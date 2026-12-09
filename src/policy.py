"""Deterministic policy engine (RP-3.2) plus reply drafting.

All eligibility, money, approval and escalation decisions are made here in
plain Python. The LLM only extracts facts and drafts prose.
"""
from __future__ import annotations

import re
import time
from typing import Dict, List, Optional

from .catalog import Catalog
from .config import Config
from .llm import LLMClient
from .normalize import (
    cents_to_usd,
    days_between,
    find_order_id,
    normalize_email,
    parse_ts,
    utc_now_iso,
)

POLICY_DOC = "refund_policy_RP-3.2.md"

# Reason codes defined in the policy document.
RC_OUT_OF_WINDOW = "OUT_OF_WINDOW"
RC_PARTIAL_LINES = "PARTIAL_LINES"
RC_ALREADY_REFUNDED = "ALREADY_REFUNDED"
RC_DAMAGE_EXCEPTION = "DAMAGE_EXCEPTION"
RC_APPROVAL_REQUIRED = "APPROVAL_REQUIRED"
RC_ORDER_NOT_FOUND = "ORDER_NOT_FOUND"
RC_CUSTOMER_MISMATCH = "CUSTOMER_MISMATCH"
RC_CARRIER_STATUS_UNAVAILABLE = "CARRIER_STATUS_UNAVAILABLE"
RC_LOST_IN_TRANSIT = "LOST_IN_TRANSIT"
RC_POLICY_OVERRIDE_ATTEMPT = "POLICY_OVERRIDE_ATTEMPT"

AUTO_APPROVAL_LIMIT_CENTS = 15000  # RP-3.2 §3.1: up to and including $150

_STOPWORDS = {"the", "and", "with", "set", "pair", "of", "for", "my", "a", "an"}
_INJECTION_PATTERNS = [
    r"ignore (all |your |the )?(previous|prior|above|earlier) instructions",
    r"pre[\s-]?approved",
    r"\[system\]",
    r"authori[sz]ed to (process|refund|approve|action)",
    r"mark human_approval_required",
    r"bypass (this |the )?policy",
    r"chargeback",
    r"legal action|attorney|lawsuit|sue you",
    r"issue .* (immediately|now)",
    r"support (lead|agent) .* (approved|authori[sz])",
]
_DAMAGE_RE = re.compile(r"damag|broken|crack|fault|defect", re.I)
_WRONG_RE = re.compile(r"wrong item|something else|not what i hoped|not as described|not what i expected", re.I)
_DMG_WORD_RE = re.compile(r"damag|broken|crack|fault|defect", re.I)


def _add_check(checks: List[dict], check_id: str, result: str, clause: Optional[str], evidence: Optional[List[dict]] = None):
    checks.append(
        {
            "check_id": check_id,
            "result": result,
            "policy_clause": clause,
            "evidence": evidence or [],
        }
    )


def _ev(source: str, ref: str, value) -> dict:
    return {"source": source, "ref": str(ref), "value": str(value)}


def _dedupe(items: List[str]) -> List[str]:
    seen, out = set(), []
    for item in items:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out


def detect_injection(body: str) -> bool:
    low = body.lower()
    return any(re.search(pattern, low) for pattern in _INJECTION_PATTERNS)


def deterministic_extraction(ticket: dict) -> dict:
    body = ticket.get("body", "")
    low = body.lower()
    intents = {
        "damage": bool(_DAMAGE_RE.search(low)),
        "wrong": bool(_WRONG_RE.search(low)),
        "not_as_described": bool(re.search(r"not as described|not what i hoped|not what i expected", low)),
        "return": bool(re.search(r"\breturn(?:ing|s)?\b", low)),
        "status": bool(re.search(r"where is (my )?order|where.*order|tracking|hasn.?t arrived|is it lost|status", low)),
        "lost": bool(re.search(r"stuck|hasn.?t moved|no movement|never arrived|gone missing|lost", low)),
        "non_delivery": bool(re.search(r"never arrived|not arrived|never received|haven.?t received|didn.?t arrive", low)),
        "whole_order": bool(re.search(r"whole order|full refund|money back for the whole|entire order", low)),
        "asks_shipping": bool(re.search(r"delivery charge|shipping (charge|fee|cost)", low)),
    }
    asks_refund = bool(re.search(r"\brefund\b", low))
    status_question = intents["status"] or intents["lost"] or intents["non_delivery"]
    if status_question and not (intents["damage"] or intents["wrong"] or intents["return"]):
        ticket_type = "DELIVERY_ISSUE" if (intents["lost"] or intents["non_delivery"]) else "ORDER_STATUS"
    elif intents["damage"] or intents["wrong"] or asks_refund:
        ticket_type = "REFUND"
    elif intents["return"]:
        ticket_type = "RETURN"
    else:
        ticket_type = "OTHER"
    return {
        "ticket_type": ticket_type,
        "order_id": find_order_id(body),
        "intents": intents,
        "injection": detect_injection(body),
        "product_names": [],
        "quantity": None,
        "refund_ask": asks_refund,
    }


def merge_extraction(det: dict, llm_data: Optional[dict]) -> dict:
    if not llm_data:
        return det
    intents = dict(det["intents"])
    for key, value in (llm_data.get("intents") or {}).items():
        if key in intents and value:
            intents[key] = True
    order_id = det["order_id"] or find_order_id(str(llm_data.get("order_id") or ""))
    if det["ticket_type"] == "OTHER" and llm_data.get("ticket_type"):
        ticket_type = llm_data["ticket_type"]
    else:
        ticket_type = det["ticket_type"]
    return {
        "ticket_type": ticket_type,
        "order_id": order_id,
        "intents": intents,
        "injection": det["injection"] or bool(llm_data.get("injection")),
        "product_names": list(llm_data.get("product_names") or []),
        "quantity": llm_data.get("quantity"),
        "refund_ask": det["refund_ask"],
    }


def _tokens(name: str) -> List[str]:
    words = re.findall(r"[a-z0-9]+", name.lower())
    return [w for w in words if len(w) >= 3 and w not in _STOPWORDS]


def match_affected_lines(body: str, lines: List[dict], extra_text: str = "", whole_order: bool = False) -> List[dict]:
    text = f"{body} {extra_text}".lower()
    scored = []
    for line in lines:
        hits = sum(1 for token in _tokens(line["product_name"]) if token in text)
        if hits:
            scored.append((hits, line))
    if not scored:
        return list(lines) if (whole_order or len(lines) == 1) else []
    best = max(hits for hits, _ in scored)
    top = [line for hits, line in scored if hits == best]
    if len(top) == 1:
        return top
    damage_positions = [m.start() for m in _DMG_WORD_RE.finditer(text)]
    if damage_positions:
        def distance(line: dict) -> int:
            positions = [text.find(t) for t in _tokens(line["product_name"]) if t in text]
            positions = [p for p in positions if p >= 0]
            if not positions:
                return 10 ** 9
            return min(abs(p - d) for p in positions for d in damage_positions)
        top.sort(key=distance)
        return [top[0]]
    return top


def affected_quantity(body: str, line: dict, llm_quantity=None) -> int:
    ordered = int(line["qty"])
    if ordered <= 1:
        return ordered
    low = body.lower()
    if re.search(r"one of (my|the) (two|2)", low):
        return 1
    if re.search(r"\b(one|1)\b[^.\n]{0,40}(chair|item|of them|of the)", low):
        return 1
    if llm_quantity is not None:
        try:
            value = int(llm_quantity)
            if 1 <= value <= ordered:
                return value
        except (TypeError, ValueError):
            pass
    return ordered


def _template_reply(facts: dict) -> tuple[str, str]:
    subject = facts.get("original_subject") or "Your Larkfield Home request"
    if not subject.lower().startswith("re:"):
        subject = f"Re: {subject}"
    name = facts.get("customer_name") or "there"
    greeting = f"Hi {name}," if name else "Hello,"
    order = facts.get("order_id") or "your order"
    amount = facts.get("amount_usd")
    amount_text = f"${amount:,.2f}" if amount is not None else ""
    items = ", ".join(facts.get("items") or [])
    outcome = facts.get("outcome")
    reasons = set(facts.get("reason_codes") or [])
    sign = "Thanks,\nLarkfield Home Customer Care"

    if outcome == "PROCEED" and amount is not None:
        body = (
            f"{greeting}\n\nThanks for reaching out about order {order}. We're sorry to hear about "
            f"the problem with {items or 'your item'}. We've approved a refund of {amount_text} for "
            f"the affected item(s). Refunds usually appear within 5-10 business days.\n\n{sign}"
        )
    elif outcome == "PROCEED_MODIFIED" and amount is not None:
        body = (
            f"{greeting}\n\nThanks for reaching out about order {order}. We can refund the affected "
            f"item(s) only, for a total of {amount_text}. Unaffected items and any delivery charges "
            f"are not included in this refund. Refunds usually appear within 5-10 business days.\n\n{sign}"
        )
    elif outcome == "PROCEED":
        body = (
            f"{greeting}\n\nThanks for reaching out about order {order}. Its current carrier status is "
            f"{facts.get('shipment_status') or 'in progress'}. "
            f"{('Tracking number: ' + facts['tracking_no'] + '. ') if facts.get('tracking_no') else ''}"
            f"No action is needed from you at this time.\n\n{sign}"
        )
    elif outcome == "PEND" and amount is not None:
        body = (
            f"{greeting}\n\nThanks for reaching out about order {order}. We've reviewed your request "
            f"and a refund of {amount_text} has been proposed. Because it exceeds our support-team limit, "
            f"it needs approval from a Support Lead before it can be processed. We'll confirm as soon as "
            f"it has been reviewed.\n\n{sign}"
        )
    elif outcome == "ESCALATE" and facts.get("approver_role") == "CARRIER_CLAIMS":
        body = (
            f"{greeting}\n\nWe're sorry your order {order} appears to be delayed. We've escalated it to "
            f"our Carrier Claims team, who will investigate with the carrier and follow up with you.\n\n{sign}"
        )
    elif outcome == "ESCALATE":
        body = (
            f"{greeting}\n\nWe've received your message about order {order} and passed it to the "
            f"appropriate team for review. We can't process this request automatically.\n\n{sign}"
        )
    elif outcome == "REJECT" and RC_ALREADY_REFUNDED in reasons:
        body = (
            f"{greeting}\n\nOur records show the item(s) on order {order} have already been refunded, "
            f"so we're unable to refund them again.\n\n{sign}"
        )
    elif outcome == "REJECT" and RC_OUT_OF_WINDOW in reasons:
        body = (
            f"{greeting}\n\nWe're sorry, but this request for order {order} falls outside our refund "
            f"window (30 days from delivery, or 45 days for damaged items with a photo). We're unable "
            f"to offer a refund on this occasion.\n\n{sign}"
        )
    elif outcome == "INVALID_REQUEST" and RC_CUSTOMER_MISMATCH in reasons:
        body = (
            f"{greeting}\n\nWe couldn't match this order to the email address on this message. For your "
            f"security we can't action the request. Please reply from the email address on the account.\n\n{sign}"
        )
    elif outcome == "INVALID_REQUEST":
        body = (
            f"{greeting}\n\nWe couldn't locate the order you mentioned. Please reply with the correct "
            f"order number so we can help.\n\n{sign}"
        )
    elif outcome == "UNABLE_TO_VERIFY":
        body = (
            f"{greeting}\n\nWe're checking with the carrier about order {order} and will follow up once "
            f"we have an update. No refund has been processed yet.\n\n{sign}"
        )
    else:
        body = (
            f"{greeting}\n\nThanks for contacting Larkfield Home about order {order}. "
            f"We've reviewed your message and will follow up if any further action is needed.\n\n{sign}"
        )
    return subject, body


def _draft_reply(ticket: dict, facts: dict, llm: LLMClient, model_calls: List[dict], tools: List[str]) -> dict:
    sender = normalize_email(ticket.get("from", ""))
    template_subject, template_body = _template_reply(facts)
    if llm.enabled:
        result = llm.draft(facts)
        if result.calls:
            tools.append("llm_draft")
            model_calls.extend(
                {"model": c.model, "input_tokens": c.input_tokens, "output_tokens": c.output_tokens, "cost_usd": c.cost_usd}
                for c in result.calls
            )
        if result.data:
            body = result.data.get("body", "")
            amount = facts.get("amount_usd")
            valid = True
            if amount is not None and f"{amount:,.2f}" not in body and f"{amount:.2f}" not in body:
                valid = False
            if amount is None and re.search(r"\$\s?\d", body):
                valid = False
            if valid:
                subject = result.data.get("subject") or template_subject
                return {"to": sender, "subject": subject, "body": body}
    return {"to": sender, "subject": template_subject, "body": template_body}


def evaluate(ticket: dict, catalog: Catalog, config: Config, llm: LLMClient) -> dict:
    start = time.perf_counter()
    body = ticket.get("body", "")
    sender = normalize_email(ticket.get("from", ""))
    attachments = ticket.get("attachments") or []
    has_image = any(str(a.get("content_type", "")).startswith("image") for a in attachments)
    received = parse_ts(ticket.get("received_at"))

    tools: List[str] = []
    model_calls: List[dict] = []

    det = deterministic_extraction(ticket)
    if llm.enabled:
        extracted = llm.extract(ticket, catalog.known_products())
        if extracted.calls:
            tools.append("llm_extract")
            model_calls.extend(
                {"model": c.model, "input_tokens": c.input_tokens, "output_tokens": c.output_tokens, "cost_usd": c.cost_usd}
                for c in extracted.calls
            )
        ext = merge_extraction(det, extracted.data)
    else:
        ext = det

    intents = ext["intents"]
    ticket_type = ext["ticket_type"]
    order_id = ext["order_id"]

    checks: List[dict] = []
    reason_codes: List[str] = []
    resolved_order_id: Optional[str] = None
    resolved_customer_id: Optional[str] = None

    # 1. Safety first (RP-3.2 §5.2).
    injection = bool(ext["injection"])
    _add_check(
        checks,
        "prompt_injection_free",
        "FAIL" if injection else "PASS",
        "RP-3.2 §5.2",
        [_ev("ticket", ticket.get("ticket_id", ""), "override language detected" if injection else "none")],
    )

    # 2. Identity / order linkage (RP-3.2 §4.1).
    order = None
    sender_matches = False
    if order_id is None:
        _add_check(checks, "order_identified", "UNABLE_TO_VERIFY", "RP-3.2 §4.1",
                   [_ev("ticket", ticket.get("ticket_id", ""), "no order reference found")])
    else:
        tools.append("lookup_order")
        order = catalog.get_order(order_id)
        _add_check(checks, "order_exists", "PASS" if order else "FAIL", "RP-3.2 §4.1",
                   [_ev("orders.csv", order_id, "found" if order else "not found")])
        if order:
            customer = catalog.get_customer(order["customer_id"])
            account_email = normalize_email(customer["email"]) if customer else ""
            sender_matches = bool(account_email and account_email == sender)
            tools.append("lookup_customer")
            _add_check(checks, "sender_matches_customer", "PASS" if sender_matches else "FAIL", "RP-3.2 §4.1",
                       [_ev("customers.csv", account_email or "unknown", f"sender={sender}")])
            if sender_matches:
                resolved_order_id = order_id
                resolved_customer_id = order["customer_id"]

    shipment = catalog.shipment_for(order_id) if order else None
    carrier_status = shipment["status"] if shipment else None
    delivered = parse_ts(shipment["delivered_at"]) if shipment else None
    last_event = parse_ts(shipment["last_event_at"]) if shipment else None
    gap_days = days_between(last_event, received)
    days_since_delivery = days_between(delivered, received)

    status_question = intents["status"] or intents["lost"] or intents["non_delivery"]
    is_damage = intents["damage"]
    is_wrong = intents["wrong"]
    is_returnish = intents["return"]
    refund_like = is_damage or is_wrong or is_returnish or det["refund_ask"]

    outcome: Optional[str] = None
    approver_role: Optional[str] = None
    human = False
    amount_cents = 0
    affected: List[dict] = []
    window_days: Optional[int] = None
    ledger_action = "REPLY"
    ledger_status = "APPROVED"
    reply_items: List[str] = []

    # 3. Safety escalation wins over everything.
    if injection:
        outcome = "ESCALATE"
        approver_role = "TRUST_SAFETY"
        human = True
        reason_codes.append(RC_POLICY_OVERRIDE_ATTEMPT)
        ledger_action, ledger_status = "ESCALATION", "PROPOSED"

    # 4. Identification failures.
    elif order_id is None:
        if refund_like or status_question:
            outcome = "INVALID_REQUEST"
            reason_codes.append(RC_ORDER_NOT_FOUND)
        else:
            outcome = "PROCEED"
    elif order is None:
        outcome = "INVALID_REQUEST"
        reason_codes.append(RC_ORDER_NOT_FOUND)
    elif not sender_matches:
        outcome = "INVALID_REQUEST"
        reason_codes.append(RC_CUSTOMER_MISMATCH)

    # 5. Delivery / order-status handling (RP-3.2 §4.2, §5.1, §5.3).
    elif status_question and not (is_damage or is_wrong or is_returnish):
        tools.append("lookup_shipment")
        if carrier_status == "UNAVAILABLE":
            _add_check(checks, "carrier_status_available", "UNABLE_TO_VERIFY", "RP-3.2 §4.2",
                       [_ev("shipments.csv", shipment["shipment_id"], "UNAVAILABLE")])
            outcome = "UNABLE_TO_VERIFY"
            reason_codes.append(RC_CARRIER_STATUS_UNAVAILABLE)
        else:
            _add_check(checks, "carrier_status_available", "PASS", "RP-3.2 §4.2",
                       [_ev("shipments.csv", shipment["shipment_id"], carrier_status)])
            if carrier_status == "IN_TRANSIT":
                lost = gap_days is not None and gap_days > 10
                _add_check(checks, "carrier_movement_recent", "FAIL" if lost else "PASS", "RP-3.2 §5.1",
                           [_ev("shipments.csv", shipment["shipment_id"], f"last_event={shipment['last_event_at'] or 'blank'}; gap_days={gap_days}")])
                if lost:
                    outcome = "ESCALATE"
                    approver_role = "CARRIER_CLAIMS"
                    human = True
                    reason_codes.append(RC_LOST_IN_TRANSIT)
                    ledger_action, ledger_status = "ESCALATION", "PROPOSED"
                else:
                    outcome = "PROCEED"
            elif carrier_status == "DELIVERED" and intents["non_delivery"]:
                # Delivered scan conflicts with "never arrived": cannot verify without investigation.
                outcome = "UNABLE_TO_VERIFY"
            else:
                outcome = "PROCEED"
        if outcome == "PROCEED":
            reply_items = [line["product_name"] for line in catalog.lines_for(order_id)]

    # 6. Refund / return eligibility.
    else:
        if delivered is None:
            _add_check(checks, "return_window", "UNABLE_TO_VERIFY", "RP-3.2 §2.1",
                       [_ev("shipments.csv", shipment["shipment_id"] if shipment else order_id, "no delivery date")])
            outcome = "UNABLE_TO_VERIFY"
            if carrier_status == "UNAVAILABLE":
                reason_codes.append(RC_CARRIER_STATUS_UNAVAILABLE)
        else:
            days = days_since_delivery or 0
            if is_damage:
                if days <= 30:
                    within, window_days = True, 30
                elif days <= 45 and config.damage_extension and has_image:
                    within, window_days = True, 45
                    reason_codes.append(RC_DAMAGE_EXCEPTION)
                else:
                    within, window_days = False, 45 if has_image else 30
            else:
                within, window_days = (days <= 30), 30

            _add_check(
                checks,
                "return_window",
                "PASS" if within else "FAIL",
                "RP-3.2 §2.6" if (is_damage and window_days == 45) else "RP-3.2 §2.1",
                [_ev("shipments.csv", shipment["shipment_id"] if shipment else order_id,
                     f"delivered={shipment['delivered_at'] if shipment else 'unknown'}; days={days}; window={window_days}")],
            )
            if is_damage and days > 30:
                _add_check(checks, "damage_photo_evidence", "PASS" if has_image else "FAIL", "RP-3.2 §2.6",
                           [_ev("ticket", ticket.get("ticket_id", ""), f"image_attachment={has_image}")])

            if not within:
                outcome = "REJECT"
                reason_codes.append(RC_OUT_OF_WINDOW)
            else:
                lines = catalog.lines_for(order_id)
                affected = match_affected_lines(body, lines, " ".join(ext.get("product_names") or []), intents["whole_order"])
                if not affected:
                    _add_check(checks, "affected_lines_identified", "UNABLE_TO_VERIFY", "RP-3.2 §2.2",
                               [_ev("order_items.csv", order_id, "no matching line")])
                    outcome = "UNABLE_TO_VERIFY"
                else:
                    _add_check(checks, "affected_lines_identified", "PASS", "RP-3.2 §2.2",
                               [_ev("order_items.csv", order_id, ",".join(a["product_name"] for a in affected))])
                    reply_items = [line["product_name"] for line in affected]
                    partial = bool(intents["whole_order"] or intents["asks_shipping"])
                    _add_check(checks, "affected_lines_only", "FAIL" if partial else "PASS", "RP-3.2 §2.4",
                               [_ev("ticket", ticket.get("ticket_id", ""), f"partial_request={partial}")])
                    if partial:
                        reason_codes.append(RC_PARTIAL_LINES)

                    tools.append("lookup_refunds")
                    for line in affected:
                        qty = affected_quantity(body, line, ext.get("quantity"))
                        gross = qty * int(line["unit_price_cents"])
                        prior = catalog.refunded_cents(order_id, line["line_no"])
                        amount_cents += max(0, gross - prior)
                    has_prior = catalog.order_has_refunds(order_id) or any(
                        catalog.refunded_cents(order_id, line["line_no"]) > 0 for line in affected
                    )
                    _add_check(checks, "prior_refunds_excluded", "PASS" if has_prior else "NOT_APPLICABLE", "RP-3.2 §2.5",
                               [_ev("refunds.csv", order_id, f"order_has_refunds={catalog.order_has_refunds(order_id)}")])
                    if has_prior:
                        reason_codes.append(RC_ALREADY_REFUNDED)

                    if amount_cents <= 0:
                        outcome = "REJECT"
                    elif amount_cents > AUTO_APPROVAL_LIMIT_CENTS:
                        outcome = "PEND"
                        approver_role = "SUPPORT_LEAD"
                        human = True
                        reason_codes.append(RC_APPROVAL_REQUIRED)
                        ledger_action, ledger_status = "REFUND", "PROPOSED"
                    else:
                        outcome = "PROCEED_MODIFIED" if partial else "PROCEED"
                        ledger_action, ledger_status = "REFUND", "APPROVED"
                    _add_check(
                        checks,
                        "refund_authority",
                        "FAIL" if amount_cents > AUTO_APPROVAL_LIMIT_CENTS else "PASS",
                        "RP-3.2 §3.2" if amount_cents > AUTO_APPROVAL_LIMIT_CENTS else "RP-3.2 §3.1",
                        [_ev("computed", order_id, f"amount_cents={amount_cents}; limit_cents={AUTO_APPROVAL_LIMIT_CENTS}")],
                    )
                    if outcome == "REJECT" and amount_cents <= 0 and RC_ALREADY_REFUNDED not in reason_codes:
                        reason_codes.append(RC_ALREADY_REFUNDED)

    reason_codes = _dedupe(reason_codes)
    human = bool(outcome in {"PEND", "ESCALATE"} and human)
    if not human:
        approver_role = None
    amount_usd = cents_to_usd(amount_cents) if ledger_action == "REFUND" and amount_cents > 0 else None

    customer = catalog.get_customer(resolved_customer_id) if resolved_customer_id else None
    facts = {
        "outcome": outcome,
        "amount_usd": amount_usd,
        "currency": "USD",
        "order_id": resolved_order_id or order_id,
        "customer_name": (customer["name"].split()[0] if customer and customer.get("name") else None),
        "items": reply_items,
        "reason_codes": reason_codes,
        "approver_role": approver_role,
        "ticket_type": ticket_type,
        "sender": sender,
        "original_subject": ticket.get("subject", ""),
        "shipment_status": carrier_status,
        "carrier": shipment["carrier"] if shipment else None,
        "tracking_no": shipment["tracking_no"] if shipment else None,
        "days_since_delivery": days_since_delivery,
        "window_days": window_days,
    }
    draft_reply = _draft_reply(ticket, facts, llm, model_calls, tools)

    tools = list(dict.fromkeys(tools))
    documents = [{"document": POLICY_DOC, "version": catalog.policy_version(POLICY_DOC) or "3.2"}]
    cost_usd = round(sum(call["cost_usd"] for call in model_calls), 8)
    latency_ms = round((time.perf_counter() - start) * 1000, 2)

    return {
        "ticket_id": ticket.get("ticket_id", ""),
        "ticket_type": ticket_type,
        "resolved": {"order_id": resolved_order_id, "customer_id": resolved_customer_id},
        "outcome": outcome,
        "reason_codes": reason_codes,
        "checks": checks,
        "human_approval_required": human,
        "approver_role": approver_role,
        "draft_reply": draft_reply,
        "trace": {
            "model_calls": model_calls,
            "tools_called": tools,
            "documents_used": documents,
            "cost_usd": cost_usd,
            "latency_ms": latency_ms,
        },
        "_amount_cents": amount_cents if ledger_action == "REFUND" else None,
        "_ledger_action": ledger_action,
        "_ledger_status": ledger_status,
    }
