"""Provider clients. Submit, poll, and reconcile by external task id.

Every submit passes external_task_id = idem_key. Kling is documented to
require uniqueness per account; whether a duplicate is rejected or silently
creates a second task is the open question blocker 1 answers.
"""
import os
from dataclasses import dataclass

import httpx

from models import GenerateRequest

SUBMIT_TIMEOUT = httpx.Timeout(connect=10.0, read=100.0, write=30.0, pool=10.0)
POLL_TIMEOUT = httpx.Timeout(30.0)


class ProviderRejected(Exception):
    """The provider refused the request outright. Not retryable."""


class DuplicateExternalId(Exception):
    """The provider refused the external id as already existing.

    Authoritative proof that a prior submission was accepted.
    """


@dataclass
class TaskStatus:
    done: bool
    failed: bool
    output_url: str | None = None
    detail: str = ""


class KlingClient:
    """api.klingai.com. Resolution floor is 720p; there is no 480p."""

    BASE = os.environ.get("KLING_BASE_URL", "https://api.klingai.com")

    def __init__(self) -> None:
        self._token = os.environ["KLING_API_TOKEN"]

    def _headers(self) -> dict:
        return {
            "Authorization": f"Bearer {self._token}",
            "Content-Type": "application/json",
        }

    async def submit(self, req: GenerateRequest, external_task_id: str) -> str:
        body = {
            "model_name": os.environ.get("KLING_MODEL", "kling-v1-6"),
            "prompt": req.prompt,
            "duration": str(req.seconds),
            "aspect_ratio": req.aspect,
            "mode": "std",
            "options": {"external_task_id": external_task_id},
        }
        if req.image_url:
            body["image"] = req.image_url

        async with httpx.AsyncClient(timeout=SUBMIT_TIMEOUT) as c:
            r = await c.post(
                f"{self.BASE}/v1/videos/text2video",
                json=body,
                headers=self._headers(),
            )

        if r.status_code == 400:
            payload = r.json()
            # Code 1201 is reported as the duplicate-external-id rejection.
            # BLOCKER 1: confirm this against the live API before relying on it.
            if payload.get("code") == 1201 or "already exists" in str(payload).lower():
                raise DuplicateExternalId(str(payload))
            raise ProviderRejected(str(payload))
        if r.status_code in (401, 403):
            raise ProviderRejected(f"auth: {r.status_code} {r.text}")
        r.raise_for_status()           # 5xx and timeouts propagate as uncertain

        return r.json()["data"]["task_id"]

    async def status(self, provider_job_id: str) -> TaskStatus:
        async with httpx.AsyncClient(timeout=POLL_TIMEOUT) as c:
            r = await c.get(
                f"{self.BASE}/v1/videos/text2video/{provider_job_id}",
                headers=self._headers(),
            )
        r.raise_for_status()
        data = r.json()["data"]
        state = data.get("task_status")
        if state == "succeed":
            videos = data.get("task_result", {}).get("videos", [])
            if not videos:
                raise ProviderRejected("succeeded with no video")
            return TaskStatus(True, False, videos[0]["url"])
        if state == "failed":
            return TaskStatus(True, True, detail=data.get("task_status_msg", ""))
        return TaskStatus(False, False)

    async def find_by_external_id(self, external_task_id: str) -> str | None:
        """Kling's documented recovery path: query by external_task_ids."""
        async with httpx.AsyncClient(timeout=POLL_TIMEOUT) as c:
            r = await c.get(
                f"{self.BASE}/v1/videos/text2video",
                params={"external_task_ids": external_task_id},
                headers=self._headers(),
            )
        if r.status_code == 404:
            return None
        r.raise_for_status()
        rows = r.json().get("data") or []
        for row in rows:
            info = row.get("task_info") or {}
            if info.get("external_task_id") == external_task_id:
                return row["task_id"]
        return None


class MiniMaxClient:
    """No native idempotency key. Recovery is listing recent tasks only."""

    BASE = os.environ.get("MINIMAX_BASE_URL", "https://api.minimax.io")

    def __init__(self) -> None:
        self._token = os.environ["MINIMAX_API_TOKEN"]

    def _headers(self) -> dict:
        return {
            "Authorization": f"Bearer {self._token}",
            "Content-Type": "application/json",
        }

    async def submit(self, req: GenerateRequest, external_task_id: str) -> str:
        # external_task_id is not accepted by MiniMax. It is kept in our own
        # provider_submissions row and matched on reconcile by timestamp and
        # prompt, which is why MiniMax is QUERY_ONLY and escalates.
        body = {
            "model": os.environ.get("MINIMAX_MODEL", "MiniMax-Hailuo-2.3"),
            "prompt": req.prompt,
            "duration": req.seconds,
            "resolution": req.resolution,
        }
        if req.image_url:
            body["first_frame_image"] = req.image_url

        async with httpx.AsyncClient(timeout=SUBMIT_TIMEOUT) as c:
            r = await c.post(
                f"{self.BASE}/v1/video_generation",
                json=body,
                headers=self._headers(),
            )
        if r.status_code in (400, 422):
            raise ProviderRejected(r.text)
        r.raise_for_status()
        payload = r.json()
        base = payload.get("base_resp", {})
        if base.get("status_code") not in (0, None):
            # 1026 sensitive content, 2013 invalid params -> not retryable
            if base.get("status_code") in (1026, 2013):
                raise ProviderRejected(str(base))
            raise RuntimeError(str(base))     # transient; uncertain
        return payload["task_id"]

    async def status(self, provider_job_id: str) -> TaskStatus:
        async with httpx.AsyncClient(timeout=POLL_TIMEOUT) as c:
            r = await c.get(
                f"{self.BASE}/v1/query/video_generation",
                params={"task_id": provider_job_id},
                headers=self._headers(),
            )
        r.raise_for_status()
        data = r.json()
        state = data.get("status")
        if state == "Success":
            return TaskStatus(True, False, data.get("file_id") or data.get("download_url"))
        if state == "Fail":
            return TaskStatus(True, True, detail=str(data))
        return TaskStatus(False, False)

    async def find_by_external_id(self, external_task_id: str) -> str | None:
        """MiniMax has no external id. Always returns None.

        The workflow treats None as inconclusive, not as proof of
        non-acceptance, and escalates. Reconciliation for MiniMax is a
        human reading the account's recent task list.
        """
        return None


_REAL_CLIENTS = {"kling": KlingClient, "minimax": MiniMaxClient}


def client_for(provider: str):
    """Real client by default. GENERATION_MODE=fake selects the fake.

    Fake mode fails closed: if the fake cannot be constructed, the error
    is raised rather than quietly handing back a real client that would
    call a provider and spend money.
    """
    import runtime

    if runtime.is_fake():
        try:
            from fakes.client import FakeProviderClient
            return FakeProviderClient(provider)
        except Exception as e:
            runtime.require_fake_ok("provider client", e)

    if provider not in _REAL_CLIENTS:
        raise ProviderRejected(f"unknown provider: {provider}")
    return _REAL_CLIENTS[provider]()
