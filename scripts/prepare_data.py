#!/usr/bin/env python3
"""One-command, reproducible data preparation.

Usage: python scripts/prepare_data.py
Reads assessment_data/ (read-only) and writes var/catalog.json + var/prep_report.json.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.config import Config  # noqa: E402
from src.prepare import write_outputs  # noqa: E402


def main() -> int:
    config = Config.load()
    report_path = config.catalog_path.parent / "prep_report.json"
    report = write_outputs(config.data_dir, config.catalog_path, report_path)
    print(json.dumps(report, indent=2))
    print(f"\nWrote {config.catalog_path}")
    print(f"Wrote {report_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
