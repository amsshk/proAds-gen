"""client.py validation and id derivation. No database, no Temporal."""
import hashlib
import json
import sys

MIN_TOKEN_LEN = 16
RESULTS = []


def check(name, cond, detail=""):
    RESULTS.append((name, bool(cond), detail))
    print(f"{'PASS' if cond else 'FAIL'}  {name}" + (f"   [{detail}]" if detail else ""))


class Req:
    def __init__(self, user_id="u1", prompt="a cup", provider="kling",
                 seconds=5, resolution="720p", aspect="16:9", image_url=None):
        self.user_id, self.prompt, self.provider = user_id, prompt, provider
        self.seconds, self.resolution = seconds, resolution
        self.aspect, self.image_url = aspect, image_url


def validate(req, token):
    if not token or len(token.strip()) < MIN_TOKEN_LEN:
        raise ValueError("request_token too short")
    if not req.user_id:
        raise ValueError("user_id is required")
    if not req.prompt or not req.prompt.strip():
        raise ValueError("prompt is required")


def derive(req, token):
    validate(req, token)
    body = json.dumps({"prompt": req.prompt, "provider": req.provider,
                       "seconds": req.seconds, "resolution": req.resolution,
                       "aspect": req.aspect, "image_url": req.image_url},
                      sort_keys=True)
    return f"gen-{req.user_id}-" + hashlib.sha256(
        f"{token}|{body}".encode()).hexdigest()[:32]


GOOD = "b4f1c0de-1111-2222-3333-444455556666"

print("--- request_token validation (review 501 gap)")
for bad, label in [("", "empty"), ("   ", "whitespace"), ("short", "too short"),
                   (None, "None"), ("0123456789abcde", "15 chars")]:
    try:
        derive(Req(), bad)
        check(f"{label} token refused", False, "an id was produced")
    except (ValueError, TypeError) as e:
        check(f"{label} token refused", True, str(e)[:40])
check("16-char token accepted", bool(derive(Req(), "0123456789abcdef")))

print("\n--- other required fields")
for req, label in [(Req(user_id=""), "empty user_id"),
                   (Req(prompt=""), "empty prompt"),
                   (Req(prompt="   "), "whitespace prompt")]:
    try:
        derive(req, GOOD)
        check(f"{label} refused", False, "an id was produced")
    except ValueError as e:
        check(f"{label} refused", True, str(e)[:40])

print("\n--- id derivation")
a, b = derive(Req(), GOOD), derive(Req(), GOOD)
check("same token + same body gives the same id", a == b)
check("changed prompt gives a new id", derive(Req(prompt="a bottle"), GOOD) != a)
check("changed resolution gives a new id",
      derive(Req(resolution="1080p"), GOOD) != a)
check("changed seconds gives a new id", derive(Req(seconds=10), GOOD) != a)
check("changed provider gives a new id", derive(Req(provider="minimax"), GOOD) != a)
check("changed aspect gives a new id", derive(Req(aspect="9:16"), GOOD) != a)
check("added image gives a new id", derive(Req(image_url="x"), GOOD) != a)
check("different token gives a new id",
      derive(Req(), "ffffffff-0000-1111-2222-333344445555") != a)
check("id is namespaced by user", derive(Req(user_id="u2"), GOOD).startswith("gen-u2-"))
check("two users, same token and body, get different ids",
      derive(Req(user_id="u2"), GOOD) != a)

print("\n" + "=" * 62)
passed = sum(1 for _, ok, _ in RESULTS if ok)
print(f"{passed}/{len(RESULTS)} checks passed")
sys.exit(0 if passed == len(RESULTS) else 1)
