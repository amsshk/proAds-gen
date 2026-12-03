# GENERATION_MODE: the injection switch

One environment variable selects real services or fakes, for both the
provider and storage together. Added for the Phase 2 verification run so
that nobody has to patch the tree locally and then report on a tree that
is not in git.

## Behaviour

| GENERATION_MODE | Provider | Storage |
|---|---|---|
| unset | real | real |
| `real` | real | real |
| `fake` | `fakes/client.py` | `fakes/s3.py`, writes under `FAKE_S3_ROOT` |
| anything else | **refused** — `runtime.ModeError` | refused |

Case and surrounding whitespace are ignored, so `FAKE` and ` fake ` work.
A typo such as `fakes` or `true` raises rather than resolving to real: a
misspelled request for fake mode must never spend money.

## Fail closed

`runtime.require_fake_ok()` never returns. If a fake cannot be
constructed in fake mode, the error propagates and the activity fails.
There is no path from "the fake is broken" to "use the real provider".

`store_output` accepts a `file://` source URL only in fake mode. In real
mode such a URL is refused, because a provider response that looked like
a local path would otherwise be a file-read primitive.

The two selections are driven by the same function, so a run cannot end
up with a fake provider writing into a real bucket.

## Scripting a run

    GENERATION_MODE=fake
    FAKE_PROVIDER_MODE=ok          # ok | timeout | reject | lost
    FAKE_PROVIDER_LIST_LAG=0       # rounds before find_by_external_id succeeds
    FAKE_PROVIDER_REJECTS_DUPLICATE=true
    FAKE_S3_ROOT=/tmp/fake-r2
    FAKE_S3_FAIL_UPLOADS=0         # fail the first N uploads, then succeed
    FAKE_S3_FAIL_HEADS=0

`timeout` accepts the task server-side and then loses the response, which
is the UNKNOWN path. `lost` never reaches the provider at all.

## What this does not prove

Fake mode proves the implementation behaves correctly against a simulated
provider and a local directory. It says nothing about live Kling, live
MiniMax or live R2. Keep those as separate evidence categories.
