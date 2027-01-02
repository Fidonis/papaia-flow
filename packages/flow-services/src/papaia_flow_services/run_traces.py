"""The trace of a run as flow-control sees it (ADR 0237).

flow-control knows the definition of a run, so it names what a span may say:
the workflow, the declared step and the tool a model asked for. It hands the
names out with the claim, and the worker puts them on its spans and adds none
of its own: a rendered configuration can hold data of the run, also in the name
of a target. Provider and action are named only as the approved registration
of the provider lists them, a model only if it has a route. The workflow, its
steps and its tools in a folder at most one person reaches are named by that
person alone and nobody else approved them; they are sent as ``other``.

flow-control also sends the root span ``flow.run`` once a run has ended, and a
``flow.step`` for each step it executes itself. Both wait in a queue and are
read and sent in the background: no run and no claim waits for them. A full
queue drops them, and a process that dies loses them; a trace is no evidence.

Nothing of this runs without an OTLP endpoint.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import functools
import logging
import re
from collections import deque
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol

from papaia_flow_contract import tracing
from papaia_flow_contract.registry import Target
from papaia_flow_definition.schema import MODEL_TYPES
from papaia_flow_definition.walk import iter_steps
from papaia_flow_engine.interface import Claim, RunEnding, RunView, StepPlan
from papaia_flow_interpreter.executors import Call, Result
from papaia_flow_interpreter.planner import base_type
from papaia_flow_interpreter.tool_rounds import calls_of
from papaia_flow_services import trace_codes
from papaia_flow_services.capability_approval import hashes
from papaia_flow_services.trace_known import Known
from papaia_flow_services.trace_modes import TraceModes
from papaia_flow_services.trace_sources import Sources

log = logging.getLogger("papaia.flow.traces")

QUEUE_MAX = 2048
EVERY_S = 1.0
# A call a model asked for: ``<step>[<round>]/call[<index>]`` (ADR 0192).
_TOOL_CALL = re.compile(r"(?P<round>.*\[\d+\])/call\[(?P<index>\d+)\]")
_EPOCH = dt.datetime(1970, 1, 1, tzinfo=dt.UTC)


@dataclass(frozen=True)
class OwnStep:
    """A step flow-control executed itself."""

    claim: Claim
    data: dict[str, Any]  # the definition
    view: RunView
    step_type: str
    result: Result
    start_ns: int
    end_ns: int


class EndingLayer(Protocol):
    async def ending(self, run_id: int) -> RunEnding | None: ...


def _ns(at: dt.datetime) -> int:
    return (at - _EPOCH) // dt.timedelta(microseconds=1) * 1000


def declared_step(steps: dict[str, dict[str, Any]], path: str) -> str:
    """The id of the declared step a plan ``path`` belongs to: the innermost
    one it names, without iterations and the parts Flow adds (``/model``)."""
    parts = [part.split("[", 1)[0] for part in path.split("/")]
    if len(parts) > 1 and parts[-1] in ("model", "call"):
        above = steps.get(parts[-2])
        if above is not None and base_type(str(above.get("type", ""))) == "llm.tools":
            return parts[-2]
    return next((part for part in reversed(parts) if part in steps), tracing.OTHER)


def asked_tool(step: dict[str, Any], view: RunView, path: str) -> str | None:
    """The tool of a call a model asked for, by the name the step offered it
    under; None for any other step."""
    found = _TOOL_CALL.fullmatch(path)
    if found is None or "tools" not in step:
        return None
    asked = f"{found['round']}/model"
    output = next((s.output for s in view.steps if s.id == asked), None)
    calls = calls_of(output)
    index = int(found["index"])
    name = calls[index].name if index < len(calls) else ""
    offered = {str(t.get("name")) for t in step["tools"]}
    return name if name in offered else tracing.OTHER


def registered(target: Target | None, step_type: str) -> dict[str, str]:
    """Provider and action of ``step_type`` if the approved registration of
    the provider lists the action, else nothing: the name may come from the
    input of the run."""
    if target is None or step_type not in hashes(target.approved_manifest):
        return {}
    provider, _, action = base_type(step_type).partition("/")
    return {"provider": provider, "action": action}


@dataclass
class RunTraces:
    tracer: tracing.Tracer
    layer: EndingLayer
    # Which runs may leave something at the collector (ADR 0240).
    modes: TraceModes
    # Whether at most one person reaches a folder (``AccessStore.unshared``).
    private: Callable[[str], Awaitable[bool]]
    # Whether the installation has a route for a model; a step may render the
    # name of its model with data of the run.
    routed: Callable[[str], bool] = lambda _model: False
    # The classes of what a step takes in and gives back (ADR 0242); None: no
    # content.
    sources: Sources | None = None
    # The credentials that the data of a run names, for the worker that asks.
    known: Known | None = None
    _queue: deque[Callable[[], Awaitable[None]]] = field(default_factory=deque)

    async def _own(self, folder: str) -> bool:
        """Names of a private folder do not leave Flow; neither do those of
        a folder that cannot be looked up."""
        try:
            return await self.private(folder)
        except Exception as exc:  # noqa: BLE001 - a trace never stops a step
            log.warning("folder of a trace not read: %s", type(exc).__name__)
            return True

    async def names(
        self, data: dict[str, Any], view: RunView, path: str, action: Mapping[str, str]
    ) -> dict[str, str]:
        """What the spans of the step at ``path`` say of the definition, and
        of the :func:`registered` ``action`` it calls."""
        steps = {str(ref.step.get("id")): ref.step for ref in iter_steps(data)}
        step_id = declared_step(steps, path)
        tool = asked_tool(steps.get(step_id, {}), view, path)
        out = {"workflow": view.workflow, "step_id": step_id}
        if tool is not None:
            out["tool"] = tool
        if await self._own(view.folder):
            out = dict.fromkeys(out, tracing.OTHER)
        return {**out, **action}

    async def handed(  # noqa: PLR0913 - the facts of one call
        self,
        data: dict[str, Any],
        view: RunView,
        call: Call,
        *,
        target: Target | None,
        kind: str,
    ) -> dict[str, str]:
        """The names for a worker. Never an error: a claim does not fail for
        its trace, its spans then say ``other``."""
        try:
            names = await self.names(data, view, call.step_id, registered(target, kind))
            config = call.config if isinstance(call.config, dict) else {}
            model = config.get("model")
            if base_type(call.type) in MODEL_TYPES and self.routed(str(model)):
                names["model"] = str(model)
            return names
        except Exception as exc:  # noqa: BLE001 - see above
            log.warning("names of a trace not found: %s", type(exc).__name__)
            return {}

    async def content(
        self, call: Call, plan: StepPlan, mode: tracing.Mode, worker: str = ""
    ) -> dict[str, Any]:
        """Where the content of a step comes from, for the ``worker``; empty unless
        content of the run may be recorded right now."""
        if self.sources is None or not mode.records:
            return {}
        try:
            since = await self.modes.debug.released_at(call.run_id)
        except Exception as exc:  # noqa: BLE001 - a trace never stops a step
            log.warning("debug of a run not read: %s", type(exc).__name__)
            return {}
        if since is None:
            return {}
        found = await self.sources.of_step(call.run_id, plan, since, compensation=call.compensation)
        if self.known is not None and worker:
            model = base_type(plan.type or "") in MODEL_TYPES
            self.known.handed(call.run_id, worker, call.config, model=model)
        return {"content": found}

    async def credentials(self, run_id: int, worker: str) -> dict[str, Any] | None:
        """What the data of a run names, while content of it may be recorded."""
        if self.known is None:
            return None
        mode = (await self.modes.of([run_id])).get(run_id)
        if mode is None or not mode.records:
            return None
        return await self.known.of(run_id, worker)

    def finished(self, run_id: int) -> None:
        """A run has ended: send its root span soon."""
        if self.known is not None:
            self.known.ended(run_id)
        self._add(functools.partial(self._run, run_id))

    def step(self, done: OwnStep) -> None:
        """A step flow-control executed itself has ended."""
        self._add(functools.partial(self._step, done))

    def _add(self, work: Callable[[], Awaitable[None]]) -> None:
        if len(self._queue) < QUEUE_MAX:
            self._queue.append(work)

    async def _run(self, run_id: int) -> None:
        ending = await self.layer.ending(run_id)
        # Only its own trace: the one of the caller or event never leaves Flow.
        root = tracing.TraceContext.parse(ending.own_trace if ending else None)
        if ending is None or root is None:
            return
        start, end = _ns(ending.started_at), _ns(ending.finished_at)
        span = tracing.Span(tracing.RUN, root, "", tracing.INTERNAL, start, end, run=run_id)
        own = await self._own(ending.folder)
        span.set("flow.workflow", tracing.OTHER if own else ending.workflow)
        span.end(*trace_codes.of_run(ending))
        self.tracer.add(span)

    async def _step(self, done: OwnStep) -> None:
        claim = done.claim
        root = tracing.TraceContext.parse(claim.own_trace)
        if root is None:
            return
        names = await self.names(done.data, done.view, claim.step_id, {})
        span = tracing.Span(
            tracing.STEP,
            root.child(),
            root.span_id,
            tracing.INTERNAL,
            done.start_ns,
            done.end_ns,
            run=claim.run_id,
        )
        span.set("flow.workflow", names["workflow"])
        span.set("flow.step_id", names["step_id"])
        span.set("flow.step_type", base_type(done.step_type))
        span.set("flow.attempt", claim.attempt)
        span.end(*trace_codes.of_step(done.result.outcome.value, done.result.output))
        self.tracer.add(span)

    async def collect(self) -> None:
        """Hand the spans that wait to the export."""
        while self._queue:
            work = self._queue.popleft()
            try:
                await work()
            except Exception as exc:  # noqa: BLE001 - one lost span, not the loop
                log.warning("span not recorded: %s", type(exc).__name__)

    async def run(self, stop: asyncio.Event) -> None:
        async def work() -> None:
            # At least once, also when the process ends before this begins.
            while True:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(stop.wait(), EVERY_S)
                await self.collect()
                if stop.is_set():
                    break
            # The tracer may have sent its last batch before.
            await self.tracer.flush()

        # Beside the tracer, within the same time: flow-control gives up the
        # leadership only after both.
        await tracing.until_ended(stop, work())
        if self.known is not None:
            self.known.close()
