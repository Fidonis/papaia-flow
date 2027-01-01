"""The trace of a run as flow-control sees it (ADR 0237).

flow-control knows the definition of a run, so it names what a span may say:
the workflow, the declared step and the tool a model asked for. It hands the
names out with the claim, and the worker puts them on its spans. The workflow,
its steps and its tools in a folder of a single person are named by that person alone
and nobody else approved them; they are sent as ``other``.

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
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from papaia_flow_contract import tracing
from papaia_flow_definition.walk import iter_steps
from papaia_flow_engine.interface import Claim, RunEnding, RunView
from papaia_flow_interpreter.executors import Result
from papaia_flow_interpreter.planner import base_type
from papaia_flow_interpreter.tool_rounds import calls_of
from papaia_flow_services import trace_codes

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


@dataclass
class RunTraces:
    tracer: tracing.Tracer
    layer: EndingLayer
    # Whether a single person alone reaches a folder (``AccessStore.private``).
    private: Callable[[str], Awaitable[bool]]
    _queue: deque[Callable[[], Awaitable[None]]] = field(default_factory=deque)

    async def _own(self, folder: str) -> bool:
        """Names of a private folder do not leave Flow; neither do those of
        a folder that cannot be looked up."""
        try:
            return await self.private(folder)
        except Exception as exc:  # noqa: BLE001 - a trace never stops a step
            log.warning("folder of a trace not read: %s", type(exc).__name__)
            return True

    async def names(self, data: dict[str, Any], view: RunView, path: str) -> dict[str, str]:
        """What the spans of the step at ``path`` say of the definition."""
        steps = {str(ref.step.get("id")): ref.step for ref in iter_steps(data)}
        step_id = declared_step(steps, path)
        tool = asked_tool(steps.get(step_id, {}), view, path)
        out = {"workflow": view.workflow, "step_id": step_id}
        if tool is not None:
            out["tool"] = tool
        if await self._own(view.folder):
            return dict.fromkeys(out, tracing.OTHER)
        return out

    def finished(self, run_id: int) -> None:
        """A run has ended: send its root span soon."""
        self._add(functools.partial(self._run, run_id))

    def step(self, done: OwnStep) -> None:
        """A step flow-control executed itself has ended."""
        self._add(functools.partial(self._step, done))

    def _add(self, work: Callable[[], Awaitable[None]]) -> None:
        if len(self._queue) < QUEUE_MAX:
            self._queue.append(work)

    async def _run(self, run_id: int) -> None:
        ending = await self.layer.ending(run_id)
        root = tracing.TraceContext.parse(ending.traceparent if ending else None)
        if ending is None or root is None:
            return
        start, end = _ns(ending.started_at), _ns(ending.finished_at)
        span = tracing.Span(tracing.RUN, root, "", tracing.INTERNAL, start, end)
        own = await self._own(ending.folder)
        span.set("flow.workflow", tracing.OTHER if own else ending.workflow)
        span.end(*trace_codes.of_run(ending))
        self.tracer.add(span)

    async def _step(self, done: OwnStep) -> None:
        claim = done.claim
        root = tracing.TraceContext.parse(claim.traceparent)
        if root is None:
            return
        names = await self.names(done.data, done.view, claim.step_id)
        span = tracing.Span(
            tracing.STEP,
            root.child(),
            root.span_id,
            tracing.INTERNAL,
            done.start_ns,
            done.end_ns,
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
        while not stop.is_set():
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), EVERY_S)
            await self.collect()
        # The tracer may have sent its last batch before.
        await self.tracer.flush()
