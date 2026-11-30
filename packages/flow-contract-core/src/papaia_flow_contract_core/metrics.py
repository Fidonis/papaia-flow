"""Metrics in the Prometheus text format 0.0.4 (OP-27, OP-87; ADR 0081).

Every Flow service and every provider keeps one :class:`Registry` and serves
it at ``/metrics`` on a listener of its own (:func:`metrics_app`). The
platform's pattern is followed: Prometheus reads the text form with a bearer
token from a file; nothing is pushed anywhere and there is no vendor
telemetry (SE-61).

Metrics never carry personal data or run payload (SE-61, DS-03): label names
come from a fixed list, and a label value must look like a code (workflow
name, folder, provider, state, reason code). A person id, a pseudonym, a mail
address, free text or anything longer than 100 characters is refused with
:class:`LabelRefusedError` before it reaches a series.
"""

from __future__ import annotations

import asyncio
import hmac
import logging
import math
import re
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import PlainTextResponse, Response
from starlette.routing import Route

log = logging.getLogger("papaia.flow.metrics")

CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"
TOKEN_MIN_BYTES = 32
COLLECT_TIMEOUT_S = 5.0

_NAME = re.compile(r"^flow_[a-z][a-z0-9_]*$")
# Label names a series may carry. No name stands for a person (DS-03).
# ``operation`` takes only the names of the fixed API operations (ADR 0117).
LABEL_NAMES = frozenset(
    {
        "action",
        "code",
        "code_class",
        "folder",
        "kind",
        "operation",
        "outcome",
        "pool",
        "provider",
        "reason",
        "risk",
        "service",
        "sink",
        "state",
        "step_type",
        "subscription",
        "trigger",
        "workflow",
    }
)
_VALUE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:/+-]{0,99}$")
# A Keycloak user id (person_id, ADR 0069) or a pseudonym of the export.
_PERSONAL = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
    r"|(^|[^0-9a-f])p-[0-9a-f]{16,}"
)


class LabelRefusedError(ValueError):
    """A label name outside the list or a value that is not a code."""


def check_value(value: str) -> str:
    if not _VALUE.match(str(value)) or _PERSONAL.search(str(value)):
        raise LabelRefusedError("a label value must be a code, never a person or free text")
    return value


def _check_names(labels: Sequence[str]) -> tuple[str, ...]:
    for name in labels:
        if name not in LABEL_NAMES:
            raise LabelRefusedError(f"label {name!r} is not allowed")
    if len(set(labels)) != len(labels):
        raise LabelRefusedError("a label is declared twice")
    return tuple(labels)


def _number(value: float) -> str:
    if math.isinf(value):
        return "+Inf" if value > 0 else "-Inf"
    if math.isnan(value):
        return "NaN"
    if value == int(value) and abs(value) < 1e15:  # noqa: PLR2004
        return str(int(value))
    return repr(float(value))


def _labels(names: Sequence[str], values: Sequence[str], extra: str = "") -> str:
    parts = [f'{n}="{v}"' for n, v in sorted(zip(names, values, strict=True))]
    if extra:
        parts.append(extra)
    return "{" + ",".join(parts) + "}" if parts else ""


Key = tuple[str, ...]


@dataclass
class _Metric:
    name: str
    help: str
    labels: tuple[str, ...]
    kind: str

    def key(self, given: Mapping[str, str]) -> Key:
        if set(given) != set(self.labels):
            raise LabelRefusedError(f"{self.name} takes the labels {list(self.labels)}")
        return tuple(check_value(given[n]) for n in self.labels)

    def head(self) -> list[str]:
        return [f"# HELP {self.name} {self.help}", f"# TYPE {self.name} {self.kind}"]

    def lines(self) -> list[str]:  # pragma: no cover - overridden
        raise NotImplementedError


@dataclass
class Counter(_Metric):
    values: dict[Key, float] = field(default_factory=dict)

    def inc(self, amount: float = 1.0, **labels: str) -> None:
        if amount < 0:
            raise ValueError("a counter never goes down")
        key = self.key(labels)
        self.values[key] = self.values.get(key, 0.0) + amount

    def set_total(self, values: Mapping[Key, float]) -> None:
        """Totals kept elsewhere (a monotonic column), copied at the scrape."""
        checked = {tuple(check_value(v) for v in k): float(n) for k, n in values.items()}
        self.values = checked

    def lines(self) -> list[str]:
        return [
            f"{self.name}{_labels(self.labels, k)} {_number(v)}"
            for k, v in sorted(self.values.items())
        ]


@dataclass
class Gauge(_Metric):
    values: dict[Key, float] = field(default_factory=dict)

    def set(self, value: float, **labels: str) -> None:
        self.values[self.key(labels)] = float(value)

    def inc(self, amount: float = 1.0, **labels: str) -> None:
        key = self.key(labels)
        self.values[key] = self.values.get(key, 0.0) + amount

    def replace(self, values: Mapping[Key, float]) -> None:
        """The whole set of series at once; series not given disappear."""
        checked: dict[Key, float] = {}
        for key, value in values.items():
            if len(key) != len(self.labels):
                raise LabelRefusedError(f"{self.name} takes the labels {list(self.labels)}")
            checked[tuple(check_value(v) for v in key)] = float(value)
        self.values = checked

    def lines(self) -> list[str]:
        return [
            f"{self.name}{_labels(self.labels, k)} {_number(v)}"
            for k, v in sorted(self.values.items())
        ]


@dataclass
class Histogram(_Metric):
    buckets: tuple[float, ...] = ()
    counts: dict[Key, list[int]] = field(default_factory=dict)
    sums: dict[Key, float] = field(default_factory=dict)

    def observe(self, value: float, **labels: str) -> None:
        key = self.key(labels)
        counts = self.counts.setdefault(key, [0] * (len(self.buckets) + 1))
        for i, bound in enumerate(self.buckets):
            if value <= bound:
                counts[i] += 1
        counts[-1] += 1
        self.sums[key] = self.sums.get(key, 0.0) + value

    def lines(self) -> list[str]:
        out = []
        for key, counts in sorted(self.counts.items()):
            for bound, n in zip(self.buckets, counts, strict=False):
                le = f'le="{_number(bound)}"'
                out.append(f"{self.name}_bucket{_labels(self.labels, key, le)} {n}")
            inf = 'le="+Inf"'
            out.append(f"{self.name}_bucket{_labels(self.labels, key, inf)} {counts[-1]}")
            out.append(f"{self.name}_sum{_labels(self.labels, key)} {_number(self.sums[key])}")
            out.append(f"{self.name}_count{_labels(self.labels, key)} {counts[-1]}")
        return out


Collect = Callable[[], Awaitable[None]]

DEFAULT_BUCKETS = (0.05, 0.1, 0.25, 0.5, 1.0, 2.0, 5.0, 10.0, 30.0, 60.0, 300.0)


@dataclass
class Registry:
    """The metrics of one process; collectors refresh gauges at the scrape."""

    metrics: dict[str, _Metric] = field(default_factory=dict)
    collectors: dict[str, Collect] = field(default_factory=dict)
    timeout_s: float = COLLECT_TIMEOUT_S

    def __post_init__(self) -> None:
        self._errors = self.counter(
            "flow_metrics_collector_errors_total",
            "Scrapes in which a collector failed or timed out.",
            ["kind"],
        )

    def _add(self, metric: _Metric) -> None:
        if not _NAME.match(metric.name):
            raise ValueError(f"metric name {metric.name!r} must start with flow_")
        if metric.name in self.metrics:
            raise ValueError(f"metric {metric.name!r} registered twice")
        self.metrics[metric.name] = metric

    def counter(self, name: str, help_text: str, labels: Iterable[str] = ()) -> Counter:
        metric = Counter(name, help_text, _check_names(list(labels)), "counter")
        self._add(metric)
        return metric

    def gauge(self, name: str, help_text: str, labels: Iterable[str] = ()) -> Gauge:
        metric = Gauge(name, help_text, _check_names(list(labels)), "gauge")
        self._add(metric)
        return metric

    def histogram(
        self,
        name: str,
        help_text: str,
        buckets: Sequence[float] = DEFAULT_BUCKETS,
        labels: Iterable[str] = (),
    ) -> Histogram:
        metric = Histogram(
            name, help_text, _check_names(list(labels)), "histogram", tuple(sorted(buckets))
        )
        self._add(metric)
        return metric

    def collector(self, kind: str, collect: Collect) -> None:
        self.collectors[check_value(kind)] = collect

    async def _collect(self, kind: str, collect: Collect) -> None:
        try:
            await asyncio.wait_for(collect(), self.timeout_s)
        except Exception as exc:  # noqa: BLE001 - one failing source never breaks the scrape
            log.warning("metrics collector %s failed: %s", kind, type(exc).__name__)
            self._errors.inc(kind=kind)

    async def render(self) -> str:
        await asyncio.gather(*(self._collect(k, c) for k, c in sorted(self.collectors.items())))
        out: list[str] = []
        for name in sorted(self.metrics):
            metric = self.metrics[name]
            out += metric.head() + metric.lines()
        return "\n".join(out) + "\n"


def load_token(path: Path) -> bytes:
    """The scrape token; at least 32 bytes."""
    token = path.read_bytes().strip()
    if len(token) < TOKEN_MIN_BYTES:
        raise ValueError("the metrics token needs at least 32 bytes")
    return token


def metrics_app(registry: Registry, token: bytes) -> Starlette:
    """``GET /metrics`` with ``Authorization: Bearer <token>``; nothing else."""
    expected = b"Bearer " + token

    async def scrape(request: Request) -> Response:
        given = request.headers.get("authorization", "").encode()
        if not hmac.compare_digest(given, expected):
            return PlainTextResponse(
                "unauthorized\n", status_code=401, headers={"WWW-Authenticate": "Bearer"}
            )
        return Response(
            await registry.render(),
            media_type=CONTENT_TYPE,
            headers={"Cache-Control": "no-store"},
        )

    return Starlette(routes=[Route("/metrics", scrape, methods=["GET"])])
