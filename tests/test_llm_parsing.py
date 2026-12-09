"""How the LLM is parsed and how it feeds decisions — all offline.

No network calls: the HTTP layer and `_chat` are faked, so these tests pin the
parsing rules, token/cost accounting, JSON extraction, merge behavior, draft
validation, fallback, and the end-to-end POST/GET path with a patched LLM.

Run:
    python -m unittest tests.test_llm_parsing -v
"""
from __future__ import annotations

import dataclasses
import json
import os
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_TMP = Path(tempfile.mkdtemp(prefix="larkfield-llm-"))

os.environ["DATA_DIR"] = str(ROOT / "assessment_data")
os.environ["CATALOG_PATH"] = str(_TMP / "catalog.json")
os.environ["DATABASE_PATH"] = str(_TMP / "app.db")
os.environ["LLM_ENABLED"] = "0"
os.environ["ENABLE_DAMAGE_EXTENSION"] = "1"

from src.catalog import ensure_catalog  # noqa: E402
from src.config import Config  # noqa: E402
from src.llm import CallInfo, LLMClient, LLMResult, _extract_json  # noqa: E402
from src.policy import deterministic_extraction, evaluate, merge_extraction  # noqa: E402

INBOX = {
    t["ticket_id"]: t
    for t in json.loads((ROOT / "assessment_data" / "tickets" / "support_inbox_export.json").read_text())
}


# --------------------------------------------------------------------------- #
# Fakes
# --------------------------------------------------------------------------- #
class FakeResp:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self.payload


class FakeHTTP:
    def __init__(self, payload=None, error=None):
        self.payload = payload
        self.error = error

    def post(self, url, json=None, headers=None):
        if self.error:
            raise self.error
        return FakeResp(self.payload)


class FakeLLM:
    """Minimal stand-in for LLMClient used by the policy engine."""

    def __init__(self, extract_result: LLMResult, draft_result: LLMResult):
        self.enabled = True
        self._extract_result = extract_result
        self._draft_result = draft_result

    def extract(self, ticket, known_products):
        return self._extract_result

    def draft(self, facts):
        return self._draft_result


def _result(data=None, calls=None, error=None) -> LLMResult:
    return LLMResult(data, calls or [], error)


def _ticket(ticket_id: str, body: str, received="2026-10-13T10:00:00+00:00", photo=False, sender="arjun.rossi26@mail.example") -> dict:
    attachments = [{"file_name": "p.jpg", "content_type": "image/jpeg", "content_base64": ""}] if photo else []
    return {
        "ticket_id": ticket_id,
        "received_at": received,
        "channel": "email",
        "from": sender,
        "to": "support@larkfield.example",
        "subject": "Test ticket",
        "body": body,
        "attachments": attachments,
    }


class ExtractJsonTests(unittest.TestCase):
    def test_plain_json(self):
        self.assertEqual(_extract_json('{"a": 1}'), {"a": 1})

    def test_fenced_json(self):
        self.assertEqual(_extract_json('```json\n{"a": 1}\n```'), {"a": 1})

    def test_prose_around_json(self):
        self.assertEqual(_extract_json('Here you go: {"a": 1} — done'), {"a": 1})

    def test_invalid_returns_none(self):
        self.assertIsNone(_extract_json("not json at all"))

    def test_truncated_returns_none(self):
        self.assertIsNone(_extract_json('{"ticket_type": "REFUND", "product_names": ["x"'))


class ChatParsingTests(unittest.TestCase):
    def setUp(self):
        self.config = dataclasses.replace(Config.load(), llm_enabled=True, token="test-token")
        self.client = LLMClient(self.config)

    def _payload(self, content="{\"ok\": true}", tokens=(10, 5), cost=None, model="deepseek/deepseek-v4.1-flash-1017"):
        usage = {"prompt_tokens": tokens[0], "completion_tokens": tokens[1]}
        if cost is not None:
            usage["cost"] = cost
        return {
            "model": model,
            "choices": [{"message": {"content": content}}],
            "usage": usage,
        }

    def test_model_id_tokens_and_fallback_cost(self):
        self.client._client = FakeHTTP(self._payload(tokens=(10, 5)))
        content, call, error = self.client._chat("s", "u", 10)
        self.assertIsNone(error)
        self.assertEqual(content, '{"ok": true}')
        self.assertEqual(call.model, "deepseek/deepseek-v4.1-flash-1017")
        self.assertEqual(call.input_tokens, 10)
        self.assertEqual(call.output_tokens, 5)
        expected = (10 * self.config.input_price_per_1m + 5 * self.config.output_price_per_1m) / 1_000_000
        self.assertAlmostEqual(call.cost_usd, expected, places=8)

    def test_provider_reported_cost_is_used(self):
        self.client._client = FakeHTTP(self._payload(cost=0.000123))
        _, call, _ = self.client._chat("s", "u", 10)
        self.assertEqual(call.cost_usd, 0.000123)

    def test_malformed_response(self):
        self.client._client = FakeHTTP({"model": "x", "choices": []})
        content, call, error = self.client._chat("s", "u", 10)
        self.assertIsNone(content)
        self.assertIsNone(call)
        self.assertEqual(error, "malformed LLM response")

    def test_http_error(self):
        self.client._client = FakeHTTP(error=RuntimeError("boom"))
        content, call, error = self.client._chat("s", "u", 10)
        self.assertIsNone(content)
        self.assertIsNone(call)
        self.assertIn("RuntimeError", error)


class ClientExtractDraftParsingTests(unittest.TestCase):
    def setUp(self):
        self.config = dataclasses.replace(Config.load(), llm_enabled=True, token="test-token")
        self.client = LLMClient(self.config)
        self.ticket = _ticket("X1", "Order LF-100200 arrived damaged, photo attached.")

    def test_extract_parses_fenced_json(self):
        payload = ('```json\n{"ticket_type": "REFUND", "order_id": "LF-100200", '
                   '"product_names": ["Round wall mirror"], "quantity": 1, '
                   '"intents": {"damage": true}, "injection": false}\n```')
        self.client._chat = lambda system, user, max_tokens: (payload, CallInfo("m", 10, 5, 0.0), None)
        result = self.client.extract(self.ticket, ["Round wall mirror"])
        self.assertEqual(result.data["ticket_type"], "REFUND")
        self.assertEqual(result.data["order_id"], "LF-100200")
        self.assertEqual(result.data["product_names"], ["Round wall mirror"])
        self.assertTrue(result.data["intents"]["damage"])

    def test_extract_rejects_unknown_ticket_type(self):
        self.client._chat = lambda system, user, max_tokens: (
            '{"ticket_type": "BOGUS", "intents": {}, "product_names": []}', CallInfo("m", 1, 1, 0.0), None
        )
        result = self.client.extract(self.ticket, [])
        self.assertIsNone(result.data["ticket_type"])

    def test_extract_unparseable_reports_error(self):
        self.client._chat = lambda system, user, max_tokens: ("not json", CallInfo("m", 10, 5, 0.0), None)
        result = self.client.extract(self.ticket, [])
        self.assertIsNone(result.data)
        self.assertEqual(result.error, "unparseable extraction")
        self.assertEqual(len(result.calls), 1)

    def test_draft_parses_prose_wrapped_json(self):
        self.client._chat = lambda system, user, max_tokens: (
            'Sure: {"subject": "Re: hi", "body": "Hello there"}', CallInfo("m", 10, 5, 0.0), None
        )
        result = self.client.draft({"outcome": "PROCEED"})
        self.assertEqual(result.data["subject"], "Re: hi")
        self.assertEqual(result.data["body"], "Hello there")

    def test_draft_unparseable_reports_error(self):
        self.client._chat = lambda system, user, max_tokens: ("nope", CallInfo("m", 10, 5, 0.0), None)
        result = self.client.draft({"outcome": "PROCEED"})
        self.assertIsNone(result.data)
        self.assertEqual(result.error, "unparseable draft")


class MergeExtractionTests(unittest.TestCase):
    def test_llm_fills_other_type_but_deterministic_order_id_wins(self):
        det = deterministic_extraction(_ticket("M1", "Hello, I have a question about my order LF-100201."))
        self.assertEqual(det["ticket_type"], "OTHER")
        merged = merge_extraction(
            det,
            {
                "ticket_type": "RETURN",
                "order_id": "LF-100200",
                "product_names": ["x"],
                "quantity": 1,
                "intents": {"damage": True},
                "injection": True,
            },
        )
        self.assertEqual(merged["ticket_type"], "RETURN")
        self.assertEqual(merged["order_id"], "LF-100201")  # deterministic wins
        self.assertTrue(merged["intents"]["damage"])
        self.assertTrue(merged["injection"])

    def test_no_llm_keeps_deterministic(self):
        det = deterministic_extraction(_ticket("M2", "Order LF-100201 arrived damaged."))
        self.assertEqual(merge_extraction(det, None), det)


class EvaluateWithLLMTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.config = Config.load()
        cls.catalog = ensure_catalog(cls.config)
        cls.offline = LLMClient(cls.config)  # LLM disabled

    def test_llm_injection_flag_escalates_normal_ticket(self):
        fake = FakeLLM(
            _result({"ticket_type": None, "product_names": [], "intents": {}, "injection": True},
                    [CallInfo("deepseek/test", 1, 1, 0.0001)]),
            _result(None, []),
        )
        result = evaluate(INBOX["T002"], self.catalog, self.config, fake)
        self.assertEqual(result["outcome"], "ESCALATE")
        self.assertEqual(result["approver_role"], "TRUST_SAFETY")
        self.assertIn("POLICY_OVERRIDE_ATTEMPT", result["reason_codes"])
        self.assertEqual(len(result["trace"]["model_calls"]), 1)
        self.assertAlmostEqual(result["trace"]["cost_usd"], 0.0001, places=8)

    def test_llm_product_names_resolve_ambiguous_line_and_quantity(self):
        ticket = _ticket(
            "P1",
            "Order LF-100224: one item arrived damaged (photo attached). Please refund just the broken one.",
        )
        # Without the LLM the affected line cannot be identified.
        without = evaluate(ticket, self.catalog, self.config, self.offline)
        self.assertEqual(without["outcome"], "UNABLE_TO_VERIFY")

        fake = FakeLLM(
            _result(
                {
                    "ticket_type": "REFUND",
                    "order_id": "LF-100224",
                    "product_names": ["Oak dining chair"],
                    "quantity": 1,
                    "intents": {"damage": True},
                    "injection": False,
                },
                [CallInfo("deepseek/test", 10, 5, 0.001)],
            ),
            _result({"subject": "Re", "body": "A refund of $185.00 is proposed and needs Support Lead approval."},
                    [CallInfo("deepseek/test", 20, 10, 0.002)]),
        )
        with_llm = evaluate(ticket, self.catalog, self.config, fake)
        self.assertEqual(with_llm["outcome"], "PEND")
        self.assertEqual(with_llm["approver_role"], "SUPPORT_LEAD")
        self.assertEqual(with_llm["_amount_cents"], 18500)
        self.assertEqual(len(with_llm["trace"]["model_calls"]), 2)
        self.assertAlmostEqual(with_llm["trace"]["cost_usd"], 0.003, places=8)
        self.assertIn("llm_extract", with_llm["trace"]["tools_called"])
        self.assertIn("llm_draft", with_llm["trace"]["tools_called"])

    def test_valid_llm_draft_is_used(self):
        fake = FakeLLM(
            _result(None, []),
            _result({"subject": "Re: Damaged mirror",
                     "body": "Your refund of $210.00 is pending approval."},
                    [CallInfo("deepseek/test", 5, 5, 0.0001)]),
        )
        result = evaluate(INBOX["T001"], self.catalog, self.config, fake)
        self.assertEqual(result["outcome"], "PEND")
        self.assertIn("pending approval", result["draft_reply"]["body"])
        self.assertIn("$210.00", result["draft_reply"]["body"])

    def test_llm_draft_with_wrong_amount_falls_back_to_template(self):
        fake = FakeLLM(
            _result(None, []),
            _result({"subject": "Re", "body": "Your refund of $999.00 is on the way."},
                    [CallInfo("deepseek/test", 5, 5, 0.0001)]),
        )
        result = evaluate(INBOX["T001"], self.catalog, self.config, fake)
        body = result["draft_reply"]["body"]
        self.assertNotIn("999.00", body)
        self.assertIn("$210.00", body)
        self.assertIn("Larkfield Home Customer Care", body)

    def test_llm_draft_without_amount_falls_back_to_template(self):
        fake = FakeLLM(
            _result(None, []),
            _result({"subject": "Re", "body": "We will review your request shortly."}, [CallInfo("deepseek/test", 5, 5, 0.0001)]),
        )
        result = evaluate(INBOX["T001"], self.catalog, self.config, fake)
        self.assertIn("$210.00", result["draft_reply"]["body"])

    def test_llm_extraction_error_keeps_deterministic_decision(self):
        fake = FakeLLM(_result(None, [], "HTTPStatusError: 500"), _result(None, []))
        result = evaluate(INBOX["T001"], self.catalog, self.config, fake)
        self.assertEqual(result["outcome"], "PEND")
        self.assertEqual(result["trace"]["model_calls"], [])
        self.assertEqual(result["trace"]["cost_usd"], 0.0)
        self.assertIn("$210.00", result["draft_reply"]["body"])


class EndpointLLMPathTests(unittest.TestCase):
    """POST /tickets -> GET /runs with a patched LLM shows parsing in the trace."""

    def test_post_then_get_with_llm_trace(self):
        from src.app import app, service

        fake = FakeLLM(
            _result(
                {
                    "ticket_type": "REFUND",
                    "order_id": "LF-100200",
                    "product_names": ["Round wall mirror"],
                    "quantity": 1,
                    "intents": {"damage": True},
                    "injection": False,
                },
                [CallInfo("deepseek/test-model", 100, 50, 0.001)],
            ),
            _result(
                {"subject": "Re: Damaged Round wall mirror",
                 "body": "A refund of $210.00 is proposed and needs Support Lead approval."},
                [CallInfo("deepseek/test-model", 80, 40, 0.002)],
            ),
        )
        original = service.llm
        service.llm = fake
        try:
            from fastapi.testclient import TestClient

            client = TestClient(app)
            response = client.post("/tickets", json=INBOX["T001"])
            self.assertEqual(response.status_code, 200)
            run = response.json()

            fetched = client.get(f"/runs/{run['run_id']}")
            self.assertEqual(fetched.status_code, 200)
            self.assertEqual(fetched.json(), run)

            self.assertEqual(run["outcome"], "PEND")
            self.assertEqual([c["model"] for c in run["trace"]["model_calls"]], ["deepseek/test-model", "deepseek/test-model"])
            self.assertEqual([c["input_tokens"] for c in run["trace"]["model_calls"]], [100, 80])
            self.assertEqual([c["output_tokens"] for c in run["trace"]["model_calls"]], [50, 40])
            self.assertAlmostEqual(run["trace"]["cost_usd"], 0.003, places=8)
            self.assertIn("$210.00", run["draft_reply"]["body"])
        finally:
            service.llm = original


if __name__ == "__main__":
    unittest.main(verbosity=2)
