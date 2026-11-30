"""Trace context through the provider contract and span export (OP-29; ADR 0081).

* :class:`TraceContext` is the W3C Trace Context ``traceparent`` (version
  ``00``). Flow passes it from the API through ``flow-control`` and the worker
  to the provider as the HTTP header ``traceparent``; an invalid header is
  ignored, never an error, so a caller cannot break a run with it.
* :class:`Tracer` records spans of one process. Spans leave the process only
  through :class:`OtlpExporter` (OTLP over HTTP with JSON encoding), and only
  when ``FLOW_OTEL_EXPORTER_OTLP_ENDPOINT`` names an ``https`` endpoint; the
  default is off (OP-29). Without an exporter the context is still passed on.
  ``FLOW_OTEL_EXPORTER_OTLP_CERTIFICATE`` names the trust anchor of the
  collector; the export ignores proxy settings of the environment, so spans
  never take the way out of a provider (ADR 0098).
* Span attributes come from a fixed list and carry codes and numbers only:
  no payload, no argument, no person (SE-61, OP-28). An error is recorded by
  its class name, never by its text.

The export is best effort: a full queue drops spans and a failed request
loses its batch; neither ever delays a step.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import logging
import re
import secrets
import ssl
import time
from collections import deque
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

import httpx

from papaia_flow_contract_core.metrics import LabelRefusedError, check_value

log = logging.getLogger("papaia.flow.tracing")

HEADER = "traceparent"
ENV_ENDPOINT = "FLOW_OTEL_EXPORTER_OTLP_ENDPOINT"
ENV_CERTIFICATE = "FLOW_OTEL_EXPORTER_OTLP_CERTIFICATE"

_TRACEPARENT = re.compile(r"^([0-9a-f]{2})-([0-9a-f]{32})-([0-9a-f]{16})-([0-9a-f]{2})$")

# OTLP span kinds and status codes.
INTERNAL, SERVER, CLIENT, PRODUCER, CONSUMER = 1, 2, 3, 4, 5
STATUS_OK, STATUS_ERROR = 1, 2

# Attribute keys a span may carry, each a code or a number.
ATTRIBUTE_KEYS = frozenset(
    {
        "flow.action",
        "flow.attempt",
        "flow.error_class",
        "flow.folder",
        "flow.outcome",
        "flow.provider",
        "flow.run_id",
        "flow.step_id",
        "flow.step_type",
        "flow.workflow",
        "http.request.method",
        "http.response.status_code",
        "http.route",
    }
)

EXPORT_INTERVAL_S = 2.0
MAX_QUEUE = 2048
MAX_BATCH = 512


class AttributeRefusedError(ValueError):
    """An attribute outside the list or a value that is not a code or number."""


@dataclass(frozen=True)
class TraceContext:
    trace_id: str
    span_id: str
    flags: str = "01"

    @property
    def sampled(self) -> bool:
        return bool(int(self.flags, 16) & 1)

    @property
    def header(self) -> str:
        return f"00-{self.trace_id}-{self.span_id}-{self.flags}"

    @classmethod
    def parse(cls, value: str | None) -> TraceContext | None:
        """The context of a ``traceparent`` header, or None if it is invalid."""
        if not value:
            return None
        found = _TRACEPARENT.match(value.strip())
        if found is None:
            return None
        version, trace_id, span_id, flags = found.groups()
        if version != "00" or trace_id == "0" * 32 or span_id == "0" * 16:
            return None
        return cls(trace_id, span_id, flags)

    @classmethod
    def new(cls) -> TraceContext:
        return cls(secrets.token_hex(16), secrets.token_hex(8))

    def child(self) -> TraceContext:
        return TraceContext(self.trace_id, secrets.token_hex(8), self.flags)

    @classmethod
    def continue_or_start(cls, value: str | None) -> TraceContext:
        """A span of this hop: child of a valid caller context, else a new trace."""
        given = cls.parse(value)
        return given.child() if given is not None else cls.new()


_CURRENT: contextvars.ContextVar[TraceContext | None] = contextvars.ContextVar(
    "flow_trace", default=None
)


def current() -> TraceContext | None:
    """The span context of the request or step being handled, if any."""
    return _CURRENT.get()


def use(context: TraceContext | None) -> contextvars.Token[TraceContext | None]:
    return _CURRENT.set(context)


def reset(token: contextvars.Token[TraceContext | None]) -> None:
    _CURRENT.reset(token)


def _check_attribute(key: str, value: Any) -> Any:
    if key not in ATTRIBUTE_KEYS:
        raise AttributeRefusedError(f"span attribute {key!r} is not allowed")
    if isinstance(value, bool | int):
        return value
    if isinstance(value, str):
        try:
            return check_value(value)
        except LabelRefusedError as exc:
            raise AttributeRefusedError(f"span attribute {key!r} must be a code") from exc
    raise AttributeRefusedError(f"span attribute {key!r} must be a code or an integer")


@dataclass
class Span:
    name: str
    context: TraceContext
    parent_span_id: str
    kind: int
    start_ns: int
    end_ns: int = 0
    attributes: dict[str, Any] = field(default_factory=dict)
    status: int = STATUS_OK
    error_class: str = ""

    def set(self, key: str, value: Any) -> None:
        self.attributes[key] = _check_attribute(key, value)

    def otlp(self) -> dict[str, Any]:
        attributes = [
            {"key": k, "value": _otlp_value(v)} for k, v in sorted(self.attributes.items())
        ]
        if self.error_class:
            error = {"stringValue": self.error_class}
            attributes.append({"key": "flow.error_class", "value": error})
        out: dict[str, Any] = {
            "traceId": self.context.trace_id,
            "spanId": self.context.span_id,
            "name": self.name,
            "kind": self.kind,
            "startTimeUnixNano": str(self.start_ns),
            "endTimeUnixNano": str(self.end_ns),
            "attributes": attributes,
            "status": {"code": self.status},
        }
        if self.parent_span_id:
            out["parentSpanId"] = self.parent_span_id
        return out


def _otlp_value(value: Any) -> dict[str, Any]:
    if isinstance(value, bool):
        return {"boolValue": value}
    if isinstance(value, int):
        return {"intValue": str(value)}
    return {"stringValue": str(value)}


def _check_endpoint(endpoint: str) -> str:
    parts = urlsplit(endpoint)
    if parts.scheme != "https" or not parts.hostname:
        raise ValueError("the OTLP endpoint must be an https URL")
    return endpoint.rstrip("/") + "/v1/traces"


@dataclass
class OtlpExporter:
    """Batches finished spans and posts them as OTLP/HTTP JSON."""

    http: httpx.AsyncClient
    endpoint: str
    max_queue: int = MAX_QUEUE
    dropped: int = 0
    failed: int = 0
    _queue: deque[tuple[str, Span]] = field(default_factory=deque)

    def __post_init__(self) -> None:
        self.url = _check_endpoint(self.endpoint)

    def add(self, service: str, span: Span) -> None:
        if len(self._queue) >= self.max_queue:
            self.dropped += 1
            return
        self._queue.append((service, span))

    async def flush(self) -> int:
        """Sends what is queued; returns the number of spans delivered."""
        sent = 0
        while self._queue:
            batch = [self._queue.popleft() for _ in range(min(MAX_BATCH, len(self._queue)))]
            by_service: dict[str, list[dict[str, Any]]] = {}
            for service, span in batch:
                by_service.setdefault(service, []).append(span.otlp())
            body = {
                "resourceSpans": [
                    {
                        "resource": {
                            "attributes": [{"key": "service.name", "value": {"stringValue": s}}]
                        },
                        "scopeSpans": [{"scope": {"name": "papaia-flow"}, "spans": spans}],
                    }
                    for s, spans in sorted(by_service.items())
                ]
            }
            try:
                r = await self.http.post(self.url, json=body, timeout=10.0)
            except httpx.HTTPError as exc:
                self.failed += 1
                log.warning("span export failed: %s", type(exc).__name__)
                return sent
            if r.status_code >= 300:  # noqa: PLR2004
                self.failed += 1
                log.warning("span export refused: %s", r.status_code)
                return sent
            sent += len(batch)
        return sent


@dataclass
class Tracer:
    """Spans of one process; exported only with an exporter."""

    service: str
    exporter: OtlpExporter | None = None

    @contextlib.contextmanager
    def span(
        self,
        name: str,
        parent: TraceContext | None,
        kind: int = INTERNAL,
        attributes: Mapping[str, Any] | None = None,
    ) -> Iterator[Span]:
        context = parent.child() if parent is not None else TraceContext.new()
        span = Span(
            name,
            context,
            parent.span_id if parent is not None else "",
            kind,
            time.time_ns(),
        )
        for key, value in (attributes or {}).items():
            span.set(key, value)
        try:
            yield span
        except BaseException as exc:
            span.status = STATUS_ERROR
            span.error_class = type(exc).__name__
            raise
        finally:
            span.end_ns = time.time_ns()
            if self.exporter is not None and context.sampled:
                self.exporter.add(self.service, span)

    async def flush(self) -> int:
        if self.exporter is None:
            return 0
        return await self.exporter.flush()

    async def run(self, stop: asyncio.Event, every_s: float = EXPORT_INTERVAL_S) -> None:
        """Exports in the background until ``stop``; a last flush at the end."""
        while not stop.is_set():
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), every_s)
            await self.flush()


def from_env(env: Mapping[str, str], service: str) -> Tracer:
    """The tracer of a process; off unless the OTLP endpoint is set (OP-29)."""
    endpoint = env.get(ENV_ENDPOINT, "").strip()
    if not endpoint:
        return Tracer(service)
    ca = env.get(ENV_CERTIFICATE, "").strip()
    tls = ssl.create_default_context(cafile=ca or None)
    tls.minimum_version = ssl.TLSVersion.TLSv1_2
    if ca:
        # The configured file is the trust anchor, also an intermediate CA.
        tls.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
    # No proxy from the environment: a provider's HTTPS_PROXY is its way to
    # its targets, not to the collector.
    http = httpx.AsyncClient(verify=tls, trust_env=False, follow_redirects=False)
    return Tracer(service, OtlpExporter(http, endpoint))
