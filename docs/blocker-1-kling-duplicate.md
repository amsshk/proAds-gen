# Blocker 1: Kling duplicate external_task_id — CLOSED

**Verified 2026-12-03 against the live API. Kling REJECTS a duplicate.**

    POST https://api-singapore.klingai.com/text-to-video/kling-4.0-flash
    submission 1  -> accepted, one task created
    submission 2  -> HTTP 400, code 1201,
                     "External_task_id ... already exists"
    GET /tasks?external_task_ids=<id>  -> exactly one task

So a resubmit with the same external id cannot create a second paid
generation. `PROVIDER_CAPABILITY["kling"]` is now
`REJECTS_DUPLICATE_ID`, and the duplicate-resubmit probe in
`workflows.py` is a safe acceptance test: rejected means the provider
already had it, accepted means it did not.

Verified on the 4.0 endpoint. If Kling is ever run on a legacy model
(v1-v3), re-verify there first.

## What took four attempts

Worth recording, because the same two traps apply to any Kling
integration:

1. **Host.** `api.klingai.com` is the old endpoint. It is now
   `api-singapore.klingai.com` for servers outside China.
2. **Two API shapes.** Kling's own docs: "The model version information
   located in the path is the new version, while the value set as the
   model_name parameter is the legacy version." The 4.0 family is the
   new design — version in the path, no `model_name` field at all.
   Sending `model_name: kling-v4` to a legacy endpoint returns 1203,
   which reads like "model unavailable" but actually means "wrong API".
3. **Response fields differ.** 4.0 returns `data.id` and `data.status`;
   the legacy endpoints return `data.task_id` and `data.task_status`.

---

## Original brief

## The question

Submitting the same `external_task_id` twice — is the second rejected, or
does it create a second billable generation?

## Why it decides the architecture

`workflows.py` has a `REJECTS_DUPLICATE_ID` path in which resubmitting
after an uncertain timeout is itself the acceptance probe: rejected means
the provider already had it, accepted means it did not. That is only safe
if Kling genuinely refuses duplicates.

Kling's own docs say only that `external_task_id` must be unique per
account and is queryable. Rejection-on-duplicate (HTTP 400, code 1201)
is third-party reported. Until this test confirms it, Kling ships as
`QUERY_ONLY` and the probe is not armed.

## Outcomes

| Second submission | Meaning | Action |
|---|---|---|
| Rejected — HTTP 4xx, **or HTTP 200 with a non-zero `code`** | The external id is a real uniqueness constraint | Set `PROVIDER_CAPABILITY["kling"] = REJECTS_DUPLICATE_ID` |
| Accepted — HTTP 200, `code` 0, new task_id | No deduplication; a resubmit double-charges | Kling stays `QUERY_ONLY` permanently |

Kling can return HTTP 200 with a non-zero `code` in the body for a
refusal. Judging by HTTP status alone would read that refusal as an
acceptance, which is exactly the mistake this probe exists to prevent,
so the script checks both.

## Credentials

Kling's official API issues an **Access Key** and a **Secret Key**, not a
ready-made bearer token. The caller signs a short-lived HS256 JWT from
them: `iss` is the access key, `exp` is 30 minutes out, signed with the
secret key. The script does this itself, with no extra dependency.

A reseller or gateway may hand out a signed token instead; pass
`KLING_API_TOKEN` and it is used as-is.

## Image mode (cheap)

Kling documents `external_task_id` uniqueness as per-ACCOUNT, not
per-endpoint, so the image endpoint answers the same question for a
fraction of the price:

    KLING_PROBE_MODE=image KLING_MODEL=<the image model on your account> \
        python3 scripts/kling_duplicate_probe.py --i-accept-the-charge

Strong evidence, not conclusive. Confirm on video before relying on
`REJECTS_DUPLICATE_ID` in production. Useful when the account holds an
image-only resource pack, which is what a Kling "flagship trial" pack
turned out to be.

## Running it

Keep the secret out of shell history by reading it with hidden input:

    cd /tmp/proads-verify && git pull
    read -rsp "Kling access key: " KLING_ACCESS_KEY && echo
    read -rsp "Kling secret key: " KLING_SECRET_KEY && echo
    export KLING_ACCESS_KEY KLING_SECRET_KEY
    python3 scripts/kling_duplicate_probe.py --i-accept-the-charge
    unset KLING_ACCESS_KEY KLING_SECRET_KEY

Refuses to run without the flag and credentials. Hard cap of two
submissions; the constant is not configurable by environment on purpose.

## Model and cost

Valid `model_name` values per Kling's text2video docs: `kling-v1`,
`kling-v1-6`, `kling-v2-master`, `kling-v2-1-master`, `kling-v2-5-turbo`,
`kling-v2-6`, `kling-v3`.

`kling-v1-6` is still listed but returned code 1203 (model unavailable to
the account) on a live attempt, so the script no longer defaults to it.

Default is `kling-v3` at 3 seconds, because only v3 accepts a duration
below 5 — v2 models are 5 or 10 only. At roughly $0.084 per second in
std mode that is about $0.25 a generation, so two is about $0.50. If the
duplicate is rejected, only one bills.

Override with `KLING_MODEL=kling-v2-6` if v3 is not on the account; the
script then requires a 5s duration and refuses an invalid combination
before sending anything.

720p is the floor in std mode. There is no 480p tier.

If the FIRST submission fails, the script stops and sends nothing more.
An inconclusive probe is better than a blind retry.

## Reporting

Paste the whole log. Do not summarise the second response: the exact HTTP
status and error code are the finding. Also report how many tasks the
external-id lookup returns — more than one means duplicates were created
even if the second submission looked like an error.
