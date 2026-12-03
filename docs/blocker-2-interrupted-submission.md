# Blocker 2: interrupted submission — CLOSED

**Verified 2026-12-03 against the live API. An interrupted submission is
recoverable.**

    POST /text-to-video/kling-4.0-flash, read cut at 0.15s
    read timed out after 0.30s, before any response arrived
    -> exactly the failure submit_generation raises as SubmissionUncertain

    GET /tasks?external_task_ids=<id>
    -> found on the FIRST poll, 0.8s after submission
       id 957521156507699010, status submitted

So the request had already landed, and reconciliation resolved it. The
hold settles against the real task; no second generation is needed and
no credits are stranded.

With blocker 1, Kling 4.0 is safe on both counts: a resubmit with the
same id is refused, and a cut-off submission can be found again.

**One limit, stated plainly:** this is a single sample, not a worst
case. 0.8s was measured on an idle account. `RECONCILE_ROUNDS x
RECONCILE_GAP` is about two minutes, which is a wide margin over it, but
it is not proof of behaviour under heavy load.

---

## Original brief

## The question

If the connection dies after Kling accepts a submission but before we
see the response, can the task still be found by `external_task_id`?

That is the case `activities.submit_generation` turns into
`SubmissionUncertain`, and the whole UNKNOWN path exists for it. The
workflow currently reconciles, and escalates to a human if
reconciliation comes up empty. This test says whether reconciliation
actually works against the live API, and how fast.

## Measured so far (2026-12-03)

A **normal** submission is findable by `external_task_id` **0.9 seconds**
after submission, on the first poll. So the ~2 minute reconcile window in
`workflows.py` is ample for the ordinary case.

The interrupted case is still open. The first attempt used
`KLING_CUT_AFTER=0.4`, and Kling answered in about 0.48s including the
connection, so nothing was actually cut off. The default is now 0.15.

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

Tunables: `KLING_CUT_AFTER` (default 0.15s), `KLING_POLL_SECONDS`
(default 180), `KLING_TEST_DURATION` (default 3).

If the response beats the cut, the script reports query latency only and
makes no claim about the interrupted case — a cut request can behave
differently, because Kling may still be creating the task when the
connection drops.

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
