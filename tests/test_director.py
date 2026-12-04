"""Director tests. Pure functions, no services needed.

The rule that matters most: the plan is deterministic. The workflow id is
derived from the request body, and the Director writes part of that body,
so any variation for the same input would turn a double click into two
billable generations.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from director import (LOOKS, MAX_PROMPT_CHARS, VIDEO_LENGTHS, detect_look,  # noqa: E402
                      direct, snap_length)

PASS = FAIL = 0
def check(name, cond):
    global PASS, FAIL
    if cond: PASS += 1
    else:
        FAIL += 1
        print(f"  FAIL  {name}")

def raises(name, fn):
    try:
        fn(); check(name, False)
    except ValueError:
        check(name, True)

print("director: determinism")
p1 = direct("perfume bottle on black stone", seconds=10, aspect="9:16")
p2 = direct("perfume bottle on black stone", seconds=10, aspect="9:16")
check("same input, same plan", p1 == p2)
check("whitespace does not change the plan",
      direct("perfume   bottle on black stone ", seconds=10, aspect="9:16") == p1)

print("director: routing")
check("video -> kling 720p", (p1.provider, p1.resolution) == ("kling", "720p"))
img = direct("perfume bottle", media="image", aspect="1:1")
check("image -> cloudflare 1024", (img.provider, img.resolution) == ("cloudflare", "1024"))
check("image has no seconds", img.seconds == 0)
check("image prompt has no audio block", "Audio:" not in img.model_prompt)
for s, want in ((1, 5), (3, 5), (5, 5), (7, 5), (8, 10), (12, 10), (13, 15), (20, 15), (99, 15)):
    check(f"snap {s}s -> {want}s", snap_length(s) == want)
check("every snapped length is offered", all(snap_length(s) in VIDEO_LENGTHS for s in range(0, 40)))

print("director: looks")
check("perfume -> luxury", detect_look("Oud perfume bottle").name == "luxury")
check("watches -> fashion", detect_look("two watches on velvet").name == "fashion")
check("coffee -> food", detect_look("iced coffee pour").name == "food")
check("villa -> property", detect_look("sea view villa at dusk").name == "property")
check("headphones -> tech", detect_look("headphones floating").name == "tech")
check("caramel is not a car", detect_look("caramel drizzle").name != "tech")
check("spring is not a ring", detect_look("spring flowers").name == "general")
check("unknown -> general", detect_look("a red balloon").name == "general")
check("all looks have every block",
      all(l.camera and l.lighting and l.physics and l.audio for l in LOOKS.values()))

print("director: prompt format (Kling guide)")
lines = p1.model_prompt.split("\n")
check("blocks in guide order",
      [l.split(":")[0] for l in lines] == ["Scene", "Camera", "Lighting", "Physics", "Audio", "Locks"])
check("length stated in scene", "10-second" in lines[0])
check("locks forbid added text", "No added text" in p1.model_prompt)
check("no model name in summary", "kling" not in p1.client_summary.lower())
check("summary mentions shape", "vertical" in p1.client_summary)
cin = direct("whisky bottle", capability="cinema")
check("cinema widens the camera", cin.direction["camera"].startswith("wide establishing frame"))
check("unknown capability falls back", direct("x", capability="nope").provider == "kling")
long = direct("word " * 2000)
check("prompt stays under Kling's limit", len(long.model_prompt) <= MAX_PROMPT_CHARS)

print("director: audio")
quiet = direct("perfume bottle", audio=False)
check("audio off asks for silence", "Audio: silent video" in quiet.model_prompt)
check("audio off drops the chime", "chime" not in quiet.model_prompt)
check("audio on keeps the look's sound", "chime" in direct("perfume bottle").model_prompt)
check("audio changes the plan (so a new workflow id)", quiet != direct("perfume bottle"))

print("director: wan route (only when wan is public)")
WAN = frozenset({"wan", "kling", "cloudflare"})
w = direct("perfume bottle", seconds=30, aspect="9:16", providers=WAN)
check("wan default is standard 720p", (w.provider, w.resolution) == ("wan", "720p"))
h = direct("perfume bottle", quality="hd", providers=WAN)
check("hd only when chosen", h.resolution == "1080p")
check("preview is 480p", direct("x", quality="preview", providers=WAN).resolution == "480p")
check("director suggests hd for luxury, never applies it", w.suggest_hd and w.resolution == "720p")
check("no hd suggestion once hd is chosen", not h.suggest_hd)
raises("kling refuses hd instead of downgrading", lambda: direct("x", quality="hd"))
raises("unknown quality", lambda: direct("x", quality="4k", providers=WAN))
check("wan keeps 30 s", w.seconds == 30)
check("hd summary says HD", " HD " in h.client_summary)
check("wan off -> kling, 30 s snaps to 15",
      (direct("perfume bottle", seconds=30).provider, direct("perfume bottle", seconds=30).seconds) == ("kling", 15))
check("images ignore wan", direct("x", media="image", providers=WAN).provider == "cloudflare")
check("audio flag carried on the plan", direct("x", audio=False, providers=WAN).audio is False)

print("director: rejects")
raises("empty prompt", lambda: direct("   "))
raises("bad media", lambda: direct("x", media="audio"))
raises("bad aspect", lambda: direct("x", aspect="21:9"))

print(f"\n{PASS} passed, {FAIL} failed")
sys.exit(1 if FAIL else 0)
