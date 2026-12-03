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

Run with the Access Key and Secret Key Kling issues:
  KLING_ACCESS_KEY=... KLING_SECRET_KEY=... \
      python3 scripts/kling_duplicate_probe.py --i-accept-the-charge

Kling's official API does not hand out a bearer token; it issues an
access key and a secret key, and the caller signs a short-lived JWT from
them. This script does that itself. If your gateway or reseller gives a
ready-made token instead, pass KLING_API_TOKEN and it is used as-is.

Everything is logged raw. Do not summarise the second response: the
exact HTTP status and error code decide the architecture.
"""
import argparse
import base64
import hashlib
import hmac
import json
import os
import sys
import time
import uuid
from datetime import datetime, timezone

import httpx

# api.klingai.com is the old host. The docs now give
# api-singapore.klingai.com for servers outside China.
BASE = os.environ.get("KLING_BASE_URL", "https://api-singapore.klingai.com")

# Valid model_name values per Kling's text2video docs. kling-v1-6 is
# still listed but a live attempt returned code 1203, so it is treated as
# unavailable here. v3 is the default because only v3 accepts a 3s
# duration, which makes it the cheapest possible probe.
VALID_MODELS = {
    "kling-v1": (5, 10),
    "kling-v1-6": (5, 10),
    "kling-v2-master": (5, 10),
    "kling-v2-1-master": (5, 10),
    "kling-v2-5-turbo": (5, 10),
    "kling-v2-6": (5, 10),
    "kling-v3": tuple(range(3, 16)),
    # 4.0 family. A "Trial-Video-Flagship" pack covers only these two.
    "kling-v4-flash": tuple(range(3, 21)),      # 720p std only
    "kling-v4": tuple(range(3, 31)),
}
# Image mode answers the same question far more cheaply. Kling documents
# external_task_id uniqueness as per-ACCOUNT, not per-endpoint, so a
# duplicate rejection on images is strong evidence for video too --
# strong, not conclusive. Confirm on video before going live.
MODE = os.environ.get("KLING_PROBE_MODE", "video").strip().lower()
IMAGE_PATH = "/v1/images/generations"
VIDEO_PATH = "/v1/videos/text2video"

# The 4.0 family uses Kling's NEW design: the model version sits in the
# path and there is no model_name field. Legacy endpoints keep model_name.
# A "Trial-Video-Flagship" pack covers 4.0 and 4.0 Flash only, so this is
# the shape that pack can actually pay for.
V4_PATHS = {
    "flash": "/text-to-video/kling-4.0-flash",
    "v4": "/text-to-video/kling-4.0",
}
V4_QUERY_PATH = "/tasks"

# Image endpoint has its own enum; there is no kling-v4 on the API, even
# though the console sells a pack called "4.0".
VALID_IMAGE_MODELS = (
    "kling-v1", "kling-v1-5", "kling-v2", "kling-v2-new", "kling-v2-1",
    "kling-v3",
)

MODEL = os.environ.get("KLING_MODEL", "kling-v4-flash" if MODE == "video"
                       else "kling-v3")

# 720p is the floor; there is no 480p. std mode is the cheap tier.
# 3s wherever the model allows it; the v2 family is 5 or 10 only.
DURATION = os.environ.get(
    "KLING_TEST_DURATION",
    "5" if MODE == "video" and MODEL.startswith(("kling-v1", "kling-v2")) else "3",
)
PROMPT = "A plain white ceramic cup on a grey table, still camera."

MAX_SUBMISSIONS = 2          # hard cap. Never raise this.


def _b64(raw: bytes) -> bytes:
    return base64.urlsafe_b64encode(raw).rstrip(b"=")


def sign_jwt(access_key: str, secret_key: str, ttl: int = 1800) -> str:
    """Kling's auth: HS256 JWT signed with the secret key.

    Written out rather than pulling in PyJWT, so the probe has no
    dependency the rest of the project does not already have.
    """
    now = int(time.time())
    header = {"alg": "HS256", "typ": "JWT"}
    payload = {"iss": access_key, "exp": now + ttl, "nbf": now - 5}
    signing_input = (
        _b64(json.dumps(header, separators=(",", ":")).encode())
        + b"."
        + _b64(json.dumps(payload, separators=(",", ":")).encode())
    )
    sig = hmac.new(secret_key.encode(), signing_input, hashlib.sha256).digest()
    return (signing_input + b"." + _b64(sig)).decode()


def resolve_token() -> str | None:
    """A ready-made token wins; otherwise sign one from the key pair."""
    ready = os.environ.get("KLING_API_TOKEN")
    if ready:
        log("using KLING_API_TOKEN as supplied")
        return ready
    ak = os.environ.get("KLING_ACCESS_KEY")
    sk = os.environ.get("KLING_SECRET_KEY")
    if ak and sk:
        log(f"signing a JWT from KLING_ACCESS_KEY ({ak[:4]}...) and the secret key")
        return sign_jwt(ak, sk)
    return None


def failed(resp: dict) -> bool:
    """Kling can return HTTP 200 with a non-zero `code` in the body.

    Judging success by HTTP status alone would read a refusal as an
    acceptance, which is the exact mistake this probe exists to avoid.
    """
    if resp.get("_status", 0) >= 400:
        return True
    code = resp.get("code")
    return code is not None and code != 0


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
    if MODE in V4_PATHS:
        path = V4_PATHS[MODE]
        body = {
            "prompt": PROMPT,
            "settings": {
                "resolution": "720p",
                "aspect_ratio": "16:9",
                "duration": int(DURATION),
            },
            "options": {"external_task_id": external_task_id},
        }
    elif MODE == "image":
        path = IMAGE_PATH
        body = {
            "model_name": MODEL,
            "prompt": PROMPT,
            "n": 1,
            "aspect_ratio": "16:9",
            "external_task_id": external_task_id,
        }
    else:
        path = VIDEO_PATH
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
        f"{BASE}{path}",
        json=body,
        headers={"Authorization": f"Bearer {token}",
                 "Content-Type": "application/json"},
        timeout=httpx.Timeout(connect=10, read=120, write=30, pool=10),
    )
    return dump(f"response to submission {n}", r) | {"_status": r.status_code}


def query(client: httpx.Client, token: str, external_task_id: str) -> dict:
    log(f"querying by external_task_ids={external_task_id}")
    if MODE in V4_PATHS:
        qpath = V4_QUERY_PATH
    elif MODE == "image":
        qpath = IMAGE_PATH
    else:
        qpath = VIDEO_PATH
    r = client.get(
        f"{BASE}{qpath}",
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

    if MODE not in ("video", "image", "flash", "v4"):
        print("REFUSING: KLING_PROBE_MODE must be video, image, flash or v4; "
              f"got {MODE!r}")
        return 2

    if MODE in V4_PATHS:
        if not 3 <= int(DURATION) <= (20 if MODE == "flash" else 30):
            print(f"REFUSING: {MODE} accepts 3-{20 if MODE == 'flash' else 30}s, "
                  f"not {DURATION}")
            return 2
        log(f"{MODE.upper()} MODE: Kling's new design -- version in the path, "
            "no model_name field.")

    if MODE == "image" and MODEL not in VALID_IMAGE_MODELS:
        print(f"REFUSING: KLING_MODEL={MODEL!r} is not an image model. "
              f"Valid: {', '.join(VALID_IMAGE_MODELS)}")
        return 2

    if MODE == "image":
        log("IMAGE MODE: testing the duplicate-id rule on the image endpoint.")
        log("Kling documents external_task_id uniqueness per ACCOUNT, so this")
        log("is strong evidence for video too -- but confirm on video before")
        log("relying on it in production.")
    elif MODE == "video" and MODEL not in VALID_MODELS:
        print(f"REFUSING: KLING_MODEL={MODEL!r} is not a known model. "
              f"Valid: {', '.join(sorted(VALID_MODELS))}")
        return 2
    elif MODE == "video" and int(DURATION) not in VALID_MODELS[MODEL]:
        print(f"REFUSING: {MODEL} accepts durations {VALID_MODELS[MODEL]}, "
              f"not {DURATION}. v2 models are 5 or 10 only.")
        return 2

    token = resolve_token()
    if not token:
        print("REFUSING: set KLING_ACCESS_KEY and KLING_SECRET_KEY, "
              "or KLING_API_TOKEN if you already hold a signed token.")
        return 2

    external_task_id = f"dup-probe-{datetime.now(timezone.utc):%Y%m%d}-{uuid.uuid4().hex[:8]}"

    log("=" * 62)
    log("Kling duplicate external_task_id probe (BLOCKER 1)")
    if MODE in V4_PATHS:
        log(f"base={BASE} mode={MODE.upper()} path={V4_PATHS[MODE]} "
            f"duration={DURATION}s resolution=720p (no model_name field)")
    elif MODE == "image":
        log(f"base={BASE} mode=IMAGE model={MODEL} path={IMAGE_PATH}")
    else:
        log(f"base={BASE} mode=VIDEO model={MODEL} duration={DURATION}s "
            f"resolution=720p(std) path={VIDEO_PATH}")
    log(f"external_task_id={external_task_id}")
    log(f"hard cap: {MAX_SUBMISSIONS} submissions")
    log("=" * 62)

    with httpx.Client() as c:
        first = submit(c, token, external_task_id, 1)
        if failed(first):
            log("RESULT: the FIRST submission failed. The probe is inconclusive.")
            log("Nothing further will be sent. Fix the request and rerun.")
            if first.get("code") == 1203:
                log("code 1203 means the model is unavailable to this account.")
                pool = VALID_IMAGE_MODELS if MODE == "image" else sorted(VALID_MODELS)
                log(f"Try another: KLING_MODEL=... with one of {', '.join(pool)}")
            return 1

        # The 4.0 API returns data.id; the legacy ones return data.task_id.
        data = first.get("data") or {}
        task_id = data.get("id") or data.get("task_id")
        log(f"first submission accepted, task_id={task_id}")

        log("waiting 5s before the duplicate")
        time.sleep(5)

        second = submit(c, token, external_task_id, 2)

        log("")
        log("=" * 62)
        status = second["_status"]
        code = second.get("code")
        log(f"second response: HTTP {status}, body code={code}, "
            f"message={second.get('message')!r}")
        if failed(second):
            log(f"VERDICT: duplicate REJECTED (HTTP {status}, code {code})")
            log("Kling may move to REJECTS_DUPLICATE_ID. The duplicate-resubmit")
            log("probe in workflows.py is a safe acceptance test.")
            log("IMPORTANT: confirm below that only ONE task exists.")
        else:
            sdata = second.get("data") or {}
            second_task = sdata.get("id") or sdata.get("task_id")
            log(f"VERDICT: duplicate ACCEPTED (HTTP {status}, code {code}), "
                f"task_id={second_task}")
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
            log(f"    task_id={row.get('id') or row.get('task_id')} "
                f"status={row.get('status') or row.get('task_status')}")
        if len(rows) > 1:
            log("WARNING: more than one task carries this external id.")

    log("")
    log("Paste this entire log into the review. Do not summarise the second")
    log("response: the exact status and code decide the architecture.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
