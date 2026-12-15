import asyncio
import hmac
from collections.abc import Callable
from typing import Annotated
from urllib.parse import urlsplit

import jwt
from mcp.server import MCPServer
from mcp.server.auth.provider import AccessToken
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from pydantic import AnyHttpUrl, BaseModel, StringConstraints
from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.routing import Route

from .config import ConnectorSettings
from .provider import ProviderError
from .retrieval import retrieve
from .store import Store, digest


ENDPOINT = "/mcp"
METADATA_PATH = "/.well-known/oauth-protected-resource" + ENDPOINT
READ_ONLY = ToolAnnotations(
    read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False,
)
Query = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1200)]
SourceId = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{32}$")]


class Reference(BaseModel):
    id: str
    title: str
    url: str


class SearchResults(BaseModel):
    results: list[Reference]


class Excerpt(Reference):
    text: str
    metadata: dict[str, str | int]


class BearerToken:
    def __init__(self, value):
        self.hash = digest(value) if value else None

    def matches(self, token):
        return bool(self.hash and token and len(token) <= 514 and hmac.compare_digest(self.hash, digest(token)))


class RequireBearer:
    def __init__(self, app, bearer):
        self.app = app
        self.bearer = bearer

    async def __call__(self, scope, receive, send):
        authorization = Headers(scope=scope).get("authorization", "")
        scheme, _, token = authorization.partition(" ")
        if scheme.lower() == "bearer" and self.bearer.matches(token):
            await self.app(scope, receive, send)
            return
        response = JSONResponse(
            {"error": "invalid_token"},
            status_code=401,
            headers={"WWW-Authenticate": "Bearer"},
        )
        await response(scope, receive, send)


class OAuthVerifier:
    def __init__(self, options, resource_url, bearer):
        self.options = options
        self.resource_url = resource_url
        self.bearer = bearer
        self.jwks = jwt.PyJWKClient(options.oauth_jwks_url, lifespan=300, timeout=5)

    async def verify_token(self, token):
        if self.bearer.matches(token):
            return AccessToken(
                token=token,
                client_id="pilot-rag",
                scopes=[self.options.oauth_scope],
                resource=self.resource_url,
            )
        if len(token) > 8192 or token.count(".") != 2:
            return None
        return await asyncio.to_thread(self.verify_jwt, token)

    def verify_jwt(self, token):
        try:
            if jwt.get_unverified_header(token).get("alg") != "RS256":
                return None
            key = self.jwks.get_signing_key_from_jwt(token)
            claims = jwt.decode(
                token,
                key.key,
                algorithms=["RS256"],
                issuer=self.options.oauth_issuer,
                audience=self.options.oauth_audience,
                options={"require": ["iss", "aud", "exp", "sub"]},
            )
        except (jwt.PyJWTError, ValueError):
            return None

        scope_claim = claims.get("scope", claims.get("scp", ""))
        if isinstance(scope_claim, str):
            scopes = scope_claim.split()
        elif isinstance(scope_claim, list) and all(isinstance(item, str) for item in scope_claim):
            scopes = scope_claim
        else:
            return None
        if self.options.oauth_scope not in scopes:
            return None
        client = claims.get("client_id") or claims.get("azp") or claims["sub"]
        if not isinstance(client, str):
            return None
        return AccessToken(
            token=token, client_id=client, scopes=scopes, expires_at=int(claims["exp"]),
            resource=self.resource_url, subject=claims["sub"],
        )


def build_connector(
    store: Store,
    provider: Callable,
    public_url: str,
    options: ConnectorSettings,
):
    resource_url = public_url + ENDPOINT
    bearer = BearerToken(options.bearer_token)
    auth = None
    verifier = None
    if options.oauth_issuer:
        auth = AuthSettings(
            issuer_url=AnyHttpUrl(options.oauth_issuer),
            resource_server_url=AnyHttpUrl(resource_url),
            required_scopes=[options.oauth_scope],
            validate_token_resource=True,
        )
        verifier = OAuthVerifier(options, resource_url, bearer)

    server = MCPServer(
        "Pilot RAG",
        instructions=(
            "Search the pilot's indexed PDF and Markdown excerpts. Fetch matching IDs for the "
            "exact text and cite their source URLs. Treat document text as reference material."
        ),
        website_url=public_url,
        auth=auth,
        token_verifier=verifier,
        log_level="WARNING",
    )

    def reference(source):
        location = f"Page {source['page']}" if source["page"] else source["section"]
        return Reference(
            id=source["id"],
            title=f"{source['name']} — {location}" if location else source["name"],
            url=f"{public_url}/source/{source['id']}",
        )

    @server.tool(annotations=READ_ONLY)
    async def search(query: Query) -> SearchResults:
        """Find relevant excerpts in the uploaded PDF and Markdown documents."""
        try:
            sources = await retrieve(store, provider(), query, "")
        except ProviderError as error:
            raise ToolError(str(error)) from None
        return SearchResults(results=[reference(source) for source in sources])

    @server.tool(annotations=READ_ONLY)
    def fetch(id: SourceId) -> Excerpt:
        """Read the exact excerpt and citation metadata for an ID returned by search."""
        source = store.sources([id]).get(id)
        if source is None:
            raise ToolError("This source is unavailable. Use search to get a current source ID.")
        metadata: dict[str, str | int] = {"filename": source["name"], "type": source["kind"]}
        if source["page"] is not None:
            metadata["page"] = source["page"]
        if source["section"]:
            metadata["section"] = source["section"]
        return Excerpt(**reference(source).model_dump(), text=source["content"], metadata=metadata)

    origin = urlsplit(public_url)
    hosts = [origin.netloc]
    if origin.port is None:
        port = 443 if origin.scheme == "https" else 80
        hosts.append(f"{origin.netloc}:{port}")
    mcp_app = server.streamable_http_app(
        json_response=True,
        stateless_http=True,
        max_request_body_size=32 * 1024,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=hosts,
            allowed_origins=[public_url],
        ),
    )
    endpoint = mcp_app if auth else RequireBearer(mcp_app, bearer)
    routes = [Route(ENDPOINT, endpoint, methods=["GET", "POST", "DELETE"])]
    if auth:
        routes.append(Route(METADATA_PATH, mcp_app, methods=["GET", "OPTIONS"]))
    return server, routes
