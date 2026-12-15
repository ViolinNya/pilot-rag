import hashlib
import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit


OPENAI_URL = "https://api.openai.com/v1"
DEFAULT_CHAT_MODEL = "gpt-5.6-luna"
DEFAULT_EMBEDDING_MODEL = "text-embedding-3-small"
LEGACY_DIMENSIONS = 512
MAX_EMBEDDING_DIMENSIONS = 8192


def api_base(variable, default):
    value = (os.getenv(variable) or default).strip().rstrip("/")
    try:
        url = urlsplit(value)
        if (
            url.scheme in ("http", "https") and url.hostname
            and url.username is None and not url.query and not url.fragment
            and not any(character.isspace() for character in value)
        ):
            _ = url.port
            if url.hostname == "api.openai.com" and url.scheme != "https":
                raise RuntimeError(f"{variable} must use HTTPS for the OpenAI API.")
            return url._replace(netloc=url.netloc.lower()).geturl()
    except ValueError:
        pass
    raise RuntimeError(f"{variable} must be an HTTP(S) API base URL without credentials, query, or fragment.")


@dataclass(frozen=True)
class Endpoint:
    base_url: str
    model: str
    api_key: str = field(default="", repr=False)


@dataclass(frozen=True)
class ModelSettings:
    chat: Endpoint = Endpoint(OPENAI_URL, DEFAULT_CHAT_MODEL)
    embeddings: Endpoint = Endpoint(OPENAI_URL, DEFAULT_EMBEDDING_MODEL)
    dimensions: int | None = LEGACY_DIMENSIONS
    index_revision: str = ""

    @classmethod
    def from_env(cls):
        chat_url = api_base("OPENAI_BASE_URL", OPENAI_URL)
        embedding_url = api_base("EMBEDDING_BASE_URL", chat_url)
        chat_key = os.getenv("OPENAI_API_KEY", "").strip()
        embedding_key = os.getenv("EMBEDDING_API_KEY", "").strip() or (
            chat_key if embedding_url == chat_url else ""
        )
        for url, key, variable in (
            (chat_url, chat_key, "OPENAI_API_KEY"),
            (embedding_url, embedding_key, "EMBEDDING_API_KEY"),
        ):
            if urlsplit(url).hostname == "api.openai.com" and not key:
                raise RuntimeError(f"Set {variable} to use the OpenAI API.")

        chat_model = (os.getenv("CHAT_MODEL") or DEFAULT_CHAT_MODEL).strip()
        embedding_model = (os.getenv("EMBEDDING_MODEL") or DEFAULT_EMBEDDING_MODEL).strip()
        if not chat_model or not embedding_model:
            raise RuntimeError("CHAT_MODEL and EMBEDDING_MODEL must contain model IDs.")
        dimensions = None
        requested = os.getenv("EMBEDDING_DIMENSIONS", "").strip()
        if requested:
            if not re.fullmatch(r"[0-9]{1,4}", requested) or not 1 <= int(requested) <= MAX_EMBEDDING_DIMENSIONS:
                raise RuntimeError(f"EMBEDDING_DIMENSIONS must be between 1 and {MAX_EMBEDDING_DIMENSIONS}.")
            dimensions = int(requested)
        elif embedding_url == OPENAI_URL and embedding_model == DEFAULT_EMBEDDING_MODEL:
            dimensions = LEGACY_DIMENSIONS
        return cls(
            chat=Endpoint(chat_url, chat_model, chat_key),
            embeddings=Endpoint(embedding_url, embedding_model, embedding_key),
            dimensions=dimensions,
            index_revision=os.getenv("EMBEDDING_INDEX_REVISION", "").strip(),
        )

    @property
    def embedding_profile(self):
        values = (self.embeddings.base_url, self.embeddings.model, self.dimensions, self.index_revision)
        return hashlib.sha256(json.dumps(values).encode()).hexdigest()


LEGACY_EMBEDDING_PROFILE = ModelSettings().embedding_profile


@dataclass(frozen=True)
class ConnectorSettings:
    bearer_token: str | None = None
    oauth_issuer: str | None = None
    oauth_jwks_url: str | None = None
    oauth_audience: str | None = None
    oauth_scope: str = "pilot:read"

    @classmethod
    def from_env(cls):
        bearer = os.getenv("PILOT_MCP_TOKEN") or None
        issuer = os.getenv("PILOT_MCP_OAUTH_ISSUER") or None
        jwks_url = os.getenv("PILOT_MCP_OAUTH_JWKS_URL") or None
        audience = os.getenv("PILOT_MCP_OAUTH_AUDIENCE") or None
        scope = os.getenv("PILOT_MCP_OAUTH_SCOPE", "pilot:read")

        if bearer and not re.fullmatch(r"[A-Za-z0-9._~+/-]{32,512}={0,2}", bearer):
            raise RuntimeError("PILOT_MCP_TOKEN must be a random bearer token of at least 32 characters.")
        if any((issuer, jwks_url, audience)) and not all((issuer, jwks_url, audience)):
            raise RuntimeError("Set the MCP OAuth issuer, JWKS URL and audience together.")
        for value in (issuer, jwks_url):
            if value:
                url = urlsplit(value)
                if url.scheme != "https" or not url.hostname or url.username is not None or url.query or url.fragment:
                    raise RuntimeError("The MCP OAuth issuer and JWKS URL must be HTTPS URLs without credentials.")
        if issuer and not re.fullmatch(r"[A-Za-z0-9._:/-]{1,128}", scope):
            raise RuntimeError("PILOT_MCP_OAUTH_SCOPE must contain one OAuth scope.")
        if bearer or issuer:
            return cls(bearer, issuer, jwks_url, audience, scope)
        return None


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    admin_password: str
    public_url: str
    models: ModelSettings = ModelSettings()
    connector: ConnectorSettings | None = None

    @classmethod
    def from_env(cls):
        admin_password = os.getenv("ADMIN_PASSWORD", "")
        if len(admin_password) < 16:
            raise RuntimeError("Set ADMIN_PASSWORD to a unique secret of at least 16 characters.")
        volume = os.getenv("RAILWAY_VOLUME_MOUNT_PATH")
        if os.getenv("RAILWAY_PROJECT_ID") and not volume:
            raise RuntimeError("Attach a persistent Railway volume at /data.")
        domain = os.getenv("RAILWAY_PUBLIC_DOMAIN")
        port = os.getenv("PORT", "8000")
        default_url = f"https://{domain}" if domain else f"http://localhost:{port}"
        public_url = os.getenv("PUBLIC_BASE_URL") or default_url
        url = urlsplit(public_url)
        if (
            not url.hostname or url.username is not None
            or url.path not in ("", "/") or url.query or url.fragment
            or (url.scheme != "https" and not (
                url.scheme == "http" and url.hostname in ("localhost", "127.0.0.1", "::1")
            ))
        ):
            raise RuntimeError("PUBLIC_BASE_URL must be an HTTPS origin or a local HTTP origin.")
        return cls(
            Path(volume or os.getenv("DATA_DIR", "data")),
            admin_password,
            public_url.rstrip("/"),
            ModelSettings.from_env(),
            ConnectorSettings.from_env(),
        )

    @property
    def secure_cookies(self):
        return self.public_url.startswith("https://")
