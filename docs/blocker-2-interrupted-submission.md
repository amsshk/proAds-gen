# Blocker 2: interrupted submission

## The question

If the connection dies after Kling accepts a submission but before we
see the response, can the task still be found by `external_task_id`?

That is the case `activities.submit_generation` turns into
`SubmissionUncertain`, and the whole UNKNOWN path exists for it. The
workflow currently reconciles, and escalates to a human if
reconciliation comes up empty. This test says whether reconciliation
actually works against the live API, and how fast.

## Outcomes

| Result | Meaning | Action |
|---|---|---|
| Task found | An interrupted submission is recoverable | Confirm `RECONCILE_ROUNDS x RECONCILE_GAP` exceeds the time it took to appear |
| Not found | An accepted task is not queryable that soon, or was never accepted — and the API cannot distinguish the two | Keep escalating; this is why the workflow never resubmits on absence |

## Method

Submit with a read timeout far shorter than Kling needs to reply. The
request lands; the response never arrives. Then poll
`GET /tasks?external_task_ids=` and record whether the task appears and
after how long.

    KLING_API_TOKEN=... python3 scripts/kling_interrupt_probe.py --i-accept-the-charge

At most one generation. If the response arrives before the cut, the
script says so and the run is inconclusive as an interruption test —
lower `KLING_CUT_AFTER` and try again only if you want a true one.

Tunables: `KLING_CUT_AFTER` (default 0.4s), `KLING_POLL_SECONDS`
(default 180), `KLING_TEST_DURATION` (default 3).

## Why the timing matters

`workflows.py` reconciles `RECONCILE_ROUNDS` times with `RECONCILE_GAP`
between, so roughly 2 minutes today. If a real task takes longer than
that to become queryable, the workflow escalates jobs that would have
resolved themselves — stranding a customer's credits on a generation
that actually succeeded. The number this test produces is what those
constants should be set against.

## After the run

Check the resource pack's consumption. Exactly one generation should be
billed, or none if Kling never accepted the request.
