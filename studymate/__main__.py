"""Run the API: python -m studymate"""
from __future__ import annotations

import logging

import uvicorn

from .config import SETTINGS


def main() -> None:
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    uvicorn.run("studymate.app:app", host=SETTINGS.host, port=SETTINGS.port,
                log_level="info", access_log=False)


if __name__ == "__main__":
    main()
