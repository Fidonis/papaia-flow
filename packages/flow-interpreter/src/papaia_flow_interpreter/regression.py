"""Regression files of workflow templates (FA-03, FA-15; ADR 0093).

A regression file holds cases for one template. Each case gives the trigger
event, the result of every step the run reaches and what is expected: whether
the trigger's filter admits the event, the steps in the order they are
planned, the outcome and optionally the output. The replay needs no database
and no provider: the planner decides as in a real run, the results come from
the file and the clock is the case's start time (a virtual clock: timers
elapse at once). A failed run compensates its finished steps in reverse
order, as the execution layer does (AR-17).

Format ``flow.regression/1``::

    format: flow.regression/1
    cases:
      - name: an offer is answered after approval
        trigger: mail-in               # the trigger id (default: the first one)
        event: {id: m-1, data: {...}}
        results:                       # by step path, else by step id
          classify: {output: {intent: offer}}
          approve: {output: {outcome: approve}}
          send: {output: {message_id: "<m-2@example>"}}
        expect:
          started: true                # false: the filter refuses the event
          # signal: {name: reply, correlation: "<q-1@example>"}  for an event
          # of a signalling trigger, which wakes a run instead (ADR 0095)
          steps: [classify, approve, send]
          outcome: succeeded           # failed, compensated, compensation_failed
          output: {...}                # optional
          config:                      # optional: rendered configuration of
            send: {subject: Offer}     # a planned step (its last plan), by
                                       # step path and only the keys given

A case may give ``settings``: values of the settings block of the definition
(ADR 0117) that replace the defaults, as an installation would set them.

A result is the final result of the step after the retries of the execution
layer: ``{output: ...}`` (succeeded) or ``{status: failed, error: {class,
detail}}``. A list gives the results of a step that is planned more than once
(``repeat``, ``for``) in order. A timer (``wait@1``) needs no result. A step
without a result fails the case.
"""

from __future__ import annotations

import datetime as dt
from collections import defaultdict, deque
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from papaia_flow_definition.walk import iter_steps
from papaia_flow_engine.interface import Complete, Extend
from papaia_flow_interpreter.planner import Interpreter, PlanFailure, Record, Workflow

FORMAT = "flow.regression/1"
# The virtual clock of a case without ``started_at``.
DEFAULT_START = dt.datetime(2026, 11, 16, 8, 0, tzinfo=dt.UTC)
# Upper bound of planned steps per case; a template that plans more loops.
MAX_STEPS = 1000
OUTCOMES = frozenset({"succeeded", "failed", "compensated", "compensation_failed"})
# Step types no template may use (FA-03: every case without a code step).
FORBIDDEN_TYPES = frozenset({"code"})


class RegressionFormatError(ValueError):
    """The regression file does not follow ``flow.regression/1``."""


@dataclass
class CaseResult:
    name: str
    started: bool = True
    steps: list[str] = field(default_factory=list)
    outcome: str | None = None
    output: Any = None
    # (name, correlation) when the event of a signalling trigger wakes a run.
    signal: tuple[str, str | None] | None = None
    # Rendered configuration of the last plan of each step path.
    configs: dict[str, Any] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)
    # The trace of the replay (ADR 0117): every planned step with its
    # rendered configuration and the scripted result it was answered with,
    # the branch decisions and the values of ``set`` and ``transform``.
    trace: list[dict[str, Any]] = field(default_factory=list)
    decisions: list[dict[str, Any]] = field(default_factory=list)
    values: list[dict[str, Any]] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems


class _Results:
    """The scripted results of one case, consumed in order per key."""

    def __init__(self, results: Mapping[str, Any]) -> None:
        self.queues: dict[str, deque[Any]] = defaultdict(deque)
        for key, value in results.items():
            self.queues[key].extend(value if isinstance(value, list) else [value])

    def take(self, path: str) -> Record | None:
        step_id = path.rsplit("/", 1)[-1].split("[", 1)[0]
        for key in (path, step_id):
            if self.queues.get(key):
                return _record(self.queues[key].popleft(), path)
        return None


def _record(value: Any, path: str) -> Record:
    if not isinstance(value, dict):
        raise RegressionFormatError(f"result of {path} is not a mapping")
    status = value.get("status", "succeeded")
    if status == "succeeded":
        return Record("succeeded", value.get("output"), None)
    if status == "failed":
        error = value.get("error") or {}
        if not isinstance(error, dict) or "class" not in error:
            raise RegressionFormatError(f"failed result of {path} needs error.class")
        return Record("failed", None, {"class": error["class"], "detail": error.get("detail")})
    raise RegressionFormatError(f"result of {path} has unknown status {status!r}")


def forbidden_steps(workflow: Workflow) -> list[str]:
    """Pointers of steps whose type no template may use."""
    return [
        ref.pointer
        for ref in iter_steps(workflow.data)
        if ref.type.split("@", 1)[0] in FORBIDDEN_TYPES
    ]


def check(interpreter: Interpreter, text: str, regression: Mapping[str, Any]) -> list[CaseResult]:
    """Replay every case of ``regression`` against the template ``text``."""
    if regression.get("format") != FORMAT:
        raise RegressionFormatError(f"format is not {FORMAT}")
    cases = regression.get("cases")
    if not isinstance(cases, list) or not cases:
        raise RegressionFormatError("a regression file needs at least one case")
    workflow = interpreter.load(text)
    forbidden = forbidden_steps(workflow)
    results = [replay(interpreter, workflow, case) for case in cases]
    if forbidden:
        for result in results:
            result.problems.append(f"forbidden step types at {', '.join(forbidden)}")
    return results


def replay(interpreter: Interpreter, workflow: Workflow, case: Mapping[str, Any]) -> CaseResult:
    name = str(case.get("name") or "unnamed")
    event = case.get("event") or {"id": "e-1", "data": {}}
    started_at = _start(case)
    expect = case.get("expect") or {}
    result = CaseResult(name)
    triggers = workflow.spec.get("triggers") or []
    trigger = case.get("trigger") or (triggers[0]["id"] if triggers else "")
    result.started = interpreter.admits(workflow, str(trigger), event, started_at)
    if result.started:
        result.signal = interpreter.signal_of(workflow, str(trigger), event, started_at)
    if result.signal is not None:
        result.started = False
    elif result.started:
        results = _Results(case.get("results") or {})
        _Run(interpreter, workflow, event, started_at, results, result, _settings(case)).run()
    _compare(result, expect)
    return result


def _settings(case: Mapping[str, Any]) -> dict[str, Any]:
    values = case.get("settings") or {}
    if not isinstance(values, Mapping):
        raise RegressionFormatError("settings of a case is not a mapping")
    return dict(values)


def _start(case: Mapping[str, Any]) -> dt.datetime:
    value = case.get("started_at")
    if value is None:
        return DEFAULT_START
    at = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if at.tzinfo is None:
        raise RegressionFormatError("started_at needs a time zone")
    return at


@dataclass
class _Run:
    """One replayed run: the planner decides, the file answers."""

    interpreter: Interpreter
    workflow: Workflow
    event: Any
    started_at: dt.datetime
    results: _Results
    out: CaseResult
    settings: Mapping[str, Any] = field(default_factory=dict)
    records: dict[str, Record] = field(default_factory=dict)
    done: list[str] = field(default_factory=list)
    # Control values of the walk, as the checkpoint of a run keeps them.
    kept: dict[tuple[str, str], Any] = field(default_factory=dict)

    def run(self) -> None:
        try:
            self._walk()
        finally:
            _control_values(self.kept, self.out)

    def _walk(self) -> None:
        for _ in range(MAX_STEPS):
            decision = self.interpreter.decide(
                self.workflow,
                self.event,
                self.started_at,
                self.records,
                kept=self.kept,
                settings=self.settings,
            )
            if isinstance(decision, Complete):
                self.out.output = decision.output
                self.out.outcome = decision.outcome
                if decision.outcome == "failed":
                    self.out.outcome = self.compensate()
                return
            assert isinstance(decision, Extend)  # noqa: S101
            plan = decision.steps[0]
            self.out.steps.append(plan.id)
            self.out.configs[plan.id] = plan.config
            entry: dict[str, Any] = {"step": plan.id, "type": plan.type, "config": plan.config}
            self.out.trace.append(entry)
            record = self.results.take(plan.id)
            if record is None and plan.wait == "timer":
                record = Record("succeeded", None, None)
            if record is None:
                self.out.problems.append(f"no result for step {plan.id}")
                return
            entry["result"] = _result(record)
            self.records[plan.id] = record
            if record.status == "succeeded":
                self.done.append(plan.id)
        self.out.problems.append(f"more than {MAX_STEPS} steps planned")

    def compensate(self) -> str:
        """Compensate finished steps in reverse order (AR-17, ADR 0030)."""
        compensated = False
        for path in reversed(self.done):
            try:
                step, scope = self.interpreter.scope_at(
                    self.workflow,
                    self.event,
                    self.started_at,
                    self.records,
                    path,
                    settings=self.settings,
                )
            except KeyError:
                continue
            steps = step.get("compensate") or []
            if not steps:
                continue
            scope.steps[step["id"]] = {"output": self.records[path].output}
            for comp in steps:
                try:
                    plan = self.interpreter.plan_step(
                        comp, scope, f"{path}/compensate/{comp['id']}"
                    )
                except PlanFailure:
                    return "compensation_failed"
                self.out.steps.append(plan.id)
                self.out.configs[plan.id] = plan.config
                entry: dict[str, Any] = {"step": plan.id, "type": plan.type, "config": plan.config}
                self.out.trace.append(entry)
                record = self.results.take(plan.id)
                if record is None:
                    self.out.problems.append(f"no result for step {plan.id}")
                    return "compensation_failed"
                entry["result"] = _result(record)
                if record.status != "succeeded":
                    return "compensation_failed"
                scope.steps[comp["id"]] = {"output": record.output}
                compensated = True
        return "compensated" if compensated else "failed"


def _result(record: Record) -> dict[str, Any]:
    if record.status == "succeeded":
        return {"status": "succeeded", "output": record.output}
    return {"status": record.status, "error": record.error}


def _control_values(kept: Mapping[tuple[str, str], Any], out: CaseResult) -> None:
    """Branch decisions (``switch`` cases, ``repeat`` conditions) and the
    values of ``set`` and ``transform`` from the control values of the walk."""
    for (path, name), value in kept.items():
        if name.startswith("when[") or name == "until":
            out.decisions.append({"step": path, "field": name, "value": value})
        elif name in ("values", "output"):
            out.values.append({"step": path, "field": name, "value": value})


def _compare(result: CaseResult, expect: Mapping[str, Any]) -> None:
    if "signal" in expect:
        want = expect["signal"]
        got = (
            None
            if result.signal is None
            else dict(zip(("name", "correlation"), result.signal, strict=True))
        )
        if want != got:
            result.problems.append(f"signal: expected {want!r}, got {got!r}")
        return
    started = expect.get("started", True)
    if started != result.started:
        result.problems.append(f"started: expected {started}, got {result.started}")
        return
    if not started:
        return
    outcome = expect.get("outcome")
    if outcome is not None and outcome not in OUTCOMES:
        raise RegressionFormatError(f"unknown outcome {outcome!r}")
    if outcome is not None and outcome != result.outcome:
        result.problems.append(f"outcome: expected {outcome}, got {result.outcome}")
    steps = expect.get("steps")
    if steps is not None and list(steps) != result.steps:
        result.problems.append(f"steps: expected {list(steps)}, got {result.steps}")
    if "output" in expect and expect["output"] != result.output:
        result.problems.append(f"output: expected {expect['output']!r}, got {result.output!r}")
    _compare_config(result, expect.get("config", {}))


def _compare_config(result: CaseResult, expect: Any) -> None:
    if not isinstance(expect, Mapping):
        raise RegressionFormatError("expect.config is not a mapping")
    for path, want in expect.items():
        if not isinstance(want, Mapping):
            raise RegressionFormatError(f"expect.config of {path} is not a mapping")
        got = result.configs.get(path)
        if got is None:
            result.problems.append(f"config: step {path} was not planned")
            continue
        for key, value in want.items():
            if got.get(key) != value:
                result.problems.append(
                    f"config: {path}.{key} expected {value!r}, got {got.get(key)!r}"
                )
