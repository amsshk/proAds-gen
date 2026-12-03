"""The injection switch. No database, no Temporal, no network.

Acceptance condition under test: fake mode must fail closed. If a fake
cannot be initialised, nothing may fall through to a real provider or a
real bucket.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import runtime
from fakes.s3 import FakeS3Client, FakeS3Error

RESULTS = []


def check(name, cond, detail=""):
    RESULTS.append((name, bool(cond), detail))
    print(f"{'PASS' if cond else 'FAIL'}  {name}" + (f"   [{detail}]" if detail else ""))


def with_mode(value):
    if value is None:
        os.environ.pop("GENERATION_MODE", None)
    else:
        os.environ["GENERATION_MODE"] = value


print("--- mode resolution: default is real")
with_mode(None)
check("unset means real", runtime.mode() == "real" and not runtime.is_fake())
for v in ("real", "REAL", " Real "):
    with_mode(v)
    check(f"{v!r} means real", runtime.mode() == "real")
for v in ("fake", "FAKE", " Fake "):
    with_mode(v)
    check(f"{v!r} means fake", runtime.is_fake())

print("\n--- a typo must never resolve to real")
for v in ("fakes", "faek", "true", "1", "yes", "test"):
    with_mode(v)
    try:
        runtime.mode()
        check(f"{v!r} refused", False, "resolved instead of raising")
    except runtime.ModeError as e:
        check(f"{v!r} refused", "must be 'real' or 'fake'" in str(e))

print("\n--- fail closed: a broken fake must not become a real client")
with_mode("fake")
try:
    runtime.require_fake_ok("provider client", ImportError("no module"))
    check("require_fake_ok always raises", False, "it returned")
except runtime.ModeError as e:
    msg = str(e)
    check("require_fake_ok always raises", True)
    check("the error names fake mode", "GENERATION_MODE=fake" in msg)
    check("the error refuses fallback explicitly",
          "Refusing to fall back" in msg, msg[:60])

print("\n--- fake S3: retry path")
root = "/tmp/fake-s3-test"
os.system(f"rm -rf {root}")
s3 = FakeS3Client(root, fail_uploads=2)
open("/tmp/payload.bin", "wb").write(b"x" * 64)

try:
    s3.head_object(Bucket="b", Key="u/k.mp4")
    check("head on a missing object raises", False, "it returned")
except FakeS3Error:
    check("head on a missing object raises", True)

failures = 0
for attempt in range(1, 5):
    try:
        s3.upload_file("/tmp/payload.bin", "b", "u/k.mp4")
        break
    except FakeS3Error:
        failures += 1
check("first two uploads fail, third succeeds", failures == 2, f"failures={failures}")
check("exactly one object written", s3.objects("b") == ["u/k.mp4"], str(s3.objects("b")))

print("\n--- fake S3: retries never duplicate an object")
for _ in range(3):
    s3.upload_file("/tmp/payload.bin", "b", "u/k.mp4")
check("key is deterministic, still one object", s3.objects("b") == ["u/k.mp4"],
      str(s3.objects("b")))
check("head now succeeds", s3.head_object(Bucket="b", Key="u/k.mp4")["ContentLength"] == 64)

print("\n--- fake S3: head failure is scriptable")
s3b = FakeS3Client("/tmp/fake-s3-test-b", fail_heads=1)
try:
    s3b.head_object(Bucket="b", Key="k")
    check("scripted head failure raises", False, "it returned")
except FakeS3Error as e:
    check("scripted head failure raises", "scripted" in str(e))

print("\n--- no credentials are read in fake mode")
for var in ("R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "KLING_API_TOKEN",
            "MINIMAX_API_TOKEN"):
    os.environ.pop(var, None)
with_mode("fake")
try:
    from fakes.s3 import client as fake_client, reset
    reset()
    c = fake_client()
    check(f"fake S3 builds with no credentials set", c is not None)
except Exception as e:
    check("fake S3 builds with no credentials set", False, str(e)[:60])

with_mode(None)
print("\n" + "=" * 62)
passed = sum(1 for _, ok, _ in RESULTS if ok)
print(f"{passed}/{len(RESULTS)} checks passed")
for n, ok, d in RESULTS:
    if not ok:
        print(f"  FAILED: {n}  [{d}]")
sys.exit(0 if passed == len(RESULTS) else 1)
