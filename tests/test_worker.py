"""Real worker run: activities.py and workflows.py executing under Temporal.

This is the only test that exercises the Python and Temporal wiring. The
others prove the SQL and the switch. Requires temporalio and asyncpg, and
a Postgres reachable at DATABASE_URL.

GENERATION_MODE=fake throughout. No provider call, no real bucket.
"""
import asyncio
import os
import sys
import uuid
from datetime import timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("GENERATION_MODE", "fake")

import asyncpg
from temporalio.client import WorkflowFailureError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

import activities
import db
from client import derive_workflow_id, start_generation
from models import GenerateRequest
from workflows import GenerateVideoWorkflow, _is_definitive

TASK_QUEUE = "generation-test"
# Temporal retries a failed workflow task indefinitely. Without a timeout a
# bug in the workflow hangs the suite instead of failing it, which is what
# happened on the first real run.
# Generous because reconciliation spans ~2.5 minutes of workflow time.
# With time skipping that costs no wall clock.
WF_TIMEOUT = timedelta(seconds=600)
TOKEN = "11111111-2222-3333-4444-555555555555"
RESULTS = []

ALL_ACTIVITIES = [
    activities.hold_credits, activities.settle_hold, activities.refund_hold,
    activities.authorize_attempt, activities.record_attempt,
    activities.submit_generation, activities.reconcile_submission,
    activities.escalate_unknown, activities.poll_provider,
    activities.store_output,
]


def check(name, cond, detail=""):
    RESULTS.append((name, bool(cond), detail))
    print(f"{'PASS' if cond else 'FAIL'}  {name}" + (f"   [{detail}]" if detail else ""),
          flush=True)


async def new_user(balance=5000):
    uid = str(uuid.uuid4())
    p = await db.pool()
    async with p.acquire() as c:
        await c.execute(
            "INSERT INTO user_credits (user_id, balance) VALUES ($1::uuid, $2)",
            uid, balance)
    return uid


async def row(sql, *a):
    p = await db.pool()
    async with p.acquire() as c:
        return await c.fetchval(sql, *a)


async def main() -> int:
    try:
        return await asyncio.wait_for(_main(), timeout=420)
    except asyncio.TimeoutError:
        print("\nFAIL  suite timed out after 420s — a workflow is hanging")
        return 1


async def _main() -> int:
    # start_time_skipping, not start_local: _reconcile sleeps 4 x 30s
    # before escalating, and in real time that outruns any sane test
    # timeout. Timers are skipped; activities still execute normally.
    env = await WorkflowEnvironment.start_time_skipping()
    seen: set[str] = set()

    def spy(fn):
        async def wrapped(*a, **k):
            seen.add(fn.__name__)
            return await fn(*a, **k)
        wrapped.__name__ = fn.__name__
        return wrapped

    print("--- 0. definitive vs uncertain classification", flush=True)
    from temporalio.exceptions import ApplicationError as AE
    for t_ in ("ProviderRejected", "ContentPolicy", "InsufficientCredits"):
        check(f"{t_} is definitive", _is_definitive(AE("x", type=t_)))
    for t_ in ("SubmissionUncertain", "TimeoutError", None):
        check(f"{t_} is not definitive", not _is_definitive(AE("x", type=t_)))
    nested = AE("outer", type="ActivityError")
    nested.__cause__ = AE("inner", type="ProviderRejected")
    check("a wrapped definitive error is still definitive", _is_definitive(nested))

    async with env:
        worker = Worker(env.client, task_queue=TASK_QUEUE,
                        workflows=[GenerateVideoWorkflow],
                        activities=ALL_ACTIVITIES)
        async with worker:
            print("--- 1. happy path through a real worker", flush=True)
            u = await new_user()
            req = GenerateRequest(user_id=u, prompt="a ceramic cup at sunrise",
                                  provider="kling", seconds=5,
                                  resolution="720p", aspect="16:9")
            wid = derive_workflow_id(req, TOKEN)
            handle = await env.client.start_workflow(
                GenerateVideoWorkflow.run, req, id=wid, task_queue=TASK_QUEUE,
                execution_timeout=WF_TIMEOUT)
            res = await handle.result()
            check("workflow completed", res.credits_charged == 45,
                  f"charged={res.credits_charged}")
            check("asset url returned", bool(res.asset_url), res.asset_url)
            check("hold settled in the database",
                  await row("SELECT state::text FROM credit_holds WHERE idem_key=$1",
                            wid) == "settled")
            check("balance decremented",
                  await row("SELECT balance FROM user_credits WHERE user_id=$1::uuid",
                            u) == 5000 - 45)
            check("one ledger row",
                  await row("SELECT count(*) FROM credit_ledger WHERE idem_key=$1",
                            wid) == 1)

            print("\n--- 2. double-click: same id, one workflow", flush=True)
            before = await row("SELECT count(*) FROM generations")
            wid2 = await start_generation(env.client, req, TOKEN)
            check("same workflow id returned", wid2 == wid, wid2)
            after = await row("SELECT count(*) FROM generations")
            check("no second generation row", before == after, f"{before}->{after}")

            print("\n--- 3. changed prompt yields a new id", flush=True)
            req3 = GenerateRequest(user_id=u, prompt="a bottle at dusk",
                                   provider="kling", seconds=5,
                                   resolution="720p", aspect="16:9")
            check("new id for a new prompt", derive_workflow_id(req3, TOKEN) != wid)

            print("\n--- 4. empty request_token refused", flush=True)
            for bad in ("", "short"):
                try:
                    await start_generation(env.client, req, bad)
                    check(f"token {bad!r} refused", False, "accepted")
                except ValueError:
                    check(f"token {bad!r} refused", True)

            print("\n--- 5. definitive rejection refunds", flush=True)
            os.environ["FAKE_PROVIDER_MODE"] = "reject"
            u2 = await new_user()
            req5 = GenerateRequest(user_id=u2, prompt="rejected please",
                                   provider="kling", seconds=5,
                                   resolution="720p", aspect="16:9")
            w5 = derive_workflow_id(req5, TOKEN)
            try:
                h = await env.client.start_workflow(
                    GenerateVideoWorkflow.run, req5, id=w5, task_queue=TASK_QUEUE,
                    execution_timeout=WF_TIMEOUT)
                await h.result()
                check("workflow failed as expected", False, "it succeeded")
            except WorkflowFailureError:
                check("workflow failed as expected", True)
            check("hold released",
                  await row("SELECT state::text FROM credit_holds WHERE idem_key=$1",
                            w5) == "released")
            check("balance untouched",
                  await row("SELECT balance FROM user_credits WHERE user_id=$1::uuid",
                            u2) == 5000)

            print("\n--- 6. INVARIANT 3: unresolved submission keeps credits held",
                  flush=True)
            os.environ["FAKE_PROVIDER_MODE"] = "lost"
            u3 = await new_user()
            req6 = GenerateRequest(user_id=u3, prompt="never arrives",
                                   provider="minimax", seconds=5,
                                   resolution="720p", aspect="16:9")
            w6 = derive_workflow_id(req6, TOKEN)
            try:
                h = await env.client.start_workflow(
                    GenerateVideoWorkflow.run, req6, id=w6, task_queue=TASK_QUEUE,
                    execution_timeout=WF_TIMEOUT)
                await h.result()
                check("workflow failed as expected", False, "it succeeded")
            except WorkflowFailureError:
                check("workflow failed as expected", True)
            check("hold STILL held",
                  await row("SELECT state::text FROM credit_holds WHERE idem_key=$1",
                            w6) == "held")
            check("generation marked UNKNOWN",
                  await row("SELECT state::text FROM generations WHERE idem_key=$1",
                            w6) == "UNKNOWN")
            check("in the unknown_holds queue",
                  await row("SELECT count(*) FROM unknown_holds WHERE idem_key=$1",
                            w6) == 1)
            check("no ledger row",
                  await row("SELECT count(*) FROM credit_ledger WHERE idem_key=$1",
                            w6) == 0)
            os.environ["FAKE_PROVIDER_MODE"] = "ok"

            print("\n--- 7. R2 retry through the real activity", flush=True)
            os.environ["FAKE_S3_FAIL_UPLOADS"] = "2"
            from fakes import s3 as fake_s3
            fake_s3.reset()
            u4 = await new_user()
            req7 = GenerateRequest(user_id=u4, prompt="retry the upload",
                                   provider="kling", seconds=5,
                                   resolution="720p", aspect="16:9")
            w7 = derive_workflow_id(req7, TOKEN)
            h = await env.client.start_workflow(
                GenerateVideoWorkflow.run, req7, id=w7, task_queue=TASK_QUEUE,
                execution_timeout=WF_TIMEOUT)
            res7 = await h.result()
            c = fake_s3.client()
            check("upload succeeded after scripted failures",
                  c.upload_calls >= 3, f"upload_calls={c.upload_calls}")
            mine = [o for o in c.objects("fake-bucket") if w7 in o]
            check("exactly one object for this generation", len(mine) == 1,
                  f"mine={mine} all={c.objects('fake-bucket')}")
            check("charged once despite retries",
                  await row("SELECT count(*) FROM credit_ledger WHERE idem_key=$1",
                            w7) == 1)
            os.environ["FAKE_S3_FAIL_UPLOADS"] = "0"

            print("\n--- 8. global invariants after a real worker run", flush=True)
            dupes = await row(
                "SELECT count(*) FROM (SELECT idem_key FROM provider_submissions "
                "WHERE billable GROUP BY idem_key HAVING count(*) > 1) x")
            check("no generation has two billable submissions", dupes == 0, str(dupes))
            orphan = await row(
                "SELECT count(*) FROM provider_submissions ps LEFT JOIN "
                "attempt_authorizations aa ON aa.id=ps.authorization_id "
                "WHERE aa.id IS NULL")
            check("every submission has an authorization", orphan == 0, str(orphan))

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
