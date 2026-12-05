"""Cloudflare image provider: pricing, capability, and client behaviour.

temporalio and httpx are stubbed so this runs anywhere. What is under
test is the money-relevant behaviour, not the HTTP plumbing.
"""
import os, sys, types, asyncio
from dataclasses import dataclass

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

PASS = FAIL = 0
def check(name, cond):
    global PASS, FAIL
    if cond: PASS += 1
    else:
        FAIL += 1; print(f"  FAIL  {name}")

# ---- stubs -------------------------------------------------------
def _stub(name, **attrs):
    m = types.ModuleType(name)
    for k, v in attrs.items(): setattr(m, k, v)
    sys.modules[name] = m
    return m

class ApplicationError(Exception):
    def __init__(self, msg, type=None, non_retryable=False):
        super().__init__(msg); self.type = type

class _Resp:
    def __init__(self, status, payload, *, content_type="application/json", content=b""):
        self.status_code, self._p = status, payload
        self.headers = {"content-type": content_type}
        self.content = content
    def json(self): return self._p
    @property
    def text(self): return str(self._p)

class _HttpxClient:
    """Captures the request and replays a scripted response."""
    script = None
    last = {}
    def __init__(self, *a, **k): pass
    async def __aenter__(self): return self
    async def __aexit__(self, *a): return False
    async def post(self, url, json=None, headers=None, **kw):
        _HttpxClient.last = {"url": url, "json": json, "headers": headers}
        return _HttpxClient.script

_stub("httpx", AsyncClient=_HttpxClient, Response=_Resp,
      Timeout=lambda *a, **k: None, HTTPError=Exception,
      ReadTimeout=type("ReadTimeout",(Exception,),{}),
      ConnectTimeout=type("ConnectTimeout",(Exception,),{}),
      TimeoutException=type("TimeoutException",(Exception,),{}),
      RequestError=type("RequestError",(Exception,),{}),
      ConnectError=type("ConnectError",(Exception,),{}),
      RemoteProtocolError=type("RemoteProtocolError",(Exception,),{}))

print("cloudflare: pricing")
# workflows imports temporalio; stub just enough to import it
_stub("temporalio")
_stub("temporalio.common", RetryPolicy=lambda **k: None)
_stub("temporalio.exceptions", ActivityError=Exception,
      ApplicationError=ApplicationError)

class _WF:
    class unsafe:
        @staticmethod
        def imports_passed_through():
            import contextlib; return contextlib.nullcontext()
    @staticmethod
    def defn(c): return c
    @staticmethod
    def query(f): return f
    @staticmethod
    def run(f): return f
_stub("temporalio.workflow", workflow=_WF)
sys.modules["temporalio"].workflow = _WF

@dataclass
class GenerateRequest:
    user_id: str; prompt: str; provider: str; seconds: int
    resolution: str; aspect: str; image_url: str | None = None
@dataclass
class GenerateResult:
    asset_url: str; credits_charged: int; provider_job_id: str
_stub("models", GenerateRequest=GenerateRequest, GenerateResult=GenerateResult)
_stub("activities", **{n: None for n in [
    "HoldResult","ReconcileOutcome","SubmitOutcome","authorize_attempt",
    "escalate_unknown","hold_credits","poll_provider","reconcile_submission",
    "record_attempt","refund_hold","settle_hold","store_output",
    "submit_generation"]})

import workflows as W

check("image priced flat, not off the video curve",
      W.quote_credits("cloudflare", 5, "1024") == W.IMAGE_CREDITS)
check("image price is far below a video",
      W.quote_credits("cloudflare", 5, "1024") < W.quote_credits("kling", 5, "720p"))
check("duration is ignored for images",
      W.quote_credits("cloudflare", 3, "1024")
      == W.quote_credits("cloudflare", 15, "1024"))
# a duration outside 3-15 would reject a video; it must not reject an image
try:
    W.quote_credits("cloudflare", 0, "1024"); check("zero seconds still prices", True)
except Exception: check("zero seconds still prices", False)
try:
    W.quote_credits("cloudflare", 5, "720p"); check("wrong size rejected", False)
except ApplicationError: check("wrong size rejected", True)

print("cloudflare: capability")
check("is NO_RECONCILE",
      W.PROVIDER_CAPABILITY["cloudflare"] is W.ProviderCapability.NO_RECONCILE)
check("NO_RECONCILE is distinct from QUERY_ONLY",
      W.ProviderCapability.NO_RECONCILE is not W.ProviderCapability.QUERY_ONLY)
src = open(os.path.join(ROOT, "workflows.py")).read()
check("escalates before reconciling",
      src.index("NO_RECONCILE:\n                    await self._escalate")
      < src.index("found = await self._reconcile(req, idem_key)\n"
                  "                if found.provider_job_id"))
check("cloudflare is in IMAGE_PROVIDERS", "cloudflare" in W.IMAGE_PROVIDERS)

print("cloudflare: client")
os.environ.update(CF_ACCOUNT_ID="acct", CF_API_TOKEN="tok")
sys.modules.pop("runtime", None)
import providers as P
c = P.CloudflareClient()
req = GenerateRequest("u", "a bottle on black", "cloudflare", 5, "1024", "16:9")

_HttpxClient.script = _Resp(200, {"success": True, "result": {"image": "QUJD"}})
out = asyncio.run(c.submit(req, "ext-123"))
check("returns the image, not a job id", out.startswith("cf:"))
check("external id is NOT sent (nowhere to put it)",
      "ext-123" not in str(_HttpxClient.last["json"]))
check("aspect becomes pixels", _HttpxClient.last["json"]["width"] == 1024
      and _HttpxClient.last["json"]["height"] == 576)
check("steps are capped", _HttpxClient.last["json"]["steps"] <= P.CloudflareClient.MAX_STEPS)
check("token sent as bearer",
      _HttpxClient.last["headers"]["Authorization"] == "Bearer tok")

_HttpxClient.script = _Resp(200, {"success": False,
                                  "errors": [{"message": "prompt blocked"}]})
try:
    asyncio.run(c.submit(req, "x")); check("200 with success:false is a rejection", False)
except P.ProviderRejected: check("200 with success:false is a rejection", True)
except Exception as e: check("200 with success:false is a rejection", False)

_HttpxClient.script = _Resp(500, {"success": False, "errors": [{"message": "boom"}]})
try:
    asyncio.run(c.submit(req, "x")); check("5xx is uncertain, not a rejection", False)
except P.ProviderRejected: check("5xx is uncertain, not a rejection", False)
except RuntimeError: check("5xx is uncertain, not a rejection", True)

_HttpxClient.script = _Resp(200, {"success": True, "result": {}})
try:
    asyncio.run(c.submit(req, "x")); check("missing image is an error", False)
except RuntimeError: check("missing image is an error", True)

_HttpxClient.script = _Resp(200, None, content_type="image/png", content=b"ABC")
check("binary image response uses the same output path",
      asyncio.run(c.submit(req, "x")) == "cf:QUJD")

st = asyncio.run(c.poll("cf:QUJD"))
check("poll reports done immediately", st.done and not st.failed)
check("find_by_external_id is always None",
      asyncio.run(c.find_by_external_id("anything")) is None)

check("flux dev is not selectable",
      "flux-1-dev" not in open(os.path.join(ROOT,"providers.py")).read())

os.environ["CF_IMAGE_MODEL"] = "flux-dev"
try:
    P.CloudflareClient(); check("unknown model refused", False)
except P.ProviderRejected: check("unknown model refused", True)
os.environ["CF_IMAGE_MODEL"] = "flux-schnell"

keep = os.environ.pop("CF_API_TOKEN")
try:
    P.CloudflareClient(); check("missing CF_API_TOKEN refused", False)
except P.ProviderRejected: check("missing CF_API_TOKEN refused", True)
os.environ["CF_API_TOKEN"] = keep

# the account id is not a secret and defaults, so only the token is needed
keep = os.environ.pop("CF_ACCOUNT_ID")
c2 = P.CloudflareClient()
check("account id defaults when unset",
      c2.account == P.CloudflareClient.DEFAULT_ACCOUNT)
check("default account appears in the url",
      P.CloudflareClient.DEFAULT_ACCOUNT in c2._url())
os.environ["CF_ACCOUNT_ID"] = "other-acct"
check("env still overrides the default",
      P.CloudflareClient().account == "other-acct")
os.environ["CF_ACCOUNT_ID"] = keep

print(f"\n{PASS} passed, {FAIL} failed")
sys.exit(1 if FAIL else 0)
