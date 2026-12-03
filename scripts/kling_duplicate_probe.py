"""BLOCKER 1: does Kling reject a duplicate external_task_id?

This script SPENDS MONEY. It is the only thing in this repo that calls a
real provider. Approved scope: exactly two submissions at the cheapest
settings, under $1 total.

What it answers:
  Submitting the same external_task_id twice -- is the second rejected,
  or does it create a second billable generation?

  Rejected  -> Kling can move to REJECTS_DUPLICATE_ID and the
               duplicate-resubmit probe in workflows.py is safe.
  Accepted  -> Kling stays QUERY_ONLY permanently. A resubmit after an
               uncertain timeout would double-charge, so the workflow
               must escalate instead.

Run:
  KLING_API_TOKEN=... python3 scripts/kling_duplicate_probe.py --i-accept-the-charge

Everything is logged raw. Do not summarise the second response: the
exact HTTP status and error code decide the architecture.
"""
import argparse
import json
import os
import sys
import time
import uuid
from datetime import datetime, timezone

import httpx

BASE = os.environ.get("KLING_BASE_URL", "https://api.klingai.com")
MODEL = os.environ.get("KLING_MODEL", "kling-v1-6")

# Cheapest settings Kling offers. 720p is the floor; there is no 480p.
DURATION = os.environ.get("KLING_TEST_DURATION", "5")
PROMPT = "A plain white ceramic cup on a grey table, still camera."

MAX_SUBMISSIONS = 2          # hard cap. Never raise this.


def stamp() -> str:
    return datetime.now(timezone.utc).isoformat()


def log(msg: str) -> None:
    print(f"[{stamp()}] {msg}", flush=True)


def dump(label: str, r: httpx.Response) -> dict:
    log(f"--- {label}")
    log(f"    HTTP {r.status_code}")
    log(f"    headers: {dict(r.headers)}")
    body = r.text
    log(f"    body: {body}")
    try:
        return r.json()
    except Exception:
        return {}


def submit(client: httpx.Client, token: str, external_task_id: str, n: int) -> dict:
    body = {
        "model_name": MODEL,
        "prompt": PROMPT,
        "duration": DURATION,
        "aspect_ratio": "16:9",
        "mode": "std",
        "options": {"external_task_id": external_task_id},
    }
    log(f"submission {n}/{MAX_SUBMISSIONS}, external_task_id={external_task_id}")
    log(f"    request: {json.dumps(body)}")
    r = client.post(
        f"{BASE}/v1/videos/text2video",
        json=body,
        headers={"Authorization": f"Bearer {token}",
                 "Content-Type": "application/json"},
        timeout=httpx.Timeout(connect=10, read=120, write=30, pool=10),
    )
    return dump(f"response to submission {n}", r) | {"_status": r.status_code}


def query(client: httpx.Client, token: str, external_task_id: str) -> dict:
    log(f"querying by external_task_ids={external_task_id}")
    r = client.get(
        f"{BASE}/v1/videos/text2video",
        params={"external_task_ids": external_task_id},
        headers={"Authorization": f"Bearer {token}"},
        timeout=httpx.Timeout(30),
    )
    return dump("response to query", r)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--i-accept-the-charge", action="store_true",
                    help="required; this script spends real money")
    args = ap.parse_args()

    if not getattr(args, "i_accept_the_charge"):
        print(__doc__)
        print("REFUSING: pass --i-accept-the-charge. This calls a paid API.")
        return 2

    token = os.environ.get("KLING_API_TOKEN")
    if not token:
        print("REFUSING: KLING_API_TOKEN is not set.")
        return 2

    external_task_id = f"dup-probe-{datetime.now(timezone.utc):%Y%m%d}-{uuid.uuid4().hex[:8]}"

    log("=" * 62)
    log("Kling duplicate external_task_id probe (BLOCKER 1)")
    log(f"base={BASE} model={MODEL} duration={DURATION}s resolution=720p(std)")
    log(f"external_task_id={external_task_id}")
    log(f"hard cap: {MAX_SUBMISSIONS} submissions")
    log("=" * 62)

    with httpx.Client() as c:
        first = submit(c, token, external_task_id, 1)
        if first["_status"] >= 400:
            log("RESULT: the FIRST submission failed. The probe is inconclusive.")
            log("Nothing further will be sent. Fix the request and rerun.")
            return 1

        task_id = (first.get("data") or {}).get("task_id")
        log(f"first submission accepted, task_id={task_id}")

        log("waiting 5s before the duplicate")
        time.sleep(5)

        second = submit(c, token, external_task_id, 2)

        log("")
        log("=" * 62)
        status = second["_status"]
        code = second.get("code")
        if status >= 400:
            log(f"VERDICT: duplicate REJECTED (HTTP {status}, code {code})")
            log("Kling may move to REJECTS_DUPLICATE_ID. The duplicate-resubmit")
            log("probe in workflows.py is a safe acceptance test.")
            log("IMPORTANT: confirm below that only ONE task exists.")
        else:
            second_task = (second.get("data") or {}).get("task_id")
            log(f"VERDICT: duplicate ACCEPTED (HTTP {status}), task_id={second_task}")
            log("Kling stays QUERY_ONLY PERMANENTLY. A resubmit after an")
            log("uncertain timeout would double-charge. Do not enable the probe.")
            if second_task and second_task != task_id:
                log("TWO BILLABLE GENERATIONS WERE CREATED. Expect two charges.")
        log("=" * 62)
        log("")

        time.sleep(3)
        q = query(c, token, external_task_id)
        rows = q.get("data") or []
        log(f"tasks returned by external id lookup: {len(rows)}")
        for row in rows:
            log(f"    task_id={row.get('task_id')} status={row.get('task_status')}")
        if len(rows) > 1:
            log("WARNING: more than one task carries this external id.")

    log("")
    log("Paste this entire log into the review. Do not summarise the second")
    log("response: the exact status and code decide the architecture.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
