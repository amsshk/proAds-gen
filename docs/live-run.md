# The first live generation

The last unproven thing. Every piece has been tested alone — the SQL
against live Postgres, the workflow under Temporal with fakes, the Kling
client against the live API — but never all of them in one run.

This spends money: one Kling generation, plus a real write to the
database and the R2 bucket.

## Prepare

    git clone https://github.com/amsshk/proads-gen /opt/proads-gen
    cd /opt/proads-gen
    python3.11 -m venv .venv && . .venv/bin/activate
    pip install -r requirements.txt

Create a database and apply the schema. Use a NEW database, not the
engine's:

    docker exec engine-postgres-1 psql -U engine -c "CREATE DATABASE proads;"
    docker exec -i engine-postgres-1 psql -U engine -d proads < schema.sql

Seed a user:

    INSERT INTO user_credits (user_id, balance)
    VALUES (gen_random_uuid(), 5000) RETURNING user_id;

Fill `.env` from `.env.example`. `GENERATION_MODE=real`,
`KLING_MODEL=kling-4.0-flash`, the R2 values, and `DATABASE_URL`
pointing at the new `proads` database.

## Run

    set -a; . ./.env; set +a
    python3 scripts/live_generate.py --user <uuid> --i-accept-the-charge

It prints the balance and ledger before, starts a worker in process,
follows the workflow's status query, then prints the hold,
authorizations, submissions and generation row afterwards, and checks
the invariants that matter: at most one billable submission, at most one
ledger row, nothing stranded in `unknown_holds`.

## What to look for

A healthy run moves through `reserving`, `submitting`, `rendering`,
`storing`, `settling`, `done`, charges exactly the quote, writes exactly
one ledger row, and leaves the hold `settled`.

If it ends `unknown`, the hold stays `held` by design and the generation
appears in `unknown_holds`. That is correct behaviour, not a bug — check
the Kling console for a task before touching anything.

Afterwards, confirm against Kling's resource pack that exactly one
generation was billed.
