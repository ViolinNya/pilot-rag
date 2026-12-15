import json
import os
import re
import socket
import subprocess
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread

import httpx


PASSWORD = "unpublished-release-smoke-test"
TOKEN = "release-smoke-test-token-for-loopback-only"
FACT = "The handbook's approval code is MAPLE-942."
DEMO_FACT = "The Atlas pilot launches on Tuesday at 16:30 UTC."


class ModelHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == "/v1/embeddings" and request["model"] == "smoke-embed":
            result = {"data": [{"embedding": [1, 0]} for _ in request["input"]]}
        elif self.path == "/v1/chat/completions" and request["model"] == "smoke-chat":
            messages = request["messages"]
            if len(messages) == 1:
                assert messages[0]["role"] == "user" and "READY" in messages[0]["content"]
                content = "READY"
            else:
                context = json.loads(messages[1]["content"])
                fact = DEMO_FACT if context["question"] == "When does the Atlas pilot launch?" else FACT
                source = next(item["number"] for item in context["excerpts"] if fact in item["text"])
                content = f"{fact} [{source}]"
            result = {"choices": [{"message": {"content": content}}]}
        else:
            self.send_error(404)
            return
        body = json.dumps(result).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@contextmanager
def compatible_api():
    with ThreadingHTTPServer(("127.0.0.1", 0), ModelHandler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/v1"
        finally:
            server.shutdown()
            thread.join()


def csrf(response):
    return re.search(r'name="csrf" value="([^"]+)"', response.raise_for_status().text)[1]


def wait_for_health(process, client):
    deadline = time.monotonic() + 40
    while process.poll() is None and time.monotonic() < deadline:
        try:
            if client.get("/health").json() == {"status": "ok"}:
                return
        except (httpx.RequestError, ValueError):
            pass
        time.sleep(0.2)
    raise RuntimeError("The packaged server did not start.")


def check_pilot(process, origin):
    with httpx.Client(base_url=origin, trust_env=False, follow_redirects=True) as admin:
        wait_for_health(process, admin)
        sign_in = admin.get("/")
        assert "Sign in" in sign_in.text
        assert admin.get("/static/style.css").is_success
        assert admin.post("/admin/check-connection", data={"csrf": csrf(sign_in)}).status_code == 403
        page = admin.post("/login", data={"password": PASSWORD, "csrf": csrf(sign_in)})
        token = csrf(page)
        assert admin.post("/admin/check-connection", data={"csrf": "wrong"}).status_code == 403
        checks = admin.post("/admin/check-connection", data={"csrf": token}).raise_for_status().json()
        assert checks["chat"]["ok"] and checks["embeddings"]["ok"], checks
        for _ in range(2):
            admin.post("/admin/demo", data={"csrf": token}).raise_for_status()
        admin.post("/admin/upload", data={"csrf": token}, files=[
            ("files", ("Handbook.md", f"# Approvals\n\n{FACT}\n", "text/markdown")),
        ]).raise_for_status()
        for _ in range(150):
            state = admin.get("/admin/status").raise_for_status().json()
            if not state["pending"]:
                break
            time.sleep(0.1)
        assert state["documents"].count('data-status="ready"') == 3, state
        assert "Try the sample question" in state["demo"]
        preview = admin.get("/chat?preview=true&demo=true").raise_for_status()
        assert ">When does the Atlas pilot launch?</textarea>" in preview.text
        invite = admin.post("/admin/invites", data={
            "csrf": token, "lifetime": 24, "question_limit": 10,
        }).raise_for_status().json()

    question = "What is the handbook's approval code?"
    with httpx.Client(base_url=origin, trust_env=False, follow_redirects=True) as guest:
        assert guest.get(invite["url"]).raise_for_status().url.path == "/chat"
        answer = guest.post("/chat/question", json={"question": question}).raise_for_status().json()
        assert answer["answer"] == FACT and answer["remaining"] == 9, answer
        source, = answer["citations"]
        assert source["name"] == "Handbook.md" and source["section"] == "Approvals", source
        assert "MAPLE-942" in guest.get(f'/source/{source["id"]}').raise_for_status().text

        demo_question = "When does the Atlas pilot launch?"
        answer = guest.post("/chat/question", json={"question": demo_question}).raise_for_status().json()
        assert answer["answer"] == DEMO_FACT and answer["remaining"] == 8, answer
        demo, = answer["citations"]
        assert demo["page"] == 2 and demo["kind"] == "pdf", demo
        pdf = guest.get(f'/source/{demo["id"]}/page.pdf').raise_for_status()
        assert pdf.headers["content-type"] == "application/pdf" and pdf.content.startswith(b"%PDF-")

        headers = {"Accept": "application/json, text/event-stream", "MCP-Protocol-Version": "2025-11-25"}
        search = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
            "name": "search", "arguments": {"query": question},
        }}
        assert guest.post("/mcp", headers=headers, json=search).status_code == 401
        headers["Authorization"] = f"Bearer {TOKEN}"
        result = guest.post("/mcp", headers=headers, json=search).raise_for_status().json()["result"]
        hit = next(hit for hit in result["structuredContent"]["results"] if hit["id"] == source["id"])
        fetch = {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {
            "name": "fetch", "arguments": {"id": hit["id"]},
        }}
        result = guest.post("/mcp", headers=headers, json=fetch).raise_for_status().json()["result"]
        assert FACT in result["structuredContent"]["text"], result


def verify(executable):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    origin = f"http://127.0.0.1:{port}"
    with compatible_api() as upstream, TemporaryDirectory(prefix="pilot-rag-smoke-") as directory:
        data_dir = Path(directory)
        env = dict(os.environ, ADMIN_PASSWORD=PASSWORD, DATA_DIR=str(data_dir), HOST="127.0.0.1",
                   PORT=str(port), PUBLIC_BASE_URL=origin, OPENAI_BASE_URL=upstream, OPENAI_API_KEY="",
                   CHAT_MODEL="smoke-chat", EMBEDDING_BASE_URL="", EMBEDDING_MODEL="smoke-embed",
                   EMBEDDING_API_KEY="", EMBEDDING_DIMENSIONS="", PILOT_MCP_TOKEN=TOKEN, NO_PROXY="127.0.0.1",
                   PILOT_DROP_PRIVILEGES="0")
        log_path = data_dir / "server.log"
        try:
            with log_path.open("wb") as log:
                process = subprocess.Popen([str(executable)], cwd=executable.parent, env=env,
                                           stdout=log, stderr=subprocess.STDOUT)
                try:
                    check_pilot(process, origin)
                finally:
                    if process.poll() is None:
                        process.terminate()
                    process.wait(timeout=10)
        except Exception:
            print(log_path.read_text(errors="replace"), flush=True)
            raise
