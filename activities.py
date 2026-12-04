"""Activities: every side effect the workflow needs.

Two rules, without exception:

  1. Every activity may run more than once. Idempotent, keyed on idem_key
     (which is the Temporal workflow_id).
  2. Before any call that costs money, commit a durable record first, so a
     crash between the call and its response still leaves evidence to
     reconcile from.
"""
import asyncio
import os
import re
from dataclasses import dataclass

import asyncpg
import boto3
import httpx
from botocore.config import Config
from botocore.exceptions import ClientError
from temporalio import activity
from temporalio.exceptions import ApplicationError

import db
import runtime
from models import GenerateRequest
from providers import (
    DuplicateExternalId,
    IMAGE_EXTENSIONS,
    NanoBananaClient,
    ProviderRejected,
    client_for,
)

# An uncertain submission: the POST may or may not have reached the
# provider. The fake raises its own transport error, which must be treated
# identically or a fake run would not exercise the UNKNOWN path.
_UNCERTAIN: tuple[type[BaseException], ...] = (
    httpx.TimeoutException,
    httpx.TransportError,
    httpx.HTTPStatusError,
)
if runtime.is_fake():
    from fakes.client import FakeTransportError
    _UNCERTAIN = _UNCERTAIN + (FakeTransportError,)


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
    duplicate_rejected: bool = False


@dataclass
class ReconcileOutcome:
    provider_job_id: str | None
    evidence: str = ""


# --------------------------------------------------------------------------
# Credits
# --------------------------------------------------------------------------

@activity.defn
async def hold_credits(
    user_id: str, amount: int, idem_key: str, provider: str, quoted: int
) -> HoldResult:
    p = await db.pool()
    async with p.acquire() as conn:
        async with conn.transaction():
            # The generations row is the parent of every other row for this
            # request, so it must exist before the hold.
            await conn.execute(
                """
                INSERT INTO generations
                       (idem_key, user_id, provider, quoted_credits)
                VALUES ($1, $2::uuid, $3, $4)
                ON CONFLICT (idem_key) DO NOTHING
                """,
                idem_key, user_id, provider, quoted,
            )
            row = await conn.fetchrow(
                """
                INSERT INTO credit_holds (idem_key, user_id, amount)
                VALUES ($1, $2::uuid, $3)
                ON CONFLICT (idem_key) DO NOTHING
                RETURNING hold_id, amount
                """,
                idem_key, user_id, amount,
            )
            if row is None:
                # Replay: the hold already exists. Return it unchanged.
                row = await conn.fetchrow(
                    "SELECT hold_id, amount FROM credit_holds WHERE idem_key = $1",
                    idem_key,
                )
                return HoldResult(row["hold_id"], row["amount"])

            balance = await conn.fetchval(
                """
                SELECT balance FROM user_credits WHERE user_id = $1::uuid FOR UPDATE
                """,
                user_id,
            )
            held = await conn.fetchval(
                """
                SELECT coalesce(sum(amount), 0) FROM credit_holds
                 WHERE user_id = $1::uuid AND state = 'held'
                """,
                user_id,
            )
            if balance is None or balance < held:
                raise ApplicationError(
                    f"InsufficientCredits: need {amount}, available "
                    f"{(balance or 0) - (held - amount)}",
                    type="InsufficientCredits",
                    non_retryable=True,
                )
            return HoldResult(row["hold_id"], row["amount"])


@activity.defn
async def settle_hold(hold_id: int, amount: int, idem_key: str) -> int:
    p = await db.pool()
    async with p.acquire() as conn:
        async with conn.transaction():
            settled = await conn.fetchval(
                """
                UPDATE credit_holds
                   SET state = 'settled', settled_amount = $2
                 WHERE hold_id = $1 AND state = 'held'
                RETURNING settled_amount
                """,
                hold_id, amount,
            )
            if settled is None:
                # Already settled on a previous attempt. Report what stands.
                settled = await conn.fetchval(
                    "SELECT settled_amount FROM credit_holds WHERE hold_id = $1",
                    hold_id,
                )
                if settled is None:
                    raise ApplicationError(
                        f"hold {hold_id} is not settleable (released?)",
                        non_retryable=True,
                    )
                return settled

            # The ledger row is keyed on idem_key, so a replay cannot write
            # it twice. The balance decrement is guarded by the same row:
            # it only runs when this statement actually inserted.
            # Casts are load-bearing. In a SELECT list there is no target
            # column for Postgres to infer from, so an untyped -$2 fails
            # with AmbiguousFunctionError: operator is not unique: - unknown.
            wrote = await conn.fetchval(
                """
                INSERT INTO credit_ledger (idem_key, user_id, delta, reason)
                SELECT $1::text, user_id, -($2::int), 'generation'
                  FROM credit_holds WHERE hold_id = $3::bigint
                ON CONFLICT (idem_key) DO NOTHING
                RETURNING id
                """,
                idem_key, amount, hold_id,
            )
            if wrote is not None:
                await conn.execute(
                    """
                    UPDATE user_credits SET balance = balance - $2
                     WHERE user_id = (SELECT user_id FROM credit_holds
                                       WHERE hold_id = $1)
                    """,
                    hold_id, amount,
                )
            return settled


@activity.defn
async def refund_hold(hold_id: int, idem_key: str) -> None:
    p = await db.pool()
    async with p.acquire() as conn:
        await conn.execute(
            "UPDATE credit_holds SET state = 'released' "
            " WHERE hold_id = $1 AND state = 'held'",
            hold_id,
        )


# --------------------------------------------------------------------------
# Submission and reconciliation — the financial-safety surface
# --------------------------------------------------------------------------

@activity.defn
async def authorize_attempt(
    idem_key: str, seq: int, reason: str,
    evidence: str | None, authorized_by: str | None,
) -> int:
    p = await db.pool()
    async with p.acquire() as conn:
        try:
            row = await conn.fetchrow(
                """
                INSERT INTO attempt_authorizations
                       (idem_key, seq, reason, evidence, authorized_by)
                VALUES ($1, $2, $3, $4, $5)
                ON CONFLICT (idem_key, seq) DO NOTHING
                RETURNING id
                """,
                idem_key, seq, reason, evidence, authorized_by,
            )
        except asyncpg.CheckViolationError as e:
            # later_attempts_need_grounds: seq > 1 with no evidence and no
            # human. The invariant working as designed.
            raise ApplicationError(
                f"attempt {seq} refused: no evidence and no authorizer ({e})",
                type="UnauthorizedAttempt",
                non_retryable=True,
            )
        if row is not None:
            return row["id"]
        return await conn.fetchval(
            "SELECT id FROM attempt_authorizations "
            " WHERE idem_key = $1 AND seq = $2",
            idem_key, seq,
        )


@activity.defn
async def record_attempt(
    idem_key: str, authorization_id: int, external_task_id: str
) -> int:
    """Commit SUBMITTING before the paid call."""
    p = await db.pool()
    async with p.acquire() as conn:
        existing = await conn.fetchval(
            "SELECT id FROM provider_submissions "
            " WHERE authorization_id = $1 AND billable",
            authorization_id,
        )
        if existing is not None:
            # Replay of this same activity. Reuse the row; do NOT insert a
            # second billable submission against one authorization.
            return existing
        try:
            return await conn.fetchval(
                """
                INSERT INTO provider_submissions
                       (idem_key, authorization_id, external_task_id, state, billable)
                VALUES ($1, $2, $3, 'SUBMITTING', true)
                RETURNING id
                """,
                idem_key, authorization_id, external_task_id,
            )
        except asyncpg.ExclusionViolationError as e:
            # one_billable_per_authorization. Never retry past this.
            raise ApplicationError(
                f"second billable submission refused for authorization "
                f"{authorization_id}: {e}",
                type="DuplicateBillableSubmission",
                non_retryable=True,
            )


@activity.defn
async def submit_generation(
    req: GenerateRequest, idem_key: str, submission_id: int
) -> SubmitOutcome:
    """NEVER retried by Temporal. maximum_attempts=1."""
    try:
        client = client_for(req.provider)
        if isinstance(client, NanoBananaClient):
            provider_job_id = await _render_nano_banana(client, req, idem_key)
        else:
            provider_job_id = await client.submit(req, idem_key)
    except DuplicateExternalId as e:
        p = await db.pool()
        async with p.acquire() as conn:
            await conn.execute(
                "UPDATE provider_submissions SET state = 'UNKNOWN', billable = false "
                " WHERE id = $1",
                submission_id,
            )
        activity.logger.warning("duplicate external id rejected: %s", e)
        return SubmitOutcome(None, duplicate_rejected=True)
    except ProviderRejected as e:
        p = await db.pool()
        async with p.acquire() as conn:
            await conn.execute(
                "UPDATE provider_submissions SET state = 'FAILED', billable = false "
                " WHERE id = $1",
                submission_id,
            )
        raise ApplicationError(
            f"ProviderRejected: {e}", type="ProviderRejected", non_retryable=True
        )
    except _UNCERTAIN as e:
        # Uncertain. The POST may have landed. Leave the row SUBMITTING and
        # billable so reconciliation can find it; never mark it FAILED here.
        raise ApplicationError(f"SubmissionUncertain: {e}", type="SubmissionUncertain")

    p = await db.pool()
    async with p.acquire() as conn:
        await conn.execute(
            "UPDATE provider_submissions "
            "   SET provider_job_id = $2, state = 'SUBMITTED' WHERE id = $1",
            submission_id, provider_job_id,
        )
    return SubmitOutcome(provider_job_id)


@activity.defn
async def reconcile_submission(
    provider: str, idem_key: str, user_id: str
) -> ReconcileOutcome:
    """Ask the provider whether it ever accepted this submission."""
    # Our own record first — free, and authoritative if the id was persisted.
    p = await db.pool()
    async with p.acquire() as conn:
        known = await conn.fetchval(
            "SELECT provider_job_id FROM provider_submissions "
            " WHERE idem_key = $1 AND provider_job_id IS NOT NULL "
            " ORDER BY id DESC LIMIT 1",
            idem_key,
        )
    if known:
        return ReconcileOutcome(known, evidence="local provider_submissions row")

    client = client_for(provider)
    found = await client.find_by_external_id(idem_key)
    if found:
        async with p.acquire() as conn:
            await conn.execute(
                "UPDATE provider_submissions "
                "   SET provider_job_id = $2, state = 'SUBMITTED' "
                " WHERE idem_key = $1 AND provider_job_id IS NULL",
                idem_key, found,
            )
        return ReconcileOutcome(found, evidence=f"{provider} external id lookup")

    # Absence is NOT proof of non-acceptance. The workflow decides.
    return ReconcileOutcome(None)


@activity.defn
async def escalate_unknown(
    idem_key: str, user_id: str, provider: str, reason: str
) -> None:
    p = await db.pool()
    async with p.acquire() as conn:
        await conn.execute(
            "UPDATE generations SET state = 'UNKNOWN', escalated_at = now() "
            " WHERE idem_key = $1",
            idem_key,
        )
    activity.logger.error(
        "ESCALATE %s user=%s provider=%s reason=%s — credits stay held",
        idem_key, user_id, provider, reason,
    )
    hook = os.environ.get("OPS_ALERT_WEBHOOK")
    if hook:
        try:
            async with httpx.AsyncClient(timeout=10.0) as c:
                await c.post(hook, json={
                    "event": "generation_unknown",
                    "idem_key": idem_key,
                    "user_id": user_id,
                    "provider": provider,
                    "reason": reason,
                })
        except Exception:
            # The DB row is the source of truth; the view unknown_holds is
            # the queue. A failed alert must not fail the escalation.
            activity.logger.exception("ops alert failed for %s", idem_key)


# --------------------------------------------------------------------------
# Generation and storage
# --------------------------------------------------------------------------

@activity.defn
async def poll_provider(provider: str, provider_job_id: str) -> str:
    if provider == "nano_banana" and provider_job_id.startswith("nano-image:"):
        return provider_job_id
    client = client_for(provider)
    while True:
        activity.heartbeat(provider_job_id)
        try:
            st = await client.status(provider_job_id)
        except ProviderRejected as e:
            raise ApplicationError(
                f"ProviderRejected: {e}", type="ProviderRejected", non_retryable=True
            )
        if st.done and st.failed:
            raise ApplicationError(
                f"ProviderRejected: generation failed: {st.detail}",
                type="ProviderRejected",
                non_retryable=True,
            )
        if st.done:
            return st.output_url
        await asyncio.sleep(5)


async def _render_nano_banana(
    client: NanoBananaClient, req: GenerateRequest, idem_key: str
) -> str:
    bucket = os.environ.get("R2_BUCKET")
    public = os.environ.get("R2_PUBLIC_BASE", "").rstrip("/")
    if not bucket or not public:
        raise ProviderRejected("Image storage is unavailable")

    s3 = _r2()
    reference = None
    if req.image_url:
        prefix = f"{public}/{req.user_id}/"
        name = req.image_url.removeprefix(prefix)
        if not req.image_url.startswith(prefix) or not re.fullmatch(
                r"[A-Za-z0-9_-]{1,200}\.(?:png|jpe?g|webp)", name, re.I):
            raise ProviderRejected("Choose an image from your proGen library")

        def read_reference():
            try:
                result = s3.get_object(Bucket=bucket, Key=f"{req.user_id}/{name}")
            except ClientError as exc:
                if exc.response.get("Error", {}).get("Code") in {"NoSuchKey", "404"}:
                    raise ProviderRejected("That reference image does not exist") from exc
                raise
            with result["Body"] as body:
                mime = result.get("ContentType")
                size = result["ContentLength"]
                if mime not in IMAGE_EXTENSIONS or not 0 < size <= 8 * 1024 * 1024:
                    raise ProviderRejected("Choose a PNG, JPEG or WebP up to 8 MB")
                return mime, body.read()

        reference = await asyncio.to_thread(read_reference)

    mime, data = await client.render(req, reference)
    ext = IMAGE_EXTENSIONS[mime]
    key = f"{req.user_id}/{idem_key}.{ext}"
    # Save the image before returning to Temporal, so large images never
    # enter workflow history. A storage failure must never resubmit Google.
    await asyncio.to_thread(s3.put_object, Bucket=bucket, Key=key, Body=data, ContentType=mime)
    return f"nano-image:{ext}:{idem_key}"


def _r2():
    """Real R2 by default. GENERATION_MODE=fake selects the local fake.

    Fails closed in fake mode: a fake that cannot be constructed raises
    rather than falling through to a real bucket.
    """
    import runtime

    if runtime.is_fake():
        try:
            from fakes.s3 import client as fake_client
            return fake_client()
        except Exception as e:
            runtime.require_fake_ok("S3 client", e)

    return boto3.client(
        "s3",
        endpoint_url=os.environ["R2_ENDPOINT"],
        aws_access_key_id=os.environ["R2_ACCESS_KEY_ID"],
        aws_secret_access_key=os.environ["R2_SECRET_ACCESS_KEY"],
        config=Config(signature_version="s3v4", retries={"max_attempts": 3}),
    )


@activity.defn
async def store_output(user_id: str, idem_key: str, source_url: str) -> str:
    """Stream the provider's output into R2. Key is deterministic."""
    fake = runtime.is_fake()
    bucket = os.environ.get("R2_BUCKET") or ("fake-bucket" if fake else None)
    public = os.environ.get("R2_PUBLIC_BASE") or ("file:///tmp/fake-r2" if fake else None)
    if bucket is None or public is None:
        raise ApplicationError(
            "R2_BUCKET and R2_PUBLIC_BASE are required", non_retryable=True
        )
    if source_url.startswith("nano-image:"):
        _, ext, job = source_url.split(":", 2)
        if job != idem_key or ext not in IMAGE_EXTENSIONS.values():
            raise ApplicationError("Invalid stored image reference", non_retryable=True)
        key = f"{user_id}/{idem_key}.{ext}"
        await asyncio.to_thread(_r2().head_object, Bucket=bucket, Key=key)
        return f"{public.rstrip('/')}/{key}"
    key = f"{user_id}/{idem_key}.mp4"
    loop = asyncio.get_running_loop()
    r2 = _r2()

    # Already uploaded on an earlier attempt?
    def _head():
        try:
            r2.head_object(Bucket=bucket, Key=key)
            return True
        except Exception:
            return False

    if await loop.run_in_executor(None, _head):
        return f"{public.rstrip('/')}/{key}"

    tmp = f"/tmp/{idem_key}.mp4"
    # file:// is accepted ONLY in fake mode. In real mode a provider URL
    # that looked like a local path would be a file-read primitive.
    if fake and source_url.startswith("file://"):
        src = source_url[len("file://"):]
        if not os.path.exists(src):
            os.makedirs(os.path.dirname(src) or "/tmp", exist_ok=True)
            with open(src, "wb") as fh:
                fh.write(b"\x00" * 1024)      # stand-in payload
        with open(src, "rb") as a_, open(tmp, "wb") as b_:
            b_.write(a_.read())
    elif source_url.startswith("file://"):
        raise ApplicationError(
            "refusing a file:// output URL outside fake mode",
            type="ProviderRejected", non_retryable=True,
        )
    else:
        await _download(source_url, tmp)

    await loop.run_in_executor(
        None,
        lambda: r2.upload_file(
            tmp, bucket, key, ExtraArgs={"ContentType": "video/mp4"}
        ),
    )
    os.unlink(tmp)
    return f"{public.rstrip('/')}/{key}"


async def _download(source_url: str, tmp: str) -> None:
    async with httpx.AsyncClient(timeout=httpx.Timeout(600.0)) as c:
        async with c.stream("GET", source_url) as r:
            r.raise_for_status()
            with open(tmp, "wb") as fh:
                async for chunk in r.aiter_bytes(1 << 20):
                    fh.write(chunk)
                    activity.heartbeat(tmp)
