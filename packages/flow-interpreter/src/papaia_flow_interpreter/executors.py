"""Execution of effect steps: worker loop, compensator and stand-ins (WP5).

The worker claims steps, writes the attempt mark directly before the call and
reports the result (AR-13). Real providers (llm, mail, MCP, external
providers) arrive with M4 and the worker protocol (WP8); until then every
effect type has a stand-in that records the call and returns a scripted
result. ``artifact.*`` and ``state.*`` have small in-memory stand-ins with the
semantics of the real ones (content address, compare-and-set).
"""

from __future__ import annotations

import asyncio
import datetime as dt
import hashlib
import json
from collections import defaultdict, deque
from dataclasses import dataclass, field
from typing import Any, Protocol

from papaia_flow_definition.sections import step_mode
from papaia_flow_engine.interface import (
    Claim,
    CompensationClaim,
    ExecutionLayer,
    StepPlan,
    step_key,
)
from papaia_flow_engine.retry import Outcome
from papaia_flow_interpreter.planner import (
    Interpreter,
    PlanFailure,
    Record,
    Workflow,
    base_type,
)


@dataclass(frozen=True)
class Call:
    run_id: int
    step_id: str
    type: str
    config: Any
    idempotency_key: str
    attempt: int
    data_class: str
    run_as: dict[str, Any]
    compensation: bool = False


@dataclass(frozen=True)
class Result:
    outcome: Outcome
    output: Any = None
    retry_after: float | None = None


class Executor(Protocol):
    async def execute(self, call: Call) -> Result: ...


@dataclass
class Recorder:
    """Stand-in for providers of M4: records calls, returns scripted results.

    Results are scripted per step path or per step id (the last part of the
    path); without a script a call succeeds with ``{"recorded": <type>}``.
    """

    calls: list[Call] = field(default_factory=list)
    scripts: dict[str, deque[Result]] = field(default_factory=lambda: defaultdict(deque))

    def script(self, step: str, *results: Result) -> None:
        self.scripts[step].extend(results)

    async def execute(self, call: Call) -> Result:
        self.calls.append(call)
        for key in (call.step_id, call.step_id.rsplit("/", 1)[-1].split("[", 1)[0]):
            if self.scripts.get(key):
                return self.scripts[key].popleft()
        return Result(Outcome.OK, {"recorded": base_type(call.type)})


@dataclass
class MemoryArtifacts:
    """``artifact.put`` / ``artifact.get`` with content addresses, bound to
    the run that put them (ADR 0125): an address can be computed from the
    content, so it proves nothing. A foreign or unknown address is refused
    alike, so the answer tells nothing about other runs."""

    blobs: dict[tuple[int, str], Any] = field(default_factory=dict)

    async def execute(self, call: Call) -> Result:
        if base_type(call.type) == "artifact.put":
            content = call.config.get("content")
            raw = json.dumps(content, sort_keys=True).encode()
            ref = "sha256:" + hashlib.sha256(raw).hexdigest()
            self.blobs[(call.run_id, ref)] = content
            return Result(Outcome.OK, {"ref": ref, "name": call.config.get("name")})
        ref = call.config.get("ref")
        if (call.run_id, ref) not in self.blobs:
            return Result(Outcome.PERMANENT, {"class": "artifact_not_of_run", "ref": ref})
        return Result(Outcome.OK, {"ref": ref, "content": self.blobs[(call.run_id, ref)]})


@dataclass
class MemoryState:
    """``state.get`` / ``state.set`` per workflow or folder, compare-and-set."""

    values: dict[tuple[str, str], Any] = field(default_factory=dict)

    async def execute(self, call: Call) -> Result:
        key = (str(call.config["scope"]), str(call.config["key"]))
        if base_type(call.type) == "state.get":
            return Result(Outcome.OK, {"value": self.values.get(key)})
        if "expected" in call.config and self.values.get(key) != call.config["expected"]:
            return Result(Outcome.CONFLICT, {"value": self.values.get(key)})
        self.values[key] = call.config["value"]
        return Result(Outcome.OK, {"value": call.config["value"]})


class Executors:
    """Executor per step type; provider types fall back to the recorder."""

    def __init__(self, recorder: Recorder | None = None) -> None:
        self.recorder = recorder or Recorder()
        self.artifacts = MemoryArtifacts()
        self.state = MemoryState()
        self._by_type: dict[str, Executor] = {
            "artifact.put": self.artifacts,
            "artifact.get": self.artifacts,
            "state.get": self.state,
            "state.set": self.state,
        }

    def register(self, type_name: str, executor: Executor) -> None:
        self._by_type[type_name] = executor

    async def execute(self, call: Call) -> Result:
        executor = self._by_type.get(base_type(call.type), self.recorder)
        return await executor.execute(call)


def build_call(workflow: Workflow, run_id: int, plan: StepPlan, key: str, attempt: int) -> Call:
    spec = workflow.spec
    return Call(
        run_id=run_id,
        step_id=plan.id,
        type=plan.type or "",
        config=plan.config,
        idempotency_key=key,
        attempt=attempt,
        data_class=str(spec["data_class"]),
        # The identity of the step's section (AR-06, ADR 0092).
        run_as=step_mode(workflow.data, plan.id),
    )


class Worker:
    """Claims effect steps and executes them (one process, M1)."""

    def __init__(
        self,
        layer: ExecutionLayer,
        interpreter: Interpreter,
        executors: Executors,
        name: str = "worker-1",
    ) -> None:
        self.layer = layer
        self.interpreter = interpreter
        self.executors = executors
        self.name = name

    async def step(self, slots: int = 10) -> int:
        claims = await self.layer.claim(self.name, slots)
        for claim in claims:
            await self._run(claim)
        return len(claims)

    async def _run(self, claim: Claim) -> None:
        assert claim.plan is not None  # noqa: S101 - planned runs carry their plan
        view = await self.layer.run(claim.run_id)
        workflow = await self.interpreter.workflow(view.deployment_digest)
        call = build_call(workflow, claim.run_id, claim.plan, claim.idempotency_key, claim.attempt)
        await self.layer.mark(claim)
        remaining = (claim.deadline - dt.datetime.now(dt.UTC)).total_seconds()
        try:
            result = await asyncio.wait_for(self.executors.execute(call), max(remaining, 0.001))
        except TimeoutError:
            result = Result(Outcome.UNKNOWN_OUTCOME, {"error": "step timeout"})
        except Exception as exc:  # noqa: BLE001 - the call may have had an effect
            result = Result(Outcome.UNKNOWN_OUTCOME, {"error": type(exc).__name__})
        await self.layer.report(claim, result.outcome, result.output, result.retry_after)


@dataclass(frozen=True)
class CompensationStep:
    """Next call of a compensation, or the end (``plan`` is ``None``)."""

    ok: bool
    plan: StepPlan | None = None
    call: Call | None = None


class CompensationRenderer:
    """Renders the ``compensate`` steps of one finished step, one at a time.

    ``outputs`` are the outputs of the compensation steps already executed;
    a later step may refer to them, so it is rendered only after them. The
    renderer keeps no state: a remote worker sends the outputs back
    (ADR 0036). If an earlier attempt was marked but never reported
    (``unfinished``), an ``at_most_once`` step is not called again: the
    compensation fails and the run ends in ``compensation_failed``.
    """

    def __init__(self, layer: ExecutionLayer, interpreter: Interpreter) -> None:
        self.layer = layer
        self.interpreter = interpreter

    async def next(self, claim: CompensationClaim, outputs: list[Any]) -> CompensationStep:
        run_id = claim.run_id
        view = await self.layer.run(run_id)
        workflow = await self.interpreter.workflow(view.deployment_digest)
        path = claim.path
        records = {s.id: Record(s.status, s.output, s.error) for s in view.steps}
        assert view.started_at is not None  # noqa: S101
        settings = await self.interpreter.settings_of(workflow, run_id, view.input, view.origin_run)
        step, scope = self.interpreter.scope_at(
            workflow, view.input, view.started_at, records, path, settings=settings
        )
        scope.steps[step["id"]] = {"output": records[path].output}
        steps = step["compensate"]
        if len(outputs) > len(steps):
            return CompensationStep(ok=False)
        for comp, output in zip(steps, outputs, strict=False):
            scope.steps[comp["id"]] = {"output": output}
        if len(outputs) == len(steps):
            return CompensationStep(ok=True)
        comp = steps[len(outputs)]
        try:
            plan = self.interpreter.plan_step(comp, scope, f"{path}/compensate/{comp['id']}")
        except PlanFailure:
            return CompensationStep(ok=False)  # the compensation cannot be rendered
        if plan.wait is not None:
            return CompensationStep(ok=False)  # waiting steps cannot compensate (ADR 0030)
        if claim.unfinished > 0 and plan.repeatability == "at_most_once":
            return CompensationStep(ok=False)
        key = plan.idempotency_key or step_key(run_id, plan.id)
        call = build_call(workflow, run_id, plan, key, claim.attempt)
        return CompensationStep(
            ok=True, plan=plan, call=Call(**{**call.__dict__, "compensation": True})
        )


class Compensator:
    """Runs the ``compensate`` steps of finished steps in reverse order (AR-17).

    Each compensation is claimed with a fenced lease and marked directly
    before the first call (ADR 0033); the steps are rendered one by one by
    :class:`CompensationRenderer`.
    """

    def __init__(
        self,
        layer: ExecutionLayer,
        interpreter: Interpreter,
        executors: Executors,
        worker: str = "compensator",
    ) -> None:
        self.layer = layer
        self.renderer = CompensationRenderer(layer, interpreter)
        self.executors = executors
        self.worker = worker

    async def step(self) -> int:
        done = 0
        while (claim := await self.layer.claim_compensation(self.worker)) is not None:
            await self._one(claim)
            done += 1
        return done

    async def _one(self, claim: CompensationClaim) -> None:
        await self.layer.mark_compensation(claim)
        outputs: list[Any] = []
        while True:
            nxt = await self.renderer.next(claim, outputs)
            if nxt.call is None:
                ok = nxt.ok
                break
            result = await self.executors.execute(nxt.call)
            if result.outcome is not Outcome.OK:
                ok = False
                break
            outputs.append(result.output)
        await self.layer.report_compensation(claim, ok)


async def drive(
    layer: ExecutionLayer, worker: Worker, compensator: Compensator, rounds: int = 200
) -> None:
    """Run claims, timers and compensations until nothing moves (tests, M1)."""
    for _ in range(rounds):
        moved = await worker.step() + await compensator.step() + await layer.wake_due()
        if not moved:
            return
    raise RuntimeError(f"still moving after {rounds} rounds")
