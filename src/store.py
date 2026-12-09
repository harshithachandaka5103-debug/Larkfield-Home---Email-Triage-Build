"""SQLite persistence for runs and the action ledger.

Idempotency: exactly one ledger row per (run_id, action). The first decision
transitions that row and later decisions are no-ops (RP-3.2 §3.3).
"""
from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path
from typing import List, Optional

from .normalize import utc_now_iso

_SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY,
    ticket_id TEXT NOT NULL,
    ticket_json TEXT NOT NULL,
    response_json TEXT NOT NULL,
    outcome TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ledger (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    ticket_id TEXT NOT NULL,
    action TEXT NOT NULL,
    amount_cents INTEGER,
    status TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    decided_at TEXT,
    decided_by TEXT,
    UNIQUE(run_id, action)
);
"""


class Store:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.executescript(_SCHEMA)
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA foreign_keys=ON;")
            self._conn.commit()

    def _row_to_run(self, row: sqlite3.Row) -> dict:
        return json.loads(row["response_json"])

    def create_run(self, run_id: str, ticket: dict, response: dict, action: str, status: str, amount_cents: Optional[int]) -> dict:
        now = utc_now_iso()
        with self._lock:
            self._conn.execute(
                "INSERT INTO runs(run_id, ticket_id, ticket_json, response_json, outcome, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    run_id,
                    response["ticket_id"],
                    json.dumps(ticket),
                    json.dumps(response),
                    response["outcome"],
                    now,
                    now,
                ),
            )
            self._conn.execute(
                "INSERT OR IGNORE INTO ledger(run_id, ticket_id, action, amount_cents, status, recorded_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (run_id, response["ticket_id"], action, amount_cents, status, now),
            )
            self._conn.commit()
        return response

    def get_run(self, run_id: str) -> Optional[dict]:
        with self._lock:
            row = self._conn.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
        return self._row_to_run(row) if row else None

    def apply_decision(self, run_id: str, decision: str, approver: str) -> Optional[dict]:
        now = utc_now_iso()
        with self._lock:
            try:
                self._conn.execute("BEGIN IMMEDIATE")
                row = self._conn.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
                if row is None:
                    self._conn.rollback()
                    return None
                response = self._row_to_run(row)

                ledger = self._conn.execute(
                    "SELECT * FROM ledger WHERE run_id = ? ORDER BY id LIMIT 1", (run_id,)
                ).fetchone()
                if ledger is None:
                    self._conn.rollback()
                    return response

                # Idempotent: an action is recorded/decided exactly once.
                if ledger["status"] in ("APPROVED", "REJECTED"):
                    self._conn.rollback()
                    return response

                new_status = "APPROVED" if decision == "approve" else "REJECTED"
                self._conn.execute(
                    "UPDATE ledger SET status = ?, decided_at = ?, decided_by = ? WHERE id = ?",
                    (new_status, now, approver, ledger["id"]),
                )

                if decision == "approve":
                    if response.get("outcome") == "PEND":
                        response["outcome"] = (
                            "PROCEED_MODIFIED" if "PARTIAL_LINES" in response.get("reason_codes", []) else "PROCEED"
                        )
                else:
                    response["outcome"] = "REJECT"

                response["human_approval_required"] = False
                response["approver_role"] = None
                response["decision"] = {
                    "decision": decision,
                    "approver": approver,
                    "decided_at": now,
                    "ledger_status": new_status,
                }
                self._conn.execute(
                    "UPDATE runs SET response_json = ?, outcome = ?, updated_at = ? WHERE run_id = ?",
                    (json.dumps(response), response["outcome"], now, run_id),
                )
                self._conn.commit()
                return response
            except Exception:
                self._conn.rollback()
                raise

    def list_ledger(self) -> List[dict]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM ledger ORDER BY id").fetchall()
        entries = []
        for row in rows:
            cents = row["amount_cents"]
            entries.append(
                {
                    "run_id": row["run_id"],
                    "ticket_id": row["ticket_id"],
                    "action": row["action"],
                    "amount_usd": (cents / 100.0) if cents is not None else None,
                    "status": row["status"],
                    "recorded_at": row["recorded_at"],
                    "decided_at": row["decided_at"],
                    "decided_by": row["decided_by"],
                }
            )
        return entries

    def close(self) -> None:
        with self._lock:
            self._conn.close()
