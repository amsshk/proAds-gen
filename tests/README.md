# Backend tests

Phase 1: prove the engine against a real Postgres with a fake provider.
Zero provider calls, zero spend.

## What these run

`test_suite.py` drives the activity SQL in the order `workflows.py` drives
it, against a live database, including the failure, replay and
reconciliation paths. `fake_provider.py` scripts the provider's behaviour
(ok, timeout-after-acceptance, connect-timeout, definitive rejection,
duplicate-id rejection, eventually-consistent listing).

`harness.py` issues the SQL through `psql` rather than `asyncpg`, because
the sandbox these were written in had no package-registry access. The SQL
is copied verbatim from `activities.py`. One psql quirk is handled: it
prints a command tag such as `INSERT 0 0` when a RETURNING clause yields no
row, where `asyncpg.fetchrow` returns None.

`test_switch.py` covers the GENERATION_MODE injection switch and the fake
S3 retry path. No database needed.

`test_worker.py` is the only test that executes `activities.py` and
`workflows.py` under a real Temporal. It needs `temporalio` and `asyncpg`
installed and a Postgres at `DATABASE_URL`. Everything else proves the SQL
or the switch, not the Python wiring.

## Running

    initdb -D /tmp/pgdata -U postgres --auth=trust
    pg_ctl -D /tmp/pgdata -o "-k /tmp/pgrun -p 5433" start
    createdb -h /tmp/pgrun -p 5433 -U postgres proads
    psql -h /tmp/pgrun -p 5433 -U postgres -d proads -f ../schema.sql
    python3 test_suite.py

Expects a fresh database. Rerunning without recreating it fails the global
accounting checks, which assume they see only this run's rows. Drop with
`DROP DATABASE IF EXISTS proads WITH (FORCE);` -- a plain DROP fails while
a connection is open, and the suite then runs against stale rows.

CI (`.github/workflows/verify.yml`) runs all four suites on every push,
against a Postgres 16 service container with `GENERATION_MODE=fake`. That
is the independently reproducible evidence: logs, exit codes and the
tested SHA, with no shell needed by the reviewer.

## Still unproven

These exercise the data layer, not the Python or Temporal wiring.
`activities.py` and `workflows.py` have never executed — `asyncpg` and
`temporalio` could not be installed. Before paid production, run the real
worker against a real Temporal and database.

`store_output`'s retry path is exercised against `fakes/s3.py` in
`test_switch.py`, not against a real bucket. The boto3 call shapes
(`head_object`, `upload_file`) are mirrored by the fake but have never
been issued to R2.
