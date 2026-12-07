"""Regression: a wrapper must not change how a recorded submit result decodes."""
import unittest
from unittest.mock import AsyncMock, patch

from temporalio.converter import DataConverter

from activities import SubmitOutcome
import workflows


class SubmitResultTests(unittest.IsolatedAsyncioTestCase):
    async def test_replays_recorded_receipt_with_untyped_submit_wrapper(self):
        outcome = SubmitOutcome(provider_job_id="fixture-provider-job")
        converter = DataConverter.default
        recorded = await converter.encode([outcome])
        calls = []

        async def wrapper(*args):
            raise AssertionError("replay must not call a provider")

        async def run_activity(fn, **kwargs):
            calls.append(fn)
            if fn is wrapper:
                self.assertIs(kwargs.get("result_type"), SubmitOutcome)
                self.assertEqual(kwargs["retry_policy"].maximum_attempts, 1)
                return (await converter.decode(recorded, [kwargs["result_type"]]))[0]
            return 1

        with (
            patch.object(workflows, "submit_generation", wrapper),
            patch.object(workflows.workflow, "execute_activity", new=AsyncMock(side_effect=run_activity)),
        ):
            result = await workflows.GenerateVideoWorkflow()._acquire_task(None, "fixture", None)
        self.assertEqual(result, "fixture-provider-job")
        self.assertEqual(calls.count(wrapper), 1)


if __name__ == "__main__":
    unittest.main()
