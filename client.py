"""How the API layer starts a generation and reads its status.

The workflow id IS the idempotency key, so it must be derived from the
customer's request, never generated per call. A uuid4 here would let a
double-clicked Generate button start two workflows -- two holds, two
billable generations -- and the database invariant would not catch it,
because they would be two different idem_keys.
"""
import hashlib
import json
import os

from temporalio.client import Client
from temporalio.common import WorkflowIDReusePolicy
from temporalio.service import RPCError, RPCStatusCode

# WorkflowAlreadyStartedError lives in temporalio.exceptions on the pinned
# 1.7.0 and is re-exported from temporalio.client on some later versions.
# Import from exceptions first so the pin works, and fall back so a
# deliberate bump does not break on this line.
try:
    from temporalio.exceptions import WorkflowAlreadyStartedError
except ImportError:                                   # pragma: no cover
    from temporalio.client import WorkflowAlreadyStartedError

from models import GenerateRequest
from workflows import GenerateVideoWorkflow

TASK_QUEUE = "generation"


async def connect() -> Client:
    return await Client.connect(
        os.environ.get("TEMPORAL_ADDRESS", "localhost:7233"),
        namespace=os.environ.get("TEMPORAL_NAMESPACE", "default"),
    )


MIN_TOKEN_LEN = 16


def _validate(req: GenerateRequest, request_token: str) -> None:
    """An empty or reused-looking token would collapse every request from
    one user into a single workflow id, or make every one distinct. Both
    break idempotency, so this is checked before anything is started."""
    if not request_token or len(request_token.strip()) < MIN_TOKEN_LEN:
        raise ValueError(
            f"request_token must be at least {MIN_TOKEN_LEN} characters; "
            "mint a uuid4 when the form renders and resend it unchanged"
        )
    if not req.user_id:
        raise ValueError("user_id is required")
    if not req.prompt or not req.prompt.strip():
        raise ValueError("prompt is required")


def derive_workflow_id(req: GenerateRequest, request_token: str) -> str:
    """Stable id for one customer intent.

    request_token is minted by the browser when the Generate form is rendered
    (a uuid in a hidden field) and resent unchanged on every submit of that
    form. A double click, a retried fetch, or a refresh-and-resubmit all
    carry the same token, so they all resolve to the same workflow.

    The request body is folded in so that editing the prompt and pressing
    Generate again is correctly a NEW generation, not a duplicate.
    """
    body = json.dumps(
        {
            "prompt": req.prompt,
            "provider": req.provider,
            "seconds": req.seconds,
            "resolution": req.resolution,
            "aspect": req.aspect,
            "audio": req.audio,
            "image_url": req.image_url,
        },
        sort_keys=True,
    )
    _validate(req, request_token)
    digest = hashlib.sha256(f"{request_token}|{body}".encode()).hexdigest()[:32]
    return f"gen-{req.user_id}-{digest}"


async def start_generation(client: Client, req: GenerateRequest, request_token: str) -> str:
    """Idempotent start. Returns the workflow id.

    A second call with the same token and body attaches to the running
    workflow instead of starting a second one.
    """
    _validate(req, request_token)
    workflow_id = derive_workflow_id(req, request_token)
    try:
        await client.start_workflow(
            GenerateVideoWorkflow.run,
            req,
            id=workflow_id,
            task_queue=TASK_QUEUE,
            # REJECT_DUPLICATE: the id may never be reused, even after the
            # first run finishes. Without this, a resubmit after completion
            # would start a second paid generation under the same id.
            id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
        )
    except WorkflowAlreadyStartedError:
        # Duplicate click. The first workflow owns this generation.
        # The SDK raises this, NOT an RPCError -- it is not an RPCError
        # subclass, so catching RPCError alone lets it escape to the caller.
        return workflow_id
    except RPCError as e:
        # Belt and braces: some paths surface the same condition as a raw
        # gRPC status instead.
        if e.status is RPCStatusCode.ALREADY_EXISTS:
            return workflow_id
        raise
    return workflow_id


async def get_status(client: Client, workflow_id: str) -> dict:
    handle = client.get_workflow_handle(workflow_id)
    return await handle.query(GenerateVideoWorkflow.status)
