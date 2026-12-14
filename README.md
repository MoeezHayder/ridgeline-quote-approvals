# Ridgeline Quote Approvals

Service that prices AI-drafted quotes, checks stock and routes each quote to the right human approver.

## Repository

https://github.com/MoeezHayder/ridgeline-quote-approvals

```
config/rules.yaml        approval policy: tiers, thresholds, cutoffs, duplicate window
data/                    challenge inputs (reporting export, draft quotes, stock API mock)
outputs/                 routing_results.json from the last `make process`
src/ridgeline/
  domain/                pure business rules, no I/O
    policy.py            loads and validates rules.yaml
    pricing.py           contract vs list price, discount, effective discount
    checks.py            confidence, stock and staleness flags
    routing.py           tier, approver, out-of-office backup, approval steps
    duplicates.py        same rfq_id + same lines within the window
  adapters/              read-only reporting export, stock API client with retries
  storage/               SQLite schema, quote and audit repositories
  services/              quote_service (process drafts), approval_service (approve/reject)
  api/                   Flask blueprints: /health, /quotes
  cli/process_drafts.py  batch entry point behind `make process`
tests/                   unit tests per layer, API integration tests
.chat-history/log.md     AI chat log for this project
```

## How to Run

Requires Python 3.13.

```bash
make install                 # create .venv and install pinned dependencies
cp .env.example .env         # then fill it in, see below
make mock                    # stock API mock on :8080 (10% of requests fail on purpose)
make process                 # in a second terminal: route data/draft_quotes.json
make run                     # API on :5000
make test
make lint
```

`.env` values used for the sample data:

```
STOCK_API_URL=http://localhost:8080
REPORTING_DATA_DIR=data/reporting_db
DB_PATH=ridgeline.db
RULES_PATH=config/rules.yaml
PROCESSING_TIME=2026-10-12T09:30:00-05:00
```

`PROCESSING_TIME` pins "now" to the moment the policy says the quotes are processed. Leave it empty to use the real clock. Relative paths resolve against the project root.

`make process` writes `outputs/routing_results.json` and stores every quote in SQLite. Running it again routes nothing twice; delete `ridgeline.db` to start over.

API:

```bash
curl -s localhost:5000/quotes                                   # all quotes and who each waits on
curl -s 'localhost:5000/quotes?status=pending_approval'
curl -s localhost:5000/quotes/DQ-24106                          # result, steps and audit trail
curl -s -X POST localhost:5000/quotes/DQ-24106/approve \
  -H 'Content-Type: application/json' -d '{"approver_id": "U04", "comment": "ok"}'
curl -s -X POST localhost:5000/quotes/DQ-24101/reject \
  -H 'Content-Type: application/json' -d '{"approver_id": "S01"}'
```

Errors are JSON: 400 for a missing approver_id, 404 for an unknown quote, 409 when the wrong person acts or the quote is already decided.

## Approach

**Policy is configuration.** Every number in the approval rules (15% and 25% discount tiers, the $25,000 total, the 0.85 confidence cutoff, 24h stock and 36h export staleness, the 24h duplicate window) lives in `config/rules.yaml`. Tiers are checked top to bottom and the first match wins, so a new tier is a YAML change. The file is validated at start-up and the app refuses to run on a bad policy.

**Domain logic is pure.** `domain/` takes data in and returns decisions, with no database, HTTP or clock access. "Today" is the business date in America/Chicago, derived from the processing time. Money is `Decimal` and rounded half-up to cents only at line level; the effective discount (`1 - net / list`) is not rounded, so boundaries such as exactly 15% or exactly $25,000 behave as the rules say. Tests cover each boundary.

**Pricing.** A contract price is used if it is valid today (both end dates inclusive). If the customer only has an expired contract for the part, the list price is used and the line is flagged. The proposed discount applies on top of the line price.

**Routing.**
1. Pick the tier from effective discount and net total: specialist only, regional manager for the customer's region, or VP.
2. If the approver is out of office today, follow `backup_approver_id` (loops are guarded) and record who was replaced.
3. If any flag is raised (low confidence, out of stock, not found, stale stock, stale export, expired contract, stock API down), the quote goes to `needs_specialist_review` first. It still shows the approver it will go to next, so nothing is lost.
4. Every quote ends with the preparing specialist's final approval (or their backup).

Approval steps are stored in order and must be decided in order. Only the approver on the current step can act.

**Duplicates.** A draft with the same `rfq_id` and the same lines (part, quantity and unit, in any order) as one received in the previous 24 hours is marked `duplicate` and gets no approval request. It points at the original, not at another duplicate. DQ-24110 is caught as a resubmission of DQ-24102.

**Audit.** Every receive, route, decision and status change writes an `audit_log` row: actor, action, time, field, before and after. Triggers in the schema reject updates and deletes, so the log is append-only.

**Sample results** (`outputs/routing_results.json`): 3 quotes pending approval (DQ-24106 goes to U04 because U02 is out of office), 6 held for specialist review, and 1 duplicate.

## Reliability

- **Stock API retries.** One batch call covers all parts (50 per request). Timeouts, connection errors and 429/502/503/504 are retried up to 4 attempts, with exponential backoff (0.5s doubling, 8s cap, jitter). `retry_after_seconds` or `Retry-After` is honoured when present. Other 4xx responses and malformed payloads fail fast. Tests use `httpx.MockTransport` for "fails twice then succeeds" and "always fails".
- **No guessing when stock is down.** If the API is still failing after retries, the batch keeps going: every quote is flagged `stock_unavailable` and held for specialist review.
- **Bad input does not stop the batch.** An unreadable draft is listed under `invalid_drafts` and the rest are processed. A bad reporting export or rules file stops start-up with an error naming the file and row.
- **Idempotent.** Re-running `make process` skips drafts already stored, so approval requests are never created twice. Each quote, its approval requests and its audit rows commit in one transaction.
- **Concurrent decisions.** A decision only updates a step that is still pending, so if two people act at once, one wins and the other gets 409.
- **Safe output.** The results file is written to a temp file and renamed, so a crash never leaves half a file. Timestamps are stored in UTC.
- **Tests.** 133 tests (`make test`) across domain, adapters, storage, services and API. Lint and format are checked with ruff (`make lint`).

## Production

What I would change before real use:

- **Authentication.** Today `approver_id` comes from the request body. In production it would come from SSO (OIDC/JWT) and be checked against the approver directory.
- **Database.** Move from SQLite to Postgres with migrations (Alembic), keeping the same repositories and the same "only update a pending step" guard for concurrent decisions.
- **Run as a worker.** Process drafts from a queue as they arrive, rather than as a file batch. A quote held because stock was unavailable would be retried automatically.
- **Reporting data.** Read the nightly export from its real source with a freshness alert. Today the 36h staleness check flags quotes but does not page anyone.
- **Stock API.** Add a circuit breaker, a short cache of recent readings, and metrics on retry and failure rates.
- **Notifications.** Notify each approver (email or Slack) when a step is waiting on them, and remind them if it waits too long.
- **Observability.** Structured JSON logs with a request and draft ID, metrics per status and tier, and alerts on stuck quotes.
- **Policy changes.** Version `rules.yaml` and store the policy version on each quote, so an audit can show which rules a decision was made under.
- **Deployment.** Containerise, run behind gunicorn, and run tests and lint in CI on every push.
