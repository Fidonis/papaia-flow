"""Client of the Flow side of the contract (``/provider/v1``, part 1.7).

One :class:`FlowClient` per provider instance (AR-63):

* sign-in: ``POST /sessions`` with provider, instance and manifest digest;
  the session token is renewed once when Flow answers ``401``;
* subscriptions with lease: ``GET /subscriptions`` is the heartbeat (long
  poll); each subscription carries its configuration, last position marker
  and lease epoch;
* delivery: ``POST /events`` in batches of GW-52 (100 events, 1 MiB), each
  envelope within GW-51; ``429`` is waited out after ``Retry-After``
  (GW-54) without loss; the position marker goes only with the last batch
  (AR-54); a stale epoch raises :class:`StaleLeaseError` and the instance
  stops its source (AR-63);
* :meth:`FlowClient.flush` delivers from a buffer (GW-56) and drops only
  what Flow answered;
* back channel (AR-61): ``GET /actions`` and ``POST /actions/{id}/result``;
* callbacks of asynchronous actions: ``POST /callbacks/{id}`` with the
  one-time token of the call;
* artifacts (AR-62): ``POST /artifacts`` with checksum, bound to one
  subscription or one execution, and ``GET /artifacts/{ref}`` with the
  fetch token of an action.

The HTTP client handed in carries the transport security of the
installation: the provider certificate (mTLS) and the request signature
(``papaia_flow_contract_core.signing.SigningAuth``, SE-91).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Protocol

import httpx

from papaia_flow_contract_core import limits
from papaia_flow_sdk.telemetry import TELEMETRY, ProviderTelemetry

FLOW_PREFIX = "/provider/v1"


class StaleLeaseError(Exception):
    """The lease of the subscription moved to another instance (AR-63)."""


class EventTooLargeError(ValueError):
    """An envelope above GW-51; the payload belongs in an artifact (AR-62)."""


class EventBuffer(Protocol):
    def __len__(self) -> int: ...

    def peek(self, n: int) -> list[dict[str, Any]]: ...

    def confirm(self, n: int) -> None: ...


def envelope_size(event: dict[str, Any]) -> int:
    return len(json.dumps(event, separators=(",", ":")).encode("utf-8"))


def batches(events: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """Split into batches of GW-52 (count and bytes); every envelope within GW-51."""
    out: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = []
    size = 0
    for event in events:
        n = envelope_size(event)
        if n > limits.ENVELOPE_MAX_BYTES:
            raise EventTooLargeError(
                f"event {event.get('id')!r} has {n} bytes (GW-51); hand the payload over"
                " as an artifact (AR-62)"
            )
        if current and (
            len(current) >= limits.BATCH_MAX_EVENTS or size + n + 2 > limits.BATCH_MAX_BYTES - 256
        ):
            out.append(current)
            current, size = [], 0
        current.append(event)
        size += n + 2
    if current or not out:
        out.append(current)
    return out


@dataclass
class FlowClient:
    http: httpx.AsyncClient
    provider: str
    instance: str
    manifest_digest: str
    max_attempts: int = 8
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
    token: str | None = None
    telemetry: ProviderTelemetry | None = None
    # Client of the long polls for answers of runs (ADR 0121): held callers
    # never take the connections of deliveries and leases. None: ``http``.
    answers: httpx.AsyncClient | None = None

    def _auth(self) -> dict[str, str]:
        if self.token is None:
            raise RuntimeError("open a session first")
        return {"Authorization": "Bearer " + self.token}

    async def open(self) -> dict[str, Any]:
        r = await self.http.post(
            FLOW_PREFIX + "/sessions",
            json={
                "provider": self.provider,
                "instance": self.instance,
                "manifest_digest": self.manifest_digest,
                "contract": [limits.CONTRACT_VERSION],
            },
        )
        r.raise_for_status()
        body: dict[str, Any] = r.json()
        self.token = str(body["token"])
        return body

    async def _send(
        self,
        method: str,
        path: str,
        headers: dict[str, str] | None = None,
        *,
        via: httpx.AsyncClient | None = None,
        **kwargs: Any,
    ) -> httpx.Response:
        """A request with the session token (over ``via``, else ``http``);
        one new session after ``401``."""
        http = via or self.http
        if self.token is None:
            await self.open()
        r = await http.request(
            method, FLOW_PREFIX + path, headers={**(headers or {}), **self._auth()}, **kwargs
        )
        if r.status_code == 401:  # noqa: PLR2004
            await self.open()
            r = await http.request(
                method, FLOW_PREFIX + path, headers={**(headers or {}), **self._auth()}, **kwargs
            )
        return r

    # -- subscriptions and delivery ---------------------------------------------------

    async def subscriptions(
        self, wait_s: float = 0.0, revision: str | None = None
    ) -> dict[str, Any]:
        """Heartbeat and current leases (long poll)."""
        params: dict[str, str] = {"wait": str(wait_s)}
        if revision is not None:
            params["revision"] = revision
        r = await self.http.get(
            FLOW_PREFIX + "/subscriptions",
            params=params,
            headers=self._auth(),
            timeout=wait_s + 10,
        )
        r.raise_for_status()
        listing: dict[str, Any] = r.json()
        return listing

    async def deliver(
        self,
        subscription: str,
        epoch: int,
        events: list[dict[str, Any]],
        position: str | None = None,
    ) -> list[dict[str, Any]]:
        """Deliver one batch; waits and repeats on ``429`` (no loss, AR-60)."""
        body: dict[str, Any] = {"subscription": subscription, "epoch": epoch, "events": events}
        if position is not None:
            body["position"] = position
        telemetry = self.telemetry or TELEMETRY
        for _ in range(self.max_attempts):
            r = await self.http.post(FLOW_PREFIX + "/events", json=body, headers=self._auth())
            if r.status_code == 429:  # noqa: PLR2004
                telemetry.event("throttled", len(events))
                await self.sleep(float(r.headers.get("retry-after", "1")))
                continue
            r.raise_for_status()
            results: list[dict[str, Any]] = r.json()["results"]
            for result in results:
                telemetry.event(str(result.get("status", "other")))
            if any(x.get("reason") == "stale_lease" for x in results):
                raise StaleLeaseError(subscription)
            return results
        raise TimeoutError(f"delivery to {subscription} still limited after retries")

    async def deliver_all(
        self,
        subscription: str,
        epoch: int,
        events: list[dict[str, Any]],
        position: str | None,
    ) -> list[dict[str, Any]]:
        """Batches of GW-52; the marker goes only with the last batch (AR-54)."""
        parts = batches(events)
        results: list[dict[str, Any]] = []
        for n, batch in enumerate(parts):
            last = n == len(parts) - 1
            results += await self.deliver(subscription, epoch, batch, position if last else None)
        return results

    async def flush(
        self,
        subscription: str,
        epoch: int,
        buffer: EventBuffer,
        position: str | None = None,
    ) -> list[dict[str, Any]]:
        """Deliver what the buffer holds, oldest first, and drop each batch
        once Flow answered it. A batch Flow did not answer (``429`` after all
        attempts, network error, stale lease) stays in the buffer.

        Every answered event leaves the buffer: ``accepted`` and
        ``duplicate`` are delivered; a ``rejected`` event would be rejected
        again and is returned to the caller for its log.
        """
        results: list[dict[str, Any]] = []
        while len(buffer):
            events = buffer.peek(limits.BATCH_MAX_EVENTS)
            batch = batches(events)[0]
            last = len(batch) == len(buffer)
            results += await self.deliver(subscription, epoch, batch, position if last else None)
            buffer.confirm(len(batch))
        return results

    # -- back channel (AR-61) and callbacks ------------------------------------------

    async def await_answer(self, subscription: str, event_id: str, wait_s: float) -> dict[str, Any]:
        """The answer a run gives to the caller of a webhook (ADR 0121): long
        poll at most ``wait_s``; ``{"state": ...}`` with the answer when it is
        ``answered``. Any other state means: send the fallback."""
        r = await self._send(
            "GET",
            "/answers",
            params={"subscription": subscription, "event": event_id, "wait": str(wait_s)},
            timeout=wait_s + 10,
            via=self.answers,
        )
        r.raise_for_status()
        state: dict[str, Any] = r.json()
        return state

    async def fetch_jobs(self, max_jobs: int = 1, wait_s: float = 0.0) -> list[dict[str, Any]]:
        r = await self._send(
            "GET",
            "/actions",
            params={"max": str(max_jobs), "wait": str(wait_s)},
            timeout=wait_s + 10,
        )
        r.raise_for_status()
        jobs: list[dict[str, Any]] = r.json()["jobs"]
        return jobs

    async def answer_job(self, job_id: str, answer: dict[str, Any]) -> None:
        r = await self._send("POST", f"/actions/{job_id}/result", json=answer)
        r.raise_for_status()

    async def callback(self, callback: dict[str, Any], answer: dict[str, Any]) -> None:
        """The one answer of an asynchronous action, with the call's one-time token."""
        url = str(callback["url"])
        r = await self.http.post(
            url, json=answer, headers={"Authorization": "Bearer " + str(callback["token"])}
        )
        r.raise_for_status()

    # -- artifacts (AR-62) ---------------------------------------------------------------

    async def upload_artifact(
        self,
        data: bytes,
        media_type: str,
        *,
        subscription: str | None = None,
        execution: str | None = None,
    ) -> dict[str, Any]:
        """Upload before the delivery or the answer; returns the reference
        ``{ref, sha256, size, media_type, expires_at}`` that goes into ``data``
        of the event or the output of the action."""
        if (subscription is None) == (execution is None):
            raise ValueError("bind the artifact to one subscription or one execution")
        if len(data) > limits.ARTIFACT_MAX_BYTES:
            raise ValueError(f"artifact larger than {limits.ARTIFACT_MAX_BYTES} bytes (GW-02)")
        params = {"subscription": subscription} if subscription else {"execution": str(execution)}
        r = await self._send(
            "POST",
            "/artifacts",
            params=params,
            content=data,
            headers={
                "Content-Type": media_type,
                "X-Flow-Checksum": "sha256:" + hashlib.sha256(data).hexdigest(),
            },
        )
        r.raise_for_status()
        ref: dict[str, Any] = r.json()
        return ref

    async def fetch_artifact(self, ref: str, token: str) -> tuple[bytes, str]:
        """An input artifact of an action with its short-lived fetch token."""
        r = await self.http.get(
            FLOW_PREFIX + f"/artifacts/{ref}", headers={"Authorization": "Bearer " + token}
        )
        r.raise_for_status()
        return r.content, r.headers.get("content-type", "application/octet-stream")
