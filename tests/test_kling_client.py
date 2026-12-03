"""KlingClient's 4.0 response handling. No network, no credentials.

These are the parsing and classification rules the workflow depends on:
a duplicate must surface as DuplicateExternalId, a business rejection as
ProviderRejected, and anything unknown as a transient error so the
workflow treats it as an uncertain submission rather than a final one.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("KLING_API_TOKEN", "test-token")

# These checks are pure logic -- no request is ever built -- so a missing
# httpx should not stop them running. Where httpx IS installed (the
# worker, CI) the real module is used and this stub never loads.
try:
    import httpx  # noqa: F401
except ModuleNotFoundError:        # pragma: no cover
    import types
    stub = types.ModuleType("httpx")
    stub.Timeout = lambda *a, **k: None
    stub.AsyncClient = object
    stub.Response = object
    stub.TimeoutException = type("TimeoutException", (Exception,), {})
    stub.TransportError = type("TransportError", (Exception,), {})
    stub.HTTPStatusError = type("HTTPStatusError", (Exception,), {})
    sys.modules["httpx"] = stub

from providers import DuplicateExternalId, KlingClient, ProviderRejected

RESULTS = []


def check(name, cond, detail=""):
    RESULTS.append((name, bool(cond), detail))
    print(f"{'PASS' if cond else 'FAIL'}  {name}" + (f"   [{detail}]" if detail else ""))


c = KlingClient()

print("--- _check: duplicate is its own signal, not a failure")
for payload, status, label in [
    ({"code": 1201, "message": "External_task_id already exists"}, 400, "code 1201"),
    ({"code": 9999, "message": "external_task_id Already Exists"}, 400, "message match"),
]:
    try:
        c._check(payload, status)
        check(f"{label} raises DuplicateExternalId", False, "no exception")
    except DuplicateExternalId:
        check(f"{label} raises DuplicateExternalId", True)
    except Exception as e:
        check(f"{label} raises DuplicateExternalId", False, type(e).__name__)

print("\n--- _check: business rejections are final")
for code in sorted(KlingClient.FINAL_CODES):
    try:
        c._check({"code": code, "message": "nope"}, 400)
        check(f"code {code} is final", False, "no exception")
    except ProviderRejected:
        check(f"code {code} is final", True)
    except Exception as e:
        check(f"code {code} is final", False, type(e).__name__)

print("\n--- _check: unknown failure is transient, so the workflow calls it UNKNOWN")
for payload, status in [({"code": 5000, "message": "server"}, 500),
                        ({"code": None}, 503)]:
    try:
        c._check(payload, status)
        check(f"HTTP {status} is transient", False, "no exception")
    except (ProviderRejected, DuplicateExternalId) as e:
        check(f"HTTP {status} is transient", False, f"final: {type(e).__name__}")
    except RuntimeError:
        check(f"HTTP {status} is transient", True)

print("\n--- _check: success passes through")
try:
    c._check({"code": 0, "message": "SUCCEED", "data": {"id": "x"}}, 200)
    check("code 0 does not raise", True)
except Exception as e:
    check("code 0 does not raise", False, type(e).__name__)

print("\n--- _to_status: 4.0 field names")
done = c._to_status({"status": "succeeded", "outputs": [
    {"type": "video", "url": "https://cdn/x.mp4", "duration": 3}]})
check("succeeded returns the video url", done.done and not done.failed
      and done.output_url == "https://cdn/x.mp4")
check("picks the video output, not another type",
      c._to_status({"status": "succeeded", "outputs": [
          {"type": "image", "url": "https://cdn/thumb.png"},
          {"type": "video", "url": "https://cdn/x.mp4"}]}).output_url
      == "https://cdn/x.mp4")
for state in ("submitted", "processing"):
    st = c._to_status({"status": state})
    check(f"{state} is not done", not st.done and not st.failed)
failed = c._to_status({"status": "failed", "message": "content policy"})
check("failed is done and failed", failed.done and failed.failed)
check("failure detail is carried", failed.detail == "content policy")
try:
    c._to_status({"status": "succeeded", "outputs": []})
    check("succeeded with no output is rejected", False, "no exception")
except ProviderRejected:
    check("succeeded with no output is rejected", True)

print("\n--- legacy field names must NOT be accepted silently")
st = c._to_status({"task_status": "succeed", "task_result": {"videos": [
    {"url": "https://cdn/legacy.mp4"}]}})
check("a legacy-shaped row reads as not-done, never as success",
      not st.done, "4.0 uses status/outputs, not task_status/task_result")

print("\n--- model selection")
check("defaults to kling-4.0-flash", c._model == "kling-4.0-flash")
check("flash maps to its versioned path",
      KlingClient.PATHS["kling-4.0-flash"] == "/text-to-video/kling-4.0-flash")
check("image input uses the image-to-video path",
      KlingClient.IMAGE_PATHS["kling-4.0-flash"]
      == "/image-to-video/kling-4.0-flash")
os.environ["KLING_MODEL"] = "kling-v3"
try:
    KlingClient()
    check("a legacy model name is refused", False, "constructed")
except ProviderRejected as e:
    check("a legacy model name is refused", "unknown Kling 4.0 model" in str(e))
os.environ["KLING_MODEL"] = "kling-4.0-flash"

check("base host is the Singapore endpoint",
      "api-singapore.klingai.com" in KlingClient.BASE, KlingClient.BASE)

print("\n" + "=" * 62)
passed = sum(1 for _, ok, _ in RESULTS if ok)
print(f"{passed}/{len(RESULTS)} checks passed")
for n, ok, d in RESULTS:
    if not ok:
        print(f"  FAILED: {n}  [{d}]")
sys.exit(0 if passed == len(RESULTS) else 1)
