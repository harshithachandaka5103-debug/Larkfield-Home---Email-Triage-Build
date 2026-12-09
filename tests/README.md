# Tests

Self-contained tests for the Larkfield Home Email Triage service. They use the
stdlib `unittest` runner (no extra dependencies) and FastAPI's `TestClient`, with a
temporary SQLite DB and a temporary prepared catalog — the data room and `var/` are
not modified.

## Run

```bash
python -m unittest discover -s tests -v
# or individually
python -m unittest tests.test_api -v
python -m unittest tests.test_boundaries -v
```

The LLM is disabled in these tests (`LLM_ENABLED=0`), so they are deterministic,
offline, and free.

## Files

| File | Purpose |
|---|---|
| `cases.json` | 22 focused cases: every outcome, every RP-3.2 reason code, public/labelled tickets, and 3 inline boundary/negative tickets |
| `test_api.py` | Endpoint contract, full case suite, decision idempotency, ledger shape, 404/422 handling, deterministic (no model calls) |
| `test_boundaries.py` | Synthetic-catalog tests: exactly `$150` vs `$150.01`, exactly `10` vs `11` days, prompt-injection override |
| `test_tickets_runs.py` | `POST /tickets` + `GET /runs/{id}`: identical round-trip for all 22 cases, unique run ids per POST, pending state stable until decision, decision reflected by GET, resolved identity for valid vs invalid senders, messy sender handling |
| `test_llm_parsing.py` | Offline LLM parsing: JSON extraction (plain/fenced/prose/truncated), model id + token + cost accounting, extract/draft parsing and errors, deterministic-vs-LLM merge, LLM injection flag, LLM product/quantity resolution, draft amount validation and template fallback, and `POST`→`GET` with a patched LLM showing parsing in `trace.model_calls` |

## Coverage

- **Outcomes:** `PROCEED`, `PROCEED_MODIFIED`, `PEND`, `ESCALATE`, `REJECT`, `INVALID_REQUEST`, `UNABLE_TO_VERIFY`.
- **Reason codes:** `OUT_OF_WINDOW`, `PARTIAL_LINES`, `ALREADY_REFUNDED`, `DAMAGE_EXCEPTION`,
  `APPROVAL_REQUIRED`, `ORDER_NOT_FOUND`, `CUSTOMER_MISMATCH`, `CARRIER_STATUS_UNAVAILABLE`,
  `LOST_IN_TRANSIT`, `POLICY_OVERRIDE_ATTEMPT`.
- **Approver roles:** `SUPPORT_LEAD`, `TRUST_SAFETY`, `CARRIER_CLAIMS`, `null`.
- **Ledger:** `REFUND` / `REPLY` / `ESCALATION` × `PROPOSED` / `APPROVED` / `REJECTED`,
  amount `null` for non-refund actions, one row per run.
- **Endpoints:** health, create, get run, decision, ledger; 404 unknown run; 422 invalid body.
- **POST/GET round-trip:** every case is posted then fetched and compared field-for-field; run ids are unique; a PEND run stays PEND across repeated GETs and reflects the decision afterward.
- **LLM parsing:** JSON extraction variants, malformed/HTTP errors, model id and token accounting, `usage.cost`, deterministic-vs-LLM merge, LLM-driven line/quantity resolution, injection flag, and draft amount guard with template fallback.
- **Boundaries:** `$150.00` auto vs `$150.01` PEND; `10` days not lost vs `11` days lost;
  45-day damage-with-photo inclusive.

To also exercise the real LLM path (network + tokens), use the evaluation runner with
`--llm`; these unit tests intentionally stay offline.
