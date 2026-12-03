"""Activities: every side effect the workflow needs.

Two rules, without exception:

  1. Every activity may run more than once. Make it idempotent, keyed on
     idem_key (which is the Temporal workflow_id).
  2. Before any call that costs money, commit a durable record first, so a
     crash between the call and its response still leaves evidence to
     reconcile from.

All bodies are stubs. Implement against schema.sql.
"""
from dataclasses import dataclass

from temporalio import activity


# --------------------------------------------------------------------------
# Data passed between workflow and activities
# --------------------------------------------------------------------------

@dataclass
class HoldResult:
    hold_id: int
    amount: int


@dataclass
class SubmitOutcome:
    provider_job_id: str | None
    duplicate_rejected: bool = False   # provider refused the external id as existing


@dataclass
class ReconcileOutcome:
    provider_job_id: str | None
    evidence: str = ""                 # recorded on the authorization row


# --------------------------------------------------------------------------
# Credits
# --------------------------------------------------------------------------

@activity.defn
async def hold_credits(user_id: str, amount: int, idem_key: str) -> HoldResult:
    """Reserve `amount` credits. Idempotent on idem_key.

    INSERT INTO credit_holds (idem_key, user_id, amount)
    VALUES ($1, $2, $3)
    ON CONFLICT (idem_key) DO NOTHING
    RETURNING hold_id, amount;

    If no row returned, SELECT the existing hold and return it.
    If the balance is short, raise:
        ApplicationError("InsufficientCredits", non_retryable=True)
    """
    raise NotImplementedError


@activity.defn
async def settle_hold(hold_id: int, amount: int, idem_key: str) -> int:
    """Charge `amount` and release the rest of the hold. Returns credits charged.

    UPDATE credit_holds
       SET state = 'settled', settled_amount = $2
     WHERE hold_id = $1 AND state = 'held';
    -- no-op if already settled; re-read and return settled_amount

    Write the ledger row keyed on idem_key so a replay cannot double-charge.
    """
    raise NotImplementedError


@activity.defn
async def refund_hold(hold_id: int, idem_key: str) -> None:
    """Release a hold in full.

    UPDATE credit_holds SET state = 'released'
     WHERE hold_id = $1 AND state = 'held';

    Never called while the generation is UNKNOWN — the workflow gates this.
    """
    raise NotImplementedError


# --------------------------------------------------------------------------
# Submission and reconciliation — the financial-safety surface
# --------------------------------------------------------------------------

@activity.defn
async def authorize_attempt(
    idem_key: str, seq: int, reason: str, evidence: str | None, authorized_by: str | None
) -> int:
    """Mint the authorization that permits ONE billable provider call.

    INSERT INTO attempt_authorizations (idem_key, seq, reason, evidence, authorized_by)
    VALUES ($1, $2, $3, $4, $5)
    ON CONFLICT (idem_key, seq) DO NOTHING
    RETURNING id;

    seq = 1 is self-authorizing. seq > 1 requires evidence or authorized_by;
    the CHECK constraint rejects anything else. Returns authorization_id.
    """
    raise NotImplementedError


@activity.defn
async def record_attempt(idem_key: str, authorization_id: int, external_task_id: str) -> int:
    """Commit SUBMITTING before the paid call. Returns submission row id.

    INSERT INTO provider_submissions
        (idem_key, authorization_id, external_task_id, state, billable)
    VALUES ($1, $2, $3, 'SUBMITTING', true);

    The EXCLUDE constraint on (authorization_id) WHERE billable is what makes
    a second billable call against the same authorization impossible. If this
    raises a conflict, that is the invariant working — do not catch and retry.
    Must COMMIT before returning.
    """
    raise NotImplementedError


@activity.defn
async def submit_generation(req, idem_key: str, submission_id: int) -> SubmitOutcome:
    """Submit to the provider. NEVER retried by Temporal (maximum_attempts=1).

    external_task_id = idem_key

    kling:
        POST /v1/videos/... with options.external_task_id = idem_key
        On 400 / code 1201 "already exists" -> this is NOT an error. Return
        SubmitOutcome(None, duplicate_rejected=True): proof the task exists.
        VERIFY this behaviour on the live API before relying on it.

    minimax:
        POST /v1/video_generation. No idempotency key exists. A timeout here
        is genuinely ambiguous.

    On success:
        UPDATE provider_submissions
           SET provider_job_id = $1, state = 'SUBMITTED'
         WHERE id = $submission_id;
        COMMIT, then return.

    On timeout or connection reset: raise. Do not retry inside this activity.
    """
    raise NotImplementedError


@activity.defn
async def reconcile_submission(provider: str, idem_key: str, user_id: str) -> ReconcileOutcome:
    """Ask the provider whether it ever accepted this submission.

    kling:   GET tasks?external_task_ids={idem_key}
    minimax: list recent tasks (queryable ~7 days) and match against
             provider_submissions for this idem_key.

    Found   -> ReconcileOutcome(provider_job_id, evidence="<what proved it>")
    Absent  -> ReconcileOutcome(None)

    Absence is NOT proof of non-acceptance. Listings may be eventually
    consistent. The workflow decides what to do with a negative result.
    """
    raise NotImplementedError


@activity.defn
async def escalate_unknown(idem_key: str, user_id: str, provider: str, reason: str) -> None:
    """Terminal UNKNOWN. Credits stay held until a human resolves it.

    UPDATE generations SET state = 'UNKNOWN', escalated_at = now()
     WHERE idem_key = $1;

    Alert ops. No refund, no resubmission. The unknown_holds view is the queue.
    """
    raise NotImplementedError


# --------------------------------------------------------------------------
# Generation and storage
# --------------------------------------------------------------------------

@activity.defn
async def poll_provider(provider: str, provider_job_id: str) -> str:
    """Poll until the provider finishes. Returns its output URL.

    Heartbeat every loop so a stalled worker is detected and the activity is
    retried rather than the job resubmitted.

        while True:
            activity.heartbeat(provider_job_id)
            status = await client.get_status(provider_job_id)
            if status.done:   return status.output_url
            if status.failed: raise ApplicationError("ProviderRejected", non_retryable=True)
            await asyncio.sleep(5)
    """
    raise NotImplementedError


@activity.defn
async def store_output(user_id: str, idem_key: str, source_url: str) -> str:
    """Stream the provider's output into R2. Returns the asset URL.

    Key is deterministic: f"{user_id}/{idem_key}.mp4"
    Overwriting on retry is harmless because the key never changes.
    """
    raise NotImplementedError
