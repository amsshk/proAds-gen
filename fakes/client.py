"""Fake provider client with the same interface as KlingClient.

Wraps fakes.provider.FakeProvider and translates its exceptions into the
ones providers.py defines, so activities.py cannot tell the difference.
Imports providers at module scope; providers imports this module only
inside client_for(), so there is no cycle.
"""
import os

from providers import DuplicateExternalId, ProviderRejected, TaskStatus

from .provider import DuplicateExternalId as _FakeDup
from .provider import EventuallyConsistentProvider, FakeProvider
from .provider import ProviderRejected as _FakeRejected
from .provider import Timeout as _FakeTimeout


class FakeTransportError(Exception):
    """Stands in for httpx.TimeoutException: an uncertain submission."""


class FakeProviderClient:
    """mode and lag come from the environment so a verification run can
    script the provider without editing code."""

    def __init__(self, provider: str):
        self.provider = provider
        mode = os.environ.get("FAKE_PROVIDER_MODE", "ok")
        lag = int(os.environ.get("FAKE_PROVIDER_LIST_LAG", "0"))
        rejects_dup = os.environ.get(
            "FAKE_PROVIDER_REJECTS_DUPLICATE", "true"
        ).lower() in ("1", "true", "yes")
        if lag:
            self._p = EventuallyConsistentProvider(
                lag=lag, mode=mode, rejects_duplicate=rejects_dup
            )
        else:
            self._p = FakeProvider(mode=mode, rejects_duplicate=rejects_dup)
        self._outputs: dict[str, str] = {}

    async def submit(self, req, external_task_id: str) -> str:  # noqa: ANN001
        try:
            job_id = self._p.submit(external_task_id)
        except _FakeDup as e:
            raise DuplicateExternalId(str(e)) from e
        except _FakeRejected as e:
            raise ProviderRejected(str(e)) from e
        except _FakeTimeout as e:
            # Uncertain submission. activities.submit_generation catches
            # httpx transport errors; this must land in the same branch.
            raise FakeTransportError(str(e)) from e
        self._outputs[job_id] = _sample_video()
        return job_id

    async def status(self, provider_job_id: str) -> TaskStatus:
        if provider_job_id not in self._outputs:
            # Recovered through reconciliation; we never saw the submit.
            self._outputs[provider_job_id] = _sample_video()
        if os.environ.get("FAKE_PROVIDER_FAILS_DURING_RENDER") == "1":
            return TaskStatus(True, True, detail="scripted render failure")
        return TaskStatus(True, False, self._outputs[provider_job_id])

    async def find_by_external_id(self, external_task_id: str) -> str | None:
        return self._p.find_by_external_id(external_task_id)


def _sample_video() -> str:
    """A local file URL, so store_output never reaches the network."""
    return os.environ.get("FAKE_PROVIDER_OUTPUT", "file:///tmp/fake-output.mp4")
