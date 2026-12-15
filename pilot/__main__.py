import os

import uvicorn

from .config import Settings
from .web import create_app


def prepare_volume(settings):
    if os.getenv("PILOT_DROP_PRIVILEGES") == "1" and os.geteuid() == 0:
        settings.data_dir.mkdir(parents=True, exist_ok=True)
        os.chown(settings.data_dir, 10001, 10001)
        os.setgroups([])
        os.setgid(10001)
        os.setuid(10001)


def main():
    settings = Settings.from_env()
    prepare_volume(settings)
    uvicorn.run(
        create_app(settings),
        host=os.getenv("HOST", "127.0.0.1"),
        port=int(os.getenv("PORT", "8000")),
        workers=1,
        access_log=False,
    )


if __name__ == "__main__":
    main()
