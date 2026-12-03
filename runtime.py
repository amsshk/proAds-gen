"""The one switch that chooses real services or fakes.

Rules this module enforces, and the reasons they are enforced here rather
than at each call site:

  * Default is real. An unset GENERATION_MODE behaves exactly as before
    this module existed.
  * Fake mode never silently falls back. If a fake cannot be constructed,
    the error propagates; it is never replaced by a real client.
  * Real mode never silently falls back either. There is no path from a
    missing credential to a fake that quietly produces nothing.
  * One switch covers both the provider and storage, so a run cannot end
    up with a fake provider writing to a real bucket.

Set GENERATION_MODE=fake for a verification run. Anything else, including
unset, means real.
"""
import os

REAL = "real"
FAKE = "fake"


class ModeError(RuntimeError):
    """Fake mode was requested and could not be honoured. Fail closed."""


def mode() -> str:
    raw = (os.environ.get("GENERATION_MODE") or REAL).strip().lower()
    if raw not in (REAL, FAKE):
        # An unrecognised value is not a reason to guess. A typo such as
        # GENERATION_MODE=fakes must not quietly run against real services.
        raise ModeError(
            f"GENERATION_MODE must be 'real' or 'fake', got {raw!r}"
        )
    return raw


def is_fake() -> bool:
    return mode() == FAKE


def require_fake_ok(what: str, exc: Exception) -> None:
    """Called when a fake fails to initialise. Never returns normally."""
    raise ModeError(
        f"GENERATION_MODE=fake but the fake {what} could not be "
        f"initialised: {exc}. Refusing to fall back to the real service."
    ) from exc
