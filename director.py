"""The Director: turns what a customer typed into one exact generation job.

The customer never picks a model, a provider or a resolution. They write
one line, choose a length and a shape, and the Director decides the rest:
which provider, which resolution, and the model prompt itself, written in
the block format the provider's own guide recommends (scene, camera,
lighting, physics, audio, locks).

PURE AND DETERMINISTIC, on purpose. The workflow id is derived from the
request body (client.derive_workflow_id), and the Director's output is
part of that body. If the same customer input could produce two different
model prompts -- an LLM rewrite, a random style pick, a timestamp -- then
a double-clicked Generate button would produce two different workflow ids:
two holds and two billable generations. Same input in, same plan out,
always. Anything non-deterministic added later must key the workflow on
the customer's raw input instead, and must be reviewed against that rule.

Only providers the API exposes publicly appear here. Adding a provider to
the Director does not make it public; api.PUBLIC_PROVIDERS does.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

# What the customer may choose. 30 s only when Wan is public: Kling 4.0
# Flash runs 3-20 s and is priced to 15 s.
VIDEO_LENGTHS = (5, 10, 15)
WAN_LENGTHS = (5, 10, 15, 30)
ASPECTS = ("16:9", "9:16", "1:1")
CAPABILITIES = ("product", "cinema", "clone")

# Provider and resolution per medium. Wan 3.0 first when it is public:
# it is the cheapest 1080p we have and the only one that does 30 s.
# Otherwise Kling 4.0 Flash, which is 720p only. Images are Cloudflare
# FLUX schnell at the one size it is priced for.
WAN_ROUTE = ("wan", "720p")

# The customer picks the quality; the Director never upgrades it on its
# own, because HD doubles the price. Standard is the default.
QUALITIES = {"preview": "480p", "standard": "720p", "hd": "1080p"}
# Looks where HD is worth suggesting (the customer still decides).
HD_WORTHY = {"luxury", "fashion", "property"}
VIDEO_ROUTE = ("kling", "720p")
IMAGE_ROUTE = ("cloudflare", "1024")
MANUAL_MODELS = {
    "dreamina-seedance-2-5-260628": ("video", "seedance"),
    "dreamina-seedance-2-5-flash-261115": ("video", "seedance_flash"),
    "grok-imagine-video-1.5": ("video", "grok"),
    "gemini-nano-banana-2.1": ("image", "nano_banana"),
}

# Kling truncates past 2,500 characters. The customer's own words are
# capped well below that so the Director's blocks always survive.
MAX_PROMPT_CHARS = 2400
MAX_SCENE_CHARS = 1000

LOCKS = ("Keep the product's shape, colours, label and logo exactly as "
         "described. No added text, no subtitles, no watermarks, no extra "
         "people, no distortion.")


@dataclass(frozen=True)
class Look:
    name: str
    camera: str
    lighting: str
    physics: str
    audio: str
    summary: str          # shown to the customer, plain words


LOOKS: dict[str, Look] = {
    "luxury": Look(
        "luxury",
        camera="slow dolly in, ending on a macro of the label",
        lighting="warm backlight with a soft rim, deep black shadows, "
                 "gold and black palette",
        physics="slow drifting haze; glass and liquid catch the light",
        audio="soft ambient hum and one low chime; no music, no dialogue",
        summary="a slow, luxury feel",
    ),
    "fashion": Look(
        "fashion",
        camera="smooth orbit around the subject at eye level",
        lighting="single hard key light from above left, clean highlights "
                 "on metal and fabric",
        physics="fabric moves naturally; reflections slide across metal",
        audio="a soft whoosh as the camera turns; no music, no dialogue",
        summary="a clean, editorial look",
    ),
    "food": Look(
        "food",
        camera="slow push-in at table height",
        lighting="warm window light from the side, soft shadows",
        physics="steam rises slowly; liquid pours with real weight",
        audio="gentle cafe ambience and the sound of pouring; no music, "
              "no dialogue",
        summary="a warm, appetising feel",
    ),
    "property": Look(
        "property",
        camera="smooth gimbal glide forward, wide lens, straight vertical "
               "lines",
        lighting="golden-hour sunlight through the windows",
        physics="still air; curtains move slightly",
        audio="quiet room tone and faint birdsong; no music, no dialogue",
        summary="a calm, wide walkthrough",
    ),
    "tech": Look(
        "tech",
        camera="slow orbit with a light sweep across the surface",
        lighting="cool, minimal studio light with one sharp edge highlight",
        physics="the light sweep travels smoothly; nothing else moves",
        audio="a low electronic hum; no music, no dialogue",
        summary="a clean, modern look",
    ),
    "general": Look(
        "general",
        camera="slow dolly in",
        lighting="soft key light with a gentle rim, dark background",
        physics="natural, real-time motion",
        audio="subtle ambient sound; no music, no dialogue",
        summary="a polished, simple look",
    ),
}

# First match wins, so the order matters: "perfume bag" is perfume.
_INDUSTRY_WORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("luxury", ("perfume", "parfum", "fragrance", "oud", "bakhoor",
                "cologne", "skincare", "cosmetic", "serum", "cream",
                "lipstick", "makeup", "whisky", "whiskey", "cognac",
                "champagne", "luxury")),
    ("fashion", ("watch", "jewel", "jewelry", "jewellery", "ring", "necklace", "bracelet",
                 "earring", "handbag", "bag", "shoe", "sneaker", "dress",
                 "abaya", "kandura", "fashion", "outfit", "sunglasses",
                 "leather")),
    ("food", ("coffee", "cafe", "café", "burger", "pizza", "cake", "dish",
              "food", "drink", "juice", "tea", "dessert", "restaurant",
              "menu", "dates", "chocolate")),
    ("property", ("villa", "apartment", "room", "property", "hotel",
                  "real estate", "interior", "house", "home", "office",
                  "penthouse", "lobby")),
    ("tech", ("phone", "laptop", "headphone", "earbud", "speaker", "car",
              "gadget", "tech", "camera", "console", "tablet")),
)


def detect_look(text: str) -> Look:
    low = text.lower()
    for name, words in _INDUSTRY_WORDS:
        for w in words:
            # Whole words, plural allowed: "car" must not match "caramel".
            if re.search(r"\b" + re.escape(w) + r"(?:s|es)?\b", low):
                return LOOKS[name]
    return LOOKS["general"]


def snap_length(seconds: int, lengths: tuple[int, ...] = VIDEO_LENGTHS) -> int:
    """Nearest offered length; ties go to the shorter (cheaper) one."""
    return min(lengths, key=lambda s: (abs(s - seconds), s))


@dataclass(frozen=True)
class Plan:
    media: str                    # "video" | "image"
    provider: str
    resolution: str
    seconds: int                  # 0 for images
    aspect: str
    model_prompt: str
    look: str
    client_summary: str
    direction: dict = field(default_factory=dict)
    audio: bool = True
    quality: str = "standard"
    suggest_hd: bool = False


def _clean_scene(prompt: str) -> str:
    scene = " ".join(prompt.split())[:MAX_SCENE_CHARS].rstrip(" .")
    return scene[:1].upper() + scene[1:]


def _bottle_lighting(scene: str) -> str:
    description = scene.casefold()
    if re.search(r"\b(?:glossy black|black glass|dark glass)\b", description):
        return ("narrow rim lights outline the dark bottle, with a soft front fill "
                "to keep the label readable and reflections off the lettering")
    if re.search(r"\b(?:clear glass|transparent glass|clear bottle)\b", description):
        return ("soft side lighting brings out the glass edges, with gentle front "
                "fill to keep the label readable")
    return "soft lighting shaped around the bottle in the reference, with a readable label"


# Kling 4.0 Flash has no audio setting in its API (settings are only
# resolution, aspect_ratio and duration), so silence is asked for in the
# prompt. The model usually obeys but it is not a guarantee; strip the
# track after download if a customer must get a silent file.
SILENT = "silent video: no music, no sound effects, no dialogue"


def direct(prompt: str, *, media: str = "video", seconds: int = 5,
           aspect: str = "16:9", capability: str = "product",
           audio: bool = True, quality: str = "standard",
           has_reference_image: bool = False,
           model: str | None = None,
           providers: frozenset[str] = frozenset({"kling", "cloudflare"}),
           ) -> Plan:
    """Plan one job. Raises ValueError on input the API should reject."""
    if media not in ("video", "image"):
        raise ValueError("media must be video or image")
    if aspect not in ASPECTS:
        raise ValueError("unsupported aspect")
    if capability not in CAPABILITIES:
        capability = "product"
    scene = _clean_scene(prompt or "")
    if not scene:
        raise ValueError("prompt is required")

    look = detect_look(scene)

    manual = MANUAL_MODELS.get(model)
    if model is not None:
        if manual is None or manual[0] != media or manual[1] not in providers:
            raise ValueError("selected model is unavailable")

    if media == "image":
        provider, resolution = IMAGE_ROUTE
        if manual:
            provider = manual[1]
        if provider == "nano_banana" and has_reference_image:
            return Plan(
                "image", provider, resolution, 0, aspect,
                f"Edit the supplied image. {scene}. Preserve details the user did not ask to change.",
                look.name, "One edited image.", audio=False,
            )
        model_prompt = (
            f"{scene}. "
            f"Composition: subject centred, {aspect} frame, medium close-up. "
            f"Lighting: {look.lighting}. "
            "Style: high-end commercial product photography, sharp focus, "
            "85mm lens look, shallow depth of field. "
            "Exclude: added text, watermarks, warped labels, extra objects, "
            "distortion."
        )
        summary = f"One image with {look.summary}."
        return Plan("image", provider, resolution, 0, aspect,
                    model_prompt[:MAX_PROMPT_CHARS], look.name, summary,
                    {"lighting": look.lighting}, audio=False)

    if quality not in QUALITIES:
        raise ValueError("quality must be preview, standard or hd")
    if manual:
        provider = manual[1]
        if provider == "seedance_flash" and quality == "hd":
            raise ValueError("Seedance 2.5 Flash supports 480p and 720p")
        lengths = WAN_LENGTHS if provider in {"seedance", "seedance_flash"} else VIDEO_LENGTHS
        resolution = QUALITIES[quality]
    elif "wan" in providers:
        provider, lengths = "wan", WAN_LENGTHS
        resolution = QUALITIES[quality]
    else:
        # Kling 4.0 Flash makes 720p only. Refuse rather than quietly give
        # the customer a different quality from the one they chose.
        if quality != "standard":
            raise ValueError(f"{quality} quality is not available yet")
        (provider, resolution), lengths = VIDEO_ROUTE, VIDEO_LENGTHS
    secs = snap_length(int(seconds), lengths)
    camera = look.camera
    if capability == "cinema":
        camera = f"wide establishing frame, then {camera}; calm pacing"
    elif capability == "clone":
        # Kling 4.0 Flash text-to-video has no video reference yet, so the
        # move is described rather than copied. Revisit when a reference
        # route is live.
        camera = f"{camera}, matching the move the customer described"

    lighting = look.lighting
    locks = LOCKS
    reference = ""
    if has_reference_image and capability == "product":
        reference = "Use the supplied product photo as the first frame and visual reference. "
        locks = LOCKS.replace("exactly as described", "as shown in the reference image")
        if re.search(r"\b(?:perfume|parfum|fragrance|oud|cologne)s?\b", scene, re.I):
            lighting = _bottle_lighting(scene)

    # Kling's guide: scene first, then one camera move, lighting, physics,
    # audio, and the locks last. One main action, one move.
    model_prompt = "\n".join((
        f"Scene: {reference}{scene}. One continuous {secs}-second shot, real-time "
        "motion.",
        f"Camera: {camera}.",
        f"Lighting: {lighting}.",
        f"Physics: {look.physics}.",
        f"Audio: {look.audio if audio else SILENT}.",
        f"Locks: {locks}",
    ))
    shape = {"16:9": "wide", "9:16": "vertical", "1:1": "square"}[aspect]
    hd = {"1080p": " HD", "480p": " preview"}.get(resolution, "")
    summary = f"{secs}-second {shape}{hd} video with {look.summary}."
    return Plan("video", provider, resolution, secs, aspect,
                model_prompt[:MAX_PROMPT_CHARS], look.name, summary,
                {"camera": camera, "lighting": lighting,
                 "audio": look.audio if audio else SILENT}, audio=audio,
                quality=quality,
                suggest_hd=(quality == "standard" and provider == "wan"
                            and (look.name in HD_WORTHY or capability == "cinema")))
