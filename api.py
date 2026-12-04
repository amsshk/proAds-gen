"""HTTP layer between the studio UI and Temporal.

Three routes, and they are thin on purpose. Every rule about money lives
in workflows.py; nothing here may decide whether a customer is charged.

The two things this file is actually responsible for:

  1. user_id comes from the authenticated session, NEVER from the request
     body. A body-supplied user_id lets any caller spend another
     customer's credits by typing their id. This is the single most
     dangerous field in the request and it is dropped on arrival.

  2. request_token is passed through UNCHANGED from the browser. It is
     minted once when the form renders. If this layer ever generated one
     per call, every retry would become a new workflow id -- a second
     hold and a second billable generation -- and no database constraint
     would catch it, because they would be two different idem_keys.

Pure ASGI, no web framework, so it adds one dependency (the server) and
not a stack. Run it with:

    uvicorn api:app --host 127.0.0.1 --port 8080
"""
from __future__ import annotations

import json
import os
import re
from typing import Awaitable, Callable

from temporalio.client import Client
from temporalio.service import RPCError, RPCStatusCode

from client import connect, get_status, start_generation
from director import direct
from models import GenerateRequest
from workflows import (
    PROVIDER_CAPABILITY,
    PROVIDER_RESOLUTIONS,
    quote_credits,
)

MAX_BODY = 16 * 1024
MIN_SECONDS, MAX_SECONDS = 3, 30
WORKFLOW_ID_RE = re.compile(r"^gen-[A-Za-z0-9_.:-]{1,128}-[0-9a-f]{32}$")

# Models the public UI may select. A provider that has never produced a
# video stays out of this set even though workflows.py knows how to call
# it -- see docs/providers.md. Widen only after a verified live run.
PUBLIC_PROVIDERS = {"kling", "cloudflare"}
# Wan 3.0 is built and tested but stays off for customers until its
# commercial licence is confirmed in writing (needs-ahmed, licence gap).
# Turning it on is one setting, WAN_PUBLIC=1, and a restart.
if os.environ.get("WAN_PUBLIC") == "1":
    PUBLIC_PROVIDERS = PUBLIC_PROVIDERS | {"wan"}
if os.environ.get("GROK_PUBLIC") == "1":
    PUBLIC_PROVIDERS = PUBLIC_PROVIDERS | {"grok"}
if os.environ.get("NANO_BANANA_PUBLIC") == "1":
    PUBLIC_PROVIDERS = PUBLIC_PROVIDERS | {"nano_banana"}
if os.environ.get("SEEDANCE_PUBLIC") == "1":
    PUBLIC_PROVIDERS = PUBLIC_PROVIDERS | {"seedance", "seedance_flash"}

# A typo here would silently reject every request, so it is checked at
# import rather than discovered by a customer.
assert PUBLIC_PROVIDERS <= set(PROVIDER_CAPABILITY), (
    f"PUBLIC_PROVIDERS has names workflows.py does not know: "
    f"{PUBLIC_PROVIDERS - set(PROVIDER_CAPABILITY)}"
)


class HttpError(Exception):
    def __init__(self, status: int, message: str):
        self.status, self.message = status, message


# --------------------------------------------------------------------
# Authentication
# --------------------------------------------------------------------
async def resolve_user_id(scope: dict) -> str:
    """Return the authenticated user's id, or raise 401.

    Replace this with the real session lookup. It fails closed: with no
    session backend wired up, the API refuses to start generations rather
    than falling back to a body-supplied or anonymous id.

    PROADS_DEV_USER_ID exists so the live-run script can drive the API on
    a developer machine. It is refused when PROADS_ENV is production.
    """
    dev = os.environ.get("PROADS_DEV_USER_ID")
    if dev:
        if os.environ.get("PROADS_ENV") == "production":
            raise HttpError(500, "server misconfigured")
        return dev
    raise HttpError(401, "not signed in")


# --------------------------------------------------------------------
# Request parsing
# --------------------------------------------------------------------
async def read_body(receive: Callable[[], Awaitable[dict]]) -> bytes:
    body, size = b"", 0
    while True:
        msg = await receive()
        if msg["type"] != "http.request":
            raise HttpError(400, "bad request")
        body += msg.get("body", b"")
        size = len(body)
        if size > MAX_BODY:
            raise HttpError(413, "request too large")
        if not msg.get("more_body"):
            return body


def parse_generate(payload: dict, user_id: str) -> tuple[GenerateRequest, str]:
    req, token, _ = parse_and_direct(payload, user_id)
    return req, token


def parse_and_direct(payload: dict, user_id: str):
    if not isinstance(payload, dict):
        raise HttpError(400, "body must be an object")

    # Passed through untouched. Never regenerated here.
    token = payload.get("request_token")
    if not isinstance(token, str) or len(token.strip()) < 16:
        raise HttpError(400, "request_token missing or too short")

    prompt = payload.get("prompt")
    if not isinstance(prompt, str) or not prompt.strip():
        raise HttpError(400, "prompt is required")
    if len(prompt) > 2000:
        raise HttpError(400, "prompt too long")

    # The customer chooses only WHAT (prompt), HOW LONG and WHAT SHAPE.
    # Provider, model and resolution are the Director's decision; any
    # "provider" or "resolution" in the body is ignored, the same way
    # user_id is. See director.py for why the plan must be deterministic.
    media = payload.get("media", "video")
    if media not in ("video", "image"):
        raise HttpError(400, "media must be video or image")

    seconds = 0
    if media == "video":
        try:
            seconds = int(payload.get("seconds", 5))
        except (TypeError, ValueError):
            raise HttpError(400, "seconds must be a number")
        if not MIN_SECONDS <= seconds <= MAX_SECONDS:
            raise HttpError(400, f"seconds must be {MIN_SECONDS}-{MAX_SECONDS}")

    aspect = payload.get("aspect", "16:9")
    if aspect not in {"16:9", "9:16", "1:1"}:
        raise HttpError(400, "unsupported aspect")

    image_url = payload.get("image_url")
    if image_url is not None and not isinstance(image_url, str):
        raise HttpError(400, "image_url must be a string")

    capability = payload.get("capability", "product")
    if not isinstance(capability, str):
        capability = "product"

    quality = payload.get("quality", "standard")
    if quality not in ("preview", "standard", "hd"):
        raise HttpError(400, "quality must be preview, standard or hd")

    audio = payload.get("audio", True)
    if not isinstance(audio, bool):
        raise HttpError(400, "audio must be true or false")

    model = payload.get("model")
    if model is not None and not isinstance(model, str):
        raise HttpError(400, "model must be a string")

    try:
        plan = direct(prompt, media=media, seconds=seconds, aspect=aspect,
                      capability=capability, audio=audio, quality=quality,
                      has_reference_image=bool(image_url),
                      model=model,
                      providers=frozenset(PUBLIC_PROVIDERS))
    except ValueError as e:
        raise HttpError(400, str(e))

    # Belt and braces: the Director may only route to public providers at
    # a resolution they offer. A mismatch is a bug here, not a customer
    # error, so it fails loudly rather than quoting something unmakeable.
    if plan.provider not in PUBLIC_PROVIDERS:
        raise HttpError(500, "director chose a non-public model")
    if plan.resolution not in PROVIDER_RESOLUTIONS.get(plan.provider, ()):
        raise HttpError(500, "director chose an unsupported resolution")

    provider, resolution = plan.provider, plan.resolution
    seconds = plan.seconds or seconds
    prompt = plan.model_prompt

    req = GenerateRequest(
        user_id=user_id,          # session, not body
        prompt=prompt.strip(),
        provider=provider,
        seconds=seconds,
        resolution=resolution,
        aspect=aspect,
        image_url=image_url,
        audio=plan.audio,
    )
    return req, token, plan


def check_workflow_id(wid: str) -> str:
    """The id is used to address a workflow. Validate its shape so a
    caller cannot probe arbitrary ids, and confirm it belongs to the
    signed-in user -- the id embeds the user, so a mismatch is a leak."""
    if not WORKFLOW_ID_RE.match(wid):
        raise HttpError(400, "bad id")
    return wid


def owns(wid: str, user_id: str) -> bool:
    """Exact owner match.

    A startswith check is NOT enough: the id is gen-{user_id}-{digest},
    so user "u" would match every id belonging to "u2", "u-admin" and
    so on, and could read their generations. The id is split on its
    fixed shape instead -- strip the prefix and the 32-hex digest, and
    compare what is left exactly."""
    if not wid.startswith("gen-") or len(wid) < 4 + 1 + 1 + 32:
        return False
    middle = wid[4:-33]          # drop "gen-" and "-" + 32 hex
    return middle == user_id


# --------------------------------------------------------------------
# Routes
# --------------------------------------------------------------------
async def route_generate(client: Client, scope: dict, body: bytes) -> tuple[int, dict]:
    user_id = await resolve_user_id(scope)
    try:
        payload = json.loads(body or b"{}")
    except json.JSONDecodeError:
        raise HttpError(400, "invalid json")

    req, token, plan = parse_and_direct(payload, user_id)
    workflow_id = await start_generation(client, req, token)
    # No model or provider name goes back to the customer.
    return 200, {
        "workflow_id": workflow_id,
        "credits_quoted": quote_credits(
            req.provider, req.seconds, req.resolution, has_image=bool(req.image_url)),
        "summary": plan.client_summary,
        "suggest_hd": plan.suggest_hd,
    }


def quote_for(payload: dict) -> dict:
    """The exact price the customer will be charged, before anything runs.

    Same parse, same Director, same quote_credits and the same 1.2x hold
    as route_generate and the workflow use, so the number on the button
    cannot drift from the number that is held and charged. Starts no
    workflow, holds nothing, needs no session.
    """
    # Nothing is started, so no token is needed; the price does not
    # depend on the words, so an empty box still gets a price.
    payload = {**payload, "request_token": "quote-only-starts-nothing",
               "prompt": payload.get("prompt") or "your product"}
    req, _, plan = parse_and_direct(payload, "quote")
    credits = quote_credits(
        req.provider, req.seconds, req.resolution, has_image=bool(req.image_url))
    return {"credits": credits, "held": int(credits * 1.2),
            "summary": plan.client_summary, "suggest_hd": plan.suggest_hd}


async def route_status(client: Client, scope: dict, wid: str) -> tuple[int, dict]:
    user_id = await resolve_user_id(scope)
    check_workflow_id(wid)
    if not owns(wid, user_id):
        raise HttpError(404, "not found")
    try:
        st = await get_status(client, wid)
    except RPCError as e:
        if e.status is RPCStatusCode.NOT_FOUND:
            raise HttpError(404, "not found")
        raise
    return 200, {
        "stage": st.get("stage"),
        "pct": st.get("pct", 0),
        "unknown": bool(st.get("unknown")),
    }


async def route_result(client: Client, scope: dict, wid: str) -> tuple[int, dict]:
    """Only answers for a finished workflow. It does not wait: a waiting
    HTTP request would hold a connection open for the whole render."""
    user_id = await resolve_user_id(scope)
    check_workflow_id(wid)
    if not owns(wid, user_id):
        raise HttpError(404, "not found")

    try:
        st = await get_status(client, wid)
    except RPCError as e:
        if e.status is RPCStatusCode.NOT_FOUND:
            raise HttpError(404, "not found")
        raise
    if st.get("stage") != "done":
        raise HttpError(409, "not finished")

    handle = client.get_workflow_handle(wid)
    res = await handle.result()
    return 200, {
        "asset_url": res.asset_url,
        "credits_charged": res.credits_charged,
        "provider_job_id": res.provider_job_id,
    }


# --------------------------------------------------------------------
# ASGI
# --------------------------------------------------------------------
_client: Client | None = None


async def get_client() -> Client:
    global _client
    if _client is None:
        _client = await connect()
    return _client


def match(path: str) -> tuple[str, str | None] | None:
    if path == "/api/generate":
        return "generate", None
    for name in ("status", "result"):
        prefix = f"/api/{name}/"
        if path.startswith(prefix):
            return name, path[len(prefix):]
    if path == "/api/health":
        return "health", None
    if path == "/api/quote":
        return "quote", None
    return None


# The dev stack serves the UI on :8081 and this API on :8080, so the
# browser treats every call as cross-origin. These headers are sent ONLY
# when PROADS_DEV_ORIGIN is set, and api.py refuses to start if it is set
# while PROADS_ENV=production -- a permissive origin on the real API
# would let any site spend a signed-in customer's credits.
DEV_ORIGIN = os.environ.get("PROADS_DEV_ORIGIN")
if DEV_ORIGIN and os.environ.get("PROADS_ENV") == "production":
    raise RuntimeError(
        "PROADS_DEV_ORIGIN is set in production. Refusing to start: this "
        "would allow cross-origin requests against real customer credits."
    )


def _cors() -> list[tuple[bytes, bytes]]:
    if not DEV_ORIGIN:
        return []
    return [(b"access-control-allow-origin", DEV_ORIGIN.encode()),
            (b"access-control-allow-headers", b"content-type"),
            (b"access-control-allow-methods", b"GET, POST, OPTIONS"),
            (b"vary", b"origin")]


async def send_json(send, status: int, obj: dict) -> None:
    raw = json.dumps(obj).encode()
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", b"application/json"),
                            (b"cache-control", b"no-store"),
                            (b"x-content-type-options", b"nosniff")]
                           + _cors()})
    await send({"type": "http.response.body", "body": raw})


async def app(scope: dict, receive, send) -> None:
    if scope["type"] != "http":
        return
    path, method = scope["path"], scope["method"]

    # Preflight. Answered only when a dev origin is configured.
    if method == "OPTIONS":
        await send({"type": "http.response.start", "status": 204,
                    "headers": _cors()})
        await send({"type": "http.response.body", "body": b""})
        return

    hit = match(path)
    if hit is None:
        return await send_json(send, 404, {"error": "not found"})
    name, arg = hit

    try:
        if name == "health":
            return await send_json(send, 200, {"ok": True})

        if name == "quote":
            if method != "POST":
                raise HttpError(405, "method not allowed")
            body = await read_body(receive)
            try:
                payload = json.loads(body or b"{}")
            except json.JSONDecodeError:
                raise HttpError(400, "invalid json")
            return await send_json(send, 200, quote_for(payload))

        if name == "generate":
            if method != "POST":
                raise HttpError(405, "method not allowed")
            body = await read_body(receive)
            client = await get_client()
            status, out = await route_generate(client, scope, body)
        else:
            if method != "GET":
                raise HttpError(405, "method not allowed")
            client = await get_client()
            handler = route_status if name == "status" else route_result
            status, out = await handler(client, scope, arg or "")

        await send_json(send, status, out)

    except HttpError as e:
        await send_json(send, e.status, {"error": e.message})
    except ValueError as e:
        # client._validate raises these for a bad token or empty prompt.
        await send_json(send, 400, {"error": str(e)})
    except Exception:
        # Never leak internals. The worker logs carry the detail.
        await send_json(send, 500, {"error": "internal error"})
