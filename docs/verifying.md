# Running the verification

Two routes. The local one has no dependency on GitHub, CI minutes or
billing, and produces the same evidence.

## Local (recommended)

Needs Docker only.

    docker compose -f docker-compose.test.yml up --abort-on-container-exit

Exit code 0 means every suite passed. The full log is written to the
`verify-out` volume and printed to the terminal, so it can be pasted
straight into a review.

The log records, in order: the commit SHA and its parent, the installed
dependency freeze, each suite's command, full output and exit code, and
a zero-spend section listing any provider or R2 credentials present in
the environment (expected: none) and the objects the fake S3 wrote.

`scripts/verify.sh` refuses to start if `GENERATION_MODE` is not `fake`,
or if any of `KLING_API_TOKEN`, `MINIMAX_API_TOKEN`, `R2_ACCESS_KEY_ID`
or `R2_SECRET_ACCESS_KEY` is set. A verification run that could reach a
real provider is not a verification run.

The database is a throwaway on tmpfs. Nothing survives the container.

## GitHub Actions

`.github/workflows/verify.yml` runs the same four suites on every push.
It needs Actions minutes, which are billed on private repositories. If
the account is locked or the plan lapses, the workflow will not start
and the local route is the one to use.

## The four suites

| # | File | Proves |
|---|---|---|
| 1 | `tests/test_suite.py` | the SQL and every database constraint, against live Postgres |
| 2 | `tests/test_client.py` | request_token validation and workflow-id derivation |
| 3 | `tests/test_switch.py` | GENERATION_MODE, fail-closed behaviour, the S3 retry path |
| 4 | `tests/test_worker.py` | `activities.py` and `workflows.py` executing under Temporal |

Only 4 exercises the real Python and Temporal wiring. See
`tests/README.md` for the three evidence categories and what each does
not cover.
