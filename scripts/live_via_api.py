"""One real generation driven through the HTTP API, exactly as a
customer's browser drives it.

THIS SPENDS MONEY: one Kling generation, written to the real database
and the real R2 bucket.

live_generate.py proves the workflow. This proves the whole path --
browser -> api.py -> Temporal -> Kling -> R2 -> ledger -- using the
same three routes the studio UI calls and nothing else. A bug that
lives only in the HTTP layer (a regenerated request_token, a
body-supplied user_id) is invisible to live_generate.py and visible
here.

Two processes are needed, because api.py does not host a worker:

  terminal 1:  uvicorn api:app --host 127.0.0.1 --port 8080
  terminal 2:  python3 scripts/live_via_api.py --i-accept-the-charge

The worker is started in-process by this script, so terminal 1 is only
the API.

  PROADS_DEV_USER_ID   the uuid the API will bill. Required: the API
                       takes the user from the session, never from the
                       body, so it cannot be passed as an argument.
  PROADS_API           default http://127.0.0.1:8080
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import uuid
from datetime import timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# httpx, temporalio, asyncpg and the project modules are imported inside
# main(), AFTER the safety guards. A script that spends money must be able
# to refuse in an environment where none of them are installed -- if the
# guards sat behind the imports, a missing package would be the only thing
# that answered, and the refusal would never run.

TASK_QUEUE = os.environ.get("TASK_QUEUE", "generation")
API = os.environ.get("PROADS_API", "http://127.0.0.1:8080")

def all_activities():
    return [
        activities.hold_credits, activities.settle_hold, activities.refund_hold,
        activities.authorize_attempt, activities.record_attempt,
        activities.submit_generation, activities.reconcile_submission,
        activities.escalate_unknown, activities.poll_provider,
        activities.store_output,
    ]


def _late_imports():
    global httpx, Client, Worker, activities, db, GenerateVideoWorkflow, quote_credits
    import httpx
    from temporalio.client import Client
    from temporalio.worker import Worker
    import activities
    import db
    from workflows import GenerateVideoWorkflow, quote_credits


async def preflight(http) -> None:
    """Fail before spending anything if the API is not actually up."""
    try:
        r = await http.get(f"{API}/api/health", timeout=5)
    except Exception as e:
        raise SystemExit(f"API not reachable at {API}: {type(e).__name__}: {e}\n"
                         f"Start it:  uvicorn api:app --host 127.0.0.1 --port 8080")
    if r.status_code != 200:
        raise SystemExit(f"API health returned {r.status_code}")
    print(f"  API up at {API}")


async def show(user_id: str, wid: str | None = None) -> None:
    p = await db.pool()
    async with p.acquire() as c:
        bal = await c.fetchval(
            "SELECT balance FROM user_credits WHERE user_id = $1::uuid", user_id)
        print(f"  balance: {bal}")
        if not wid:
            return
        subs = await c.fetch(
            "SELECT id, state::text, billable, provider_job_id FROM "
            " provider_submissions WHERE idem_key = $1 ORDER BY id", wid)
        print(f"  submissions: {len(subs)}")
        for s in subs:
            print(f"    #{s['id']}  {s['state']}  billable={s['billable']}  "
                  f"job={s['provider_job_id']}")
        led = await c.fetch(
            "SELECT delta, reason FROM credit_ledger WHERE idem_key = $1", wid)
        print(f"  ledger rows: {len(led)}  {[dict(r) for r in led]}")


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--prompt",
                    default="A plain white ceramic cup on a black background, "
                            "slow push in, single soft key light.")
    ap.add_argument("--seconds", type=int, default=3)
    ap.add_argument("--double-submit", action="store_true",
                    help="POST the identical body twice to prove idempotency. "
                         "If the invariant HOLDS this costs nothing extra. If "
                         "it is BROKEN this buys a second generation -- which "
                         "is the bug it exists to catch.")
    ap.add_argument("--i-accept-the-charge", action="store_true")
    args = ap.parse_args()

    if not args.i_accept_the_charge:
        print(__doc__)
        print("REFUSING: pass --i-accept-the-charge. This spends money.")
        return 2

    user_id = os.environ.get("PROADS_DEV_USER_ID")
    if not user_id:
        print("REFUSING: set PROADS_DEV_USER_ID to the uuid to bill.")
        print("The API reads the user from the session, never the body,")
        print("so it cannot be passed as an argument.")
        return 2
    if os.environ.get("PROADS_ENV") == "production":
        print("REFUSING: PROADS_ENV=production. The dev user override is")
        print("disabled there, so this script cannot authenticate.")
        return 2

    _late_imports()

    mode = os.environ.get("GENERATION_MODE", "real")
    print("=" * 62)
    print("LIVE generation THROUGH THE HTTP API")
    print(f"  GENERATION_MODE={mode}")
    print(f"  api={API}")
    print(f"  user={user_id}")
    print(f"  seconds={args.seconds}  double_submit={args.double_submit}")
    print("=" * 62)
    if mode != "real":
        print("NOTE: GENERATION_MODE is not 'real'; this run uses fakes.")

    quoted = quote_credits("kling", args.seconds, "720p")
    print(f"quote: {quoted} credits, reserve {int(quoted * 1.2)}\n")

    # Minted ONCE, exactly as the browser does when the form renders.
    # Both submits below reuse it unchanged -- that is the whole test.
    request_token = str(uuid.uuid4())
    body = {
        "request_token": request_token,
        "prompt": args.prompt,
        "provider": "kling",
        "seconds": args.seconds,
        "resolution": "720p",
        "aspect": "16:9",
    }

    client = await Client.connect(
        os.environ.get("TEMPORAL_ADDRESS", "localhost:7233"),
        namespace=os.environ.get("TEMPORAL_NAMESPACE", "default"),
    )
    worker = Worker(client, task_queue=TASK_QUEUE,
                    workflows=[GenerateVideoWorkflow],
                    activities=all_activities())

    rc = 0
    async with httpx.AsyncClient() as http:
        await preflight(http)
        print("\n--- BEFORE")
        await show(user_id)

        async with worker:
            r = await http.post(f"{API}/api/generate", json=body, timeout=30)
            if r.status_code != 200:
                print(f"\nAPI REFUSED: {r.status_code} {r.text}")
                return 1
            wid = r.json()["workflow_id"]
            print(f"\nworkflow id: {wid}")

            ids = [wid]
            if args.double_submit:
                r2 = await http.post(f"{API}/api/generate", json=body, timeout=30)
                print(f"second POST: {r2.status_code} {r2.text.strip()[:120]}")
                if r2.status_code == 200:
                    ids.append(r2.json()["workflow_id"])
                print(f"  same workflow id: {ids[0] == ids[-1]}  "
                      f"({'OK' if ids[0] == ids[-1] else 'IDEMPOTENCY BROKEN'})")

            print("\npolling /api/status every 10s")
            last = None
            while True:
                s = await http.get(f"{API}/api/status/{wid}", timeout=15)
                if s.status_code != 200:
                    print(f"  status {s.status_code}: {s.text[:120]}")
                else:
                    st = s.json()
                    if st != last:
                        print(f"  {st}")
                        last = st
                    if st.get("stage") in ("done", "failed"):
                        break
                    if st.get("unknown"):
                        print("  UNKNOWN -- credits held, not charged. "
                              "Escalated; not retrying.")
                await asyncio.sleep(10)

            res = await http.get(f"{API}/api/result/{wid}", timeout=30)
            if res.status_code == 200:
                d = res.json()
                print(f"\nRESULT: charged {d['credits_charged']} credits")
                print(f"        provider job {d['provider_job_id']}")
                print(f"        asset {d['asset_url']}")
            else:
                rc = 1
                print(f"\nNO RESULT: {res.status_code} {res.text[:200]}")

        print("\n--- AFTER")
        await show(user_id, wid)

    print("\n--- invariant checks")
    p = await db.pool()
    async with p.acquire() as c:
        n = await c.fetchval(
            "SELECT count(*) FROM provider_submissions "
            " WHERE idem_key = $1 AND billable", wid)
        ok = n <= 1
        print(f"  billable submissions: {n} "
              f"({'OK' if ok else 'INVARIANT 6 VIOLATED'})")
        rc = rc or (0 if ok else 1)

        led = await c.fetchval(
            "SELECT count(*) FROM credit_ledger WHERE idem_key = $1", wid)
        print(f"  ledger rows: {led} "
              f"({'OK' if led <= 1 else 'DOUBLE CHARGED'})")
        rc = rc or (0 if led <= 1 else 1)

        # If the second POST had started its own workflow it would carry a
        # different idem_key, so counting this user's recent holds catches
        # what a per-workflow check cannot see.
        if args.double_submit:
            holds = await c.fetchval(
                "SELECT count(*) FROM credit_holds "
                " WHERE user_id = $1::uuid AND created_at > now() - interval '1 hour'",
                user_id)
            print(f"  holds in the last hour: {holds} "
                  f"({'OK' if holds <= 1 else 'A SECOND HOLD WAS CREATED'})")
            rc = rc or (0 if holds <= 1 else 1)

        stuck = await c.fetchval(
            "SELECT count(*) FROM unknown_holds WHERE idem_key = $1", wid)
        print(f"  stuck in unknown_holds: {stuck}")

    await db.close()
    print(f"\nexit {rc}")
    return rc


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
