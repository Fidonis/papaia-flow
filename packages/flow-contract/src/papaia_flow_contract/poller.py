"""Pull jobs (delivery mode ``pull``, GW-57).

The poller runs in ``flow-poller``, a role without database access: it claims
jobs and delivers pages over the mTLS worker protocol of ``flow-control``
(ADR 0038), so no service with database access joins a provider network.

Flow sets the pace: a claimed job polls the provider from the last marker,
delivers the page in batches of GW-52 with the marker on the last batch only
(MP-f proposal 4) and continues while the provider reports ``more``. Every
delivery is fenced by the epoch of the claim; a job overtaken by a newer claim
stops at its next delivery.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

import httpx

from papaia_flow_contract import limits
from papaia_flow_contract.ingress import DeliveryResult, Instance
from papaia_flow_contract.pki import provider_dns
from papaia_flow_contract.registry import PollJob


class EventSink(Protocol):
    """Where a poller delivers a page: ``PgIngress`` or the control protocol."""

    async def deliver(
        self,
        instance: Instance | None,
        subscription: str,
        epoch: int,
        events: list[Any],
        position: str | None = None,
    ) -> DeliveryResult: ...


class PollError(Exception):
    """The provider answered a poll with an error or an invalid page."""


@dataclass
class Poller:
    ingress: EventSink
    http: httpx.AsyncClient
    page_size: int = limits.PAGE_MAX_EVENTS
    max_pages: int = 20

    async def run(self, job: PollJob) -> int:
        """Poll until the provider has no more events; return the number of
        accepted events. Stops early when the job was overtaken."""
        position = job.position
        accepted = 0
        for _ in range(self.max_pages):
            page = await self._poll(job, position)
            events = page["events"]
            new_position = page.get("position")
            batches = [
                events[i : i + limits.BATCH_MAX_EVENTS]
                for i in range(0, len(events), limits.BATCH_MAX_EVENTS)
            ] or [[]]
            for n, batch in enumerate(batches):
                last = n == len(batches) - 1
                result = await self.ingress.deliver(
                    None, job.subscription, job.epoch, batch, new_position if last else None
                )
                if any(r.reason == "stale_lease" for r in result.results) or (
                    last and new_position is not None and not result.position_stored
                ):
                    return accepted
                accepted += sum(1 for r in result.results if r.status == "accepted")
            position = new_position
            if not page.get("more"):
                break
        return accepted

    async def _poll(self, job: PollJob, position: str | None) -> dict[str, Any]:
        if job.endpoint is None:
            raise PollError(f"provider {job.provider} has no endpoint")
        r = await self.http.post(
            job.endpoint.rstrip("/") + f"/v1/triggers/{job.trigger}:poll",
            json={
                "subscription": job.subscription,
                "source": job.source,
                "position": position,
                "limit": self.page_size,
                "config": job.config,
                # Name, settings and one-time secret reference of the trigger's
                # connection (ADR 0089); a reference is spent by the first page.
                **({"connection": job.connection} if job.connection else {}),
            },
            # Over mTLS the server certificate must be the one of this provider
            # (ADR 0034), whatever host name the endpoint uses.
            extensions={"sni_hostname": provider_dns(job.provider)},
        )
        if r.status_code != 200:  # noqa: PLR2004
            raise PollError(f"poll of {job.subscription} answered {r.status_code}")
        page = r.json()
        if (
            not isinstance(page, dict)
            or not isinstance(page.get("events"), list)
            or len(page["events"]) > self.page_size
        ):
            raise PollError(f"invalid page from {job.provider}")
        pos = page.get("position")
        if pos is not None and (
            not isinstance(pos, str) or len(pos.encode("utf-8")) > limits.POSITION_MAX_BYTES
        ):
            raise PollError(f"invalid position from {job.provider}")
        return page
