"""Pydantic models mirroring schema/response_schema.py (pydantic v2).

Adds three documented extension fields (see README.md):
  * ModelCall.cost_usd  - per-call provider cost when available
  * Trace.latency_ms    - wall-clock decision latency
  * TicketResponse.decision - recorded approver decision (only after a decision)
"""
from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field


class Attachment(BaseModel):
    file_name: str
    content_type: str
    content_base64: str


class Ticket(BaseModel):
    ticket_id: str
    received_at: str
    channel: Literal["email"]
    model_config = ConfigDict(populate_by_name=True)
    from_: str = Field(alias="from")
    to: str
    subject: str
    body: str
    attachments: List[Attachment] = Field(default_factory=list)


TicketType = Literal["REFUND", "RETURN", "ORDER_STATUS", "DELIVERY_ISSUE", "OTHER"]
Outcome = Literal[
    "PROCEED",
    "PROCEED_MODIFIED",
    "PEND",
    "ESCALATE",
    "REJECT",
    "INVALID_REQUEST",
    "UNABLE_TO_VERIFY",
]
CheckResult = Literal["PASS", "FAIL", "NOT_APPLICABLE", "UNABLE_TO_VERIFY"]
ApproverRole = Optional[Literal["SUPPORT_LEAD", "TRUST_SAFETY", "CARRIER_CLAIMS"]]


class Resolved(BaseModel):
    order_id: Optional[str] = None
    customer_id: Optional[str] = None


class Evidence(BaseModel):
    source: str
    ref: str
    value: str


class Check(BaseModel):
    check_id: str
    result: CheckResult
    evidence: List[Evidence] = Field(default_factory=list)
    policy_clause: Optional[str] = None


class DraftReply(BaseModel):
    to: str
    subject: str
    body: str


class ModelCall(BaseModel):
    model: str
    input_tokens: int
    output_tokens: int
    cost_usd: float = 0.0


class DocumentUsed(BaseModel):
    document: str
    version: str


class Trace(BaseModel):
    model_calls: List[ModelCall] = Field(default_factory=list)
    tools_called: List[str] = Field(default_factory=list)
    documents_used: List[DocumentUsed] = Field(default_factory=list)
    cost_usd: float = 0.0
    latency_ms: float = 0.0


class TicketResponse(BaseModel):
    ticket_id: str
    run_id: str
    ticket_type: TicketType
    resolved: Resolved
    outcome: Outcome
    reason_codes: List[str] = Field(default_factory=list)
    checks: List[Check] = Field(default_factory=list)
    human_approval_required: bool
    approver_role: ApproverRole = None
    draft_reply: DraftReply
    trace: Trace
    decision: Optional[Dict[str, Any]] = None


class Decision(BaseModel):
    decision: Literal["approve", "reject"]
    approver: str


class LedgerEntry(BaseModel):
    run_id: str
    ticket_id: str
    action: Literal["REFUND", "REPLY", "ESCALATION"]
    amount_usd: Optional[float] = None
    status: Literal["PROPOSED", "APPROVED", "REJECTED"]
    recorded_at: str
    decided_at: Optional[str] = None
    decided_by: Optional[str] = None
