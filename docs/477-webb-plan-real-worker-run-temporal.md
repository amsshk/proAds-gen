# Plan: real worker run of the ProAds Temporal backend (fake provider only)

_Daniel · Web Developer · task 547 (handed to Mouza) · revised for commit d6e6106_

Status: NOT approved for paid production. This run uses a fake provider only.
No live provider calls, no spend, no S3/R2 writes.

## Revision note
- Base commit is now d6e6106 (amsshk/proAds-gen). It supersedes 00f3c8c and fcf40c1.
  d6e6106's parent is 00f3c8c, so it contains the Phase 1 code that passed 51/51.
- Closed by d6e6106: the 480p pricing gap and the empty request_token gap.
  Both are removed from the open gaps below.
- d6e6106 adds checks that have NOT been run yet: 61 database checks (was 51)
  and 19 client checks. The 51/51 result applies to 00f3c8c only.

## What is already proven
- Commit 00f3c8c passed 51/51 checks against live Postgres 16.15 with a fake provider.
- Commit d6e6106 adds 10 database checks and 19 client checks, reported as passing
  in the commit note. Not yet re-run on a live database by us.
- activities.py and workflows.py have never executed under Temporal. asyncpg and
  temporalio could not be installed in the sandbox.

## Environment (needs a machine with package-registry and Temporal access)
1. Clone proAds-gen at commit d6e6106. Use Python 3.11+ in a venv.
2. Install pinned deps:
     pip install -r requirements.txt
   All four are pinned exactly as of the commit below.
   Record `pip freeze > run-freeze.txt` in the run log.
3. Start a Temporal dev server (local only, no cloud namespace):
     temporal server start-dev --port 7233
4. Create a throwaway Postgres 16 database (not production) and apply:
     psql "$DATABASE_URL" -f schema.sql
   Put DATABASE_URL in a local .env. Never commit it.
5. Run worker.py with a FAKE provider adapter injected. No Kling, MiniMax or
   Seedance clients. store_output writes to a local temp directory, not R2.
6. Exercise start_generation through client.py, fake provider only:
   a. One request: workflow completes; ledger shows hold, settle and attempt rows.
   b. Same request twice (double-click): same workflow id, no second run
      (REJECT_DUPLICATE path).
   c. Changed prompt: new workflow id.
   d. Empty request_token: must be rejected by _validate (minimum 16 characters).
      Closed by d6e6106; this is now a regression check.
7. Fake provider must simulate accepted, rejected, and timeout (UNKNOWN).
   Check that UNKNOWN is never refunded and held credits are not released.
8. Pass criteria:
   - all 10 activities execute at least once (visible in logs);
   - README invariants 1-6 hold in the database;
   - no uncaught exceptions in the worker.
   - quote_credits raises UnsupportedResolution for 480p, 360p and 4k, and
     UnsupportedDuration for 0s, 2s and 20s (test 21 in the suite).

## Flagged gaps (untested; keep out of paid production)
- R2 store_output retry path: never exercised. Test only with a fake S3/R2 client
  that fails N times then succeeds. Check that retries do not write duplicate
  objects (deterministic output key). No real bucket.
- Kling duplicate external_task_id (README blocker 1) and interrupted-submission
  test (blocker 2): not run. Both call providers and need Ahmed's approval.
- Kling per-second multipliers (720p baseline 45 credits per 5s, 1080p at 1.7x) are
  provisional until blocker 1 confirms the real rates.
- ~~requirements.txt uses lower bounds. Pin exact versions before production.~~
  Closed: requirements.txt pins temporalio==1.7.0, asyncpg==0.29.0,
  httpx==0.27.2, boto3==1.34.162. Step 2 below should install from the file
  rather than naming versions, and `pip freeze > run-freeze.txt` still
  records what actually resolved.

## Out of scope
Any live provider call, paid test, S3/R2 write, deploy, or key handling.
Keys stay out of files and the KB.

APPROVAL NEEDED (for Ahmed): approval to run the Kling duplicate test (blocker 1)
and the capped interrupted-submission test (blocker 2). Both spend money.
