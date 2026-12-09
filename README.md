# Larkfield Home — Email Triage Service

An HTTP service that takes a customer-support email as it arrives and returns the
Customer Care desk's **decision** (never executes a refund, sends an email, or changes an
order). Eligibility, money and approval logic is deterministic Python implementing
`refund_policy_RP-3.2.md`; an LLM is used only for ticket understanding and reply drafting.

## Quick start

```bash
python -m venv .venv
source .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -r requirements.txt

python scripts/prepare_data.py       # one command; reads assessment_data/, writes var/
python scripts/serve.py              # reads PORT (default 8000)
```

Health check: `curl localhost:8000/health` → `{"status":"ok"}`.

The data room (`assessment_data/`) is treated as **read-only**. Preparation never edits it;
it writes normalized output to `var/catalog.json` and `var/prep_report.json`. The catalog is
also built automatically on first startup if missing.

## Configuration (environment variables)

See `env.example`. Nothing is required except (optionally) LLM credentials.

| Variable | Default | Purpose |
|---|---|---|
| `PORT` | `8000` | HTTP port |
| `DATA_DIR` | `assessment_data` | read-only source data |
| `CATALOG_PATH` | `var/catalog.json` | prepared catalog |
| `DATABASE_PATH` | `var/app.db` | SQLite runs + ledger |
| `LLM_ENABLED` | on when token set | enable model calls |
| `CADRA_PROXY_URL` | `https://proxy.cadra.info/v1` | OpenAI-compatible endpoint |
| `CADRA_TOKEN` | — | bearer token (never committed) |
| `CADRA_MODEL` | `cadra` | model id |
| `LLM_TIMEOUT_S` | `30` | per-call timeout |
| `LLM_INPUT_PRICE_PER_1M` | `0.60` | fallback price if provider omits cost |
| `LLM_OUTPUT_PRICE_PER_1M` | `2.40` | fallback price if provider omits cost |
| `ENABLE_DAMAGE_EXTENSION` | `1` | RP-3.2 §2.6 (used for before/after eval) |

If `CADRA_TOKEN` is unset (or a call fails) the service stays fully functional: the
deterministic extractor and templated replies take over and record no model cost.

## API (exact contract)

| Method | Path | Body | Returns |
|---|---|---|---|
| GET | `/health` | — | `{"status":"ok"}` |
| POST | `/tickets` | a ticket (shape of `assessment_data/inbox/public_tickets.json`) | run |
| GET | `/runs/{run_id}` | — | current run (including one waiting for a person) |
| POST | `/runs/{run_id}/decision` | `{"decision":"approve"|"reject","approver":"..."}` | updated run |
| GET | `/ledger` | — | list of recorded actions |

```bash
curl -s localhost:8000/tickets -H 'content-type: application/json' -d @assessment_data/inbox/public_tickets.json
curl -s localhost:8000/tickets -H 'content-type: application/json' \
  -d '{"ticket_id":"X1","received_at":"2026-11-02T10:00:00+00:00","channel":"email","from":"bella.silva27@mail.example","to":"support@larkfield.example","subject":"Fault","body":"Order LF-100225 arrived faulty, photo attached. Please refund.","attachments":[{"file_name":"p.jpg","content_type":"image/jpeg","content_base64":""}]}'
```

Run fields and outcomes follow `schema/response_schema.py`. The service **proposes** actions
only. An approved action is recorded once; further decisions on the same run are no-ops.

### Ledger semantics

One ledger row per run: `REFUND`, `REPLY`, or `ESCALATION`.

| Outcome | Ledger action | Initial status |
|---|---|---|
| `PROCEED` / `PROCEED_MODIFIED` with a refund | `REFUND` | `APPROVED` (auto, ≤ $150) |
| `PEND` (> $150) | `REFUND` | `PROPOSED` |
| `ESCALATE` | `ESCALATION` | `PROPOSED` |
| `PROCEED` (info) / `REJECT` / `INVALID_REQUEST` / `UNABLE_TO_VERIFY` | `REPLY` | `APPROVED` |

`POST /runs/{id}/decision` settles a `PROPOSED` row (`APPROVED`/`REJECTED`) exactly once.

### Added fields (documented extensions)

- `trace.latency_ms` — wall-clock decision latency.
- `trace.model_calls[].cost_usd` — per-call provider cost (when available).
- `run.decision` — `{decision, approver, decided_at, ledger_status}` after a decision.
- `ledger[].decided_at`, `ledger[].decided_by` — decision audit fields.

## Policy and decision rules

Governing document: **RP-3.2 v3.2**. `help_centre_faq_v2.md` is superseded (its 14-day /
`$250` rules conflict and RP-3.2 says it replaces earlier guidance). `warehouse_picking_*`
is out of scope. Reason codes are only those defined in RP-3.2.

Deterministic core (`src/policy.py`): identity gate → prompt-injection check → delivery/carrier
handling → return window → affected-line amount (qty ≤ ordered, minus ISSUED refunds) →
`$150` authority → `PEND`/`ESCALATE` routing. See `APPROACH.md` and `ARTEFACT.md` for the
open-rule decisions (e.g. exactly `$150`, strict `>10 days`, shipping not refunded).

## Evaluation

```bash
python -m eval.runner --tag after
python -m eval.runner --tag before --no-damage-extension
python -m eval.runner --tag llm --llm        # needs CADRA_TOKEN
```

`eval/cases.json` holds 33 cases: 15 senior-labelled, 10 public, and 8 authored negatives
across 8 kinds. The pass rule is stated in that file and enforced by `eval/runner.py`, which
also verifies ledger idempotency (`approve` then `reject` keeps one row). Timestamped results
are written to `eval/results/`.

## Project layout

```
src/config.py       env configuration
src/schema.py       pydantic models (contract + documented extras)
src/normalize.py    email/order-id/money/date parsing
src/prepare.py      reproducible catalog + data-quality report
src/catalog.py      read-only indexes
src/llm.py          Cadra/OpenAI-compatible extraction + drafting (+token/cost)
src/policy.py       deterministic RP-3.2 engine + reply templates
src/store.py        SQLite runs + idempotent ledger
src/service.py      orchestration
src/app.py          FastAPI endpoints
scripts/prepare_data.py, scripts/serve.py
eval/               cases, runner, results
```

## Persistence & deployment notes

Runs and the ledger are stored in SQLite (`DATABASE_PATH`) so pending runs and approved actions
survive restarts. SQLite is single-instance: do not run multiple writers against one file.

**Secrets never go in git.** `.gitignore` excludes `.env`, `key`, `key `, `*.key`, `*.pem`,
`*.token`, `secrets*`, etc. `opencode.json` obtains the token at runtime from `{env:CADRA_TOKEN}`.
Set `CADRA_TOKEN` only in the host's environment/dashboard.

### Deploy on Render (recommended)

A `render.yaml` blueprint is included.

1. Push the repo to GitHub, including `assessment_data/` (it is required at startup).
2. Render → **New** → **Blueprint** → select the repo.
3. When prompted, set the secret `CADRA_TOKEN`. Leave `CADRA_PROXY_URL` / `CADRA_MODEL` as provided.
4. Deploy. The start command runs `python scripts/prepare_data.py && python scripts/serve.py`;
   Render supplies `PORT` and uses `/health` as the health check.
5. Free plan uses an ephemeral filesystem, so runs/ledger reset on redeploy. For durable SQLite,
   add a disk at `/var/data` and set `CATALOG_PATH=/var/data/catalog.json`,
   `DATABASE_PATH=/var/data/app.db` (see the comments in `render.yaml`).

### Deploy on Vercel (ephemeral caveat)

`api/index.py` + `vercel.json` are included. The function writes the catalog and SQLite to `/tmp`.

- Set `CADRA_TOKEN` (and optionally `LLM_ENABLED`, `CADRA_PROXY_URL`) in the Vercel project env.
- Caveat: the serverless filesystem is per-instance and ephemeral, so run state and the ledger do
  not persist across invocations/instances. Use Render (or a hosted Postgres behind `src/store.py`)
  for contract-grade persistence.

## Limitations

No refund execution, no email sending, no attachment content analysis (photo presence only),
no auth (per contract), and no cross-ticket de-duplication of forwarded duplicates.
