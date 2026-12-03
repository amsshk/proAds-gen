"""Fake provider. No network, no spend. Scriptable failure modes."""
import uuid


class FakeProvider:
    def __init__(self, mode="ok", rejects_duplicate=True):
        self.mode = mode                      # ok|timeout|reject|duplicate|lost
        self.rejects_duplicate = rejects_duplicate
        self.tasks = {}                       # external_id -> task_id
        self.submit_calls = 0

    def submit(self, external_id):
        self.submit_calls += 1
        if self.mode == "reject":
            raise ProviderRejected("1026 sensitive content")
        if external_id in self.tasks and self.rejects_duplicate:
            raise DuplicateExternalId("400 code 1201 already exists")
        if self.mode == "timeout":
            # Accepted server-side, response lost in transit.
            self.tasks[external_id] = f"task_{uuid.uuid4().hex[:8]}"
            raise Timeout("read timeout after 100s")
        if self.mode == "lost":
            # Never reached the provider at all.
            raise Timeout("connect timeout")
        tid = f"task_{uuid.uuid4().hex[:8]}"
        self.tasks[external_id] = tid
        return tid

    def find_by_external_id(self, external_id):
        return self.tasks.get(external_id)


class ProviderRejected(Exception):
    pass


class DuplicateExternalId(Exception):
    pass


class Timeout(Exception):
    pass


class EventuallyConsistentProvider(FakeProvider):
    """Listing lags: find_by_external_id returns None for the first N calls."""

    def __init__(self, lag=2, **kw):
        super().__init__(**kw)
        self.lag = lag
        self.lookups = 0

    def find_by_external_id(self, external_id):
        self.lookups += 1
        if self.lookups <= self.lag:
            return None
        return self.tasks.get(external_id)
