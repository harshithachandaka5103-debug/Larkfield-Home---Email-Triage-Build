#!/usr/bin/env python3
"""Run the service, reading the port from PORT (via Config)."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import uvicorn  # noqa: E402

from src.config import Config  # noqa: E402


def main() -> None:
    config = Config.load()
    uvicorn.run("src.app:app", host="0.0.0.0", port=config.port)


if __name__ == "__main__":
    main()
