import getpass
import json
import os
import secrets
import sys
import warnings
from pathlib import Path
from urllib.parse import urlsplit

from .config import DEFAULT_CHAT_MODEL, DEFAULT_EMBEDDING_MODEL, ModelSettings, OPENAI_URL, api_base


CONFIG_NAME = "pilot-rag.local.json"
CONFIG_VARIABLES = {
    "ADMIN_PASSWORD", "OPENAI_BASE_URL", "OPENAI_API_KEY", "CHAT_MODEL", "CHAT_EXTRACTIVE",
    "EMBEDDING_BASE_URL", "EMBEDDING_API_KEY", "EMBEDDING_MODEL", "EMBEDDING_DIMENSIONS",
    "EMBEDDING_INDEX_REVISION", "PILOT_MCP_TOKEN",
}


def config_path():
    directory = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path.cwd()
    return directory / CONFIG_NAME


def load_config(path):
    if not path.exists():
        return
    try:
        values = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        raise RuntimeError(f"Could not read {path.name}. Check that it contains valid JSON.") from None
    if not isinstance(values, dict) or any(
        name not in CONFIG_VARIABLES or not isinstance(value, str) or "\0" in value
        for name, value in values.items()
    ):
        raise RuntimeError(f"Use supported settings with text values in {path.name}.")
    for name, value in values.items():
        os.environ.setdefault(name, value)
    os.environ.setdefault("DATA_DIR", str(path.parent / "data"))


def prompt(label, default=""):
    hint = f" [{default}]" if default else ""
    return input(f"{label}{hint}: ").strip() or default


def provider_key(url, name):
    if os.getenv(name):
        print(f"Using {name} from the environment for this run.")
        return ""
    if urlsplit(url).hostname != "api.openai.com" and prompt("Does this endpoint require an API key? (y/N)").lower() not in {"y", "yes"}:
        return ""
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        try:
            key = getpass.getpass("API key (hidden): ").strip()
        except getpass.GetPassWarning:
            raise RuntimeError("Run setup in an interactive terminal to enter the API key securely.") from None
    if not key:
        raise RuntimeError("Enter an API key for this endpoint.")
    return key


def configure(path):
    if path.exists():
        print(f"Starting with {path.name}. Edit that file to update the provider.")
        return
    default_chat_url = os.getenv("OPENAI_BASE_URL") or OPENAI_URL
    chat_url = api_base("OPENAI_BASE_URL", prompt("Chat API base URL", default_chat_url), OPENAI_URL)
    default_chat_model = os.getenv("CHAT_MODEL") or (DEFAULT_CHAT_MODEL if chat_url == OPENAI_URL else "")
    chat_model = prompt("Chat model ID", default_chat_model)
    if not chat_model:
        raise RuntimeError("Enter the chat model ID for your provider.")
    chat_key = provider_key(chat_url, "OPENAI_API_KEY")
    default_embedding_url = os.getenv("EMBEDDING_BASE_URL") or chat_url
    embedding_url = api_base("EMBEDDING_BASE_URL", prompt("Embedding API base URL", default_embedding_url), chat_url)
    default_embedding_model = os.getenv("EMBEDDING_MODEL") or (
        DEFAULT_EMBEDDING_MODEL if embedding_url == OPENAI_URL else ""
    )
    embedding_model = prompt("Embedding model ID", default_embedding_model)
    if not embedding_model:
        raise RuntimeError("Enter the embedding model ID for your provider.")
    embedding_key = provider_key(embedding_url, "EMBEDDING_API_KEY") if embedding_url != chat_url else ""
    values = {
        "ADMIN_PASSWORD": secrets.token_urlsafe(24),
        "OPENAI_BASE_URL": chat_url, "OPENAI_API_KEY": chat_key, "CHAT_MODEL": chat_model,
        "EMBEDDING_BASE_URL": embedding_url, "EMBEDDING_API_KEY": embedding_key, "EMBEDDING_MODEL": embedding_model,
    }
    ModelSettings.from_env(values)
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        print(f"Using {path.name} created by another setup.")
        return
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as file:
            json.dump(values, file, ensure_ascii=False, indent=2)
            file.write("\n")
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    print(f"Saved {path.name}.")
    if not os.getenv("ADMIN_PASSWORD"):
        print(f"Administrator password: {values['ADMIN_PASSWORD']}")
