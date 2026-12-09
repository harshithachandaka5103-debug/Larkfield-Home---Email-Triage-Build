"""Compatibility entry point.

The implemented service lives in src/app.py (FastAPI) and is started via
`python scripts/serve.py` or `uvicorn src.app:app`. Running this module starts
the same service and honours the PORT environment variable.
"""
from __future__ import annotations

from .config import Config


def main() -> None:
    import uvicorn

    config = Config.load()
    uvicorn.run("src.app:app", host="0.0.0.0", port=config.port)


if __name__ == "__main__":
    main()
