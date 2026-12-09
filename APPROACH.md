# Approach

Larkfield's email traffic is free-text variants of a small intent set wrapped around dirty exports: order ids arrive as `LF-100200`, `LF100201`, `#100202` or `order 100203`; senders vary in case and whitespace; person names repeat across customer ids; totals are `USD 24.00`, `$129.00` or plain. So identity is the first gate.

**Architecture.** `src/prepare.py` builds a normalized catalog from the read-only `assessment_data/` in one command. `src/app.py` exposes the contract; `src/store.py` persists runs plus one ledger row per run in SQLite, so the first decision settles an action and later decisions are no-ops. `src/policy.py` is the deterministic core: email-to-customer and order-to-customer checks (never nearby orders), prompt-injection escalation, carrier status and lost-in-transit handling, the 30/45-day window, affected-line quantity with prior-refund subtraction, the `$150` authority line, and `PEND`/`ESCALATE` routing. The LLM (`src/llm.py`) only extracts facts and drafts replies; every amount, reason code and approver is computed in Python, so decisions are reproducible and auditable. `src/normalize.py` handles the parsing.

**Policy.** RP-3.2 v3.2 governs; the FAQ is superseded and the warehouse document is out of scope.

**Evaluation.** `eval/runner.py` drives the HTTP contract over 33 cases (15 senior-labelled, 10 public, 8 authored negatives across 8 kinds) from `eval/cases.json`. Before enabling the §2.6 damage extension 30/33 passed; after, 33/33 (see `eval/results/`). Cost and latency are in `ARTEFACT.md`.
