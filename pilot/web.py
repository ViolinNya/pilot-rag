import asyncio
import hashlib
import hmac
import re
import secrets
import time
from contextlib import asynccontextmanager, nullcontext, suppress
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, ConfigDict, Field
from pypdf.errors import PdfReadError
from starlette.datastructures import MutableHeaders, UploadFile
from starlette.middleware.sessions import SessionMiddleware

from .config import Settings
from .connector import build_connector
from .demo import PDF_NAME, QUESTION as DEMO_QUESTION, demo_documents
from .provider import CompatibleProvider, ProviderError, check_connection
from .retrieval import extract_page, index_forever, retrieve
from .store import LimitError, Store


ROOT = Path(__file__).parent
GUEST_COOKIE = "pilot_guest"
MAX_FILE = 12 * 1024 * 1024
MAX_UPLOAD_BODY = 24 * 1024 * 1024
MAX_FILES_PER_UPLOAD = 10
LIFETIMES = {24, 168, 720}
QUESTION_LIMITS = {10, 25, 100}


class ResponseHeaders:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path = scope["path"]

        async def protected_send(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["Referrer-Policy"] = "no-referrer"
                headers["X-Content-Type-Options"] = "nosniff"
                headers["Content-Security-Policy"] = (
                    "default-src 'self'; base-uri 'none'; form-action 'self'; "
                    "frame-ancestors 'none'; object-src 'none'; img-src 'self' data:"
                )
                if not path.startswith("/static/"):
                    headers["Cache-Control"] = "no-store"
            await send(message)

        await self.app(scope, receive, protected_send)


class Question(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    question: str = Field(min_length=1, max_length=1800)
    previous_question: str = Field(default="", max_length=1800)
    preview: bool = False


def csrf_token(request):
    if "csrf" not in request.session:
        request.session["csrf"] = secrets.token_urlsafe(24)
    return request.session["csrf"]


def check_csrf(request, token):
    if not hmac.compare_digest(token.encode(), csrf_token(request).encode()):
        raise HTTPException(403, "The form expired. Reload the page and retry.")


def require_admin(request, token=None):
    if not request.session.get("admin"):
        raise HTTPException(403, "Sign in to manage this pilot.")
    if token is not None:
        check_csrf(request, token)


def format_time(timestamp):
    return datetime.fromtimestamp(timestamp, timezone.utc).strftime("%d %b %Y, %H:%M UTC")


def format_size(size):
    kib = size / 1024
    return f"{max(1, round(kib))} KB" if kib < 1024 else f"{kib / 1024:.1f} MB"


async def read_uploads(request):
    async with request.form(max_files=MAX_FILES_PER_UPLOAD, max_fields=2) as form:
        require_admin(request, str(form.get("csrf", "")))
        files = form.getlist("files")
        if not files:
            raise LimitError("Choose at least one PDF or Markdown file.")
        uploads = []
        for file in files:
            if not isinstance(file, UploadFile) or not file.filename:
                raise LimitError("Choose at least one PDF or Markdown file.")
            name = re.sub(r"[\x00-\x1f\x7f]", "", re.split(r"[/\\]", file.filename)[-1]).strip()
            suffix = Path(name).suffix.lower()
            if not name or len(name) > 160 or suffix not in (".pdf", ".md", ".markdown"):
                raise LimitError("Use PDF or Markdown files with names of up to 160 characters.")
            payload = await file.read(MAX_FILE + 1)
            if not payload or len(payload) > MAX_FILE:
                raise LimitError(f"{name} must be between 1 byte and 12 MiB.")
            if suffix == ".pdf" and b"%PDF-" not in payload[:1024]:
                raise LimitError(f"{name} does not look like a PDF.")
            uploads.append((name, "pdf" if suffix == ".pdf" else "markdown", payload))
        return uploads


def create_app(settings=None, provider_factory=CompatibleProvider):
    settings = settings or Settings.from_env()
    store = Store(settings.data_dir / "pilot.sqlite3")
    templates = Jinja2Templates(directory=ROOT / "templates")
    templates.env.filters.update(format_time=format_time, format_size=format_size)
    connector = None

    @asynccontextmanager
    async def lifespan(app):
        store.initialize(settings.models.embedding_profile)
        provider = provider_factory(settings.models)
        app.state.provider = provider
        wake = asyncio.Event()
        app.state.index_wake = wake
        worker = asyncio.create_task(index_forever(store, provider, wake), name="index-documents")
        try:
            session_manager = connector.session_manager.run() if connector else nullcontext()
            async with session_manager:
                yield
        finally:
            worker.cancel()
            with suppress(asyncio.CancelledError):
                await worker
            await provider.close()

    app = FastAPI(
        lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None,
        max_body_size=32 * 1024, form_limits={"max_fields": 12, "max_files": 0},
    )
    app.add_middleware(
        SessionMiddleware,
        secret_key=hashlib.sha256(("pilot-admin:" + settings.admin_password).encode()).hexdigest(),
        session_cookie="pilot_admin",
        max_age=12 * 3600,
        https_only=settings.secure_cookies,
        same_site="lax",
    )
    app.add_middleware(ResponseHeaders)
    app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")
    if settings.connector:
        connector, routes = build_connector(
            store, lambda: app.state.provider, settings.public_url, settings.connector,
        )
        app.router.routes.extend(routes)

    def render(request, name, status=200, **values):
        return templates.TemplateResponse(request, name, values, status_code=status)

    def fragment(name, **values):
        return templates.get_template(name).render(**values)

    def show_login(request, error=None, status=200):
        return render(request, "login.html", status, csrf=csrf_token(request), error=error)

    def not_found(request, status=404):
        return render(request, "unavailable.html", status)

    def guest_token(request):
        return request.cookies.get(GUEST_COOKIE, "")

    def can_read_sources(request):
        return request.session.get("admin") or store.invite(guest_token(request))

    @app.get("/health")
    async def health():
        return {"status": "ok"}

    @app.get("/", response_class=HTMLResponse)
    async def home(request: Request):
        if request.session.get("admin"):
            return RedirectResponse("/admin", status_code=303)
        if store.invite(guest_token(request)):
            return RedirectResponse("/chat", status_code=303)
        return show_login(request)

    @app.post("/login")
    async def login(request: Request, password: str = Form(), csrf: str = Form()):
        check_csrf(request, csrf)
        if not hmac.compare_digest(password.encode(), settings.admin_password.encode()):
            return show_login(request, "The password is incorrect.", 401)
        request.session.clear()
        request.session["admin"] = True
        return RedirectResponse("/admin", status_code=303)

    @app.post("/logout")
    async def logout(request: Request, csrf: str = Form()):
        require_admin(request, csrf)
        request.session.clear()
        return RedirectResponse("/", status_code=303)

    @app.get("/admin", response_class=HTMLResponse)
    async def admin(request: Request):
        if not request.session.get("admin"):
            return show_login(request)
        return render(
            request, "admin.html", admin=True, csrf=csrf_token(request),
            documents=store.documents(), invites=store.invites(), now=int(time.time()),
            models=settings.models, demo_question=DEMO_QUESTION, demo_pdf=PDF_NAME,
            flash=request.session.pop("flash", None),
        )

    @app.get("/admin/status")
    async def admin_status(request: Request):
        require_admin(request)
        documents = store.documents()
        return {
            "documents": fragment("documents.html", documents=documents),
            "invites": fragment("invites.html", invites=store.invites(), now=int(time.time())),
            "demo": fragment("demo.html", documents=documents, demo_question=DEMO_QUESTION, demo_pdf=PDF_NAME),
            "pending": any(document["status"] in ("queued", "indexing") for document in documents),
        }

    @app.post("/admin/check-connection")
    async def check_models(request: Request, csrf: str = Form()):
        require_admin(request, csrf)
        return await check_connection(request.app.state.provider)

    @app.post("/admin/demo")
    async def load_demo(request: Request, csrf: str = Form()):
        require_admin(request, csrf)
        try:
            count = store.add_documents(demo_documents(), skip_existing=True)
        except LimitError as error:
            request.session["flash"] = {"text": str(error), "error": True}
        else:
            if count:
                request.app.state.index_wake.set()
            message = "Demo documents queued for indexing." if count else "Demo documents are already uploaded."
            request.session["flash"] = {"text": message, "error": False}
        return RedirectResponse("/admin#demo", status_code=303)

    @app.post("/admin/upload", max_body_size=MAX_UPLOAD_BODY)
    async def upload(request: Request):
        require_admin(request)
        try:
            uploads = await read_uploads(request)
            store.add_documents(uploads)
        except LimitError as error:
            request.session["flash"] = {"text": str(error), "error": True}
        else:
            request.app.state.index_wake.set()
            request.session["flash"] = {"text": "Documents queued for indexing.", "error": False}
        return RedirectResponse("/admin", status_code=303)

    @app.post("/admin/documents/{document_id}/{action}")
    async def document_action(request: Request, document_id: str, action: str, csrf: str = Form()):
        require_admin(request, csrf)
        if action == "retry":
            changed = store.retry_document(document_id)
            request.app.state.index_wake.set()
        elif action == "remove":
            changed = store.delete_document(document_id)
        else:
            raise HTTPException(404)
        if not changed:
            raise HTTPException(404, "The document is no longer available for that action.")
        return {"ok": True}

    @app.post("/admin/invites", status_code=201)
    async def create_invite(
        request: Request,
        csrf: str = Form(),
        lifetime: int = Form(),
        question_limit: int = Form(),
    ):
        require_admin(request, csrf)
        if lifetime not in LIFETIMES or question_limit not in QUESTION_LIMITS:
            raise HTTPException(422, "Choose a listed lifetime and question limit.")
        if not any(row["status"] == "ready" for row in store.documents()):
            raise HTTPException(409, "Wait until at least one document is ready.")
        invite_id, token = store.add_invite(lifetime, question_limit)
        return {"id": invite_id, "url": f"{settings.public_url}/i/{token}"}

    @app.post("/admin/invites/{invite_id}/revoke")
    async def revoke(request: Request, invite_id: str, csrf: str = Form()):
        require_admin(request, csrf)
        if not store.revoke_invite(invite_id):
            raise HTTPException(404, "This link has already been revoked.")
        return {"ok": True}

    @app.get("/i/{token}")
    async def open_invite(request: Request, token: str):
        invite = store.invite(token)
        if not invite:
            return not_found(request)
        response = RedirectResponse("/chat", status_code=303)
        response.set_cookie(
            GUEST_COOKIE, token, httponly=True, secure=settings.secure_cookies,
            samesite="lax", max_age=max(0, invite["expires_at"] - int(time.time())),
        )
        return response

    @app.get("/chat", response_class=HTMLResponse)
    async def chat(request: Request, preview: bool = False, demo: bool = False):
        invite = store.invite(guest_token(request))
        admin_preview = bool(request.session.get("admin")) and (preview or not invite)
        if not (invite or admin_preview):
            return not_found(request, 403)
        remaining = None if admin_preview else invite["question_limit"] - invite["used"]
        return render(
            request, "chat.html", preview=admin_preview, remaining=remaining,
            initial_question=DEMO_QUESTION if demo and admin_preview else "",
        )

    @app.post("/chat/question")
    async def answer_question(request: Request, payload: Question):
        token = guest_token(request)
        invite = store.invite(token)
        admin_preview = bool(request.session.get("admin")) and (payload.preview or not invite)
        if admin_preview:
            invite = None
        if not (invite or admin_preview):
            raise HTTPException(403, "This link is expired or revoked.")
        remaining = None
        if invite:
            reserved = store.reserve_question(invite["id"])
            if reserved is None:
                raise HTTPException(429, "This guest link has reached its question limit.")
            remaining = reserved[0]
        completed = False
        try:
            provider = request.app.state.provider
            sources = await retrieve(store, provider, payload.question, payload.previous_question)
            if not sources:
                raise HTTPException(409, "There are no indexed documents in this pilot yet.")
            reply = await provider.answer(payload.question, sources, payload.previous_question)
            if invite and not store.invite(token):
                raise HTTPException(403, "This link is expired or revoked.")
            selected = list(dict.fromkeys(reply.citations))
            cited = []
            if reply.answer.strip() and selected and all(1 <= i <= len(sources) for i in selected):
                ids = [sources[i - 1]["id"] for i in selected]
                current = store.sources(ids)
                if all(chunk_id in current for chunk_id in ids):
                    cited = [current[chunk_id] for chunk_id in ids]
            completed = True
            return {
                "answer": reply.answer if cited else None,
                "citations": cited,
                "remaining": remaining,
            }
        except ProviderError as error:
            raise HTTPException(502, str(error)) from None
        finally:
            if invite and not completed:
                store.refund_question(invite["id"])

    @app.get("/source/{chunk_id}", response_class=HTMLResponse)
    async def source(request: Request, chunk_id: str):
        if not can_read_sources(request):
            return not_found(request, 403)
        record = store.sources([chunk_id]).get(chunk_id)
        if not record:
            return not_found(request)
        return render(request, "source.html", record=record)

    @app.get("/source/{chunk_id}/page.pdf")
    async def source_page(request: Request, chunk_id: str):
        if not can_read_sources(request):
            return not_found(request, 403)
        record = store.page_source(chunk_id)
        if not record or record["page"] is None:
            return not_found(request)
        try:
            data = await asyncio.to_thread(extract_page, record["payload"], record["page"])
        except (PdfReadError, ValueError, OSError, IndexError):
            raise HTTPException(422, "Could not render this PDF page.") from None
        return Response(
            data, media_type="application/pdf",
            headers={"Content-Disposition": 'inline; filename="source-page.pdf"'},
        )

    return app
