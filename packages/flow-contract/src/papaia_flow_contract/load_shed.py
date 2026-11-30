"""Load shedding of ``flow-ingress`` (ADR 0110).

A delivery of events costs a signature check against stored keys, a replay
lock, a transaction and counts of the backlog. When the event queue is
already too deep or its oldest open event too old, :class:`LoadShed` answers
``POST /provider/v1/events`` with ``429`` and ``Retry-After`` before any of
that touches the database; the provider keeps the events and retries
(GW-54). Heartbeats, results of actions, callbacks and redemptions pass:
they keep leases alive or lower the load.

The queue is sampled at most once per ``refresh_s`` with one query, so the
check itself adds no load per request. A failed sample sheds nothing; the
delivery then meets the database and its own limits.

``FLOW_INGRESS_MAX_QUEUE_DEPTH`` (open events, default 100,000),
``FLOW_INGRESS_MAX_QUEUE_AGE_S`` (age of the oldest open event, default
60 s) and ``FLOW_INGRESS_RETRY_AFTER_S`` (default 5 s, 1 to 60) set the
thresholds.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any

from starlette.types import ASGIApp, Receive, Scope, Send

from papaia_flow_contract import limits
from papaia_flow_contract.metrics import LabelRefusedError, Registry

log = logging.getLogger("papaia.flow.ingress")

SHED_PATHS = frozenset({"/provider/v1/events"})
MAX_DEPTH = 100_000
MAX_AGE_S = 60.0
RETRY_AFTER_S = 5
REFRESH_S = 1.0


@dataclass(frozen=True)
class QueueSample:
    depth: int
    age_s: float


Sample = Callable[[], Awaitable[QueueSample]]


def _number(env: Mapping[str, str], name: str, default: float) -> float:
    text = env.get(name, "").strip()
    if not text:
        return default
    try:
        return float(text)
    except ValueError:
        raise ValueError(f"{name} must be a number, not {text!r}") from None


@dataclass(frozen=True)
class Thresholds:
    max_depth: int = MAX_DEPTH
    max_age_s: float = MAX_AGE_S
    retry_after_s: int = RETRY_AFTER_S

    def __post_init__(self) -> None:
        if self.max_depth < 1:
            raise ValueError("FLOW_INGRESS_MAX_QUEUE_DEPTH must be at least 1")
        if self.max_age_s <= 0:
            raise ValueError("FLOW_INGRESS_MAX_QUEUE_AGE_S must be positive")
        if not limits.RETRY_AFTER_MIN_S <= self.retry_after_s <= limits.RETRY_AFTER_MAX_S:
            raise ValueError(
                f"FLOW_INGRESS_RETRY_AFTER_S must lie in {limits.RETRY_AFTER_MIN_S}"
                f"-{limits.RETRY_AFTER_MAX_S} s (GW-54)"
            )

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> Thresholds:
        return cls(
            int(_number(env, "FLOW_INGRESS_MAX_QUEUE_DEPTH", MAX_DEPTH)),
            _number(env, "FLOW_INGRESS_MAX_QUEUE_AGE_S", MAX_AGE_S),
            int(_number(env, "FLOW_INGRESS_RETRY_AFTER_S", RETRY_AFTER_S)),
        )


class LoadGate:
    """Decides from a cached sample of the queue whether to shed a delivery."""

    def __init__(
        self,
        sample: Sample,
        thresholds: Thresholds,
        *,
        refresh_s: float = REFRESH_S,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._sample = sample
        self.thresholds = thresholds
        self._refresh_s = refresh_s
        self._clock = clock
        self._last: QueueSample | None = None
        self._at = float("-inf")
        self._lock = asyncio.Lock()

    async def _current(self) -> QueueSample | None:
        async with self._lock:
            if self._clock() - self._at >= self._refresh_s:
                self._at = self._clock()
                try:
                    self._last = await self._sample()
                except Exception as exc:  # noqa: BLE001 - a failed sample never sheds
                    log.warning("queue not sampled: %s", type(exc).__name__)
                    self._last = None
            return self._last

    async def reason(self) -> str | None:
        """``queue_depth`` or ``queue_age`` when a delivery is to be shed."""
        found = await self._current()
        if found is None:
            return None
        if found.depth > self.thresholds.max_depth:
            return "queue_depth"
        if found.age_s > self.thresholds.max_age_s:
            return "queue_age"
        return None


class LoadShed:
    """ASGI middleware in front of the secured Flow side."""

    def __init__(
        self,
        app: ASGIApp,
        gate: LoadGate,
        *,
        registry: Registry | None = None,
        paths: frozenset[str] = SHED_PATHS,
    ) -> None:
        self.app = app
        self.gate = gate
        self.paths = paths
        self.shed = (registry or Registry()).counter(
            "flow_ingress_shed_total",
            "Deliveries answered with 429 before the database, by reason (ADR 0110).",
            ["reason"],
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] != "POST" or scope["path"] not in self.paths:
            await self.app(scope, receive, send)
            return
        reason = await self.gate.reason()
        if reason is None:
            await self.app(scope, receive, send)
            return
        with contextlib.suppress(LabelRefusedError):
            self.shed.inc(reason=reason)
        retry = str(self.gate.thresholds.retry_after_s)
        body = json.dumps({"reason": reason}).encode()
        headers: list[Any] = [
            (b"content-type", b"application/json"),
            (b"retry-after", retry.encode()),
        ]
        await send({"type": "http.response.start", "status": 429, "headers": headers})
        await send({"type": "http.response.body", "body": body})


def pg_sample(pool: Any) -> Sample:
    """Depth and age of the open events of the installation, one query."""

    async def sample() -> QueueSample:
        row = await pool.fetchrow(
            "SELECT count(*) AS depth,"
            " coalesce(extract(epoch FROM clock_timestamp() - min(received_at)), 0) AS age"
            " FROM flow_providers.events WHERE NOT consumed"
        )
        return QueueSample(int(row["depth"]), float(row["age"]))

    return sample
