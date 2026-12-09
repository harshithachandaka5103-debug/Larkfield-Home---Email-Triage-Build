"""Application service: evaluate a ticket and persist the run + ledger entry."""
from __future__ import annotations

import uuid
from typing import List, Optional

from .catalog import ensure_catalog
from .config import Config
from .llm import LLMClient
from .policy import evaluate
from .schema import TicketResponse
from .store import Store


class Service:
    def __init__(self, config: Config):
        self.config = config
        self.catalog = ensure_catalog(config)
        self.llm = LLMClient(config)
        self.store = Store(config.database_path)

    def handle_ticket(self, ticket: dict) -> dict:
        result = evaluate(ticket, self.catalog, self.config, self.llm)
        action = result.pop("_ledger_action")
        status = result.pop("_ledger_status")
        amount_cents = result.pop("_amount_cents")
        run_id = uuid.uuid4().hex

        response = {
            "ticket_id": result["ticket_id"],
            "run_id": run_id,
            "ticket_type": result["ticket_type"],
            "resolved": result["resolved"],
            "outcome": result["outcome"],
            "reason_codes": result["reason_codes"],
            "checks": result["checks"],
            "human_approval_required": result["human_approval_required"],
            "approver_role": result["approver_role"],
            "draft_reply": result["draft_reply"],
            "trace": result["trace"],
        }
        validated = TicketResponse(**response).model_dump()
        return self.store.create_run(run_id, ticket, validated, action, status, amount_cents)

    def get_run(self, run_id: str) -> Optional[dict]:
        return self.store.get_run(run_id)

    def decide(self, run_id: str, decision: str, approver: str) -> Optional[dict]:
        return self.store.apply_decision(run_id, decision, approver)

    def ledger(self) -> List[dict]:
        return self.store.list_ledger()
