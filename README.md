# Quandale Dingle — generation backend

Durable generation workflows on Temporal. Covers the money path: credit hold,
provider submission, reconciliation of uncertain submissions, R2 storage, and
settle-or-refund.

## Status

Approved for code review. **Not approved for paid production generation.**

Blocking before paid production:
0. `scripts/kling_duplicate_probe.py` answers blocker 1. It is the only
   thing here that calls a paid API; see `docs/blocker-1-kling-duplicate.md`.
1. Verify Kling's duplicate `external_task_id` behaviour against the live API.
   Until then `PROVIDER_CAPABILITY["kling"]` stays `QUERY_ONLY`.
2. Run the interrupted-submission test against real endpoints, capped budget.
3. Integration-test the activities against a real database, R2 bucket and a
   provider sandbox. They are implemented but have never run.

## Pricing

`PROVIDER_RESOLUTIONS` in `workflows.py` lists what each provider offers.
Kling's floor is 720p; there is no 480p tier. `quote_credits` refuses to
price a resolution or duration the provider does not support rather than
quoting one and letting the provider reject it after the hold is taken.
720p is the baseline at 45 credits per 5s. Revisit the multipliers once
blocker 1 confirms the real per-second rates.

## Layout

    schema.sql      ledger + authorization gate (apply first)
    workflows.py    GenerateVideoWorkflow — the only place money logic lives
    activities.py   side effects; every one is idempotent
    providers.py    Kling and MiniMax clients
    db.py           asyncpg pool
    worker.py       worker process
    client.py       how the API starts a workflow and reads status
    .env.example    required configuration
    requirements.txt

## Financial invariants

1. `submit_generation` never auto-retries. `maximum_attempts=1`.
2. An uncertain submission is UNKNOWN, never FAILED.
3. Held credits are never released while status is UNKNOWN.
4. Resubmission requires authoritative evidence of non-acceptance.
   "Not found" in a provider listing is not such evidence.
5. If acceptance cannot be established, escalate to a human.
6. One customer attempt never produces two billable provider generations
   without an independently authorized new attempt. Enforced in the database,
   not in workflow state.

## Provider capability

| Provider | Capability | Recovery |
|---|---|---|
| Kling | `REJECTS_DUPLICATE_ID` (unverified) | Duplicate resubmit is itself an authoritative acceptance probe |
| MiniMax | `QUERY_ONLY` | Query recent tasks (~7d window); escalate if inconclusive |
| Seedance | `QUERY_ONLY` | same as MiniMax |

Kling's own docs state only that `external_task_id` must be unique per account
and is queryable. Rejection-on-duplicate is third-party reported. Until a live
test confirms it, treat `REJECTS_DUPLICATE_ID` as unproven and run Kling as
`QUERY_ONLY`.

## Setup

    cp .env.example .env     # then fill it in
    psql "$DATABASE_URL" -f schema.sql
    pip install -r requirements.txt
    python worker.py

## Tests

    docker compose -f docker-compose.test.yml up --abort-on-container-exit

Runs all four suites against a throwaway Postgres with
GENERATION_MODE=fake. Exit 0 means everything passed. No provider calls,
no spend, no GitHub needed. See `docs/verifying.md`.

61 database checks and 19 client checks pass. See `tests/README.md` for
what is and is not covered.
