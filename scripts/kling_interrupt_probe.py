"""BLOCKER 2: what happens when a submission is cut off mid-flight?

THIS SPENDS MONEY. Approved scope: at most one generation.

The question the workflow's UNKNOWN path rests on: if the connection
dies after Kling has accepted a submission but before we see the
response, can we still find that task afterwards by external_task_id?

  Found     -> reconciliation works. An interrupted submission is
               recoverable, the hold is settled against the real task,
               and no second generation is ever needed.
  Not found -> reconciliation cannot see an in-flight task. The workflow
               must keep escalating to a human, as it does today.

Method: submit with a read timeout far shorter than Kling needs to
reply. The request lands; the response never arrives. That is exactly
the failure activities.submit_generation turns into SubmissionUncertain.
Then poll /tasks?external_task_ids= and see whether the task surfaces,
and how long it takes.

Run:
  KLING_API_TOKEN=... python3 scripts/kling_interrupt_probe.py --i-accept-the-charge
"""
import argparse
import json
import os
import sys
import time
import uuid
from datetime import datetime, timezone

import httpx

BASE = os.environ.get("KLING_BASE_URL", "https://api-singapore.klingai.com")
MODEL = os.environ.get("KLING_MODEL", "kling-4.0-flash")
PATH = f"/text-to-video/{MODEL}"
DURATION = int(os.environ.get("KLING_TEST_DURATION", "3"))
PROMPT = "A plain white ceramic cup on a grey table, still camera."

# Short enough that the response cannot arrive; long enough that the
# request certainly left this machine.
# Measured: Kling answers this endpoint in about 0.48s including the
# connection, so 0.4 was not short enough to cut anything.
CUT_AFTER = float(os.environ.get("KLING_CUT_AFTER", "0.15"))
POLL_FOR = int(os.environ.get("KLING_POLL_SECONDS", "180"))
POLL_EVERY = 10


def stamp() -> str:
    return datetime.now(timezone.utc).isoformat()


def log(msg: str) -> None:
    print(f"[{stamp()}] {msg}", flush=True)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--i-accept-the-charge", action="store_true")
    args = ap.parse_args()
    if not getattr(args, "i_accept_the_charge"):
        print(__doc__)
        print("REFUSING: pass --i-accept-the-charge. This calls a paid API.")
        return 2

    token = os.environ.get("KLING_API_TOKEN")
    if not token:
        print("REFUSING: KLING_API_TOKEN is not set.")
        return 2

    ext = f"interrupt-probe-{datetime.now(timezone.utc):%Y%m%d}-{uuid.uuid4().hex[:8]}"
    headers = {"Authorization": f"Bearer {token}",
               "Content-Type": "application/json"}
    body = {
        "prompt": PROMPT,
        "settings": {"resolution": "720p", "aspect_ratio": "16:9",
                     "duration": DURATION},
        "options": {"external_task_id": ext},
    }

    log("=" * 62)
    log("Kling interrupted-submission probe (BLOCKER 2)")
    log(f"base={BASE} path={PATH} duration={DURATION}s")
    log(f"external_task_id={ext}")
    log(f"cutting the read after {CUT_AFTER}s, then polling for {POLL_FOR}s")
    log("at most ONE generation is submitted")
    log("=" * 62)

    # --- the interruption
    sent_at = time.time()
    log(f"submitting, read timeout {CUT_AFTER}s")
    log(f"    request: {json.dumps(body)}")
    interrupted = False
    try:
        with httpx.Client(timeout=httpx.Timeout(connect=10.0, read=CUT_AFTER,
                                                write=10.0, pool=10.0)) as c:
            r = c.post(f"{BASE}{PATH}", json=body, headers=headers)
        log(f"    the response ARRIVED before the cut: HTTP {r.status_code}")
        log(f"    body: {r.text}")
        log("    the submission was NOT interrupted. Any verdict about the")
        log("    interrupted case would be unfounded, so this run reports")
        log("    query latency only.")
    except httpx.TimeoutException as e:
        interrupted = True
        log(f"    read timed out after {time.time() - sent_at:.2f}s: {e}")
        log("    this is exactly what submit_generation raises as")
        log("    SubmissionUncertain -- the request may or may not have landed")
    except httpx.TransportError as e:
        interrupted = True
        log(f"    transport error: {e}")

    # --- reconciliation, the thing actually under test
    log("")
    log("polling by external_task_id, as reconcile_submission does")
    found_at = None
    task = None
    deadline = time.time() + POLL_FOR
    attempt = 0
    while time.time() < deadline:
        attempt += 1
        try:
            with httpx.Client(timeout=httpx.Timeout(30.0)) as c:
                q = c.get(f"{BASE}/tasks",
                          params={"external_task_ids": ext}, headers=headers)
            payload = q.json()
            rows = payload.get("data") or []
            elapsed = time.time() - sent_at
            log(f"  attempt {attempt} at +{elapsed:5.1f}s: HTTP {q.status_code} "
                f"code={payload.get('code')} rows={len(rows)}")
            for row in rows:
                log(f"      id={row.get('id')} status={row.get('status')} "
                    f"external_id={row.get('external_id')}")
            if rows:
                found_at = elapsed
                task = rows[0]
                break
        except Exception as e:
            log(f"  attempt {attempt}: query failed: {e}")
        time.sleep(POLL_EVERY)

    log("")
    log("=" * 62)

    if not interrupted:
        # Nothing was cut off, so this run says NOTHING about the
        # interrupted case. It must not claim otherwise: a cut request
        # can behave differently, because Kling may still be creating
        # the task when the connection drops.
        log("INCONCLUSIVE as an interruption test: the response arrived")
        log("before the cut, so the submission completed normally.")
        log(f"Lower KLING_CUT_AFTER (try 0.15) and rerun for a true one.")
        log("")
        if task is not None:
            log("What this run DOES establish -- query latency:")
            log(f"  a freshly submitted task was findable by external id")
            log(f"  {found_at:.1f}s after submission, on attempt {attempt}.")
            log("  RECONCILE_ROUNDS x RECONCILE_GAP in workflows.py is about")
            log("  2 minutes, so the reconcile window is ample for a normal")
            log("  submission. It says nothing yet about an interrupted one.")
        else:
            log(f"The task was not findable within {POLL_FOR}s even though the")
            log("submission succeeded. That alone is a reconciliation problem.")
        log("=" * 62)
        return 0

    if task is not None:
        log("VERDICT: an INTERRUPTED submission WAS recoverable.")
        log(f"  found after {found_at:.1f}s, task id={task.get('id')}, "
            f"status={task.get('status')}")
        log("  reconcile_submission can resolve an uncertain submission, so")
        log("  the hold settles against the real task and no second")
        log("  generation is needed.")
        log(f"  RECONCILE_ROUNDS x RECONCILE_GAP must exceed {found_at:.1f}s,")
        log("  or the workflow escalates a job that would have been found.")
    else:
        log(f"VERDICT: an interrupted submission was NOT found within {POLL_FOR}s.")
        log("  Either Kling never accepted it, or an accepted task is not")
        log("  queryable by external id this soon. These are NOT the same,")
        log("  and the API cannot tell them apart -- which is precisely why")
        log("  the workflow escalates instead of resubmitting.")
        log("  Check the console for a task; if one exists, reconciliation")
        log("  is too slow and the gap needs widening.")
    log("=" * 62)
    log("")
    log("Check the resource pack's consumption afterwards: exactly one")
    log("generation should have been billed, or none if Kling never")
    log("accepted the request.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
