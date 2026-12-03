"""Apply the schema and seed one test user. Fake mode only.

Runs once per `docker compose up`. The database is tmpfs, so every run
starts from nothing and this is safe to repeat.

It refuses to run outside fake mode. Seeding free credits into a real
database would be inventing money.
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# asyncpg is imported inside main(), AFTER the fake-mode check. This
# script seeds free credits, so its refusal must work in an environment
# where nothing is installed -- behind the import, a missing package
# would answer instead of the guard.

DEV_USER = "00000000-0000-0000-0000-000000000001"
CREDITS = 5000


async def main() -> int:
    mode = os.environ.get("GENERATION_MODE")
    if mode != "fake":
        print(f"REFUSING: GENERATION_MODE={mode!r}, expected 'fake'.")
        print("This seeds free credits; it must never touch a real database.")
        return 2

    import asyncpg

    dsn = os.environ["DATABASE_URL"]
    conn = await asyncpg.connect(dsn)
    try:
        # btree_gist is required by the EXCLUDE constraint that enforces
        # one billable submission per authorization.
        await conn.execute("CREATE EXTENSION IF NOT EXISTS btree_gist")

        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(here, "schema.sql")) as f:
            await conn.execute(f.read())
        print("schema applied")

        await conn.execute(
            "INSERT INTO user_credits (user_id, balance) VALUES ($1::uuid, $2) "
            "ON CONFLICT (user_id) DO UPDATE SET balance = EXCLUDED.balance",
            DEV_USER, CREDITS)
        bal = await conn.fetchval(
            "SELECT balance FROM user_credits WHERE user_id = $1::uuid", DEV_USER)
        print(f"seeded {DEV_USER} with {bal} credits")

        rows = await conn.fetch(
            "SELECT tablename FROM pg_tables WHERE schemaname='public' "
            "ORDER BY tablename")
        print("tables:", ", ".join(r["tablename"] for r in rows))
        return 0
    finally:
        await conn.close()


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
