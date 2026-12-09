#!/usr/bin/env python3
"""Evaluation runner.

Runs every case through the HTTP contract using FastAPI's TestClient (so no
network or running server is required), checks the stated pass rule, exercises
the decision/ledger idempotency path, and writes a timestamped result file.

Examples:
  python -m eval.runner --tag after
  python -m eval.runner --tag before --no-damage-extension
  python -m eval.runner --tag llm --llm          # requires CADRA_TOKEN in env
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

CASES_PATH = ROOT / "eval" / "cases.json"
DATA_DIR = ROOT / "assessment_data"


def _utc_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _p90(values):
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, int(round(0.9 * (len(ordered) - 1))))
    return round(ordered[index], 2)


def _materialize(case, inbox, public):
    if case["source"] == "inbox":
        return inbox[case["ticket_id"]]
    if case["source"] == "public":
        return public[case["ticket_id"]]
    return case["ticket"]


def _check(case, response, ledger_entry) -> list:
    expected = case["expected"]
    failures = []

    if response["outcome"] != expected["outcome"]:
        failures.append(f"outcome {response['outcome']} != {expected['outcome']}")
    if response["human_approval_required"] != expected["human_approval_required"]:
        failures.append(
            f"human {response['human_approval_required']} != {expected['human_approval_required']}"
        )
    if response["approver_role"] != expected["approver_role"]:
        failures.append(f"approver {response['approver_role']} != {expected['approver_role']}")

    if expected.get("amount_usd") is not None:
        actual_amount = (ledger_entry or {}).get("amount_usd")
        if actual_amount is None or abs(actual_amount - expected["amount_usd"]) > 0.01:
            failures.append(f"amount {actual_amount} != {expected['amount_usd']}")

    actual_reasons = set(response.get("reason_codes") or [])
    for reason in expected.get("reason_codes") or []:
        if reason not in actual_reasons:
            failures.append(f"missing reason {reason}")

    if expected.get("ledger_action") and (ledger_entry or {}).get("action") != expected["ledger_action"]:
        failures.append(
            f"ledger action {(ledger_entry or {}).get('action')} != {expected['ledger_action']}"
        )
    if expected.get("ledger_status") and (ledger_entry or {}).get("status") != expected["ledger_status"]:
        failures.append(
            f"ledger status {(ledger_entry or {}).get('status')} != {expected['ledger_status']}"
        )

    if "resolved_order_id" in expected:
        actual_order = (response.get("resolved") or {}).get("order_id")
        if actual_order != expected["resolved_order_id"]:
            failures.append(f"resolved order {actual_order} != {expected['resolved_order_id']}")
    return failures


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--tag", default="run", help="label for the result file")
    parser.add_argument("--no-damage-extension", action="store_true", help="disable RP-3.2 §2.6 for before/after")
    parser.add_argument("--llm", action="store_true", help="enable LLM calls (needs CADRA_TOKEN)")
    parser.add_argument("--output-dir", default=str(ROOT / "eval" / "results"))
    args = parser.parse_args()

    # Environment must be set before importing the app (config is read at import).
    Path(args.output_dir).mkdir(parents=True, exist_ok=True)
    db_path = ROOT / "var" / f"eval_{args.tag}.db"
    for suffix in ("", "-wal", "-shm"):
        Path(str(db_path) + suffix).unlink(missing_ok=True)
    os.environ["DATA_DIR"] = str(DATA_DIR)
    os.environ["DATABASE_PATH"] = str(db_path)
    os.environ["LLM_ENABLED"] = "1" if args.llm else "0"
    os.environ["ENABLE_DAMAGE_EXTENSION"] = "0" if args.no_damage_extension else "1"

    from fastapi.testclient import TestClient  # noqa: E402

    from src.app import app  # noqa: E402

    client = TestClient(app)
    cases_doc = json.loads(CASES_PATH.read_text())
    inbox = {t["ticket_id"]: t for t in json.loads((DATA_DIR / "tickets" / "support_inbox_export.json").read_text())}
    public = {t["ticket_id"]: t for t in json.loads((DATA_DIR / "inbox" / "public_tickets.json").read_text())}

    results = []
    latencies, costs = [], []
    tickets_by_id = {}
    for case in cases_doc["cases"]:
        ticket = _materialize(case, inbox, public)
        tickets_by_id[case["id"]] = ticket

        start = time.perf_counter()
        response = client.post("/tickets", json=ticket).json()
        latency_ms = round((time.perf_counter() - start) * 1000, 2)
        latencies.append(latency_ms)
        costs.append(float(response.get("trace", {}).get("cost_usd", 0.0)))

        ledger = client.get("/ledger").json()
        entry = next((row for row in ledger if row["run_id"] == response["run_id"]), None)
        failures = _check(case, response, entry)
        results.append(
            {
                "id": case["id"],
                "kind": case["kind"],
                "negative": case["negative"],
                "passed": not failures,
                "failures": failures,
                "expected": case["expected"],
                "actual": {
                    "outcome": response["outcome"],
                    "human_approval_required": response["human_approval_required"],
                    "approver_role": response["approver_role"],
                    "reason_codes": response["reason_codes"],
                    "resolved": response["resolved"],
                    "amount_usd": (entry or {}).get("amount_usd"),
                    "ledger_action": (entry or {}).get("action"),
                    "ledger_status": (entry or {}).get("status"),
                },
                "latency_ms": latency_ms,
                "cost_usd": float(response.get("trace", {}).get("cost_usd", 0.0)),
                "run_id": response["run_id"],
            }
        )

    # Decision + ledger idempotency checks.
    decision_checks = {}

    def run_and_get(case_id):
        ticket = tickets_by_id[case_id]
        return client.post("/tickets", json=ticket).json()

    run = run_and_get("L-T001")  # PEND / REFUND / PROPOSED
    first = client.post(f"/runs/{run['run_id']}/decision", json={"decision": "approve", "approver": "lead@larkfield"}).json()
    second = client.post(f"/runs/{run['run_id']}/decision", json={"decision": "reject", "approver": "other@larkfield"}).json()
    rows = [r for r in client.get("/ledger").json() if r["run_id"] == run["run_id"]]
    decision_checks["approve_once"] = {
        "first_outcome": first["outcome"],
        "second_outcome": second["outcome"],
        "ledger_rows": len(rows),
        "ledger_status": rows[0]["status"] if rows else None,
        "decided_by": rows[0]["decided_by"] if rows else None,
        "passed": bool(
            first["outcome"] == "PROCEED"
            and second["outcome"] == "PROCEED"
            and len(rows) == 1
            and rows[0]["status"] == "APPROVED"
            and rows[0]["decided_by"] == "lead@larkfield"
        ),
    }

    run = run_and_get("L-T003")  # another PEND
    rejected = client.post(f"/runs/{run['run_id']}/decision", json={"decision": "reject", "approver": "lead@larkfield"}).json()
    rows = [r for r in client.get("/ledger").json() if r["run_id"] == run["run_id"]]
    decision_checks["reject"] = {
        "outcome": rejected["outcome"],
        "ledger_status": rows[0]["status"] if rows else None,
        "passed": bool(rejected["outcome"] == "REJECT" and rows and rows[0]["status"] == "REJECTED"),
    }

    run = run_and_get("L-T002")  # auto-approved refund, no human needed
    updated = client.post(f"/runs/{run['run_id']}/decision", json={"decision": "approve", "approver": "x"}).json()
    rows = [r for r in client.get("/ledger").json() if r["run_id"] == run["run_id"]]
    decision_checks["no_human_needed"] = {
        "outcome": updated["outcome"],
        "ledger_status": rows[0]["status"] if rows else None,
        "passed": bool(updated["outcome"] == "PROCEED" and rows and rows[0]["status"] == "APPROVED"),
    }

    passed = sum(1 for r in results if r["passed"])
    total = len(results)
    by_kind = {}
    for row in results:
        bucket = by_kind.setdefault(row["kind"], {"total": 0, "passed": 0})
        bucket["total"] += 1
        bucket["passed"] += int(row["passed"])

    summary = {
        "tag": args.tag,
        "timestamp_utc": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "config": {
            "llm_enabled": bool(args.llm),
            "damage_extension": not args.no_damage_extension,
        },
        "pass_rule": cases_doc["pass_rule"],
        "totals": {"cases": total, "passed": passed, "failed": total - passed, "pass_rate": round(passed / total, 4)},
        "by_kind": by_kind,
        "negatives": {
            "total": sum(1 for r in results if r["negative"]),
            "passed": sum(1 for r in results if r["negative"] and r["passed"]),
        },
        "latency_ms": {
            "median": round(statistics.median(latencies), 2) if latencies else 0.0,
            "p90": _p90(latencies),
            "max": round(max(latencies), 2) if latencies else 0.0,
        },
        "cost_usd": {
            "total": round(sum(costs), 8),
            "median_per_request": round(statistics.median(costs), 8) if costs else 0.0,
        },
        "decision_checks": decision_checks,
        "cases": results,
    }

    out_path = Path(args.output_dir) / f"{args.tag}_{_utc_stamp()}.json"
    out_path.write_text(json.dumps(summary, indent=2))

    print(f"tag={args.tag} cases={total} passed={passed} failed={total - passed} pass_rate={passed / total:.1%}")
    for row in results:
        if not row["passed"]:
            print(f"  FAIL {row['id']}: {'; '.join(row['failures'])}")
    for name, check in decision_checks.items():
        print(f"  decision[{name}] passed={check['passed']}")
    print(f"  latency median={summary['latency_ms']['median']}ms p90={summary['latency_ms']['p90']}ms")
    print(f"  cost total=${summary['cost_usd']['total']:.6f} median=${summary['cost_usd']['median_per_request']:.6f}")
    print(f"wrote {out_path}")
    return 0 if passed == total and all(c["passed"] for c in decision_checks.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
