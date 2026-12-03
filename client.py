"""How the API layer starts a generation and reads its status."""
import os
import uuid

from temporalio.client import Client

from workflows import GenerateRequest, GenerateVideoWorkflow

TASK_QUEUE = "generation"


async def connect() -> Client:
    return await Client.connect(
        os.environ.get("TEMPORAL_ADDRESS", "localhost:7233"),
        namespace=os.environ.get("TEMPORAL_NAMESPACE", "default"),
    )


async def start_generation(client: Client, req: GenerateRequest) -> str:
    """Returns the workflow id, which IS the idempotency key.

    Pass a caller-supplied id to make the whole generation idempotent at the
    API layer too: a duplicate POST from a double-clicked button then attaches
    to the running workflow instead of starting a second one.
    """
    workflow_id = f"gen-{req.user_id}-{uuid.uuid4()}"
    await client.start_workflow(
        GenerateVideoWorkflow.run,
        req,
        id=workflow_id,
        task_queue=TASK_QUEUE,
    )
    return workflow_id


async def get_status(client: Client, workflow_id: str) -> dict:
    handle = client.get_workflow_handle(workflow_id)
    return await handle.query(GenerateVideoWorkflow.status)
