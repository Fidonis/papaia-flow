"""Metrics and spans of a provider process (OP-27, OP-29, OP-87; ADR 0081).

One schema for every provider: actions by outcome (``succeeded`` or the
error class of AR-57) and events by delivery outcome. The provider host
serves the registry at ``/metrics``; spans continue the worker's
``traceparent``. Neither carries input, output or event data.

A span is exported only if the call also has the header
``x-papaia-flow-own-trace: 1`` (``tracing.OWN_HEADER``). With it the worker says
that the trace is the run's own. Without it, also from an older worker, the
trace may be the one of a caller, and nothing is exported (ADR 0237).
"""

from __future__ import annotations

import contextlib
from dataclasses import dataclass, field

from papaia_flow_contract_core import tracing
from papaia_flow_contract_core.metrics import LabelRefusedError, Registry


@dataclass
class ProviderTelemetry:
    registry: Registry = field(default_factory=Registry)
    tracer: tracing.Tracer = field(default_factory=lambda: tracing.Tracer("flow-provider"))

    def __post_init__(self) -> None:
        self.actions = self.registry.counter(
            "flow_provider_actions_total",
            "Action calls answered by this provider, by action and outcome.",
            ["action", "outcome"],
        )
        self.events = self.registry.counter(
            "flow_provider_events_total",
            "Events of this provider by delivery outcome (accepted, duplicate,"
            " rejected, throttled, buffer_full).",
            ["outcome"],
        )

    def action(self, name: str, outcome: str) -> None:
        try:
            self.actions.inc(action=name, outcome=outcome)
        except LabelRefusedError:
            self.actions.inc(action="other", outcome=outcome)

    def event(self, outcome: str, n: int = 1) -> None:
        with contextlib.suppress(LabelRefusedError):
            self.events.inc(n, outcome=outcome)


# The telemetry of the process; the provider host serves its registry.
TELEMETRY = ProviderTelemetry()
