"""Shared helpers of the interpreter tests (no conftest: module names stay unique)."""

from __future__ import annotations

import datetime as dt
import textwrap
from typing import Any

from papaia_flow_engine.interface import Complete, Extend, StepPlan
from papaia_flow_interpreter.planner import Interpreter, Record, Workflow

STARTED = dt.datetime(2026, 11, 16, 8, 0, tzinfo=dt.UTC)


def definition(steps: str, spec: str = "", name: str = "probe") -> str:
    """A valid definition around ``steps`` (YAML list, any indentation)."""
    body = textwrap.indent(textwrap.dedent(steps).strip("\n"), "    ")
    extra = textwrap.indent(textwrap.dedent(spec).strip("\n"), "  ") + "\n" if spec else ""
    return (
        "apiVersion: flow.papaia/v1beta1\n"
        "kind: Workflow\n"
        f"metadata: {{name: {name}, folder: ops}}\n"
        "spec:\n"
        "  data_class: internal\n"
        "  run_as: {mode: service, identity: svc-flow-ops}\n"
        f"{extra}"
        "  triggers:\n"
        "    - {id: start, type: manual@1}\n"
        "  steps:\n"
        f"{body}\n"
    )


class Replay:
    """Drives the planner without a database: records results per path."""

    def __init__(self, interpreter: Interpreter, text: str, event: Any = None) -> None:
        self.interpreter = interpreter
        self.workflow: Workflow = interpreter.load(text)
        self.event = event if event is not None else {"id": "e-1", "data": {}}
        self.records: dict[str, Record] = {}

    def next(self) -> Extend | Complete:
        return self.interpreter.decide(self.workflow, self.event, STARTED, self.records)

    def step(self) -> StepPlan:
        decision = self.next()
        assert isinstance(decision, Extend), decision
        (step,) = decision.steps
        return step

    def done(self, output: Any = None, status: str = "succeeded", error: Any = None) -> StepPlan:
        step = self.step()
        self.records[step.id] = Record(status, output, error)
        return step

    def fail(self, error_class: str = "permanent") -> StepPlan:
        return self.done(status="failed", error={"class": error_class, "detail": None})

    def paths(self, *outputs: Any) -> list[str]:
        """Complete the next steps with ``outputs`` and return their paths."""
        return [self.done(o).id for o in outputs]

    def end(self) -> Complete:
        decision = self.next()
        assert isinstance(decision, Complete), decision
        return decision
