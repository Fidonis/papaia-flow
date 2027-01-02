"""Where the content of a step comes from, and so its data class (ADR 0242).

flow-control answers this when it hands out a step of a run in debug. The
worker judges the texts by it (:mod:`papaia_flow_services.trace_content`).

The class of a workflow (``spec.data_class``) is what its author declared and a
second person released. A connection, an event or a subflow can bring more than
that into a run, and nothing refuses it. So the class of a text is the highest of
everything the run has taken data from up to that step:

============================  ===================================================
Source                        Class
============================  ===================================================
definition, its settings      the one of the workflow
start by hand, form, module   the one of the workflow
event of a provider or link   and the hint of the trigger; none: not known
event of a workflow, failure  not known
action of a provider, tool    and the one of its connection, and of the link the
                              highest its action may handle; neither: not known
memory of the company         the one of the workflow: the request to the gateway
                              names it, and the gateway adds no entry above it
state, batch                  not known: written by other runs
a call that failed            also not known, if its error holds more than codes and
                              later steps could read it
subflow, run above, the run   that of everything the other run has taken in
this one continues
compensation                  not known
============================  ===================================================

It is the run that counts and not the expression: which value an expression
read is not followed, so a step after a confidential one counts as
confidential also if it uses nothing of it. What is not in this list is not
known.

**Errors.** The message of a target can hold anything and is never shown. In the
next round of a model with tools the error stands in its transcript, where the
worker leaves it out (:mod:`papaia_flow_services.trace_content`), so that round
shows what the model was told. What it writes then, and everything after it, may
repeat the message and is not known.

``before``: the run, its first attempt, the run above it or the event that started
it is from before the release. Then everything that went into a step may be
from that time, and so may the result of a tool, which can repeat it. What a
model writes is new.

Any error gives :data:`~papaia_flow_contract.trace_content.NOT_KNOWN`. Nothing
here is stored, and no value of the run is read.
"""

from __future__ import annotations

import datetime as dt
import logging
import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any

import asyncpg

from papaia_flow_contract.registry import Registry
from papaia_flow_contract.trace_content import NOT_KNOWN, Origin, highest
from papaia_flow_definition import conversation
from papaia_flow_definition.schema import MODEL_TYPES
from papaia_flow_definition.walk import iter_triggers
from papaia_flow_engine.interface import StepPlan
from papaia_flow_engine.run_lines import RunUse, StepUse, used
from papaia_flow_interpreter.planner import BATCH_SOURCE, Interpreter, Workflow, base_type
from papaia_flow_release.environment import ConnectionBinding
from papaia_flow_services import trace_codes, workflow_events
from papaia_flow_services.failure_handler import FAILURE_SOURCE, SUBFLOW_SOURCE

log = logging.getLogger("papaia.flow.traces")

# The sources flow-api writes itself: a person or a module starts the run.
STARTED = frozenset(
    {
        "urn:papaia:flow:api",
        "urn:papaia:flow:form",
        "urn:papaia:flow:webhook",
        conversation.SOURCE,
    }
)
# Steps that bring nothing in that is not counted already.
_NOTHING_NEW = MODEL_TYPES | {
    "answer",
    "approval",
    "artifact.get",
    "artifact.put",
    "emit",
    "notify",
    "wait",
}
# Runs looked at for one step; a larger family is not known.
RUNS_MAX = 20

Connections = Callable[[], Awaitable[Mapping[str, ConnectionBinding]]]
# The highest class an action of an add-on link may handle, empty for one that names
# none; None for a provider that is no link (``links.Links.ceiling``).
LinkCeiling = Callable[[str, str], Awaitable[str | None]]


# A round of a model with tools: ``<step>[<round>]/model`` (ADR 0192).
_ROUND = re.compile(r"(?P<step>.*)\[(?P<round>\d+)\]/model")


def _round_before(path: str) -> str:
    """How the paths of the calls of the round before begin; empty for a model
    call that is told of none."""
    found = _ROUND.fullmatch(path)
    if found is None or found["round"] == "0":
        return ""
    return f"{found['step']}[{int(found['round']) - 1}]/call["


def _words(step: StepUse) -> bool:
    """Whether later steps could read words of a target in the error of a call.
    The errors of every other step are words of Flow."""
    kind, why = base_type(step.type), step.failure
    if why is None or not ("/" in kind or kind == "mcp"):
        return False
    return why.more or not all(trace_codes.listed(word) for word in why.named)


def _before(time: str | None, since: dt.datetime) -> bool:
    try:
        at = dt.datetime.fromisoformat(time or "")
        return at < since
    except (ValueError, TypeError):
        return True  # no time, or one without its zone


@dataclass
class Sources:
    pool: asyncpg.Pool
    interpreter: Interpreter
    registry: Registry
    connections: Connections | None = None
    link_ceiling: LinkCeiling | None = None

    async def of_step(
        self, run_id: int, plan: StepPlan, since: dt.datetime, *, compensation: bool = False
    ) -> dict[str, list[Any]]:
        """For the worker: the origin of what goes into the step and of what
        comes out. ``since``: when debug was released."""
        gone_in = came_out = NOT_KNOWN
        if not compensation:
            try:
                gone_in, came_out = await self._step(run_id, plan, since)
            except Exception as exc:  # noqa: BLE001 - a trace never stops a step
                log.warning("class of a content not found: %s", type(exc).__name__)
        return {
            "input": [gone_in.data_class, gone_in.before],
            "output": [came_out.data_class, came_out.before],
        }

    async def _step(self, run_id: int, plan: StepPlan, since: dt.datetime) -> tuple[Origin, Origin]:
        taken = await self._run(run_id, since, {})
        if base_type(plan.type or "") in MODEL_TYPES:
            wrote = Origin(taken.data_class)
            told = _round_before(plan.id)
            if told and taken.data_class is None:
                taken = await self._run(run_id, since, {}, told)
            return taken, wrote
        action = await self._action(plan.provider, plan.capability, plan.connection)
        return taken, Origin(highest([taken.data_class, action]), taken.before)

    async def _run(
        self, run_id: int, since: dt.datetime, seen: dict[int, bool], told: str = ""
    ) -> Origin:
        """Everything run ``run_id`` has taken in, and the runs it belongs to.
        ``told``: the calls whose errors do not count, because the worker
        leaves out their words."""
        seen[run_id] = True
        use = await used(self.pool, run_id) if len(seen) <= RUNS_MAX else None
        if use is None:
            return NOT_KNOWN
        workflow = await self.interpreter.workflow(use.deployment_digest)
        classes: list[str | None] = [workflow.spec.get("data_class")]
        before = use.created_at < since or use.first_at is None or use.first_at < since
        found = [await self._start(use, workflow, since, seen)]
        if use.retry_of is not None and use.retry_of not in seen:
            found.append(await self._run(use.retry_of, since, seen))
        for step in use.steps:
            if step.child is not None:
                if step.child not in seen:
                    found.append(await self._run(step.child, since, seen))
            else:
                classes.append(await self._taken(step, workflow))
                if _words(step) and not (told and step.path.startswith(told)):
                    classes.append(None)
        return Origin(
            highest([*classes, *(f.data_class for f in found)]),
            before or any(f.before for f in found),
        )

    async def _start(
        self, use: RunUse, workflow: Workflow, since: dt.datetime, seen: dict[int, bool]
    ) -> Origin:
        """What started the run."""
        own = workflow.spec.get("data_class")
        if use.above_run is not None:
            if use.above_run in seen:
                return Origin(own)
            return await self._run(use.above_run, since, seen) if use.above_run else NOT_KNOWN
        if use.source in STARTED and not use.by_event:
            # A run started again keeps the time of the first one.
            return Origin(own, _before(use.time, since))
        if use.source is None or use.source in (FAILURE_SOURCE, SUBFLOW_SOURCE, BATCH_SOURCE):
            return NOT_KNOWN
        # An event. Without one of its own the run repeats or continues another.
        before = not use.by_event or _before(use.time, since)
        return Origin(await self._events(workflow), before)

    async def _events(self, workflow: Workflow) -> str | None:
        """The highest class the triggers of ``workflow`` name for their events."""
        hints: list[str | None] = []
        for trigger, _ in iter_triggers(workflow.data):
            provider, slash, name = base_type(str(trigger.get("type", ""))).partition("/")
            if slash:
                hints.append(await self._hint(provider, name))
        return highest(hints)

    async def _hint(self, provider: str, name: str) -> str | None:
        if provider == workflow_events.PROVIDER:
            return None  # the class of its sender says nothing of what that one took in
        manifest = (await self.registry.target(provider)).approved_manifest or {}
        for trigger in manifest.get("spec", {}).get("triggers", []):
            if trigger.get("name") == name:
                hint = trigger.get("data_class_hint")
                return hint if isinstance(hint, str) else None
        return None

    async def _taken(self, step: StepUse, workflow: Workflow) -> str | None:
        """The class of what a step gave back, for one that may bring in more
        than what went into it."""
        kind, own = base_type(step.type), str(workflow.spec.get("data_class"))
        if "/" in kind or kind == "mcp":
            return await self._action(step.provider, step.capability, step.connection)
        if kind == "wait_signal":
            # Somebody of the workflow sends a signal, or an event of its triggers.
            events = any("/" in str(t.get("type", "")) for t, _ in iter_triggers(workflow.data))
            return await self._events(workflow) if events else own
        # The start of a subflow that gave no run: refused, with words of Flow.
        return own if kind in _NOTHING_NEW or kind == "subflow" else None

    async def _action(
        self, provider: str | None, capability: str | None, connection: str | None
    ) -> str | None:
        classes: list[str | None] = []
        if connection:
            binding = None
            if self.connections is not None:
                binding = (await self.connections()).get(connection)
            classes.append(binding.data_class if binding is not None else None)
        if self.link_ceiling is not None and provider:
            ceiling = await self.link_ceiling(provider, str(capability))
            if ceiling is not None:
                classes.append(ceiling)
        return highest(classes)
