"""Provider clients. Submit, poll, and reconcile by external task id.

Every submit passes external_task_id = idem_key. Kling is documented to
require uniqueness per account; whether a duplicate is rejected or silently
creates a second task is the open question blocker 1 answers.
"""
import base64
import binascii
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
    """Kling 4.0 family (api-singapore.klingai.com).

    Kling runs two API designs side by side. The 4.0 family puts the model
    version in the PATH and has no model_name field; everything v3 and older
    takes model_name against /v1/videos/text2video. This client speaks the
    4.0 shape, because that is what the account's resource pack covers.
    Sending model_name to a 4.0 endpoint returns code 1203, which reads as
    "model unavailable" but actually means "wrong API".

    Duplicate external_task_id behaviour was verified live on 2026-12-03:
    rejected with HTTP 400, code 1201. See docs/blocker-1-kling-duplicate.md.
    """

    BASE = os.environ.get("KLING_BASE_URL", "https://api-singapore.klingai.com")

    # Endpoint per model. 4.0 Flash is 720p only, 3-20s; 4.0 is 3-30s.
    PATHS = {
        "kling-4.0-flash": "/text-to-video/kling-4.0-flash",
        "kling-4.0": "/text-to-video/kling-4.0",
    }
    IMAGE_PATHS = {
        "kling-4.0-flash": "/image-to-video/kling-4.0-flash",
        "kling-4.0": "/image-to-video/kling-4.0",
    }

    # code 1201: external_task_id already exists -> authoritative proof the
    # provider already accepted this submission.
    DUPLICATE_CODE = 1201
    # Business rejections. Retrying these costs money and changes nothing.
    FINAL_CODES = {1102, 1103, 1203, 1301, 1302, 1303, 1304}

    def __init__(self) -> None:
        self._token = os.environ["KLING_API_TOKEN"]
        self._model = os.environ.get("KLING_MODEL", "kling-4.0-flash")
        if self._model not in self.PATHS:
            raise ProviderRejected(
                f"unknown Kling 4.0 model {self._model!r}; "
                f"expected one of {', '.join(self.PATHS)}"
            )

    def _headers(self) -> dict:
        return {
            "Authorization": f"Bearer {self._token}",
            "Content-Type": "application/json",
        }

    def _check(self, payload: dict, status: int) -> None:
        """Kling can return HTTP 200 with a non-zero body code."""
        code = payload.get("code")
        msg = payload.get("message", "")
        if code == self.DUPLICATE_CODE or "already exists" in str(msg).lower():
            raise DuplicateExternalId(f"{code}: {msg}")
        if code in self.FINAL_CODES:
            raise ProviderRejected(f"{code}: {msg}")
        if status >= 400 or (code not in (0, None)):
            # Unknown failure. Treat as transient so the caller decides.
            raise RuntimeError(f"HTTP {status} code={code} {msg}")

    async def submit(self, req: GenerateRequest, external_task_id: str) -> str:
        path = (self.IMAGE_PATHS if req.image_url else self.PATHS)[self._model]
        body = {
            "prompt": req.prompt,
            "settings": {
                "resolution": req.resolution,
                "aspect_ratio": req.aspect,
                "duration": int(req.seconds),
            },
            "options": {"external_task_id": external_task_id},
        }
        if req.image_url:
            body["image"] = req.image_url

        async with httpx.AsyncClient(timeout=SUBMIT_TIMEOUT) as c:
            r = await c.post(f"{self.BASE}{path}", json=body,
                             headers=self._headers())
        payload = _json(r)
        self._check(payload, r.status_code)
        task_id = (payload.get("data") or {}).get("id")
        if not task_id:
            raise RuntimeError(f"accepted but no data.id: {payload}")
        return task_id

    async def status(self, provider_job_id: str) -> TaskStatus:
        async with httpx.AsyncClient(timeout=POLL_TIMEOUT) as c:
            r = await c.get(f"{self.BASE}/tasks",
                            params={"task_ids": provider_job_id},
                            headers=self._headers())
        payload = _json(r)
        self._check(payload, r.status_code)
        rows = payload.get("data") or []
        if not rows:
            raise RuntimeError(f"task {provider_job_id} not found")
        return self._to_status(rows[0])

    @staticmethod
    def _to_status(row: dict) -> TaskStatus:
        state = row.get("status")
        if state == "succeeded":
            for out in row.get("outputs") or []:
                if out.get("type") == "video" and out.get("url"):
                    return TaskStatus(True, False, out["url"])
            raise ProviderRejected("succeeded with no video output")
        if state == "failed":
            return TaskStatus(True, True, detail=row.get("message", ""))
        return TaskStatus(False, False)

    async def find_by_external_id(self, external_task_id: str) -> str | None:
        """Kling's documented recovery path. Never pass task_ids with this."""
        async with httpx.AsyncClient(timeout=POLL_TIMEOUT) as c:
            r = await c.get(f"{self.BASE}/tasks",
                            params={"external_task_ids": external_task_id},
                            headers=self._headers())
        if r.status_code == 404:
            return None
        payload = _json(r)
        for row in payload.get("data") or []:
            if row.get("external_id") == external_task_id:
                return row.get("id")
        return None


def _json(r: httpx.Response) -> dict:
    try:
        return r.json()
    except Exception:
        raise RuntimeError(f"HTTP {r.status_code}, non-JSON body: {r.text[:200]}")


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


class CloudflareClient:
    """Cloudflare Workers AI, FLUX.1 [schnell]. Images, not video.

    Different in kind from Kling and MiniMax, and the difference matters
    for money rather than for features:

      * It is SYNCHRONOUS. One POST returns the finished image. There is
        no task id, no job to poll, and nothing to look up afterwards.
      * It accepts no external id, so a duplicate submission cannot be
        rejected as a duplicate -- it just generates again.

    Together those mean a lost response is PERMANENTLY unresolvable: we
    can never learn whether Cloudflare ran the model and billed us. So
    this provider is NO_RECONCILE in workflows.py, and an uncertain
    submission escalates immediately instead of probing or polling.
    Retrying would be the one thing that turns an uncertain charge into
    a certain double charge.

    FLUX.1 [schnell] is Apache 2.0, so the customer owns the output
    outright. FLUX.1 [dev] is NOT -- it is non-commercial, and must never
    be selected here however much better it looks.
    """

    MODELS = {
        "flux-schnell": "@cf/black-forest-labs/flux-1-schnell",
        "sdxl-lightning": "@cf/bytedance/stable-diffusion-xl-lightning",
    }
    # Cloudflare's FLUX binding caps steps; more is refused, not slower.
    MAX_STEPS = 8

    # The account id is not a secret -- it appears in every Workers AI
    # and R2 URL -- so it is defaulted here. Only CF_API_TOKEN has to be
    # provided, which keeps the one real secret to a single field.
    # Override with CF_ACCOUNT_ID if the account ever changes.
    DEFAULT_ACCOUNT = "90438f7e79e2ba40edeeccd1efcfb93c"

    def __init__(self) -> None:
        self.account = os.environ.get("CF_ACCOUNT_ID") or self.DEFAULT_ACCOUNT
        self.token = os.environ.get("CF_API_TOKEN", "")
        self.model = os.environ.get("CF_IMAGE_MODEL", "flux-schnell")
        if self.model not in self.MODELS:
            raise ProviderRejected(f"unknown Cloudflare model: {self.model}")
        if not self.token:
            raise ProviderRejected("CF_API_TOKEN is required")

    def _url(self) -> str:
        return (f"https://api.cloudflare.com/client/v4/accounts/{self.account}"
                f"/ai/run/{self.MODELS[self.model]}")

    @staticmethod
    def _size(aspect: str) -> tuple[int, int]:
        # Cloudflare takes explicit pixels, not an aspect string.
        return {"16:9": (1024, 576), "9:16": (576, 1024),
                "1:1": (1024, 1024), "4:5": (832, 1040)}.get(aspect, (1024, 1024))

    async def submit(self, req: GenerateRequest, external_task_id: str) -> str:
        """Returns the stored image, not a job id.

        external_task_id is accepted for interface compatibility and is
        NOT sent: Cloudflare has nowhere to put it. That is precisely why
        this provider cannot be reconciled.
        """
        w, h = self._size(req.aspect)
        body = {"prompt": req.prompt, "width": w, "height": h,
                "steps": min(int(os.environ.get("CF_STEPS", "4")), self.MAX_STEPS)}

        async with httpx.AsyncClient(timeout=90) as c:
            r = await c.post(self._url(), json=body,
                             headers={"Authorization": f"Bearer {self.token}"})
        payload = _json(r)

        # Cloudflare answers 200 with success:false for a refusal, so the
        # status code alone is not the verdict.
        if r.status_code == 400 or payload.get("success") is False:
            errs = payload.get("errors") or [{}]
            msg = errs[0].get("message", "rejected")
            raise ProviderRejected(f"{r.status_code}: {msg}")
        if r.status_code >= 500:
            # Uncertain: it may have run and billed before failing.
            raise RuntimeError(f"HTTP {r.status_code} from Cloudflare")
        if r.status_code >= 400:
            raise ProviderRejected(f"HTTP {r.status_code}: {payload}")

        result = payload.get("result") or {}
        b64 = result.get("image")
        if not b64:
            raise RuntimeError("Cloudflare returned no image")
        return "cf:" + b64

    async def poll(self, job_id: str) -> TaskStatus:
        """Nothing to poll: the image arrived with the submission.

        job_id carries the base64 payload from submit(), so this reports
        done immediately and store_output writes the bytes.
        """
        return TaskStatus(done=True, failed=False, output_url=job_id)

    async def find_by_external_id(self, external_task_id: str):
        """Always None, and that is NOT evidence of non-acceptance.

        workflows.py must never read this as proof that nothing ran --
        NO_RECONCILE exists so that it does not.
        """
        return None


class WanClient:
    """Alibaba Model Studio, Wan 3.0 (wan3.0-video), called directly.

    One model for text-to-video and image-to-video, 480P/720P/1080P,
    2-30 s, with a real audio on/off setting. Async: the POST returns a
    task_id, then GET /api/v1/tasks/{task_id}.

    No idempotency key and no lookup by our own id (the API reference
    documents neither). So it is QUERY_ONLY, like MiniMax: once we hold a
    task_id we can always ask about it, but if the POST's answer is lost
    we cannot find out whether a task was created. The workflow escalates
    that case instead of resubmitting, because a second POST would be a
    second paid generation.

    Region matters: the model, the endpoint and the key must all be in
    the same region or every call fails with 401. Keys from the
    international (Singapore) console go with WAN_BASE_URL set to the
    Singapore host; the per-workspace host from the console
    (https://<WorkspaceId>.ap-southeast-1.maas.aliyuncs.com) is the one
    Alibaba's own examples use.

    Output URLs and task ids live 24 hours, so the workflow's store step
    must copy the file to R2 well inside that.
    """

    # /keys saves Alibaba's key under DashScope's own names; accept both.
    BASE = (os.environ.get("WAN_BASE_URL") or os.environ.get("DASHSCOPE_BASE_URL")
            or "https://dashscope-intl.aliyuncs.com")
    CREATE_PATH = "/api/v1/services/aigc/video-generation/video-synthesis"
    # Creation errors that mean "nothing was created". Retrying them
    # changes nothing; the workflow releases the hold.
    FINAL_CODES = {"InvalidParameter", "InvalidApiKey", "AccessDenied",
                   "DataInspectionFailed", "Arrearage", "ModelNotFound",
                   "Throttling", "Throttling.RateQuota"}

    def __init__(self) -> None:
        self._token = os.environ.get("WAN_API_KEY") or os.environ["DASHSCOPE_API_KEY"]
        self._model = os.environ.get("WAN_MODEL", "wan3.0-video")

    def _headers(self, async_task: bool = False) -> dict:
        h = {
            "Authorization": f"Bearer {self._token}",
            "Content-Type": "application/json",
        }
        if async_task:
            h["X-DashScope-Async"] = "enable"
        return h

    def build_body(self, req: GenerateRequest) -> dict:
        media = []
        if req.image_url:
            media.append({"type": "first_frame", "url": req.image_url})
        return {
            "model": self._model,
            "input": {"prompt": req.prompt, **({"media": media} if media else {})},
            "parameters": {
                # Wan spells tiers in capitals; we use lowercase everywhere.
                "resolution": req.resolution.upper(),
                "ratio": req.aspect,
                "duration": int(req.seconds),
                "audio": bool(req.audio),
                "watermark": False,
                # The Director already wrote the prompt. Letting Wan
                # rewrite it again would make results drift from the plan
                # the customer was shown.
                "prompt_extend": False,
            },
        }

    def check_create(self, payload: dict, status: int) -> str:
        task_id = (payload.get("output") or {}).get("task_id")
        if status < 400 and task_id:
            return task_id
        code = str(payload.get("code") or "")
        msg = payload.get("message", "")
        # A 4xx with an error code is a refusal: no task exists.
        if code in self.FINAL_CODES or 400 <= status < 500:
            raise ProviderRejected(f"{status} {code}: {msg}")
        # 5xx or a 2xx without a task id: we cannot tell. Uncertain.
        raise RuntimeError(f"HTTP {status} code={code} {msg}")

    async def submit(self, req: GenerateRequest, external_task_id: str) -> str:
        # external_task_id is not accepted by Wan. It stays in our own
        # provider_submissions row for the audit trail.
        async with httpx.AsyncClient(timeout=SUBMIT_TIMEOUT) as c:
            r = await c.post(f"{self.BASE}{self.CREATE_PATH}",
                             json=self.build_body(req),
                             headers=self._headers(async_task=True))
        return self.check_create(_json(r), r.status_code)

    @staticmethod
    def to_status(payload: dict) -> TaskStatus:
        out = payload.get("output") or {}
        state = out.get("task_status")
        if state == "SUCCEEDED":
            url = out.get("video_url")
            if not url:
                raise ProviderRejected("succeeded with no video_url")
            return TaskStatus(True, False, url)
        if state in ("FAILED", "CANCELED"):
            return TaskStatus(True, True,
                              detail=f"{out.get('code')}: {out.get('message')}")
        if state in ("PENDING", "RUNNING"):
            return TaskStatus(False, False)
        # UNKNOWN: the task id has expired (24 h) or is not ours. That says
        # nothing about whether a video was made, so it is an error to
        # surface, not a failure to refund on.
        raise RuntimeError(f"task status {state!r}")

    async def status(self, provider_job_id: str) -> TaskStatus:
        async with httpx.AsyncClient(timeout=POLL_TIMEOUT) as c:
            r = await c.get(f"{self.BASE}/api/v1/tasks/{provider_job_id}",
                            headers=self._headers())
        if r.status_code >= 400:
            raise RuntimeError(f"HTTP {r.status_code} {r.text[:200]}")
        return self.to_status(_json(r))

    async def find_by_external_id(self, external_task_id: str) -> str | None:
        """Wan has no external id. Always None, and that is NOT evidence
        that nothing was created; the workflow escalates instead."""
        return None


class GrokVideoClient:
    BASE = "https://api.x.ai/v1/videos"
    MODEL = "grok-imagine-video-1.5"

    def __init__(self) -> None:
        key = os.environ.get("XAI_API_KEY")
        if not key:
            raise ProviderRejected("XAI_API_KEY is required")
        self.headers = {"Authorization": f"Bearer {key}"}

    async def submit(self, req: GenerateRequest, external_task_id: str) -> str:
        # xAI returns its own request ID and does not document a caller ID.
        body = {
            "model": self.MODEL,
            "prompt": req.prompt,
            "duration": req.seconds,
            "resolution": req.resolution,
            "generate_audio": req.audio,
        }
        if req.image_url:
            body["image"] = {"url": req.image_url}
        else:
            body["aspect_ratio"] = req.aspect

        async with httpx.AsyncClient(timeout=SUBMIT_TIMEOUT) as client:
            response = await client.post(f"{self.BASE}/generations", json=body,
                                         headers=self.headers)
        if response.status_code in {400, 401, 403, 404, 422, 429}:
            raise ProviderRejected(f"xAI rejected generation (HTTP {response.status_code})")
        response.raise_for_status()
        request_id = _json(response).get("request_id")
        if not isinstance(request_id, str) or not request_id:
            raise RuntimeError("xAI returned no video request ID")
        return request_id

    async def status(self, provider_job_id: str) -> TaskStatus:
        async with httpx.AsyncClient(timeout=POLL_TIMEOUT) as client:
            response = await client.get(f"{self.BASE}/{provider_job_id}", headers=self.headers)
        response.raise_for_status()
        payload = _json(response)
        status = payload.get("status")
        if status == "pending":
            return TaskStatus(done=False, failed=False)
        if status == "failed":
            return TaskStatus(done=True, failed=True, detail="xAI reported a failed generation")
        url = (payload.get("video") or {}).get("url")
        if status != "done" or not isinstance(url, str) or not url.startswith("https://"):
            raise RuntimeError("xAI returned an unexpected video status or result")
        return TaskStatus(done=True, failed=False, output_url=url)

    async def find_by_external_id(self, external_task_id: str) -> None:
        return None


class SeedanceClient:
    TASKS = "https://ark.ap-southeast.bytepluses.com/api/v3/contents/generations/tasks"
    MODEL = "dreamina-seedance-2-5-260628"

    def __init__(self) -> None:
        key = os.environ.get("BYTEPLUS_API_KEY") or os.environ.get("ARK_API_KEY")
        if not key:
            raise ProviderRejected("BYTEPLUS_API_KEY or ARK_API_KEY is required")
        self.headers = {"Authorization": f"Bearer {key}"}

    async def submit(self, req: GenerateRequest, external_task_id: str) -> str:
        contents = [{"type": "text", "text": req.prompt}]
        if req.image_url:
            contents.append({"type": "image_url", "image_url": {"url": req.image_url},
                             "role": "first_frame"})
        request = {
            "model": self.MODEL,
            "content": contents,
            "resolution": req.resolution,
            "ratio": req.aspect,
            "duration": req.seconds,
            "generate_audio": req.audio,
        }
        async with httpx.AsyncClient(timeout=SUBMIT_TIMEOUT) as client:
            response = await client.post(self.TASKS, json=request, headers=self.headers)
        if response.status_code in {400, 401, 403, 404, 422, 429}:
            raise ProviderRejected(f"BytePlus rejected generation (HTTP {response.status_code})")
        response.raise_for_status()
        job_id = _json(response).get("id")
        if not isinstance(job_id, str) or not job_id:
            raise RuntimeError("BytePlus returned no generation task ID")
        return job_id

    async def status(self, provider_job_id: str) -> TaskStatus:
        async with httpx.AsyncClient(timeout=POLL_TIMEOUT) as client:
            response = await client.get(f"{self.TASKS}/{provider_job_id}", headers=self.headers)
        response.raise_for_status()
        payload = _json(response)
        state = payload.get("status")
        if state in {"queued", "running"}:
            return TaskStatus(done=False, failed=False)
        if state in {"failed", "cancelled", "canceled", "expired"}:
            return TaskStatus(done=True, failed=True, detail=f"BytePlus reported {state}")
        url = (payload.get("content") or {}).get("video_url")
        if state != "succeeded" or not isinstance(url, str) or not url.startswith("https://"):
            raise RuntimeError("BytePlus returned an unexpected task status or video result")
        return TaskStatus(done=True, failed=False, output_url=url)

    async def find_by_external_id(self, external_task_id: str) -> None:
        return None


class SeedanceFlashClient(SeedanceClient):
    MODEL = "dreamina-seedance-2-5-flash-261115"


IMAGE_EXTENSIONS = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp"}


class NanoBananaClient:
    MODEL = "gemini-nano-banana-2.1"
    ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/interactions"

    def __init__(self) -> None:
        key = os.environ.get("GEMINI_API_KEY")
        if not key:
            raise ProviderRejected("GEMINI_API_KEY is required")
        self.headers = {"x-goog-api-key": key, "Api-Revision": "2026-05-20"}

    async def render(self, req: GenerateRequest, image: tuple[str, bytes] | None) -> tuple[str, bytes]:
        inputs = [{"type": "text", "text": req.prompt}]
        if image:
            mime, data = image
            inputs.append({"type": "image", "mime_type": mime,
                           "data": base64.b64encode(data).decode("ascii")})
        body = {
            "model": self.MODEL,
            "input": inputs,
            "store": False,
            "response_format": {"type": "image", "aspect_ratio": req.aspect, "image_size": "1K"},
        }
        async with httpx.AsyncClient(timeout=90) as client:
            response = await client.post(self.ENDPOINT, json=body, headers=self.headers)
        if response.status_code in {400, 401, 403, 404, 422, 429}:
            raise ProviderRejected(f"Google rejected image generation (HTTP {response.status_code})")
        response.raise_for_status()
        payload = _json(response)
        for step in reversed(payload.get("steps") or []):
            if step.get("type") != "model_output":
                continue
            for part in reversed(step.get("content") or []):
                mime = part.get("mime_type")
                if part.get("type") == "image" and mime in IMAGE_EXTENSIONS and part.get("data"):
                    try:
                        return mime, base64.b64decode(part["data"], validate=True)
                    except (binascii.Error, TypeError) as exc:
                        raise RuntimeError("Google returned invalid image bytes") from exc
        raise RuntimeError("Google returned no final image")


_REAL_CLIENTS = {"kling": KlingClient, "minimax": MiniMaxClient,
                 "wan": WanClient, "cloudflare": CloudflareClient,
                 "grok": GrokVideoClient, "nano_banana": NanoBananaClient,
                 "seedance": SeedanceClient, "seedance_flash": SeedanceFlashClient}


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
