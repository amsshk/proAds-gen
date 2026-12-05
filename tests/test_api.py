"""API layer tests.

temporalio is not importable in every environment (and must never be
needed to check request parsing), so the Temporal-facing modules are
stubbed. What is under test here is the boundary: what the API accepts,
what it rejects, and what it refuses to take from the request body.
"""
import asyncio
import json
import os
import sys
import types
from dataclasses import dataclass

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

# ---- stubs -------------------------------------------------------
def _stub(name, **attrs):
    m = types.ModuleType(name)
    for k, v in attrs.items():
        setattr(m, k, v)
    sys.modules[name] = m
    return m

class _RPCError(Exception):
    def __init__(self, status=None): self.status = status
class _Codes: NOT_FOUND = "NOT_FOUND"; ALREADY_EXISTS = "ALREADY_EXISTS"

_stub("temporalio")
_stub("temporalio.client", Client=object, WorkflowAlreadyStartedError=type("W", (Exception,), {}))
_stub("temporalio.service", RPCError=_RPCError, RPCStatusCode=_Codes)
_stub("temporalio.common", WorkflowIDReusePolicy=types.SimpleNamespace(REJECT_DUPLICATE=1))
_stub("temporalio.exceptions", WorkflowAlreadyStartedError=type("W2", (Exception,), {}))

@dataclass
class GenerateRequest:
    user_id: str; prompt: str; provider: str; seconds: int
    resolution: str; aspect: str; image_url: str | None = None
    audio: bool = True

_stub("models", GenerateRequest=GenerateRequest, GenerateResult=object)
_stub("workflows",
      PROVIDER_CAPABILITY={"kling": 1, "minimax": 2, "seedance": 3,
                           "wan": 2, "cloudflare": 4},
      PROVIDER_RESOLUTIONS={"kling": ("720p",), "minimax": ("720p", "1080p"),
                            "seedance": ("720p", "1080p"),
                            "wan": ("480p", "720p", "1080p"),
                            "cloudflare": ("1024",)},
      quote_credits=lambda p, s, r: max(1, round(s / 5 * 45)))
_stub("client", connect=None, get_status=None, start_generation=None)

import api  # noqa: E402

PASS = FAIL = 0
def check(name, cond):
    global PASS, FAIL
    if cond: PASS += 1
    else:
        FAIL += 1
        print(f"  FAIL  {name}")

def rejects(name, payload, user="u1"):
    try:
        api.parse_generate(payload, user)
        check(name, False)
    except api.HttpError:
        check(name, True)
    except Exception as e:
        print(f"  FAIL  {name}: wrong exception {type(e).__name__}")
        globals().__setitem__("FAIL", FAIL + 1)

GOOD = {"request_token": "a" * 32, "prompt": "a bottle on black",
        "provider": "kling", "seconds": 5, "resolution": "720p", "aspect": "16:9"}

print("api: request parsing")
req, tok = api.parse_generate(dict(GOOD), "user-7")
check("accepts a valid body", req.prompt.startswith("Scene: A bottle on black."))
check("director writes the camera block", "\nCamera: " in req.prompt)
check("director writes the locks block", "\nLocks: " in req.prompt)
check("token passed through unchanged", tok == "a" * 32)

# the one that matters
spoof = dict(GOOD); spoof["user_id"] = "victim"
req2, _ = api.parse_generate(spoof, "user-7")
check("user_id in body is IGNORED", req2.user_id == "user-7")

rejects("rejects missing token", {k: v for k, v in GOOD.items() if k != "request_token"})
rejects("rejects short token", {**GOOD, "request_token": "abc"})
rejects("rejects blank token", {**GOOD, "request_token": "    " + " " * 20})
rejects("rejects empty prompt", {**GOOD, "prompt": "   "})
rejects("rejects missing prompt", {k: v for k, v in GOOD.items() if k != "prompt"})
rejects("rejects huge prompt", {**GOOD, "prompt": "x" * 2001})
rejects("rejects seconds below floor", {**GOOD, "seconds": 2})
rejects("rejects seconds above ceiling", {**GOOD, "seconds": 31})
rejects("rejects non-numeric seconds", {**GOOD, "seconds": "five"})
# The customer never picks the model. A body-supplied provider or
# resolution is ignored like user_id -- it must not be able to route a job
# to an unverified provider or an unpriced tier.
for prov in ("sora", "minimax", "seedance", "cloudflare"):
    r, _ = api.parse_generate({**GOOD, "provider": prov}, "u")
    check(f"body provider {prov!r} is IGNORED", r.provider == "kling")
r, _ = api.parse_generate({**GOOD, "resolution": "1080p"}, "u")
check("body resolution is IGNORED", r.resolution == "720p")
img, _ = api.parse_generate({**GOOD, "media": "image"}, "u")
check("image goes to cloudflare at 1024",
      (img.provider, img.resolution) == ("cloudflare", "1024"))
check("image carries no duration", img.seconds == 0)
rejects("rejects unknown media", {**GOOD, "media": "audio"})
q, _ = api.parse_generate({**GOOD, "audio": False}, "u")
check("audio false reaches the prompt", "Audio: silent video" in q.prompt)
rejects("rejects non-boolean audio", {**GOOD, "audio": "off"})
rejects("rejects bad aspect", {**GOOD, "aspect": "21:9"})
rejects("rejects non-string image_url", {**GOOD, "image_url": 5})
rejects("rejects non-dict body", ["not", "a", "dict"])

# Lengths snap to what is offered (5/10/15), so 16-20 s can no longer
# reach quote_credits, which only prices 3-15 s.
check("3 seconds snaps to 5", api.parse_generate({**GOOD, "seconds": 3}, "u")[0].seconds == 5)
check("20 seconds snaps to 15", api.parse_generate({**GOOD, "seconds": 20}, "u")[0].seconds == 15)
check("strips prompt whitespace",
      api.parse_generate({**GOOD, "prompt": "  hi  "}, "u")[0].prompt.startswith("Scene: Hi."))
a, _ = api.parse_generate(dict(GOOD), "u")
b, _ = api.parse_generate(dict(GOOD), "u")
check("same input -> identical request (double-click safe)", a == b)
rejects("rejects unknown quality", {**GOOD, "quality": "ultra"})
rejects("hd refused while only kling is public", {**GOOD, "quality": "hd"})
for malformed in (None, [], ["prompt"], "text", 42, True):
    try:
        api.quote_for(malformed)
        check(f"quote rejects {type(malformed).__name__}", False)
    except api.HttpError as e:
        check(f"quote rejects {type(malformed).__name__}", e.status == 400)
qt = api.quote_for({"seconds": 10})
check("quote with empty prompt works", qt["credits"] == 90 and qt["held"] == 108)
g, _ = api.parse_generate({**GOOD, "seconds": 10}, "u")
check("quote equals what generate charges",
      qt["credits"] == api.quote_credits(g.provider, g.seconds, g.resolution))
check("quote never names a model", "kling" not in str(qt).lower())
try:
    api.quote_for({"quality": "hd"}); check("quote refuses hd on kling", False)
except api.HttpError as e:
    check("quote refuses hd on kling", e.status == 400)
check("wan is NOT public by default", "wan" not in api.PUBLIC_PROVIDERS)
check("30 s snaps to 15 while wan is off",
      api.parse_generate({**GOOD, "seconds": 30}, "u")[0].seconds == 15)
check("audio flag reaches the request",
      api.parse_generate({**GOOD, "audio": False}, "u")[0].audio is False)

print("api: workflow id handling")
VALID = "gen-user-7-" + "a" * 32
check("accepts a well-formed id", api.check_workflow_id(VALID) == VALID)
for bad in ["", "gen-x", "../../etc/passwd", "gen-u-" + "z" * 32,
            "gen-u-" + "a" * 31, "gen-u-" + "a" * 33, VALID + "x"]:
    try:
        api.check_workflow_id(bad); check(f"rejects id {bad[:18]!r}", False)
    except api.HttpError:
        check(f"rejects id {bad[:18]!r}", True)

check("owner matches", api.owns(VALID, "user-7"))
check("non-owner rejected", not api.owns(VALID, "user-8"))
check("prefix confusion rejected", not api.owns(VALID, "user"))

print("api: routing")
check("routes generate", api.match("/api/generate") == ("generate", None))
check("routes status", api.match("/api/status/abc") == ("status", "abc"))
check("routes result", api.match("/api/result/abc") == ("result", "abc"))
check("routes health", api.match("/api/health") == ("health", None))
check("unknown path is None", api.match("/api/nope") is None)
check("bare prefix is None", api.match("/api/status") is None)

print("api: auth fails closed")
async def _auth(env):
    old = dict(os.environ)
    os.environ.update(env)
    for k in ("PROADS_DEV_USER_ID", "PROADS_ENV"):
        if k not in env: os.environ.pop(k, None)
    try:
        return await api.resolve_user_id({})
    finally:
        os.environ.clear(); os.environ.update(old)

try:
    asyncio.run(_auth({})); check("no session -> 401", False)
except api.HttpError as e:
    check("no session -> 401", e.status == 401)

check("dev id works off-production", asyncio.run(_auth({"PROADS_DEV_USER_ID": "dev-1"})) == "dev-1")

try:
    asyncio.run(_auth({"PROADS_DEV_USER_ID": "dev-1", "PROADS_ENV": "production"}))
    check("dev id refused in production", False)
except api.HttpError as e:
    check("dev id refused in production", e.status == 500)

print("api: body limit")
async def _big():
    sent = {"n": 0}
    async def receive():
        sent["n"] += 1
        return {"type": "http.request", "body": b"x" * 9000,
                "more_body": sent["n"] < 4}
    return await api.read_body(receive)
try:
    asyncio.run(_big()); check("oversized body rejected", False)
except api.HttpError as e:
    check("oversized body rejected", e.status == 413)

async def _ok():
    done = {"n": 0}
    async def receive():
        done["n"] += 1
        return {"type": "http.request", "body": b'{"a":1}', "more_body": False}
    return await api.read_body(receive)
check("normal body read", json.loads(asyncio.run(_ok()))["a"] == 1)

print("api: ownership edge cases")
for uid, wid, want in [
    ("u",      "gen-u2-"      + "a"*32, False),
    ("u",      "gen-u-admin-" + "a"*32, False),
    ("u-admin","gen-u-admin-" + "a"*32, True),
    ("u2",     "gen-u2-"      + "a"*32, True),
    ("",       "gen-u-"       + "a"*32, False),
    ("u",      "gen-u-"       + "a"*31, False),
]:
    check(f"owns({uid!r}, ...{wid[-36:-32]}) == {want}", api.owns(wid, uid) is want)

print("api: CORS is dev-only")
import importlib
def reload_api(env):
    old = dict(os.environ)
    for k in ("PROADS_DEV_ORIGIN","PROADS_ENV"): os.environ.pop(k, None)
    os.environ.update(env)
    try:
        return importlib.reload(api), None
    except RuntimeError as e:
        return None, e
    finally:
        os.environ.clear(); os.environ.update(old)

m,_ = reload_api({})
check("no dev origin -> no CORS headers", m._cors() == [])

m,_ = reload_api({"PROADS_DEV_ORIGIN":"http://localhost:8081"})
hdrs = dict(m._cors())
check("dev origin -> allow-origin echoed",
      hdrs.get(b"access-control-allow-origin") == b"http://localhost:8081")
check("dev origin -> vary: origin", hdrs.get(b"vary") == b"origin")
check("no wildcard origin", b"*" not in hdrs.get(b"access-control-allow-origin", b""))

m,err = reload_api({"PROADS_DEV_ORIGIN":"http://evil","PROADS_ENV":"production"})
check("dev origin in production refuses to start", m is None and isinstance(err, RuntimeError))

reload_api({})   # leave the module clean

print(f"\n{PASS} passed, {FAIL} failed")
sys.exit(1 if FAIL else 0)
