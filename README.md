# Quandale Dingle — generation backend

Durable generation workflows on Temporal. Covers the money path: credit hold,
provider submission, reconciliation of uncertain submissions, R2 storage, and
settle-or-refund.

## Status

Approved for code review. **Not approved for paid production generation.**

Blocking before paid production:
1. Verify Kling's duplicate `external_task_id` behaviour against the live API.
2. Review activity implementations (all are `NotImplementedError` stubs).
3. Run the interrupted-submission test against real endpoints, capped budget.

## Layout

    schema.sql      ledger + authorization gate (apply first)
    workflows.py    GenerateVideoWorkflow — the only place money logic lives
    activities.py   side effects; every one must be idempotent
    worker.py       worker process
    client.py       how the API starts a workflow and reads status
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

    psql "$DATABASE_URL" -c 'CREATE EXTENSION IF NOT EXISTS btree_gist;'
    psql "$DATABASE_URL" -f schema.sql
    pip install -r requirements.txt
    python worker.py
