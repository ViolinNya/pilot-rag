import os
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    admin_password: str
    public_url: str
    chat_model: str = "gpt-5.6-luna"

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
        )

    @property
    def secure_cookies(self):
        return self.public_url.startswith("https://")
