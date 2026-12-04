"""WanClient request building and response handling. No network.

What the workflow depends on: a refusal must surface as ProviderRejected
(nothing was created, release the hold), anything we cannot read as an
uncertain error (never a refund), and the request must carry exactly the
plan the customer was quoted (1080P, duration, audio flag, no rewrite).
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("WAN_API_KEY", "test-key")
try:
    import httpx  # noqa: F401
except ModuleNotFoundError:        # pragma: no cover
    import types
    stub = types.ModuleType("httpx")
    stub.Timeout = lambda *a, **k: None
    stub.AsyncClient = object
    stub.Response = object
    sys.modules["httpx"] = stub

from models import GenerateRequest  # noqa: E402
from providers import ProviderRejected, WanClient  # noqa: E402
from workflows import PROVIDER_CAPABILITY, ProviderCapability, quote_credits  # noqa: E402

PASS = FAIL = 0
def check(name, cond):
    global PASS, FAIL
    if cond: PASS += 1
    else:
        FAIL += 1
        print(f"  FAIL  {name}")

def raises(name, exc, fn):
    try:
        fn(); check(name, False)
    except exc:
        check(name, True)
    except Exception as e:  # noqa: BLE001
        print(f"  got {type(e).__name__}: {e}"); check(name, False)

c = WanClient()
req = GenerateRequest("u", "Scene: a bottle.", "wan", 30, "1080p", "9:16")

print("wan: request body")
b = c.build_body(req)
check("model is wan3.0-video", b["model"] == "wan3.0-video")
check("resolution sent in capitals", b["parameters"]["resolution"] == "1080P")
check("duration passed through", b["parameters"]["duration"] == 30)
check("aspect sent as ratio", b["parameters"]["ratio"] == "9:16")
check("audio on by default", b["parameters"]["audio"] is True)
check("no prompt rewrite", b["parameters"]["prompt_extend"] is False)
check("no watermark", b["parameters"]["watermark"] is False)
check("text-only has no media", "media" not in b["input"])
quiet = c.build_body(GenerateRequest("u", "p", "wan", 5, "720p", "1:1", audio=False))
check("audio off reaches the API", quiet["parameters"]["audio"] is False)
i2v = c.build_body(GenerateRequest("u", "p", "wan", 5, "1080p", "16:9", image_url="https://x/a.png"))
check("photo goes in as first_frame",
      i2v["input"]["media"] == [{"type": "first_frame", "url": "https://x/a.png"}])
check("async header on create", c._headers(async_task=True)["X-DashScope-Async"] == "enable")
check("no async header on poll", "X-DashScope-Async" not in c._headers())

print("wan: create responses")
check("task id returned",
      c.check_create({"output": {"task_id": "t-1", "task_status": "PENDING"}}, 200) == "t-1")
for code in ("InvalidParameter", "InvalidApiKey", "DataInspectionFailed", "Arrearage"):
    raises(f"{code} is a refusal", ProviderRejected,
           lambda code=code: c.check_create({"code": code, "message": "x"}, 400))
raises("401 without a code is a refusal", ProviderRejected,
       lambda: c.check_create({}, 401))
raises("500 is uncertain, not a refusal", RuntimeError,
       lambda: c.check_create({"code": "InternalError"}, 500))
raises("200 without task id is uncertain", RuntimeError,
       lambda: c.check_create({"output": {}}, 200))

print("wan: task status")
done = c.to_status({"output": {"task_status": "SUCCEEDED", "video_url": "https://v/1.mp4"}})
check("succeeded gives the video", done.done and not done.failed and done.output_url == "https://v/1.mp4")
for st in ("PENDING", "RUNNING"):
    s = c.to_status({"output": {"task_status": st}})
    check(f"{st} is still working", not s.done)
for st in ("FAILED", "CANCELED"):
    s = c.to_status({"output": {"task_status": st, "code": "X", "message": "y"}})
    check(f"{st} is a failure", s.done and s.failed)
raises("UNKNOWN is never a refund", RuntimeError,
       lambda: c.to_status({"output": {"task_status": "UNKNOWN"}}))
raises("succeeded without a url is rejected", ProviderRejected,
       lambda: c.to_status({"output": {"task_status": "SUCCEEDED"}}))

print("wan: workflow rules")
check("query-only: a lost answer escalates",
      PROVIDER_CAPABILITY["wan"] is ProviderCapability.QUERY_ONLY)
check("5 s 1080p = 160 credits ($1.60)", quote_credits("wan", 5, "1080p") == 160)
check("30 s 1080p = 960 credits", quote_credits("wan", 30, "1080p") == 960)
check("5 s 480p preview = 40 credits", quote_credits("wan", 5, "480p") == 40)
check("kling price unchanged", quote_credits("kling", 5, "720p") == 45)
raises("kling still capped at 15 s", Exception, lambda: quote_credits("kling", 30, "720p"))
raises("wan capped at 30 s", Exception, lambda: quote_credits("wan", 31, "1080p"))

print(f"\n{PASS} passed, {FAIL} failed")
sys.exit(1 if FAIL else 0)
