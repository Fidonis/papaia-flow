"""``/metrics``, spans and HTTP instrumentation of a Flow process (OP-27, OP-29; ADR 0081).

Every process (``flow-control``, ``flow-api``, ``flow-ingress``, workers,
pollers, ``flow-egress``, provider hosts) builds one :class:`Telemetry` from
its environment:

``FLOW_METRICS_PORT``
    Port of the metrics listener (plain HTTP, own port, ``GET /metrics``
    only). Unset: no listener.
``FLOW_METRICS_TOKEN_FILE``
    Bearer token of the scrape, at least 32 bytes; required with the port.
    The platform's Prometheus reads it as ``credentials_file``.
``FLOW_METRICS_HOST``
    Listen address, default ``0.0.0.0``; the compose files put the listener
    on a network shared only with Prometheus.
``FLOW_OTEL_EXPORTER_OTLP_ENDPOINT``
    ``https`` endpoint of an OpenTelemetry collector; unset: spans stay in
    the process (OP-29: off by default). The trace context is passed on
    either way.

:class:`HttpTelemetry` counts the requests of an ASGI app by status class
(the SLI "accepted without 5xx" of OP-76) and opens one server span per
request, continuing a valid ``traceparent`` of the caller.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import uvicorn
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from papaia_flow_contract import tracing
from papaia_flow_contract.metrics import (
    Counter,
    Gauge,
    Histogram,
    Registry,
    load_token,
    metrics_app,
)
from papaia_flow_sdk.serving import KEEP_ALIVE_SECONDS
from papaia_flow_services.health import ProcessServer

ENV_PORT = "FLOW_METRICS_PORT"
ENV_TOKEN = "FLOW_METRICS_TOKEN_FILE"  # noqa: S105 - name of a variable, no value
ENV_HOST = "FLOW_METRICS_HOST"
HTTP_BUCKETS = (0.01, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0)
FREEZE_TICK_S = 1.0
FREEZE_MIN_S = 2.0


@dataclass
class FreezeWatch:
    """``flow_freeze_seconds`` (OP-93, B-06): a timer that wakes every second
    sees a frozen process as one long gap on the monotonic clock, which keeps
    running while the container is paused. The gauge holds the length of the
    last freeze, the counter how many there were."""

    registry: Registry
    clock: Callable[[], float] = time.monotonic
    tick_s: float = FREEZE_TICK_S
    min_s: float = FREEZE_MIN_S

    def __post_init__(self) -> None:
        last = self.registry.metrics.get("flow_freeze_seconds")
        count = self.registry.metrics.get("flow_freezes_total")
        self.last = (
            last
            if isinstance(last, Gauge)
            else self.registry.gauge(
                "flow_freeze_seconds", "Length of the last freeze of this process (OP-93)."
            )
        )
        self.count = (
            count
            if isinstance(count, Counter)
            else self.registry.counter(
                "flow_freezes_total", "Freezes of this process longer than 2 s."
            )
        )

    def observe(self, started: float, ended: float) -> float | None:
        gap = ended - started - self.tick_s
        if gap < self.min_s:
            return None
        self.last.set(round(gap, 3))
        self.count.inc()
        return gap

    async def run(self, stop: asyncio.Event) -> None:  # pragma: no cover - process loop
        while not stop.is_set():
            started = self.clock()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), self.tick_s)
            if not stop.is_set():
                self.observe(started, self.clock())


@dataclass
class Telemetry:
    service: str
    registry: Registry = field(default_factory=Registry)
    tracer: tracing.Tracer = field(default_factory=lambda: tracing.Tracer("flow"))
    token: bytes | None = None
    port: int | None = None
    host: str = "0.0.0.0"  # noqa: S104 - the compose files bind it to the metrics network

    def __post_init__(self) -> None:
        self.freeze = FreezeWatch(self.registry)

    @classmethod
    def from_env(
        cls, env: Mapping[str, str], service: str, registry: Registry | None = None
    ) -> Telemetry:
        port_text = env.get(ENV_PORT, "").strip()
        token: bytes | None = None
        port: int | None = None
        if port_text:
            token_file = env.get(ENV_TOKEN, "").strip()
            if not token_file:
                raise ValueError(f"{ENV_PORT} needs {ENV_TOKEN}")
            token = load_token(Path(token_file))
            port = int(port_text)
        return cls(
            service,
            registry or Registry(),
            tracing.from_env(env, service),
            token,
            port,
            env.get(ENV_HOST, "0.0.0.0"),  # noqa: S104 - see above
        )

    def server(self) -> ProcessServer | None:
        if self.port is None or self.token is None:
            return None
        return ProcessServer(
            uvicorn.Config(
                metrics_app(self.registry, self.token),
                host=self.host,
                port=self.port,
                lifespan="off",
                log_level="warning",
                access_log=False,
                timeout_keep_alive=KEEP_ALIVE_SECONDS,
            )
        )

    async def run(self, stop: asyncio.Event) -> None:  # pragma: no cover - process loop
        """Serves ``/metrics`` and exports spans until ``stop``."""
        server = self.server()
        tasks = [
            asyncio.create_task(self.tracer.run(stop)),
            asyncio.create_task(self.freeze.run(stop)),
        ]
        if server is not None:
            tasks.append(asyncio.create_task(server.serve()))
        await stop.wait()
        if server is not None:
            server.should_exit = True
        await asyncio.gather(*tasks, return_exceptions=True)

    @contextlib.asynccontextmanager
    async def running(self) -> Any:  # pragma: no cover - process loop
        """``async with telemetry.running():`` around the life of a process."""
        stop = asyncio.Event()
        task = asyncio.create_task(self.run(stop))
        try:
            yield self
        finally:
            stop.set()
            await task


def _code_class(status: int) -> str:
    return f"{status // 100}xx" if 100 <= status < 600 else "other"  # noqa: PLR2004


class HttpTelemetry:
    """ASGI middleware: requests by status class, duration, one server span."""

    def __init__(self, app: ASGIApp, telemetry: Telemetry) -> None:
        self.app = app
        self.telemetry = telemetry
        reg = telemetry.registry
        requests = reg.metrics.get("flow_http_requests_total")
        self.requests = (
            requests
            if isinstance(requests, Counter)
            else reg.counter(
                "flow_http_requests_total",
                "HTTP requests answered, by status class.",
                ["service", "code_class"],
            )
        )
        seconds = reg.metrics.get("flow_http_request_seconds")
        self.seconds = (
            seconds
            if isinstance(seconds, Histogram)
            else reg.histogram(
                "flow_http_request_seconds",
                "Time to answer an HTTP request.",
                HTTP_BUCKETS,
                ["service"],
            )
        )

        # ADR 0110: availability per entry point by status code, and the
        # latency of successful answers (status below 400) for the SLO.
        responses = reg.metrics.get("flow_http_responses_total")
        self.responses = (
            responses
            if isinstance(responses, Counter)
            else reg.counter(
                "flow_http_responses_total",
                "HTTP responses of an entry point, by status code.",
                ["service", "code"],
            )
        )
        success = reg.metrics.get("flow_http_success_seconds")
        self.success = (
            success
            if isinstance(success, Histogram)
            else reg.histogram(
                "flow_http_success_seconds",
                "Time to answer an HTTP request successfully (status below 400).",
                HTTP_BUCKETS,
                ["service"],
            )
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = dict(scope.get("headers") or [])
        given = headers.get(tracing.HEADER.encode(), b"").decode("latin-1")
        parent = tracing.TraceContext.parse(given)
        status = 500
        started = time.monotonic()

        async def capture(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = int(message["status"])
            await send(message)

        attributes = {"http.request.method": str(scope.get("method", "GET"))}
        with self.telemetry.tracer.span("flow.http", parent, tracing.SERVER, attributes) as span:
            token = tracing.use(span.context)
            try:
                await self.app(scope, receive, capture)
            finally:
                tracing.reset(token)
                span.set("http.response.status_code", status)
                service = self.telemetry.service
                took = time.monotonic() - started
                self.requests.inc(service=service, code_class=_code_class(status))
                self.seconds.observe(took, service=service)
                code = str(status) if 100 <= status < 600 else "other"  # noqa: PLR2004
                self.responses.inc(service=service, code=code)
                if status < 400:  # noqa: PLR2004
                    self.success.observe(took, service=service)
