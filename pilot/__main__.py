import argparse
import asyncio
import os
import sys

import uvicorn

from .config import ModelSettings, Settings
from .evaluation import evaluate, report
from .local_setup import config_path, configure, load_config
from .provider import ProviderError
from .web import create_app


def prepare_volume(settings):
    if os.getenv("PILOT_DROP_PRIVILEGES") == "1" and os.geteuid() == 0:
        settings.data_dir.mkdir(parents=True, exist_ok=True)
        os.chown(settings.data_dir, 10001, 10001)
        os.setgroups([])
        os.setgid(10001)
        os.setuid(10001)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="pilot-rag", description="Run a guest chat over your documents.")
    commands = parser.add_subparsers(dest="command")
    commands.add_parser("setup", help="Create local configuration and start the app.")
    evaluation = commands.add_parser("evaluate", help="Measure retrieval, citations, and refusals on sample documents.")
    evaluation.add_argument("--json", action="store_true", help="Write the detailed evaluation as JSON.")
    args = parser.parse_args(argv)
    path = config_path()
    try:
        if args.command == "setup":
            configure(path)
        load_config(path)
        if args.command == "evaluate":
            models = ModelSettings.from_env()
            return report(asyncio.run(evaluate(models)), models, as_json=args.json)
        settings = Settings.from_env()
    except (RuntimeError, ProviderError, OSError, EOFError) as error:
        print(f"Pilot RAG: {error or 'Setup input ended before configuration was saved.'}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130
    prepare_volume(settings)
    if args.command == "setup":
        print(f"Open {settings.public_url} in your browser.", flush=True)
    uvicorn.run(
        create_app(settings),
        host=os.getenv("HOST", "127.0.0.1"),
        port=int(os.getenv("PORT", "8000")),
        workers=1,
        access_log=False,
    )


if __name__ == "__main__":
    raise SystemExit(main())
