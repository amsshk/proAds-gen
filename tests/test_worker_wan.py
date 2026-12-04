"""Wan through the real worker: Temporal, the ledger and the fake store.

What test_worker.py proves for Kling, for Wan at all three customer
qualities, plus a customer retry after a refunded failure.

  A. preview / standard / HD: hold, charge, stored video, 40 / 80 / 160
  B. a failed Wan job (rejected at submit, and failed during render)
     refunds in full
  C. a customer retry after a refunded failure charges exactly once

Customer starts go through client.start_generation, the same call the
API makes, so REJECT_DUPLICATE and the workflow id derivation are real.
The worker polls client.TASK_QUEUE for that reason.

GENERATION_MODE=fake throughout. No provider call, no real bucket.
"""
import asyncio
import os
import sys
import uuid
from datetime import timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("GENERATION_MODE", "fake")

from temporalio.client import WorkflowFailureError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

import activities
import db
from client import TASK_QUEUE, derive_workflow_id, start_generation
from director import direct
from models import GenerateRequest
from workflows import GenerateVideoWorkflow, quote_credits

START = 5000
RESULTS = []
ALL_ACTIVITIES = [
    activities.hold_credits, activities.settle_hold, activities.refund_hold,
    activities.authorize_attempt, activities.record_attempt,
    activities.submit_generation, activities.reconcile_submission,
    activities.escalate_unknown, activities.poll_provider,
    activities.store_output,
]
WAN = frozenset({"kling", "cloudflare", "wan"})   # as api.py with WAN_PUBLIC=1


def check(name, cond, detail=""):
    RESULTS.append((name, bool(cond), detail))
    print(f"{'PASS' if cond else 'FAIL'}  {name}" + (f"   [{detail}]" if detail else ""),
          flush=True)


async def row(sql, *a):
    p = await db.pool()
    async with p.acquire() as c:
        return await c.fetchval(sql, *a)


async def new_user(balance=START):
    uid = str(uuid.uuid4())
    p = await db.pool()
    async with p.acquire() as c:
        await c.execute(
            "INSERT INTO user_credits (user_id, balance) VALUES ($1::uuid, $2)",
            uid, balance)
    return uid


def wan_request(user_id, prompt, quality):
    """Build the request the way api.py does: through the Director."""
    plan = direct(prompt, seconds=5, aspect="16:9", audio=False,
                  quality=quality, providers=WAN)
    return GenerateRequest(user_id=user_id, prompt=plan.model_prompt,
                           provider=plan.provider, seconds=plan.seconds,
                           resolution=plan.resolution, aspect=plan.aspect,
                           audio=plan.audio)


async def run(env, req, token):
    """Start as the API does and wait. Returns (wid, result or None)."""
    wid = await start_generation(env.client, req, token)
    # Typed handle, so the result comes back as GenerateResult, not a dict.
    h = env.client.get_workflow_handle_for(GenerateVideoWorkflow.run, wid)
    try:
        return wid, await asyncio.wait_for(h.result(), timeout=120)
    except WorkflowFailureError:
        return wid, None


async def balance(u):
    return await row("SELECT balance FROM user_credits WHERE user_id=$1::uuid", u)


async def hold(wid):
    p = await db.pool()
    async with p.acquire() as c:
        return await c.fetchrow(
            "SELECT state::text AS state, amount, settled_amount "
            "FROM credit_holds WHERE idem_key=$1", wid)


async def ledger(wid):
    p = await db.pool()
    async with p.acquire() as c:
        return await c.fetch(
            "SELECT delta FROM credit_ledger WHERE idem_key=$1", wid)


def stored(wid):
    from fakes import s3 as fake_s3
    return [o for o in fake_s3.client().objects("fake-bucket") if wid in o]


async def main() -> int:
    try:
        return await asyncio.wait_for(_main(), timeout=420)
    except asyncio.TimeoutError:
        print("\nFAIL  suite timed out after 420s — a workflow is hanging")
        return 1


async def _main() -> int:
    env = await WorkflowEnvironment.start_time_skipping()
    os.environ["FAKE_PROVIDER_MODE"] = "ok"
    os.environ["FAKE_S3_FAIL_UPLOADS"] = "0"
    os.environ.pop("FAKE_PROVIDER_FAILS_DURING_RENDER", None)
    from fakes import s3 as fake_s3
    fake_s3.reset()

    async with env:
        async with Worker(env.client, task_queue=TASK_QUEUE,
                          workflows=[GenerateVideoWorkflow],
                          activities=ALL_ACTIVITIES):

            # ---------------------------------------------------------- A
            for quality, res, want in (("preview", "480p", 40),
                                       ("standard", "720p", 80),
                                       ("hd", "1080p", 160)):
                print(f"\n--- A. wan {quality}: hold, charge, stored video", flush=True)
                u = await new_user()
                req = wan_request(u, f"a perfume bottle, {quality} take", quality)
                check(f"{quality}: director routes to wan {res}",
                      req.provider == "wan" and req.resolution == res,
                      f"{req.provider} {req.resolution}")
                check(f"{quality}: quote is {want}",
                      quote_credits("wan", 5, res) == want,
                      str(quote_credits("wan", 5, res)))
                wid, out = await run(env, req, str(uuid.uuid4()))
                check(f"{quality}: workflow completed", out is not None)
                if out is None:
                    continue
                check(f"{quality}: charged {want}", out.credits_charged == want,
                      f"charged={out.credits_charged}")
                h = await hold(wid)
                check(f"{quality}: hold was {int(want * 1.2)} and is settled at {want}",
                      h and h["amount"] == int(want * 1.2) and h["state"] == "settled"
                      and h["settled_amount"] == want, dict(h) if h else None)
                lg = await ledger(wid)
                check(f"{quality}: one ledger row of -{want}",
                      [r["delta"] for r in lg] == [-want], [r["delta"] for r in lg])
                b = await balance(u)
                check(f"{quality}: balance {START} -> {START - want}",
                      b == START - want, str(b))
                objs = stored(wid)
                check(f"{quality}: exactly one stored video for this job",
                      len(objs) == 1 and objs[0].endswith(".mp4"), objs)
                check(f"{quality}: asset url points at the stored video",
                      bool(out.asset_url) and wid in out.asset_url, out.asset_url)

            # ---------------------------------------------------------- B
            for label, env_key, env_val in (
                    ("rejected at submit", "FAKE_PROVIDER_MODE", "reject"),
                    ("failed during render", "FAKE_PROVIDER_FAILS_DURING_RENDER", "1")):
                print(f"\n--- B. wan standard {label}: full refund", flush=True)
                os.environ[env_key] = env_val
                u = await new_user()
                req = wan_request(u, f"a cup that fails, {label}", "standard")
                wid, out = await run(env, req, str(uuid.uuid4()))
                os.environ["FAKE_PROVIDER_MODE"] = "ok"
                os.environ.pop("FAKE_PROVIDER_FAILS_DURING_RENDER", None)
                check(f"{label}: workflow failed", out is None)
                h = await hold(wid)
                check(f"{label}: hold of 96 released, nothing settled",
                      h and h["amount"] == 96 and h["state"] == "released"
                      and h["settled_amount"] is None, dict(h) if h else None)
                check(f"{label}: no ledger row", await ledger(wid) == [])
                check(f"{label}: balance back to {START}",
                      await balance(u) == START, str(await balance(u)))
                check(f"{label}: nothing stored", stored(wid) == [], stored(wid))

            # ---------------------------------------------------------- C
            print("\n--- C. customer retry after a refunded failure", flush=True)
            u = await new_user()
            req = wan_request(u, "a watch on a wrist at dusk", "standard")
            t1 = str(uuid.uuid4())
            os.environ["FAKE_PROVIDER_MODE"] = "reject"
            w1, out1 = await run(env, req, t1)
            os.environ["FAKE_PROVIDER_MODE"] = "ok"
            check("first attempt failed and was refunded",
                  out1 is None and (await hold(w1))["state"] == "released"
                  and await balance(u) == START)

            # Same click resent (same token, same body): must not start a
            # second generation, and must not charge.
            gens = await row("SELECT count(*) FROM generations WHERE user_id=$1::uuid", u)
            w1b = await start_generation(env.client, req, t1)
            check("resending the same token reattaches, no new job",
                  w1b == w1 and await row(
                      "SELECT count(*) FROM generations WHERE user_id=$1::uuid", u) == gens)
            check("...and charges nothing", await balance(u) == START)

            # The customer presses Generate again: a new token, a new job.
            t2 = str(uuid.uuid4())
            w2, out2 = await run(env, req, t2)
            check("retry gets its own workflow id", w2 != w1 and
                  w2 == derive_workflow_id(req, t2))
            check("retry completed", out2 is not None)
            check("retry charged 80", out2 is not None and out2.credits_charged == 80,
                  getattr(out2, "credits_charged", None))
            check("balance dropped by 80 exactly once",
                  await balance(u) == START - 80, str(await balance(u)))
            n = await row("SELECT count(*) FROM credit_ledger WHERE user_id=$1::uuid", u)
            s = await row("SELECT coalesce(sum(delta),0) FROM credit_ledger "
                          "WHERE user_id=$1::uuid", u)
            check("one ledger row for this customer, -80", n == 1 and s == -80,
                  f"rows={n} sum={s}")
            check("failed attempt's hold still released, retry's settled",
                  (await hold(w1))["state"] == "released"
                  and (await hold(w2))["state"] == "settled")
            check("no hold left held for this customer",
                  await row("SELECT count(*) FROM credit_holds WHERE user_id=$1::uuid "
                            "AND state='held'", u) == 0)
            check("exactly one stored video for this customer",
                  len(stored(w1)) == 0 and len(stored(w2)) == 1,
                  f"w1={stored(w1)} w2={stored(w2)}")

            # ------------------------------------------------------ global
            print("\n--- global invariants", flush=True)
            dupes = await row(
                "SELECT count(*) FROM (SELECT idem_key FROM provider_submissions "
                "WHERE billable GROUP BY idem_key HAVING count(*) > 1) x")
            check("no generation has two billable submissions", dupes == 0, str(dupes))

    await db.close()
    print("\n" + "=" * 62)
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    print(f"{passed}/{len(RESULTS)} checks passed")
    for n, ok, d in RESULTS:
        if not ok:
            print(f"  FAILED: {n}  [{d}]")
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
