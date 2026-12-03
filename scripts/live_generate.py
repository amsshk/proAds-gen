"""One real generation, end to end, against live infrastructure.

THIS SPENDS MONEY: one Kling generation, and it writes to the real
database and the real R2 bucket.

It is the last unproven thing in the project. Every piece has been
tested on its own -- the SQL against live Postgres, the workflow under
Temporal with fakes, the Kling client against the live API -- but never
all of them in one run.

What it does:
  1. prints the user's balance and ledger BEFORE
  2. starts a worker in-process against the real Temporal
  3. starts one GenerateVideoWorkflow and follows its status
  4. prints the balance, ledger, holds, authorizations and submissions
     AFTER, so every invariant is visible rather than asserted

Run:
  cd /opt/proads-gen && . .venv/bin/activate
  set -a; . ./.env; set +a
  python3 scripts/live_generate.py --user <uuid> --i-accept-the-charge
"""
import argparse
import asyncio
import os
import sys
import uuid
from datetime import timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import asyncpg
from temporalio.client import Client
from temporalio.worker import Worker

import activities
import db
from client import derive_workflow_id
from models import GenerateRequest
from workflows import GenerateVideoWorkflow, quote_credits

TASK_QUEUE = os.environ.get("TASK_QUEUE", "generation")

ALL_ACTIVITIES = [
    activities.hold_credits, activities.settle_hold, activities.refund_hold,
    activities.authorize_attempt, activities.record_attempt,
    activities.submit_generation, activities.reconcile_submission,
    activities.escalate_unknown, activities.poll_provider,
    activities.store_output,
]


async def snapshot(user_id: str, idem: str | None = None) -> None:
    p = await db.pool()
    async with p.acquire() as c:
        bal = await c.fetchval(
            "SELECT balance FROM user_credits WHERE user_id = $1::uuid", user_id)
        print(f"  balance: {bal}")
        rows = await c.fetch(
            "SELECT idem_key, delta, reason, created_at FROM credit_ledger "
            " WHERE user_id = $1::uuid ORDER BY id DESC LIMIT 5", user_id)
        print(f"  ledger rows: {len(rows)}")
        for r in rows:
            print(f"    {r['delta']:>6}  {r['reason']}  {r['idem_key']}")
        if idem:
            h = await c.fetchrow(
                "SELECT state::text, amount, settled_amount FROM credit_holds "
                " WHERE idem_key = $1", idem)
            print(f"  hold: {dict(h) if h else 'none'}")
            auths = await c.fetch(
                "SELECT seq, reason, evidence, authorized_by FROM "
                " attempt_authorizations WHERE idem_key = $1 ORDER BY seq", idem)
            print(f"  authorizations: {len(auths)}")
            for a in auths:
                print(f"    seq {a['seq']}  {a['reason']}  "
                      f"evidence={a['evidence']}  by={a['authorized_by']}")
            subs = await c.fetch(
                "SELECT id, state::text, billable, provider_job_id FROM "
                " provider_submissions WHERE idem_key = $1 ORDER BY id", idem)
            print(f"  submissions: {len(subs)}")
            for s in subs:
                print(f"    #{s['id']}  {s['state']}  billable={s['billable']}  "
                      f"job={s['provider_job_id']}")
            g = await c.fetchrow(
                "SELECT state::text, provider, quoted_credits FROM generations "
                " WHERE idem_key = $1", idem)
            print(f"  generation: {dict(g) if g else 'none'}")


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--user", required=True, help="user_credits.user_id uuid")
    ap.add_argument("--prompt",
                    default="A plain white ceramic cup on a grey table, "
                            "slow push in, soft morning light.")
    ap.add_argument("--seconds", type=int, default=3)
    ap.add_argument("--i-accept-the-charge", action="store_true")
    args = ap.parse_args()

    if not getattr(args, "i_accept_the_charge"):
        print(__doc__)
        print("REFUSING: pass --i-accept-the-charge. This spends money.")
        return 2

    mode = os.environ.get("GENERATION_MODE", "real")
    print("=" * 62)
    print("LIVE generation, end to end")
    print(f"  GENERATION_MODE={mode}")
    print(f"  temporal={os.environ.get('TEMPORAL_ADDRESS')} "
          f"ns={os.environ.get('TEMPORAL_NAMESPACE', 'default')}")
    print(f"  kling model={os.environ.get('KLING_MODEL')}")
    print(f"  r2 bucket={os.environ.get('R2_BUCKET')}")
    print(f"  user={args.user}")
    print("=" * 62)
    if mode != "real":
        print("NOTE: GENERATION_MODE is not 'real'; this run uses fakes.")

    req = GenerateRequest(
        user_id=args.user, prompt=args.prompt, provider="kling",
        seconds=args.seconds, resolution="720p", aspect="16:9",
    )
    quoted = quote_credits("kling", args.seconds, "720p")
    print(f"\nquote: {quoted} credits, reserve {int(quoted * 1.2)}")

    print("\n--- BEFORE")
    await snapshot(args.user)

    client = await Client.connect(
        os.environ.get("TEMPORAL_ADDRESS", "localhost:7233"),
        namespace=os.environ.get("TEMPORAL_NAMESPACE", "default"),
    )
    token = str(uuid.uuid4())
    wid = derive_workflow_id(req, token)
    print(f"\nworkflow id: {wid}")

    worker = Worker(client, task_queue=TASK_QUEUE,
                    workflows=[GenerateVideoWorkflow],
                    activities=ALL_ACTIVITIES)
    rc = 0
    async with worker:
        handle = await client.start_workflow(
            GenerateVideoWorkflow.run, req, id=wid, task_queue=TASK_QUEUE,
            execution_timeout=timedelta(minutes=25),
        )
        print("started; polling status every 10s\n")
        last = None
        while True:
            try:
                st = await handle.query(GenerateVideoWorkflow.status)
                if st != last:
                    print(f"  {st}")
                    last = st
            except Exception as e:
                print(f"  (status query failed: {e})")
            if handle and (await _done(handle)):
                break
            await asyncio.sleep(10)

        try:
            res = await handle.result()
            print(f"\nRESULT: charged {res.credits_charged} credits")
            print(f"        provider job {res.provider_job_id}")
            print(f"        asset {res.asset_url}")
        except Exception as e:
            rc = 1
            print(f"\nWORKFLOW FAILED: {type(e).__name__}: {e}")

    print("\n--- AFTER")
    await snapshot(args.user, wid)

    print("\n--- invariant checks")
    p = await db.pool()
    async with p.acquire() as c:
        n = await c.fetchval(
            "SELECT count(*) FROM provider_submissions "
            " WHERE idem_key = $1 AND billable", wid)
        print(f"  billable submissions for this generation: {n} "
              f"({'OK' if n <= 1 else 'INVARIANT 6 VIOLATED'})")
        led = await c.fetchval(
            "SELECT count(*) FROM credit_ledger WHERE idem_key = $1", wid)
        print(f"  ledger rows for this generation: {led} "
              f"({'OK' if led <= 1 else 'DOUBLE CHARGED'})")
        stuck = await c.fetchval(
            "SELECT count(*) FROM unknown_holds WHERE idem_key = $1", wid)
        print(f"  stuck in unknown_holds: {stuck}")
    await db.close()
    return rc


async def _done(handle) -> bool:
    desc = await handle.describe()
    return desc.status is not None and desc.status.name != "RUNNING"


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
