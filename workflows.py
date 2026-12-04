"""Durable generation workflow.

The only place money logic lives. Six invariants, each marked where enforced:

  1. submit_generation NEVER auto-retries.                    SUBMIT_NO_RETRY
  2. An uncertain submission is UNKNOWN, never FAILED.        self._unknown
  3. Held credits are NEVER released while UNKNOWN.           refund gate
  4. Resubmission requires authoritative evidence of
     non-acceptance. "Not found" is not evidence.             _acquire_task
  5. If acceptance cannot be established, escalate.           _escalate
  6. One attempt never yields two billable generations
     without a fresh authorization.                   DB: authorize_attempt
                                                      + EXCLUDE constraint

Determinism: all identifiers come from the workflow, never an activity.
"""
import asyncio
from datetime import timedelta
from enum import Enum

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError, ApplicationError

with workflow.unsafe.imports_passed_through():
    from models import GenerateRequest, GenerateResult
    from activities import (
        HoldResult,
        ReconcileOutcome,
        SubmitOutcome,
        authorize_attempt,
        escalate_unknown,
        hold_credits,
        poll_provider,
        reconcile_submission,
        record_attempt,
        refund_hold,
        settle_hold,
        store_output,
        submit_generation,
    )


class ProviderCapability(str, Enum):
    """What the provider lets us PROVE about a submission."""

    # Rejects a duplicate external id, so resubmitting the same id is itself
    # an authoritative acceptance probe.
    REJECTS_DUPLICATE_ID = "rejects_duplicate_id"
    # Query only. Absence of a task never proves non-acceptance.
    QUERY_ONLY = "query_only"
    # Synchronous, no job id, nothing queryable afterwards. A lost
    # response can NEVER be resolved, so an uncertain submission goes
    # straight to escalation: there is no probe and no poll to try, and
    # a retry would turn a possible charge into a certain double charge.
    NO_RECONCILE = "no_reconcile"


# Kling: VERIFIED against the live API on 2026-12-03 (blocker 1 closed).
# Submitting the same external_task_id twice to
# POST /text-to-video/kling-4.0-flash was rejected with HTTP 400, code
# 1201, "External_task_id ... already exists", and a lookup by external id
# returned exactly one task. So a duplicate cannot create a second paid
# generation, and a resubmit after an uncertain timeout is a safe
# acceptance probe. Evidence: docs/blocker-1-kling-duplicate.md.
#
# This was verified on the 4.0 endpoint. If Kling is ever run on a legacy
# model (v1 to v3, which take model_name instead of a versioned path),
# re-verify there before assuming the same rule holds.
PROVIDER_CAPABILITY: dict[str, ProviderCapability] = {
    "kling": ProviderCapability.REJECTS_DUPLICATE_ID,
    "minimax": ProviderCapability.QUERY_ONLY,
    "seedance": ProviderCapability.QUERY_ONLY,
    "seedance_flash": ProviderCapability.QUERY_ONLY,
    # Wan 3.0 direct (Alibaba Model Studio): task id to poll, but no
    # idempotency key and no lookup by our id. See WanClient.
    "wan": ProviderCapability.QUERY_ONLY,
    "grok": ProviderCapability.QUERY_ONLY,
    # Cloudflare Workers AI returns the image in the POST response. No
    # task id, no external id, no history endpoint. See CloudflareClient.
    "cloudflare": ProviderCapability.NO_RECONCILE,
    "nano_banana": ProviderCapability.NO_RECONCILE,
}

# What each provider actually offers. Kling's floor is 720p -- there is no
# 480p tier, so quoting one would price a product the provider cannot make.
# Kling 4.0 Flash is 720p only; 4.0 adds 1080p in pro mode. The entry
# below is for the model KLING_MODEL selects in providers.py -- keep the
# two in step, or the workflow will quote a tier the provider refuses.
PROVIDER_RESOLUTIONS: dict[str, tuple[str, ...]] = {
    "kling": ("720p",),
    "minimax": ("720p", "1080p"),
    "seedance": ("480p", "720p", "1080p"),
    "seedance_flash": ("480p", "720p"),
    "wan": ("480p", "720p", "1080p"),
    "grok": ("480p", "720p", "1080p"),
    # Images are sized in pixels, not tiers; "1024" is the label the UI
    # shows and the only value quote_credits prices for this provider.
    "cloudflare": ("1024",),
    "nano_banana": ("1024",),
}

# Wan is priced from its own cost, not the shared curve below. Alibaba
# (Singapore) charges per output second: 480P $0.05, 720P $0.10, 1080P
# $0.20 (wan3.0-video, model page, read 2026-12-04). Customer price is
# cost x 1.6 (the agreed markup), at 1 credit = $0.01:
# 480p 8, 720p 16, 1080p 32 credits per second.
PER_SECOND_CREDITS: dict[str, dict[str, int]] = {
    "wan": {"480p": 8, "720p": 16, "1080p": 32},
    # xAI 1.5 costs 8/14/25 cents per second. Round the 1.6x rate
    # up to whole credits. Image inputs add two credits per request.
    "grok": {"480p": 13, "720p": 23, "1080p": 40},
    # BytePlus no-video-input examples at 16:9. Keep this estimate
    # separate from the rate for video references, edits and extensions.
    "seedance": {"480p": 17, "720p": 37, "1080p": 91},
    # $0.34 / $0.76 per 5s at 480p / 720p, multiplied by 1.6 and rounded up.
    "seedance_flash": {"480p": 11, "720p": 25},
}

# Longest clip each provider makes. Wan goes to 30 s; the rest stay on
# the 3-15 s range quote_credits has always priced.
MAX_SECONDS: dict[str, int] = {"wan": 30, "seedance": 30, "seedance_flash": 30}
DEFAULT_MAX_SECONDS = 15

# 720p is the baseline, priced at 1.0.
RESOLUTION_MULTIPLIER: dict[str, float] = {
    "720p": 1.0,
    "1080p": 1.7,
}

BASE_CREDITS_PER_5S = 45     # 720p, 5s of video

# An image is not a short video. FLUX schnell runs in a couple of seconds
# on Cloudflare's free allowance, so pricing it off the video curve would
# charge a customer 45 credits for something that costs us almost
# nothing. Images are priced flat, per image.
IMAGE_CREDITS = 2

# Providers that generate stills. Used for pricing and for the duration
# check: seconds is meaningless here and must not be billed for.
IMAGE_PROVIDER_CREDITS = {"cloudflare": IMAGE_CREDITS, "nano_banana": 7}

MAX_PROBE_ATTEMPTS = 2       # only meaningful for REJECTS_DUPLICATE_ID
# Measured 2026-12-03: a Kling task was findable by external id 0.8s
# after submission, including after a genuinely interrupted POST. Five
# rounds 30s apart is ~2 minutes, a wide margin over that. One sample on
# an idle account, so the margin is deliberate rather than tuned.
RECONCILE_ROUNDS = 5
RECONCILE_GAP = timedelta(seconds=30)


def _is_definitive(err: BaseException) -> bool:
    """True when the provider gave a final answer, false when the outcome
    is unknown.

    A definitive failure means the submission certainly did not create a
    billable generation, so the hold must be released. An uncertain one
    means it might have, so the hold must stay. Getting this backwards
    either strands a customer's credits or refunds work we paid for, so
    the distinction is made on the error type rather than inferred.
    """
    seen = 0
    cur: BaseException | None = err
    while cur is not None and seen < 10:
        seen += 1
        etype = getattr(cur, "type", None)
        if etype in NON_RETRYABLE:
            return True
        cur = getattr(cur, "cause", None) or cur.__cause__
    return False


NON_RETRYABLE = ["InsufficientCredits", "ProviderRejected", "ContentPolicy"]

STANDARD_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=2),
    backoff_coefficient=2.0,
    maximum_interval=timedelta(seconds=60),
    maximum_attempts=5,
    non_retryable_error_types=NON_RETRYABLE,
)

# INVARIANT 1. Do not relax this. A retried POST is a duplicate charge.
SUBMIT_NO_RETRY = RetryPolicy(maximum_attempts=1)

RECONCILE_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=10),
    backoff_coefficient=2.0,
    maximum_interval=timedelta(minutes=2),
    maximum_attempts=6,
)


@workflow.defn
class GenerateVideoWorkflow:
    def __init__(self) -> None:
        self._stage = "queued"
        self._pct = 0
        self._unknown = False

    @workflow.query
    def status(self) -> dict:
        """The studio UI polls this. No status table needed."""
        return {"stage": self._stage, "pct": self._pct, "unknown": self._unknown}

    @workflow.run
    async def run(self, req: GenerateRequest) -> GenerateResult:
        idem_key = workflow.info().workflow_id
        if req.provider not in PROVIDER_CAPABILITY:
            raise ApplicationError(
                f"UnknownProvider: {req.provider}",
                type="UnknownProvider", non_retryable=True,
            )
        capability = PROVIDER_CAPABILITY[req.provider]

        quoted = quote_credits(req.provider, req.seconds, req.resolution,
                               has_image=bool(req.image_url))
        reserve = int(quoted * 1.2)          # the "max credits" shown in the UI

        self._stage = "reserving"
        hold: HoldResult = await workflow.execute_activity(
            hold_credits,
            args=[req.user_id, reserve, idem_key, req.provider, quoted],
            start_to_close_timeout=timedelta(seconds=30),
            retry_policy=STANDARD_RETRY,
        )

        charged = 0
        try:
            provider_job_id = await self._acquire_task(req, idem_key, capability)

            self._stage = "rendering"
            output_url = await workflow.execute_activity(
                poll_provider,
                args=[req.provider, provider_job_id],
                start_to_close_timeout=timedelta(minutes=20),
                heartbeat_timeout=timedelta(seconds=45),
                retry_policy=RetryPolicy(
                    initial_interval=timedelta(seconds=5),
                    maximum_attempts=3,
                    non_retryable_error_types=NON_RETRYABLE,
                ),
            )
            self._pct = 85

            self._stage = "storing"
            asset_url = await workflow.execute_activity(
                store_output,
                args=[req.user_id, idem_key, output_url],
                start_to_close_timeout=timedelta(minutes=10),
                retry_policy=STANDARD_RETRY,
            )
            self._pct = 95

            # The customer pays only now, and only the quote. The reserve
            # above it is released.
            self._stage = "settling"
            charged = await workflow.execute_activity(
                settle_hold,
                args=[hold.hold_id, quoted, idem_key],
                start_to_close_timeout=timedelta(seconds=30),
                retry_policy=STANDARD_RETRY,
            )

            self._stage = "done"
            self._pct = 100
            return GenerateResult(asset_url, charged, provider_job_id)

        except (ActivityError, ApplicationError):
            # INVARIANT 3. UNKNOWN keeps the hold. Only a definitively
            # unsubmitted or definitively failed job releases credits.
            if charged == 0 and not self._unknown:
                await workflow.execute_activity(
                    refund_hold,
                    args=[hold.hold_id, idem_key],
                    start_to_close_timeout=timedelta(seconds=30),
                    retry_policy=RetryPolicy(maximum_attempts=10),
                )
            self._stage = "unknown" if self._unknown else "failed"
            raise

    # ------------------------------------------------------------------
    # Submission + reconciliation. The entire financial-safety surface.
    # ------------------------------------------------------------------
    async def _acquire_task(
        self, req: GenerateRequest, idem_key: str, capability: ProviderCapability
    ) -> str:
        seq = 0
        evidence: str | None = None

        while True:
            seq += 1

            # INVARIANT 6. Mint the authorization that permits exactly one
            # billable call. seq > 1 carries evidence or the DB rejects it.
            authorization_id = await workflow.execute_activity(
                authorize_attempt,
                args=[idem_key, seq, "workflow_attempt", evidence, None],
                start_to_close_timeout=timedelta(seconds=15),
                retry_policy=STANDARD_RETRY,
            )

            self._stage = "submitting"
            self._pct = 5

            # Durable evidence committed before the paid call.
            submission_id = await workflow.execute_activity(
                record_attempt,
                args=[idem_key, authorization_id, idem_key],
                start_to_close_timeout=timedelta(seconds=15),
                retry_policy=STANDARD_RETRY,
            )

            try:
                out: SubmitOutcome = await workflow.execute_activity(
                    submit_generation,
                    args=[req, idem_key, submission_id],
                    start_to_close_timeout=timedelta(seconds=120),
                    retry_policy=SUBMIT_NO_RETRY,       # INVARIANT 1
                )
            except (ActivityError, ApplicationError) as e:
                if _is_definitive(e):
                    # The provider refused outright: no generation exists,
                    # nothing was charged, so this is an ordinary failure
                    # and run() releases the hold. Marking it unknown here
                    # would strand the customer's credits.
                    self._stage = "failed"
                    raise

                # Otherwise the POST may or may not have landed.
                self._unknown = True                     # INVARIANT 2
                self._stage = "unknown"

                # NO_RECONCILE: there is no job id, no external id and no
                # history endpoint, so reconciliation cannot ever answer.
                # Running it anyway would hold the customer for five
                # rounds and still escalate, so escalate now. The hold
                # stays -- INVARIANT 3 -- because the charge may be real.
                if capability is ProviderCapability.NO_RECONCILE:
                    await self._escalate(req, idem_key, "unresolvable_sync_provider")

                found = await self._reconcile(req, idem_key)
                if found.provider_job_id:
                    self._unknown = False
                    return found.provider_job_id

                # INVARIANT 4. "Not found" is not proof of non-acceptance.
                # Only a provider that rejects duplicate ids gives us a safe
                # probe, and only once.
                if (
                    capability is ProviderCapability.REJECTS_DUPLICATE_ID
                    and seq < MAX_PROBE_ATTEMPTS
                ):
                    evidence = "probe: prior submission unresolved; duplicate-id probe authorized"
                    continue

                await self._escalate(req, idem_key, "submission_unresolved")

            if out.duplicate_rejected:
                # The provider refused the external id as already existing.
                # That IS authoritative proof of a prior acceptance.
                found = await self._reconcile(req, idem_key)
                if found.provider_job_id:
                    self._unknown = False
                    return found.provider_job_id
                # It says the task exists but will not show it. Do not guess,
                # do not resubmit. A human resolves this.
                self._unknown = True
                await self._escalate(req, idem_key, "duplicate_rejected_but_not_queryable")

            return out.provider_job_id

    async def _reconcile(self, req: GenerateRequest, idem_key: str) -> ReconcileOutcome:
        """Bounded rounds, spaced out so an eventually-consistent listing settles."""
        last = ReconcileOutcome(provider_job_id=None)
        for i in range(RECONCILE_ROUNDS):
            last = await workflow.execute_activity(
                reconcile_submission,
                args=[req.provider, idem_key, req.user_id],
                start_to_close_timeout=timedelta(seconds=60),
                retry_policy=RECONCILE_RETRY,
            )
            if last.provider_job_id:
                return last
            if i < RECONCILE_ROUNDS - 1:
                await asyncio.sleep(RECONCILE_GAP.total_seconds())
        return last

    async def _escalate(self, req: GenerateRequest, idem_key: str, reason: str):
        """Terminal UNKNOWN. The hold stays held. A human resolves it."""
        self._unknown = True
        self._stage = "unknown"
        await workflow.execute_activity(
            escalate_unknown,
            args=[idem_key, req.user_id, req.provider, reason],
            start_to_close_timeout=timedelta(seconds=30),
            retry_policy=RetryPolicy(maximum_attempts=10),
        )
        raise ApplicationError(
            f"SubmissionUnknown: {reason}",
            type="SubmissionUnknown",
            non_retryable=True,
        )


def quote_credits(provider: str, seconds: int, resolution: str, *, has_image: bool = False) -> int:
    """Pure. Safe to call inside the workflow.

    Raises rather than guessing when the provider does not offer the
    requested resolution. A quote for a tier that cannot be generated is
    worse than a refusal: the customer is charged for a hold against work
    the provider will reject.
    """
    allowed = PROVIDER_RESOLUTIONS.get(provider)
    if allowed is None:
        raise ApplicationError(
            f"UnknownProvider: {provider}", type="UnknownProvider",
            non_retryable=True,
        )
    if resolution not in allowed:
        raise ApplicationError(
            f"UnsupportedResolution: {provider} offers "
            f"{', '.join(allowed)}, not {resolution}",
            type="UnsupportedResolution", non_retryable=True,
        )
    # Images have no duration. Running them through the video curve
    # would bill a customer 45 credits for a two-second FLUX call, and
    # rejecting them on the 3-15s check would make images unbuyable.
    if provider in IMAGE_PROVIDER_CREDITS:
        return IMAGE_PROVIDER_CREDITS[provider]

    top = MAX_SECONDS.get(provider, DEFAULT_MAX_SECONDS)
    if seconds < 3 or seconds > top:
        raise ApplicationError(
            f"UnsupportedDuration: {seconds}s is outside 3-{top}s",
            type="UnsupportedDuration", non_retryable=True,
        )
    if provider in PER_SECOND_CREDITS:
        return seconds * PER_SECOND_CREDITS[provider][resolution] + (
            2 if provider == "grok" and has_image else 0
        )
    return max(1, round((seconds / 5) * BASE_CREDITS_PER_5S
                        * RESOLUTION_MULTIPLIER[resolution]))
