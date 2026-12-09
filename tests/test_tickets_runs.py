"""Tests focused on POST /tickets and GET /runs/{run_id}.

Every case is posted, then fetched by run id and compared field-for-field. Also
covers run-id uniqueness, pending-run persistence, decision reflection, 404s, and
resolved identity for valid vs invalid senders.

Run:
    python -m unittest tests.test_tickets_runs -v
"""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_TMP = Path(tempfile.mkdtemp(prefix="larkfield-tickets-"))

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
REQUIRED_FIELDS = {
    "ticket_id", "run_id", "ticket_type", "resolved", "outcome", "reason_codes",
    "checks", "human_approval_required", "approver_role", "draft_reply", "trace",
}


def _ticket(case: dict) -> dict:
    if case["source"] == "inbox":
        return INBOX[case["ticket_id"]]
    if case["source"] == "public":
        return PUBLIC[case["ticket_id"]]
    return case["ticket"]


class TicketRunTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.client = TestClient(app)

    def _post(self, case: dict) -> dict:
        response = self.client.post("/tickets", json=_ticket(case))
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_post_then_get_is_identical_for_all_cases(self):
        for case in CASES:
            with self.subTest(case=case["id"]):
                run = self._post(case)
                self.assertTrue(REQUIRED_FIELDS.issubset(run.keys()), REQUIRED_FIELDS - set(run.keys()))
                self.assertTrue(run["run_id"])
                self.assertEqual(run["ticket_id"], _ticket(case)["ticket_id"])

                fetched = self.client.get(f"/runs/{run['run_id']}")
                self.assertEqual(fetched.status_code, 200)
                self.assertEqual(fetched.json(), run, "GET /runs must return the stored run unchanged")

    def test_each_post_creates_a_unique_run(self):
        case = next(c for c in CASES if c["id"] == "TC01")
        first = self._post(case)
        second = self._post(case)
        self.assertNotEqual(first["run_id"], second["run_id"])
        self.assertEqual(first["ticket_id"], second["ticket_id"])
        self.assertEqual(first["outcome"], second["outcome"])

        for run in (first, second):
            fetched = self.client.get(f"/runs/{run['run_id']}").json()
            self.assertEqual(fetched["run_id"], run["run_id"])

    def test_get_is_stable_and_does_not_mutate(self):
        run = self._post(next(c for c in CASES if c["id"] == "TC02"))
        snapshots = [self.client.get(f"/runs/{run['run_id']}").json() for _ in range(3)]
        self.assertEqual(snapshots[0], snapshots[1])
        self.assertEqual(snapshots[1], snapshots[2])
        self.assertEqual(snapshots[0]["outcome"], "PEND")

    def test_pending_run_persists_until_decision_then_get_reflects_update(self):
        run = self._post(next(c for c in CASES if c["id"] == "TC02"))  # PEND
        waiting_1 = self.client.get(f"/runs/{run['run_id']}").json()
        waiting_2 = self.client.get(f"/runs/{run['run_id']}").json()
        self.assertEqual(waiting_1["outcome"], "PEND")
        self.assertTrue(waiting_2["human_approval_required"])

        decided = self.client.post(
            f"/runs/{run['run_id']}/decision",
            json={"decision": "approve", "approver": "lead@larkfield"},
        ).json()
        self.assertEqual(decided["outcome"], "PROCEED")

        after = self.client.get(f"/runs/{run['run_id']}").json()
        self.assertEqual(after, decided)
        self.assertFalse(after["human_approval_required"])
        self.assertEqual(after["decision"]["approver"], "lead@larkfield")

    def test_unknown_run_returns_404(self):
        self.assertEqual(self.client.get("/runs/nope").status_code, 404)
        self.assertEqual(self.client.get("/runs/nope").json()["detail"], "run not found")

    def test_resolved_identity_valid_vs_invalid(self):
        valid = self._post(next(c for c in CASES if c["id"] == "TC01"))
        self.assertEqual(valid["resolved"], {"order_id": "LF-100201", "customer_id": "C10001"})

        for case_id in ("TC11", "TC12"):  # not-found and mismatch
            run = self._post(next(c for c in CASES if c["id"] == case_id))
            self.assertIsNone(run["resolved"]["order_id"])
            self.assertIsNone(run["resolved"]["customer_id"])

    def test_messy_sender_still_resolves(self):
        # T001 arrives with leading/trailing spaces and uppercase.
        run = self._post(next(c for c in CASES if c["id"] == "TC02"))
        self.assertEqual(run["resolved"]["customer_id"], "C10000")
        self.assertEqual(run["draft_reply"]["to"], "asha.shah0@mail.example")


if __name__ == "__main__":
    unittest.main(verbosity=2)
