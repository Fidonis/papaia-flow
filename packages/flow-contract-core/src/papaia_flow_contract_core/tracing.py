"""Trace context through the provider contract and span export (OP-29; ADR 0081, ADR 0237).

* :class:`TraceContext` is the W3C Trace Context ``traceparent`` (version
  ``00``). Flow passes it from the API through ``flow-control`` and the worker
  to the provider as the HTTP header ``traceparent``; an invalid header is
  ignored, never an error, so a caller cannot break a run with it. With an
  OTLP endpoint a run has a trace of its own instead, and only that one leaves
  Flow. Only flow-control and the workers send spans, also the one of an
  action in a provider (ADR 0240).
* :class:`Tracer` records spans of one process. Spans leave the process only
  through :class:`OtlpExporter` (OTLP over HTTP with JSON encoding), and only
  when ``FLOW_OTEL_EXPORTER_OTLP_ENDPOINT`` names an ``https`` endpoint; the
  default is off (OP-29). Without an exporter the context is still passed on.
  ``FLOW_OTEL_EXPORTER_OTLP_CERTIFICATE`` names the trust anchor of the
  collector; the export ignores proxy settings of the environment, so spans
  never take the way out of a provider (ADR 0098).
  ``FLOW_OTEL_EXPORTER_OTLP_SECRET_FILE`` names a file with the secret of Flow
  at the collector, sent with HTTP Basic as the user ``flow``; unset or an
  empty file: no sign-in. The endpoint itself never carries one: an address is logged.
* Spans follow the trace contract, version 1: five names (:data:`SPANS`), each
  with a parent except ``flow.run``, and attributes from a fixed list that
  carry codes and numbers only: no payload, no argument, no person (SE-61,
  OP-28). A value that is no code is sent as ``other``. An error is recorded
  by its code or class name, never by its text. Only in debug a model or tool
  call also has its :class:`~papaia_flow_contract_core.trace_content.Content`,
  judged before it came here and asked about once more when it is sent
  (ADR 0242).

The export is best effort: a full queue drops spans and a failed request
loses its batch; neither ever delays a step.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import contextvars
import logging
import re
import secrets
import ssl
import time
from collections import deque
from collections.abc import Awaitable, Callable, Collection, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from papaia_flow_contract_core.trace_content import MAX_CLASS, NO_RELEASE, Content

log = logging.getLogger("papaia.flow.tracing")

HEADER = "traceparent"
ENV_ENDPOINT = "FLOW_OTEL_EXPORTER_OTLP_ENDPOINT"
ENV_CERTIFICATE = "FLOW_OTEL_EXPORTER_OTLP_CERTIFICATE"
ENV_SECRET = "FLOW_OTEL_EXPORTER_OTLP_SECRET_FILE"  # noqa: S105 - name of a variable, no value
# The secret of Flow for ratings, another one than that of the traces (ADR 0245).
ENV_RATINGS_SECRET = "FLOW_TRACE_RATINGS_SECRET_FILE"  # noqa: S105 - as above
ENV_DELETIONS_SECRET = "FLOW_TRACE_DELETIONS_SECRET_FILE"  # noqa: S105 - as above
USER = "flow"
_SECRET = re.compile(r"[!-~]{32,128}")

# When an action ran, in the answer of a provider to a call with a
# ``traceparent``: start and end in Unix nanoseconds. A hint, never trusted
# (ADR 0240).
ACTION_TIME = "flow-action-time"
_ACTION_TIME = re.compile(r"([0-9]{19})-([0-9]{19})")

_TRACEPARENT = re.compile(r"^([0-9a-f]{2})-([0-9a-f]{32})-([0-9a-f]{16})-([0-9a-f]{2})$")

# OTLP span kinds and status codes.
INTERNAL, SERVER, CLIENT, PRODUCER, CONSUMER = 1, 2, 3, 4, 5
STATUS_OK, STATUS_ERROR = 1, 2

# The spans of Flow (trace contract, version 1).
RUN, STEP, ACTION = "flow.run", "flow.step", "flow.provider.action"
CHAT, TOOL = "chat", "execute_tool"
SPANS = frozenset({RUN, STEP, ACTION, CHAT, TOOL})
SCOPE = "papaia-flow"

# What a run may leave at the collector (ADR 0240): nothing, or measurements
# without content.
OFF, QUALITY = "off", "quality"
MODES = frozenset({OFF, QUALITY})
# A release for a limited time on top of ``quality`` (ADR 0241). Flow knows only
# the one for everybody, up to the class ``internal``.
DEBUG, DEBUG_SCOPE, DEBUG_MAX_CLASS = "debug", "central", MAX_CLASS

# Attributes that carry a code, with their longest length.
CODES: Mapping[str, int] = {
    "error.type": 64,
    "flow.action": 63,
    "flow.provider": 63,
    "flow.step_id": 63,
    "flow.step_type": 127,
    "flow.workflow": 63,
    "gen_ai.request.model": 100,
    "gen_ai.tool.name": 128,
}
# Attributes that carry a number, with their bounds.
COUNTS: Mapping[str, tuple[int, int]] = {
    "flow.attempt": (1, 10_000),
    "gen_ai.usage.input_tokens": (0, 10**9),
    "gen_ai.usage.output_tokens": (0, 10**9),
}
# Attributes that carry one of a few fixed words.
WORDS: Mapping[str, frozenset[str]] = {
    "gen_ai.operation.name": frozenset({CHAT, TOOL}),
}
# Stands for a value that is no code, or whose name must not leave Flow.
OTHER = "other"
_CODE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/+-]*")
# An address, 16 hexadecimal digits in a row (pseudonym) or a UUID (account).
_NO_CODE = re.compile(r"://|[0-9a-fA-F]{16}|[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")

# ``papaia.outcome``: what came of a span.
OK, FAILED, REFUSED, STOPPED = "ok", "failed", "refused", "stopped"
# The outcome of a step or action (AR-57); every other class is ``failed``.
_OUTCOMES = {"ok": OK, "succeeded": OK, "auth": REFUSED, "forbidden": REFUSED}
# The error classes of AR-57 and ``not_sent``: the values of ``error.type`` a
# provider may name.
ERROR_CLASSES = frozenset(
    {
        "auth",
        "conflict",
        "forbidden",
        "invalid_input",
        "not_found",
        "not_sent",
        "permanent",
        "rate_limited",
        "retryable",
        "unknown_outcome",
    }
)

EXPORT_INTERVAL_S = 2.0
MAX_QUEUE = 2048
# How long asking for the modes and sending a batch may take together.
SEND_S = 5.0
# How long a process that ends may still work for its traces, all in all: it
# holds up nobody, and flow-control keeps the leadership until it has ended.
END_S = 3.0
# By when after the stop everything flow-control sends to the collector has ended: traces,
# deletions and ratings, which may try once more after it has given up the leadership.
ALL_ENDED_S = 4.0
# The collector bounds the parts of a request; 256 spans stay well below.
MAX_BATCH = 256
# Bytes of content in a request and in the queue. A span beyond the second
# keeps its measurements and loses its content.
MAX_BATCH_BYTES = 2 * 1024 * 1024
MAX_QUEUE_BYTES = 32 * 1024 * 1024


class AttributeRefusedError(ValueError):
    """An attribute outside the list: a mistake in the code, not in the data."""


def code(value: object, longest: int) -> str:
    """``value`` if it is a code of the trace contract, else ``other``."""
    if (
        isinstance(value, str)
        and len(value) <= longest
        and _CODE.fullmatch(value)
        and not _NO_CODE.search(value)
    ):
        return value
    return OTHER


def outcome_of(value: str) -> str:
    """``papaia.outcome`` of the outcome of a step or a provider action."""
    return _OUTCOMES.get(value, FAILED)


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


def action_time(value: str | None, opened: int, closed: int) -> tuple[int, int]:
    """Start and end a provider named in :data:`ACTION_TIME`, kept within the
    time the caller had the call open; that time itself for a value that is
    missing or makes no sense. Rounded to milliseconds: the digits below could
    carry something else."""
    found = _ACTION_TIME.fullmatch(value or "")
    if found is None:
        return opened, closed
    said = (int(part) // 10**6 * 10**6 for part in found.groups())
    start, end = max(next(said), opened), min(next(said), closed)
    return (start, end) if start <= end else (opened, closed)


def usable_endpoint(env: Mapping[str, str]) -> bool:
    """Whether the installation names a collector Flow can send to."""
    endpoint = env.get(ENV_ENDPOINT, "").strip()
    try:
        return bool(endpoint and _check_endpoint(endpoint))
    except ValueError:
        return False


@dataclass(frozen=True)
class Mode:
    """What a run may leave now: ``quality``, and with ``debug_until`` (Unix
    seconds) the release of debug it belongs to. ``withheld`` says why no
    content may be shown although debug goes on, such as the halt of the
    platform."""

    debug_until: int | None = None
    withheld: str = ""

    def wire(self) -> dict[str, int | str | None]:
        """As flow-control answers it to a worker, also to one that does not
        know ``withheld`` yet."""
        out: dict[str, int | str | None] = {"debug_until": self.debug_until}
        return {**out, "withheld": self.withheld} if self.withheld else out

    @property
    def records(self) -> bool:
        """Whether content of the run may be recorded now."""
        return self.debug_until is not None and not self.withheld

    def content(self, content: Content) -> Content:
        """What of ``content`` may leave now."""
        reason = NO_RELEASE if self.debug_until is None else self.withheld
        return content.withheld(reason) if reason else content

    @property
    def fields(self) -> dict[str, str | int]:
        if self.debug_until is None:
            return {"papaia.mode": QUALITY}
        return {
            "papaia.mode": DEBUG,
            "papaia.debug.scope": DEBUG_SCOPE,
            "papaia.debug.expires_at": self.debug_until,
            "papaia.debug.max_class": DEBUG_MAX_CLASS,
        }


@dataclass
class Span:
    name: str
    context: TraceContext
    parent_span_id: str
    kind: int
    start_ns: int
    end_ns: int = 0
    attributes: dict[str, Any] = field(default_factory=dict)
    outcome: str = OK
    error_type: str = ""
    # The run it belongs to. It asks for the mode and is never sent.
    run: int = 0
    # Only of a model or tool call in debug, judged already (ADR 0242).
    content: Content | None = None

    def set(self, key: str, value: object) -> None:
        """A value that is no code becomes ``other``; a number out of bounds
        and an unknown word are left out. Never an error because of data."""
        if key in CODES:
            self.attributes[key] = code(value, CODES[key])
        elif key in COUNTS:
            low, high = COUNTS[key]
            if isinstance(value, int) and not isinstance(value, bool) and low <= value <= high:
                self.attributes[key] = value
        elif key in WORDS:
            if value in WORDS[key]:
                self.attributes[key] = value
        else:
            raise AttributeRefusedError(f"span attribute {key!r} is not allowed")

    def end(self, outcome: str, error_type: str = "") -> None:
        """What came of it; ``error_type`` names why it is not ``ok``."""
        self.outcome = outcome
        self.error_type = "" if outcome == OK else code(error_type, CODES["error.type"])

    def otlp(self, mode: Mode) -> dict[str, Any]:
        """As it is sent. ``mode`` is that of its run at this moment."""
        values = {**self.attributes, **mode.fields, "papaia.outcome": self.outcome}
        if self.error_type:
            values["error.type"] = self.error_type
        if self.content is not None:
            values |= mode.content(self.content).attributes
        out: dict[str, Any] = {
            "traceId": self.context.trace_id,
            "spanId": self.context.span_id,
            "name": self.name,
            "kind": self.kind,
            "startTimeUnixNano": str(self.start_ns),
            "endTimeUnixNano": str(self.end_ns),
            "attributes": [{"key": k, "value": _otlp_value(v)} for k, v in sorted(values.items())],
            "status": {"code": STATUS_ERROR if self.outcome == FAILED else STATUS_OK},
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


def _check_endpoint(endpoint: str, path: str = "/v1/traces") -> str:
    try:
        parts = urlsplit(endpoint)
        httpx.URL(endpoint)
        _ = parts.port
    except (ValueError, httpx.InvalidURL):
        # The message of the library would repeat a part of the address.
        raise ValueError("the OTLP endpoint is no valid URL") from None
    if parts.scheme != "https" or not parts.hostname:
        raise ValueError("the OTLP endpoint must be an https URL")
    if "@" in parts.netloc:
        # Never repeat the address here: it holds a secret.
        raise ValueError(f"the OTLP endpoint names no user; the secret goes into {ENV_SECRET}")
    if "?" in endpoint or "#" in endpoint:
        raise ValueError("the OTLP endpoint has no query and no fragment")
    return endpoint.rstrip("/") + path


# The mode of each run that may leave something now; a run that is missing
# leaves nothing.
Modes = Callable[[Collection[int]], Awaitable[Mapping[int, Mode]]]


def _weight(span: Span) -> int:
    return span.content.size if span.content is not None else 0


@dataclass
class OtlpExporter:
    """Batches finished spans and posts them as OTLP/HTTP JSON.

    Right before each request ``modes`` says what the runs of the batch may
    leave (ADR 0240). Without an answer nothing is sent: an exporter nobody
    gave ``modes`` drops everything. Asking and sending together end after
    :data:`SEND_S`, so an answer is never used later than that."""

    http: httpx.AsyncClient
    endpoint: str
    max_queue: int = MAX_QUEUE
    dropped: int = 0
    failed: int = 0
    modes: Modes | None = None
    _queue: deque[tuple[str, Span]] = field(default_factory=deque)
    _bytes: int = 0

    def __post_init__(self) -> None:
        self.url = _check_endpoint(self.endpoint)

    def add(self, service: str, span: Span) -> None:
        if len(self._queue) >= self.max_queue:
            self.dropped += 1
            return
        if self._bytes + _weight(span) > MAX_QUEUE_BYTES:
            span.content = None
        self._bytes += _weight(span)
        self._queue.append((service, span))

    def _batch(self) -> list[tuple[str, Span]]:
        """The next spans, as many as a request takes; at least one."""
        batch: list[tuple[str, Span]] = []
        size = 0
        while self._queue and len(batch) < MAX_BATCH:
            weight = _weight(self._queue[0][1])
            if batch and size + weight > MAX_BATCH_BYTES:
                break
            size += weight
            batch.append(self._queue.popleft())
        self._bytes -= size
        return batch

    async def flush(self) -> int:
        """Sends what is queued; returns the number of spans delivered."""
        sent = 0
        while self._queue:
            batch = self._batch()
            try:
                async with asyncio.timeout(SEND_S):
                    problem, count = await self._send(batch)
            except TimeoutError:
                problem, count = "failed: TimeoutError", 0
            if problem:
                self.failed += 1
                log.warning("span export %s", problem)
                return sent
            sent += count
        return sent

    async def _send(self, batch: list[tuple[str, Span]]) -> tuple[str, int]:
        """What kept the batch from being sent, and how many spans were."""
        try:
            modes = await self.modes({span.run for _, span in batch}) if self.modes else {}
        except Exception as exc:  # noqa: BLE001 - whatever it is: unknown sends nothing
            return f"failed: modes of the runs not known ({type(exc).__name__})", 0
        by_service: dict[str, list[dict[str, Any]]] = {}
        for service, span in batch:
            mode = modes.get(span.run)
            if mode is not None:
                by_service.setdefault(service, []).append(span.otlp(mode))
        if not by_service:
            return "", 0
        body = {
            "resourceSpans": [
                {
                    "resource": {
                        "attributes": [{"key": "service.name", "value": {"stringValue": s}}]
                    },
                    "scopeSpans": [{"scope": {"name": SCOPE}, "spans": spans}],
                }
                for s, spans in sorted(by_service.items())
            ]
        }
        try:
            r = await self.http.post(self.url, json=body, timeout=SEND_S)
        except httpx.HTTPError as exc:
            return f"failed: {type(exc).__name__}", 0
        if r.status_code >= 300:  # noqa: PLR2004
            return f"refused: {r.status_code}", 0
        return "", sum(len(spans) for spans in by_service.values())


async def until_ended(stop: asyncio.Event, work: Awaitable[None]) -> None:
    """Runs ``work``, and once ``stop`` is set at most :data:`END_S` longer,
    whatever it waits for. What is left then is lost."""

    async def watch() -> None:
        await stop.wait()
        limit.reschedule(asyncio.get_running_loop().time() + END_S)

    try:
        async with asyncio.timeout(None) as limit:
            watching = asyncio.create_task(watch())
            try:
                await work
            finally:
                watching.cancel()
    except TimeoutError:
        log.warning("spans not sent before the end")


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
        *,
        export: bool = True,
        run: int = 0,
    ) -> Iterator[Span]:
        """A span below ``parent``. Without a parent it belongs to no run
        (a delivery, a test run) and is not exported; neither is one whose
        trace is not the run's own (``export`` off)."""
        context = parent.child() if parent is not None else TraceContext.new()
        above = parent.span_id if parent is not None else ""
        span = Span(name, context, above, kind, time.time_ns(), run=run)
        for key, value in (attributes or {}).items():
            span.set(key, value)
        try:
            yield span
        except BaseException as exc:
            ended_early = isinstance(exc, asyncio.CancelledError | GeneratorExit)
            span.end(STOPPED if ended_early else FAILED, type(exc).__name__)
            raise
        finally:
            span.end_ns = time.time_ns()
            if parent is not None and export:
                self.add(span)

    def add(self, span: Span, service: str = "") -> None:
        """Hand a finished span to the export. It only joins a queue: nothing
        waits for the collector. ``service``: whose span it is, if it is not
        one of this process."""
        if span.name not in SPANS:
            raise ValueError(f"{span.name!r} is no span of the trace contract")
        if self.exporter is not None and span.context.sampled:
            self.exporter.add(service or self.service, span)

    async def flush(self) -> int:
        if self.exporter is None:
            return 0
        return await self.exporter.flush()

    async def run(self, stop: asyncio.Event, every_s: float = EXPORT_INTERVAL_S) -> None:
        """Exports in the background until ``stop``; a last flush at the end,
        also of a full queue no longer than :data:`END_S`."""

        async def work() -> None:
            # At least once, also when the process ends before this begins.
            while True:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(stop.wait(), every_s)
                await self.flush()
                if stop.is_set():
                    return

        await until_ended(stop, work())


class _NoExportError(Exception):
    """A setting of the collector is not usable; names the variable only."""


def _sign_in(path: str, variable: str = ENV_SECRET) -> dict[str, str]:
    """The ``Authorization`` header with the secret in the file ``path``, which
    ``variable`` names. An empty file says that the collector asks for none."""
    try:
        secret = Path(path).read_text(encoding="ascii").strip()
    except (OSError, UnicodeDecodeError) as exc:
        raise _NoExportError(f"{variable} ({type(exc).__name__})") from None
    if not secret:
        return {}
    if not _SECRET.fullmatch(secret):
        raise _NoExportError(f"{variable} (not 32 to 128 characters without spaces)")
    return {"Authorization": "Basic " + base64.b64encode(f"{USER}:{secret}".encode()).decode()}


def _trust(path: str) -> ssl.SSLContext:
    try:
        tls = ssl.create_default_context(cafile=path or None)
    except (OSError, ValueError) as exc:
        raise _NoExportError(f"{ENV_CERTIFICATE} ({type(exc).__name__})") from None
    tls.minimum_version = ssl.TLSVersion.TLSv1_2
    if path:
        # The configured file is the trust anchor, also an intermediate CA.
        tls.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
    return tls


def from_env(env: Mapping[str, str], service: str) -> Tracer:
    """The tracer of a process; off unless the OTLP endpoint is set (OP-29).
    An endpoint or a file that is not usable never refuses the start: Flow
    works without the collector, so the export stays off and the log says so
    once, without the value."""
    endpoint = env.get(ENV_ENDPOINT, "").strip()
    if not endpoint:
        return Tracer(service)
    secret_file = env.get(ENV_SECRET, "").strip()
    try:
        headers = _sign_in(secret_file) if secret_file else {}
        http = _client(env, endpoint, headers)
    except _NoExportError as exc:
        log.error("span export is off: %s", exc)
        return Tracer(service)
    return Tracer(service, OtlpExporter(http, endpoint))


def _client(env: Mapping[str, str], endpoint: str, headers: dict[str, str]) -> httpx.AsyncClient:
    try:
        _check_endpoint(endpoint)
    except ValueError as exc:
        raise _NoExportError(f"{ENV_ENDPOINT} ({exc})") from None
    tls = _trust(env.get(ENV_CERTIFICATE, "").strip())
    # No proxy from the environment: a provider's HTTPS_PROXY is its way to
    # its targets, not to the collector.
    return httpx.AsyncClient(verify=tls, trust_env=False, follow_redirects=False, headers=headers)


def ratings_from_env(env: Mapping[str, str]) -> tuple[httpx.AsyncClient, str] | None:
    """The signed-in client and the address ratings of runs go to (ADR 0245):
    at the collector of the traces, with a secret of their own. None without a
    collector, without that secret, or while a setting is not usable."""
    return _receiver(env, ENV_RATINGS_SECRET, "/v1/ratings", "ratings of runs are off")


def deletions_from_env(env: Mapping[str, str]) -> tuple[httpx.AsyncClient, str] | None:
    """The same for deletions of traces (ADR 0243)."""
    return _receiver(env, ENV_DELETIONS_SECRET, "/v1/deletions", "deletions of traces wait")


def _receiver(
    env: Mapping[str, str], variable: str, path: str, without: str
) -> tuple[httpx.AsyncClient, str] | None:
    endpoint = env.get(ENV_ENDPOINT, "").strip()
    secret_file = env.get(variable, "").strip()
    if not endpoint or not secret_file:
        return None
    try:
        headers = _sign_in(secret_file, variable)
        if not headers:
            return None
        http = _client(env, endpoint, headers)
    except _NoExportError as exc:
        log.error("%s: %s", without, exc)
        return None
    return http, _check_endpoint(endpoint, path)
