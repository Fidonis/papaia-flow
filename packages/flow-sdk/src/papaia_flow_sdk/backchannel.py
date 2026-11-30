"""Back channel of a provider with outbound connections only (AR-61, OP-103).

:class:`BackChannel` fetches action jobs with ``GET /provider/v1/actions``
(long poll), runs each through the provider's own app as if Flow had called
it directly, and returns the answer with ``POST /actions/{id}/result``. The
rules of the provider side therefore hold unchanged: same answer for the same
idempotency key, deadline, error classes, no secrets in answers.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import Any

import httpx
from starlette.applications import Starlette

from papaia_flow_sdk.client import FlowClient

log = logging.getLogger("flow.provider.back_channel")


class BackChannel:
    def __init__(
        self, client: FlowClient, app: Starlette, *, max_jobs: int = 4, wait_s: float = 25.0
    ) -> None:
        self.client = client
        self.app = app
        self.max_jobs = max_jobs
        self.wait_s = wait_s

    async def _answer(self, local: httpx.AsyncClient, job: dict[str, Any]) -> dict[str, Any]:
        call = job.get("call") if isinstance(job.get("call"), dict) else {}
        key = str((call or {}).get("idempotency_key", ""))
        r = await local.post(
            f"/v1/actions/{job.get('action')}", json=call, headers={"Idempotency-Key": key}
        )
        answer: dict[str, Any] = r.json()
        return answer

    async def once(self, local: httpx.AsyncClient) -> int:
        """Fetch and answer one round of jobs; the number answered."""
        jobs = await self.client.fetch_jobs(self.max_jobs, self.wait_s)
        answers = await asyncio.gather(*(self._answer(local, j) for j in jobs))
        for job, answer in zip(jobs, answers, strict=True):
            await self.client.answer_job(str(job["id"]), answer)
        return len(jobs)

    async def run(self, stop: asyncio.Event) -> None:
        transport = httpx.ASGITransport(app=self.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://provider") as local:
            await self.client.open()
            while not stop.is_set():
                try:
                    await self.once(local)
                except (httpx.HTTPError, OSError) as exc:
                    log.warning("back channel interrupted: %s", type(exc).__name__)
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(stop.wait(), 2.0)
