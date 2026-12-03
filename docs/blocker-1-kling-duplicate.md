# Blocker 1: Kling duplicate external_task_id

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
| Rejected (400/1201) | The external id is a real uniqueness constraint | Set `PROVIDER_CAPABILITY["kling"] = REJECTS_DUPLICATE_ID` |
| Accepted, new task_id | No deduplication; a resubmit double-charges | Kling stays `QUERY_ONLY` permanently |

## Running it

    KLING_API_TOKEN=... python3 scripts/kling_duplicate_probe.py --i-accept-the-charge

Refuses to run without the flag and the token. Hard cap of two
submissions; the constant is not configurable by environment on purpose.

Cheapest settings: 720p standard mode, 5s, text-to-video, no image. Cost
is roughly $0.19 to $0.42 per generation depending on the model the
account has. Worst case two generations bill — under $1. If the duplicate
is rejected, only one bills, which is the hoped-for result.

If the FIRST submission fails, the script stops and sends nothing more.
An inconclusive probe is better than a blind retry.

## Reporting

Paste the whole log. Do not summarise the second response: the exact HTTP
status and error code are the finding. Also report how many tasks the
external-id lookup returns — more than one means duplicates were created
even if the second submission looked like an error.
