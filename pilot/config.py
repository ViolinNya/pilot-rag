import os
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit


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
    chat_model: str = "gpt-5.6-luna"
    connector: ConnectorSettings | None = None

    @classmethod
    def from_env(cls):
        admin_password = os.getenv("ADMIN_PASSWORD", "")
        if len(admin_password) < 16:
            raise RuntimeError("Set ADMIN_PASSWORD to a unique secret of at least 16 characters.")
        if not os.getenv("OPENAI_API_KEY"):
            raise RuntimeError("Set OPENAI_API_KEY before starting Pilot RAG.")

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
            os.getenv("CHAT_MODEL", "gpt-5.6-luna"),
            ConnectorSettings.from_env(),
        )

    @property
    def secure_cookies(self):
        return self.public_url.startswith("https://")
