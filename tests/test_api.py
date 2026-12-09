"""Contract + decision tests for the Larkfield Home Email Triage service.

Runs the real FastAPI app through TestClient with a temporary SQLite DB and a
temporary prepared catalog, and with the LLM disabled (deterministic, offline).

Run:
    python -m unittest tests.test_api -v
    python -m unittest discover -s tests -v
"""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_TMP = Path(tempfile.mkdtemp(prefix="larkfield-tests-"))

# Configure before importing the app (Config is read at import time).
os.environ["DATA_DIR"] = str(ROOT / "assessment_data")
os.environ["CATALOG_PATH"] = str(_TMP / "catalog.json")
os.environ["DATABASE_PATH"] = str(_TMP / "app.db")
os.environ["LLM_ENABLED"] = "0"
os.environ["ENABLE_DAMAGE_EXTENSION"] = "1"

from fastapi.testclient import TestClient  # noqa: E402

from src.app import app  # noqa: E402

CASES = json.loads((ROOT / "tests" / "cases.json").read_text())["cases"]
INBOX = {
    t["ticket_id"]: t
    for t in json.loads((ROOT / "assessment_data" / "tickets" / "support_inbox_export.json").read_text())
}
PUBLIC = {
    t["ticket_id"]: t
    for t in json.loads((ROOT / "assessment_data" / "inbox" / "public_tickets.json").read_text())
}


def _ticket(case: dict) -> dict:
    if case["source"] == "inbox":
        return INBOX[case["ticket_id"]]
    if case["source"] == "public":
        return PUBLIC[case["ticket_id"]]
    return case["ticket"]


class ServiceContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.client = TestClient(app)

    def _post(self, case: dict) -> dict:
        response = self.client.post("/tickets", json=_ticket(case))
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def _ledger_entry(self, run_id: str):
        rows = self.client.get("/ledger").json()
        return next((row for row in rows if row["run_id"] == run_id), None)

    def test_health(self):
        response = self.client.get("/health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok"})

    def test_case_suite(self):
        for case in CASES:
            with self.subTest(case=case["id"]):
                run = self._post(case)
                entry = self._ledger_entry(run["run_id"])
                expected = case["expected"]

                # Response shape (contract fields present).
                for field in [
                    "ticket_id", "run_id", "ticket_type", "resolved", "outcome", "reason_codes",
                    "checks", "human_approval_required", "approver_role", "draft_reply", "trace",
                ]:
                    self.assertIn(field, run)
                self.assertIn(run["ticket_type"], {"REFUND", "RETURN", "ORDER_STATUS", "DELIVERY_ISSUE", "OTHER"})
                self.assertIn(run["outcome"], {
                    "PROCEED", "PROCEED_MODIFIED", "PEND", "ESCALATE", "REJECT", "INVALID_REQUEST", "UNABLE_TO_VERIFY",
                })
                self.assertIsInstance(run["checks"], list)
                for key in ("model_calls", "tools_called", "documents_used", "cost_usd"):
                    self.assertIn(key, run["trace"])
                self.assertEqual(set(run["draft_reply"]), {"to", "subject", "body"})
                self.assertIsNotNone(entry)

                # Decision expectations.
                self.assertEqual(run["outcome"], expected["outcome"])
                self.assertEqual(run["human_approval_required"], expected["human_approval_required"])
                self.assertEqual(run["approver_role"], expected["approver_role"])
                for reason in expected["reason_codes"]:
                    self.assertIn(reason, run["reason_codes"], f"missing {reason}")
                self.assertEqual(entry["action"], expected["ledger_action"])
                self.assertEqual(entry["status"], expected["ledger_status"])
                if expected.get("resolved_order_id") is not None:
                    self.assertEqual(run["resolved"]["order_id"], expected["resolved_order_id"])
                else:
                    self.assertIsNone(run["resolved"]["order_id"])

                if expected["amount_usd"] is not None:
                    self.assertIsNotNone(entry["amount_usd"])
                    self.assertAlmostEqual(entry["amount_usd"], expected["amount_usd"], places=2)
                    body = run["draft_reply"]["body"]
                    self.assertTrue(
                        f"{expected['amount_usd']:.2f}" in body or f"{expected['amount_usd']:,.2f}" in body,
                        "refund amount must appear in the draft reply",
                    )

                # Deterministic mode records no model calls or cost.
                self.assertEqual(run["trace"]["model_calls"], [])
                self.assertEqual(run["trace"]["cost_usd"], 0.0)

    def test_get_run_returns_same_state(self):
        run = self._post(next(c for c in CASES if c["id"] == "TC02"))
        fetched = self.client.get(f"/runs/{run['run_id']}")
        self.assertEqual(fetched.status_code, 200)
        self.assertEqual(fetched.json()["run_id"], run["run_id"])
        self.assertEqual(fetched.json()["outcome"], run["outcome"])

    def test_decision_approve_is_idempotent(self):
        run = self._post(next(c for c in CASES if c["id"] == "TC02"))  # PEND, $210
        first = self.client.post(
            f"/runs/{run['run_id']}/decision",
            json={"decision": "approve", "approver": "lead@larkfield"},
        )
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.json()["outcome"], "PROCEED")
        self.assertFalse(first.json()["human_approval_required"])

        second = self.client.post(
            f"/runs/{run['run_id']}/decision",
            json={"decision": "reject", "approver": "someone-else"},
        )
        self.assertEqual(second.status_code, 200)
        self.assertEqual(second.json()["outcome"], "PROCEED")
        self.assertEqual(second.json()["decision"]["approver"], "lead@larkfield")

        rows = [r for r in self.client.get("/ledger").json() if r["run_id"] == run["run_id"]]
        self.assertEqual(len(rows), 1, "an approved action must be recorded once")
        self.assertEqual(rows[0]["status"], "APPROVED")
        self.assertEqual(rows[0]["decided_by"], "lead@larkfield")
        self.assertAlmostEqual(rows[0]["amount_usd"], 210.0, places=2)

    def test_decision_reject(self):
        run = self._post(next(c for c in CASES if c["id"] == "TC03"))  # PEND, $185
        rejected = self.client.post(
            f"/runs/{run['run_id']}/decision",
            json={"decision": "reject", "approver": "lead@larkfield"},
        )
        self.assertEqual(rejected.status_code, 200)
        self.assertEqual(rejected.json()["outcome"], "REJECT")
        self.assertFalse(rejected.json()["human_approval_required"])

        rows = [r for r in self.client.get("/ledger").json() if r["run_id"] == run["run_id"]]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["status"], "REJECTED")

    def test_decision_on_non_pending_run_is_noop(self):
        run = self._post(next(c for c in CASES if c["id"] == "TC01"))  # auto PROCEED refund
        updated = self.client.post(
            f"/runs/{run['run_id']}/decision",
            json={"decision": "approve", "approver": "x"},
        )
        self.assertEqual(updated.status_code, 200)
        self.assertEqual(updated.json()["outcome"], "PROCEED")
        rows = [r for r in self.client.get("/ledger").json() if r["run_id"] == run["run_id"]]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["status"], "APPROVED")

    def test_unknown_run_404(self):
        self.assertEqual(self.client.get("/runs/does-not-exist").status_code, 404)
        self.assertEqual(
            self.client.post("/runs/does-not-exist/decision", json={"decision": "approve", "approver": "x"}).status_code,
            404,
        )

    def test_ledger_shape(self):
        rows = self.client.get("/ledger").json()
        self.assertIsInstance(rows, list)
        self.assertGreater(len(rows), 0)
        for row in rows:
            for field in ("run_id", "ticket_id", "action", "amount_usd", "status", "recorded_at"):
                self.assertIn(field, row)
            self.assertIn(row["action"], {"REFUND", "REPLY", "ESCALATION"})
            self.assertIn(row["status"], {"PROPOSED", "APPROVED", "REJECTED"})
            if row["action"] != "REFUND":
                self.assertIsNone(row["amount_usd"])

    def test_invalid_ticket_returns_422(self):
        response = self.client.post("/tickets", json={"ticket_id": "bad"})
        self.assertEqual(response.status_code, 422)


if __name__ == "__main__":
    unittest.main(verbosity=2)
