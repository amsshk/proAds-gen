import asyncio
import os

from temporalio.client import Client
from temporalio.worker import Worker

import activities
from workflows import GenerateVideoWorkflow

TASK_QUEUE = "generation"


async def main() -> None:
    client = await Client.connect(
        os.environ.get("TEMPORAL_ADDRESS", "localhost:7233"),
        namespace=os.environ.get("TEMPORAL_NAMESPACE", "default"),
    )
    worker = Worker(
        client,
        task_queue=TASK_QUEUE,
        workflows=[GenerateVideoWorkflow],
        activities=[
            activities.hold_credits,
            activities.settle_hold,
            activities.refund_hold,
            activities.authorize_attempt,
            activities.record_attempt,
            activities.submit_generation,
            activities.reconcile_submission,
            activities.escalate_unknown,
            activities.poll_provider,
            activities.store_output,
        ],
        max_concurrent_activities=20,
    )
    await worker.run()


if __name__ == "__main__":
    asyncio.run(main())
