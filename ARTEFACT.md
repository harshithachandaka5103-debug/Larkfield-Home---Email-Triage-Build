# Artefact — Larkfield Home Email Triage

All numbers below come from the committed files in `eval/results/` and from
`python scripts/prepare_data.py` (facts in `var/prep_report.json`, reproducible from the
read-only data room).

## What preparing the data found and did

Raw vs usable: **53 customers, 49 order rows → 47 unique orders, 57 order lines, 47 shipments,
3 issued refunds**. `python scripts/prepare_data.py` reads `assessment_data/` without editing
it and writes a normalized catalog plus a data-quality report.

Found:
- **Duplicate order rows**: `LF-100216`, `LF-100239` (deduped); **`LF-100223` is absent** from the `LF-100200–247` range.
- **Referential integrity is clean**: no orphan orders/lines/shipments/refunds; every order has ≥1 line and exactly 1 shipment.
- **Order totals reconcile** to `Σ(qty×unit_price)` with 0 mismatches.
- **6 customers have no orders** (C10021, C10022, C10025, **C10030**, C10041, C10042).
- **23 person names repeat across customer ids** (e.g. Asha Shah is C10000 and C10030) → identity must key on email, never name.
- **Order-id formats** across the 40 emails: `LF-######` 16, `LF######` 10, `#100xxx` 7, `order 100xxx` 7.
- **8/40 senders** had leading/trailing whitespace and/or uppercase.
- **Dirty money** (`USD 24.00`, `$129.00`, plain) and **mixed dates** (ISO + `DD/MM/YYYY`).
- **Carrier states**: 34 `DELIVERED`, 10 `IN_TRANSIT`, 3 `UNAVAILABLE` (blank delivery/last-event).
- **Stale-tracking anomalies** (`last_event_at` before `shipped_at`) on LF-100210/211/229/239 → movement gap is measured to `received_at`.
- **Forwarded duplicates**: T027=T002, T028=T005, T029=T009, T030=T014 (distinct ticket ids).

Did: deduped orders; normalized emails, order ids, money to integer cents, and dates; indexed
customer/order/line/shipment/refund; emitted `catalog.json` + `prep_report.json`.

## Policy used

**RP-3.2 v3.2** is the only governing document. `help_centre_faq_v2.md` is **superseded**
(its 14-day return and `$250` auto-refund conflict with RP-3.2, which states it replaces
earlier guidance). `warehouse_picking_WH-PICK-1.4.md` is **out of scope** (no Customer Care
rules). Reason codes used are only those defined in RP-3.2; unsupported codes are not invented.

### Open-rule decisions (one line each, as required)
- Exactly `$150.00` needs **no** approval ("up to and including $150"); `> $150.00` pends on a Support Lead.
- Lost-in-transit is **strictly** `> 10` days; exactly 10 days is not lost.
- The 45-day damage window is **inclusive** and changes only the window; authority still applies.
- Delivery/shipping fees are **not** refunded; refund = affected order-line value.
- Any ISSUED refund on the order is flagged `ALREADY_REFUNDED` and subtracted; a fully refunded line yields `REJECT`.
- Prompt-injection / override attempts are checked **before** identity and refund logic.
- A refund/return/delivery ask with no resolvable order → `INVALID_REQUEST` + `ORDER_NOT_FOUND`.
- A "never arrived" claim conflicting with a `DELIVERED` carrier scan → `UNABLE_TO_VERIFY`.

## Evaluation before and after one change

Pass rule (also in `eval/cases.json`): outcome, `human_approval_required` and `approver_role`
must match exactly; ledger `amount_usd` within `$0.01` when expected; every expected reason
code present; ledger action/status and resolved order must match when specified.

- **Change**: enable RP-3.2 §2.6 — damaged/faulty items within **31–45 days** are eligible when a
  photo is attached (`ENABLE_DAMAGE_EXTENSION`). Code: `src/policy.py`.
- **Before** (`eval/results/before_20261209T062152Z.json`): **30/33 (90.9%)**; the three failures are
  T001, P01 and authored N7 (all 40–45 day photo-backed damage wrongly rejected).
- **After** (`eval/results/after_20261209T062148Z.json`): **33/33 (100%)**, including **13/13 negatives**
  across identity mismatch, nonexistent order, no-photo window, injection, already-refunded,
  carrier-unavailable, 45-day damage boundary and 10-day movement boundary.
- Decision/ledger checks pass: approve then reject keeps **one** ledger row; reject settles; an
  auto-approved run needs no human. A second LLM-enabled run also scored **33/33**
  (`eval/results/llm_20261209T062447Z.json`).

## Cost and latency (measured)

1. The LLM-enabled 33-case run reads token counts and `usage.cost` returned by the Cadra proxy per call; `src/llm.py` falls back to env pricing if absent.
2. Median end-to-end latency was **4,728 ms/request** (p90 6,963 ms) with the LLM; deterministic mode (LLM off) was **~0.9 ms/request**.
3. Total model spend for 33 tickets was **$0.05037**; **median cost $0.00168 per request**.

## What is not built

- SQLite is single-instance; no horizontal scaling or multi-writer support (a Postgres-backed
  store behind `src/store.py` is the next step). Deployment target is intentionally deferred.
- No refund execution, no outbound email (the service only proposes), and no attachment
  **content** analysis — photo presence only, as RP-3.2 §2.6 permits.
- No cross-ticket dedupe for forwarded duplicates, no reviewer dashboard, and no auth (per contract).
- No end-to-end fixture at exactly `$150.00` (no such line in the data); the boundary is enforced
  in integer cents in `src/policy.py` (`amount_cents > 15000`).
