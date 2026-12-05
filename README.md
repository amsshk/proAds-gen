# Quandale Dingle — generation backend

Durable generation workflows on Temporal. Covers the money path: credit hold,
provider submission, reconciliation of uncertain submissions, R2 storage, and
settle-or-refund.

## Status

Both provider blockers are closed against the live Kling 4.0 API.
Remaining before paid production: the first live end-to-end generation
(`scripts/live_generate.py`, see `docs/live-run.md`), and MiniMax, which
is still unverified against its API.

Blocking before paid production:
1. ~~Verify Kling's duplicate `external_task_id` behaviour.~~ **CLOSED
   2026-12-03.** A duplicate is rejected with HTTP 400 / code 1201 and the
   lookup returns exactly one task, so `PROVIDER_CAPABILITY["kling"]` is
   now `REJECTS_DUPLICATE_ID`. See `docs/blocker-1-kling-duplicate.md`.
2. ~~Run the interrupted-submission test.~~ **CLOSED 2026-12-03.** A read
   cut at 0.30s, before any response: the request had landed and the task
   was found by external id on the first poll, 0.8s later. Reconciliation
   resolves an uncertain submission, so credits are not stranded. See
   `docs/blocker-2-interrupted-submission.md`. Single sample, not a worst
   case under load.
3. Integration-test the activities against a real database, R2 bucket and a
   provider sandbox. They are implemented but have never run.

## Pricing

`PROVIDER_RESOLUTIONS` in `workflows.py` lists what each provider offers.
Kling's floor is 720p; there is no 480p tier. `quote_credits` refuses to
price a resolution or duration the provider does not support rather than
quoting one and letting the provider reject it after the hold is taken.
720p is the baseline at 45 credits per 5s. Revisit the multipliers once
blocker 1 confirms the real per-second rates.

## The Director

Customers never pick a model, provider or resolution. They send a prompt,
a length (5, 10 or 15 s) and a shape; `director.py` picks the provider and
resolution and writes the model prompt in the block format of the
provider's own guide (scene, camera, lighting, physics, audio, locks).
Anything the body says about `provider` or `resolution` is ignored, like
`user_id`.

The Director is pure and deterministic. Its output is part of the body
that `derive_workflow_id` hashes, so any variation for the same input
would turn a double click into two billable generations. An LLM rewrite
step, if added, must key the workflow on the customer's raw input.

## Layout

    schema.sql      ledger + authorization gate (apply first)
    director.py     customer request -> provider, resolution, model prompt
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
| Kling | `REJECTS_DUPLICATE_ID` (**verified 2026-12-03**) | Duplicate resubmit is itself an authoritative acceptance probe |
| MiniMax | `QUERY_ONLY` | Query recent tasks (~7d window); escalate if inconclusive |
| Seedance | `QUERY_ONLY` | same as MiniMax |

Confirmed against the live API: a duplicate `external_task_id` is rejected
with HTTP 400, code 1201, and a lookup by external id returns exactly one
task. Verified on `POST /text-to-video/kling-4.0-flash`.

Note that `providers.py` speaks Kling's LEGACY API shape (`model_name` in
the body, `/v1/videos/text2video`). The 4.0 family uses the new shape —
version in the path, `settings{}` and `options{}` objects, `data.id` in
the response. Running production on a 4.0 model means rewriting
`KlingClient.submit` and `.status` accordingly.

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
