"""Vercel serverless entrypoint (ASGI FastAPI app).

Vercel gives the function a read-only filesystem except /tmp, so the prepared
catalog and the SQLite database are written under /tmp. That means runs/ledger
are ephemeral per instance (see README). Render with a disk is recommended for
durable SQLite.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("CATALOG_PATH", "/tmp/catalog.json")
os.environ.setdefault("DATABASE_PATH", "/tmp/app.db")

from src.app import app  # noqa: E402,F401  (Vercel detects the ASGI `app`)
