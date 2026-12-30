"""The interpreter as planner of the execution layer (ADR 0029, ADR 0030).

A run is planned step by step. Each time the planned steps are done, the
definition is walked again from the start over the recorded steps (replay):
control steps (``switch``, ``for``, ``repeat``, ``parallel``, ``try``,
``block``, ``set``, ``transform``, ``data``, ``validate``, ``end``) are evaluated inline,
recorded effect and wait steps contribute their output, and the first effect
or wait step that has no record yet is returned as the next step. The walk is
deterministic: ``now`` is the start time of the run, and every expression sees
only the trigger, the outputs of earlier steps and the loop item.

Step ids of the execution layer are paths through the definition that include
the iteration, e.g. ``each[2]/send`` or ``guard/catch/report``; they are the
step part of the idempotency key (AR-13).
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import functools
import json
import logging
import re
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

from papaia_flow_definition import closed_schema, conversation
from papaia_flow_definition import settings as setting_rules
from papaia_flow_definition.interpolation import InterpolationError, interpolate
from papaia_flow_definition.mcp import provider_name
from papaia_flow_definition.schema import NOTE_MAX_LENGTH
from papaia_flow_definition.strict_yaml import load
from papaia_flow_definition.validator import ValidatorSettings, validate_text
from papaia_flow_definition.walk import iter_steps, nested_ids
from papaia_flow_engine.interface import (
    SYNC_STEP_MAX_S,
    Complete,
    Extend,
    PlanContext,
    RunStart,
    StepPlan,
)
from papaia_flow_engine.retry import DEFAULT_ATTEMPTS
from papaia_flow_engine.run_identity import EVENT_NO_SA, RunIdentity, RunIdentityError, for_run
from papaia_flow_interpreter import tool_rounds
from papaia_flow_interpreter.calendar import is_business
from papaia_flow_interpreter.dataops import DataError
from papaia_flow_interpreter.dataops import apply as apply_data
from papaia_flow_interpreter.evaluator import Evaluator, ExpressionFailedError

log = logging.getLogger("papaia.flow.planner")


def trigger_kind(type_name: str) -> str:
    """The trigger of the run identity (D-06) for a trigger type: a schedule,
    a webhook, a start by hand or form, a start by another module (``api``,
    ``mcp``), anything else (providers, links, other workflows) an event."""
    base = type_name.partition("@")[0]
    if base in ("manual", "form"):
        return base
    if base in ("api", "mcp"):
        return "module"
    if base.startswith("schedule/"):
        return "schedule"
    if base == "webhook" or base.startswith("webhook/"):
        # ``webhook@1``: a person's token (ADR 0169); ``webhook/*``: a system.
        return "webhook"
    return "event"


# A finished child run wakes the subflow step of its parent (ADR 0064).
SUBFLOW_SIGNAL = "subflow.done"
# A finished batch wakes its step (ADR 0078). Only flow-control starts runs
# with this source: trigger sources are urn:papaia:flow:<workflow>:<trigger>,
# manual starts urn:papaia:flow:api, so no event from outside can name it.
BATCH_SIGNAL = "batch.done"
BATCH_SOURCE = "urn:papaia:flow:batch"
BATCH_SIZE = 500  # GW-16 default
BATCH_PARALLEL = 8  # GW-16 default
# The values of the parent a chunk takes along (GW-01: one inline output).
BATCH_FRAME_MAX = 64 * 1024
# Detail of a row error kept in the error list.
ROW_ERROR_DETAIL_MAX = 500
CONTROL = frozenset(
    {
        "switch",
        "for",
        "repeat",
        "parallel",
        "try",
        "block",
        "set",
        "transform",
        "data",
        "validate",
        "end",
        "llm.tools",
    }
)
WAITS = frozenset({"wait", "wait_signal", "approval"})
# Outcomes of the review task of a rejected checked pass (ADR 0094).
REVIEW_OUTCOMES = ("approve", "reject")
# Fields every step has; everything else of an effect step is its configuration.
COMMON = frozenset(
    {
        "id",
        "type",
        "title",
        "description",
        "ui",
        "when",
        "timeout",
        "retry",
        "on_error",
        "idempotency_key",
        "compensate",
        # The test set of an ``llm`` step is checked at release (ADR 0083);
        # a run never sends it.
        "tests",
    }
)
# AR-13: without a declared idempotency key only reads are repeatable.
SAFE = frozenset({"llm", "llm.tools", "artifact.get", "state.get"})
DEFAULT_STEP_TIMEOUT_S = 300.0  # GW-21

_DURATION = re.compile(r"^([1-9][0-9]*)(ms|s|m|h|d|bh|bd)$")
# Working hours and days (bh, bd) are computed by flow-control from the
# calendar of the folder (ADR 0077); seconds() is the plain fallback.
_UNIT_SECONDS = {"ms": 0.001, "s": 1, "m": 60, "h": 3600, "d": 86400, "bh": 3600, "bd": 86400}


class DefinitionNotRunnableError(ValueError):
    """The definition is invalid or uses a step type not run in this milestone."""


def seconds(duration: str) -> float:
    match = _DURATION.match(duration)
    if match is None:
        raise ValueError(f"invalid duration {duration!r}")
    return int(match.group(1)) * _UNIT_SECONDS[match.group(2)]


def base_type(type_name: str) -> str:
    return type_name.split("@", 1)[0]


@dataclass(frozen=True)
class Record:
    status: str
    output: Any
    error: Any


@dataclass
class _Scope:
    trigger: Any
    now: dt.datetime
    records: Mapping[str, Record]
    steps: dict[str, Any] = field(default_factory=dict)
    item: Any = None
    local: Any = None
    # Steps of the round before in the innermost repeat body (ADR 0105).
    previous: dict[str, Any] = field(default_factory=dict)
    catching: int = 0  # > 0 inside try or parallel(any): failures come back to the walk
    env: Mapping[str, Any] = field(default_factory=dict)
    # Replay checkpoint of the run (ADR 0063): control values already
    # computed in an earlier decision, by step path and field.
    kept: dict[tuple[str, str], Any] | None = None
    subflows: Mapping[int, str] = field(default_factory=dict)
    batches: Mapping[int, BatchInfo] = field(default_factory=dict)
    # Values of the settings block the run started with (ADR 0117).
    settings: Mapping[str, Any] = field(default_factory=dict)

    def data(self) -> dict[str, Any]:
        return {
            "trigger": self.trigger,
            "steps": self.steps,
            "env": dict(self.env),
            "input": self.local,
            "now": self.now,
            "item": self.item,
            "previous": self.previous,
            "settings": dict(self.settings),
        }


class _Next(Exception):  # noqa: N818 - control flow of the walk, not an error
    def __init__(self, step: StepPlan) -> None:
        self.step = step


class _End(Exception):  # noqa: N818
    def __init__(self, outcome: str, output: Any) -> None:
        self.outcome = outcome
        self.output = output


def _on_failure(step: dict[str, Any], scope: _Scope) -> str:
    """``continue`` inside ``try`` or with ``on_error: continue``: the walk
    handles the failure (ADR 0029); otherwise the run ends."""
    return "continue" if scope.catching or step.get("on_error") == "continue" else "end"


class PlanFailure(Exception):  # noqa: N818 - a failed step or expression, handled by try
    def __init__(self, path: str, error: Any) -> None:
        super().__init__(path)
        self.path = path
        self.error = error


def _log_expression(run: Any, failure: PlanFailure) -> None:
    """The reason a run ends at an expression, by its code: the message of the
    evaluation can hold data of the run and stays with the run (#242)."""
    error = failure.error
    if run is not None and isinstance(error, dict) and error.get("class") == "expression":
        run_id = run[1] if isinstance(run, tuple) else run
        log.warning("run %s fails at step %s: %s", run_id, failure.path, error.get("code"))


class _Found(Exception):  # noqa: N818
    def __init__(self, step: dict[str, Any], scope: _Scope) -> None:
        self.step = step
        self.scope = scope


@dataclass(frozen=True)
class BatchInfo:
    """What the body of a batch reads from outside it: a chunk run takes
    these values of the parent along (ADR 0078)."""

    pointer: str
    steps: frozenset[str]
    trigger: bool
    input: bool


@dataclass(frozen=True)
class Workflow:
    """A validated definition, addressed by the deployment digest of its
    release (AR-05); ``env`` holds the values pinned in its lock file
    (spec change 32), None for a run that reads the values of the process."""

    digest: str
    data: dict[str, Any]
    env: Mapping[str, Any] | None = None
    # Deployment digest of each subflow step (by id of the step), from the
    # definition or the lock file (AR-42: subflows only by digest).
    subflows: Mapping[int, str] = field(default_factory=dict)
    # Capability hash per step type from the lock file of the release
    # (SE-11, T-40); empty for a dry run or a deployment without a lock file.
    capabilities: Mapping[str, str] = field(default_factory=dict)
    # Batch steps (ADR 0078) by id of the step, and by JSON Pointer for the
    # runs of their chunks.
    batches: Mapping[int, BatchInfo] = field(default_factory=dict)
    batch_steps: Mapping[str, dict[str, Any]] = field(default_factory=dict)
    # The person a workflow in mode 'owner' runs as: the submitter of its
    # active release, stored at activation (ADR 0214); empty otherwise.
    owner: str = ""

    @property
    def name(self) -> str:
        return str(self.data["metadata"]["name"])

    @property
    def folder(self) -> str:
        return str(self.data["metadata"]["folder"])

    @property
    def spec(self) -> dict[str, Any]:
        spec: dict[str, Any] = self.data["spec"]
        return spec


CHECKPOINT_RUNS = 1024  # runs whose replay checkpoint stays in memory
# Where the checkpoint of a run keeps its pinned settings (no step path is empty).
_PINNED = ("", "settings")


class Interpreter:
    """Planner of runs of the loaded workflows (implements ``Planner``)."""

    def __init__(
        self,
        evaluator: Evaluator | None = None,
        env: Mapping[str, Any] | None = None,
        validation: ValidatorSettings | None = None,
    ) -> None:
        self.evaluator = evaluator or Evaluator()
        # The rules a loaded definition is checked against: those of the
        # installation, so a person run that waits loads only where the
        # delegation key is configured (addendum to ADR 0137).
        self.validation = validation or ValidatorSettings()
        self.workflows: dict[str, Workflow] = {}
        # Values of the environment (``env.*``) for workflows without pinned
        # values (loaded without a lock file, or from before spec change 32).
        self.env: Mapping[str, Any] = dict(env or {})
        # Loads the deployment of a digest that is not loaded yet (a run of a
        # superseded deployment after a restart); set by the service.
        self.loader: Callable[[str], Awaitable[None]] | None = None
        # Replay checkpoints of the most recent runs (ADR 0063), in memory:
        # lost on a restart, rebuilt by the next replay.
        self.checkpoints: OrderedDict[Any, dict[tuple[str, str], Any]] = OrderedDict()
        # The settings values a run is pinned to (ADR 0117): pins them at the
        # first call for a run and answers the same values from then on; set
        # by the service. Without it a run reads the defaults. The third
        # argument is the first attempt of a run continued at its failed step
        # (ADR 0116), whose values the continued run keeps.
        self.settings: (
            Callable[[int, Workflow, int | None], Awaitable[Mapping[str, Any]]] | None
        ) = None
        # Drops what the service kept for a run that was planned and then
        # rolled back; set by the service.
        self.settings_forget: Callable[[int], Awaitable[None]] | None = None

    # -- loading ------------------------------------------------------------------

    def load(
        self,
        text: str,
        *,
        digest: str | None = None,
        env: Mapping[str, Any] | None = None,
        subflows: Mapping[str, str] | None = None,
        capabilities: Mapping[str, str] | None = None,
        owner: str = "",
    ) -> Workflow:
        """Load ``text`` under ``digest`` (the deployment digest; the
        definition digest when none is given, as for a dry run); ``owner``
        is the person a workflow in mode 'owner' runs as (ADR 0214)."""
        report = validate_text(text, self.validation)
        if not report.ok:
            codes = ", ".join(f"{i.code} {i.path}" for i in report.issues)
            raise DefinitionNotRunnableError(f"definition is invalid: {codes}")
        data: dict[str, Any] = load(text).data
        pinned: dict[int, str] = {}
        refs = iter_steps(data)
        for ref in refs:
            if base_type(ref.type) == "subflow":
                target = ref.step.get("digest") or (subflows or {}).get(ref.pointer)
                if isinstance(target, str):
                    pinned[id(ref.step)] = target
        batches = _batches(refs, report.expressions)
        workflow = Workflow(
            digest or report.definition_digest,
            data,
            None if env is None else dict(env),
            pinned,
            dict(capabilities or {}),
            {id(ref.step): info for ref, info in batches},
            {info.pointer: ref.step for ref, info in batches},
            owner,
        )
        self.workflows[workflow.digest] = workflow
        return workflow

    # -- starting -----------------------------------------------------------------

    def run_start(
        self,
        workflow: Workflow,
        event: Any,
        *,
        trigger: str,
        started_by: str = "",
        initiator_azp: str = "",
    ) -> RunStart:
        """Start request of a run for a trigger event (FA-04 workflow attributes).

        ``started_by`` is the ``person_id`` of a person who started the run by
        hand; triggers leave it empty (SE-05). The run mode is the ``run_as``
        mode of the definition (SE-01).

        The run acts as the declared service account of a ``service`` run or
        as the starting person of a ``caller`` run (FL-14, D-06); ``trigger``
        says how it was started and ``initiator_azp`` which module started it
        for the person. Without such an identity :class:`RunIdentityError` is
        raised and no run is started."""
        spec = workflow.spec
        run_as = spec["run_as"]
        identity = for_run(
            trigger,
            run_as["mode"],
            service_account=run_as.get("identity"),
            person=started_by,
            owner=workflow.owner,
            initiator_azp=initiator_azp,
            initiator_sub=started_by,
        )
        timeout = seconds(spec["timeout"]) if "timeout" in spec else None
        concurrency = spec.get("concurrency")
        key = None
        if concurrency is not None:
            scope = _Scope(
                event,
                dt.datetime.now(dt.UTC),
                {},
                env=self.env_of(workflow),
                subflows=workflow.subflows,
            )
            key = f"{workflow.name}:{self._render(concurrency['key'], scope)}"
        return RunStart(
            workflow=workflow.name,
            folder=workflow.folder,
            deployment_digest=workflow.digest,
            input=event,
            run_timeout_s=timeout,
            concurrency_key=key,
            concurrency_max=concurrency["max"] if concurrency else 1,
            on_conflict=concurrency.get("on_conflict", "queue") if concurrency else "queue",
            started_by=started_by,
            run_mode=run_as["mode"],
            identity=identity,
        )

    # -- planning -----------------------------------------------------------------

    def env_of(self, workflow: Workflow) -> Mapping[str, Any]:
        return self.env if workflow.env is None else workflow.env

    def trigger_identity(self, workflow: Workflow, trigger_id: str) -> RunIdentity:
        """The identity of a run a trigger starts without a person (FL-14,
        D-06): the declared service account of the workflow, or in mode
        'owner' the owner stored with its active release (ADR 0214). A
        document owner or any other value of the event never becomes the
        identity (FLO-28-A6); without either :class:`RunIdentityError` is
        raised."""
        trigger = next(
            (t for t in workflow.spec.get("triggers") or [] if t.get("id") == trigger_id), None
        )
        kind = trigger_kind(str(trigger.get("type", "")) if trigger else "")
        run_as = workflow.spec["run_as"]
        return for_run(
            kind, run_as["mode"], service_account=run_as.get("identity"), owner=workflow.owner
        )

    def admits(self, workflow: Workflow, trigger_id: str, event: Any, now: dt.datetime) -> bool:
        """The trigger's filter ``when`` for one event: a run starts only when
        it is true. A trigger without a filter admits every event; a filter
        that fails to evaluate admits none (fail closed)."""
        trigger = next(
            (t for t in workflow.spec.get("triggers") or [] if t.get("id") == trigger_id), None
        )
        if trigger is None or "when" not in trigger:
            return True
        scope = _Scope(event, now, {}, env=self.env_of(workflow))
        try:
            return self._truth(trigger["when"], scope)
        except PlanFailure:
            return False

    def signal_of(
        self, workflow: Workflow, trigger_id: str, event: Any, now: dt.datetime
    ) -> tuple[str, str | None] | None:
        """For a signalling trigger (FA-35, ADR 0095) the signal name and the
        correlation computed from the event; None for a trigger that starts
        runs. A correlation that cannot be computed is None."""
        trigger = next(
            (t for t in workflow.spec.get("triggers") or [] if t.get("id") == trigger_id), None
        )
        signal = trigger.get("signal") if trigger else None
        if not isinstance(signal, dict):
            return None
        scope = _Scope(event, now, {}, env=self.env_of(workflow))
        try:
            value = self._render(signal["correlation"], scope)
        except PlanFailure:
            return str(signal["name"]), None
        if value is None or isinstance(value, (dict, list)):
            return str(signal["name"]), None
        return str(signal["name"]), str(value)

    @staticmethod
    def signal_or_start(workflow: Workflow, trigger_id: str) -> bool:
        """Whether an event of the signalling trigger that no run waits for
        starts a run (``signal.or_start``, ADR 0116)."""
        for trigger in workflow.spec.get("triggers") or []:
            if trigger.get("id") == trigger_id:
                signal = trigger.get("signal")
                return isinstance(signal, dict) and signal.get("or_start") is True
        return False

    async def subscription_identity(self, subscription: str, digest: str) -> RunIdentity:
        """The identity of the run the trigger behind a subscription
        (``<workflow>.<trigger id>``) starts; a deployment that cannot be
        loaded names none, so its event starts no run."""
        _, _, trigger_id = subscription.partition(".")
        try:
            workflow = await self.workflow(digest)
        except KeyError as exc:
            raise RunIdentityError(EVENT_NO_SA, "deployment not loadable") from exc
        return self.trigger_identity(workflow, trigger_id)

    async def workflow(self, digest: str) -> Workflow:
        """The loaded workflow of ``digest``; asks the loader once if missing."""
        if digest not in self.workflows and self.loader is not None:
            await self.loader(digest)
        return self.workflows[digest]

    async def next(self, context: PlanContext) -> Extend | Complete:
        workflow = await self.workflow(context.deployment_digest)
        records = {r.plan.id: Record(r.status, r.output, r.error) for r in context.steps}
        run = (context.deployment_digest, context.run_id)
        settings = await self.settings_of(
            workflow, context.run_id, context.input, context.origin_run
        )
        return self.decide(
            workflow, context.input, context.started_at, records, run=run, settings=settings
        )

    async def forget(self, run_id: int) -> None:
        """The run ``run_id`` was planned and rolled back (a refused retry
        from the failed step): drop its checkpoint and its pinned settings."""
        for key in [k for k in self.checkpoints if isinstance(k, tuple) and k[1:] == (run_id,)]:
            del self.checkpoints[key]
        if self.settings_forget is not None:
            await self.settings_forget(run_id)

    async def settings_of(
        self, workflow: Workflow, run_id: int, event: Any, origin_run: int | None = None
    ) -> Mapping[str, Any] | None:
        """The settings values the run ``run_id`` is pinned to (ADR 0117);
        None when the workflow declares none, for the chunk of a batch (it
        takes the values of its parent along) or without a store. A run
        continued at its failed step is pinned to the values of
        ``origin_run``, the first attempt (ADR 0116). The answer of the store
        is kept with the replay checkpoint of the run."""
        if self.settings is None or not workflow.spec.get("settings") or _is_chunk(event):
            return None
        kept = self.checkpoint((workflow.digest, run_id))
        if _PINNED not in kept:
            kept[_PINNED] = dict(await self.settings(run_id, workflow, origin_run))
        pinned: Mapping[str, Any] = kept[_PINNED]
        return pinned

    @staticmethod
    def _settings(workflow: Workflow, given: Mapping[str, Any] | None) -> dict[str, Any]:
        """The defaults of the declared settings, replaced by ``given``."""
        values = setting_rules.defaults(setting_rules.declared(workflow.data))
        values.update({k: v for k, v in (given or {}).items() if k in values})
        return values

    def checkpoint(self, run: Any) -> dict[tuple[str, str], Any]:
        kept = self.checkpoints.pop(run, None)
        self.checkpoints[run] = kept = kept if kept is not None else {}
        while len(self.checkpoints) > CHECKPOINT_RUNS:
            self.checkpoints.popitem(last=False)
        return kept

    def decide(
        self,
        workflow: Workflow,
        event: Any,
        started_at: dt.datetime,
        records: Mapping[str, Record],
        *,
        run: Any = None,
        kept: dict[tuple[str, str], Any] | None = None,
        settings: Mapping[str, Any] | None = None,
    ) -> Extend | Complete:
        """The next decision of a run. With ``run`` the values of control
        steps (``for`` items, ``switch`` and ``repeat`` conditions, ``set``
        and ``transform``) computed before are taken from its checkpoint:
        a replay sees the same trigger, start time, pinned values and
        records, so they cannot differ (ADR 0063). ``kept`` is a checkpoint
        of the caller instead, for a replay without a run (ADR 0117)."""
        scope = _Scope(
            event,
            started_at,
            records,
            env=self.env_of(workflow),
            subflows=workflow.subflows,
            batches=workflow.batches,
            settings=self._settings(workflow, settings),
        )
        if run is not None:
            scope.kept = self.checkpoint(run)
        elif kept is not None:
            scope.kept = kept
        try:
            if _is_chunk(event):
                self._chunk(workflow, event, scope)
            self._steps(workflow.spec["steps"], scope, "")
        except _Next as nxt:
            return Extend((nxt.step,))
        except _End as end:
            if end.outcome == "succeeded":
                return self._reply(workflow, event, scope) or self._complete(
                    workflow, scope, end.outcome, end.output
                )
            return self._complete(workflow, scope, end.outcome, end.output)
        except PlanFailure as failure:
            _log_expression(run, failure)
            return self._complete(
                workflow, scope, "failed", {"step": failure.path, "error": failure.error}
            )
        return self._reply(workflow, event, scope) or self._complete(
            workflow, scope, "succeeded", None
        )

    def _complete(self, workflow: Workflow, scope: _Scope, outcome: str, output: Any) -> Complete:
        """The end of the run with its notes (ADR 0187): each rendered once
        over the steps that ran; a note that cannot be rendered is left out,
        a long one is cut."""
        notes: dict[str, str] = {}
        for name, template in (workflow.spec.get("notes") or {}).items():
            try:
                value = self._render(template, scope)
            except PlanFailure:
                continue
            if value is None or value == "":
                continue
            text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
            notes[name] = text[:NOTE_MAX_LENGTH]
        return Complete(outcome, output, notes or None)

    def _reply(self, workflow: Workflow, event: Any, scope: _Scope) -> Extend | None:
        """The reply into the conversation (FL-26, ADR 0150): after the last
        step of a successful run started from the assistant whose workflow
        declares one, a ``notify`` step to the person who started it. A text
        that cannot be rendered sends no reply and never changes the outcome."""
        if not isinstance(event, Mapping) or event.get("source") != conversation.SOURCE:
            return None
        step = conversation.reply_step(
            workflow.data,
            str(event.get("started_by") or ""),
            str(event.get("conversation_origin") or "platform-chat"),
        )
        if step is None:
            return None
        try:
            self._step(step, scope, conversation.REPLY_STEP, None)
        except _Next as nxt:
            return Extend((nxt.step,))
        except (PlanFailure, _End):
            return None
        return None

    def scope_at(
        self,
        workflow: Workflow,
        event: Any,
        started_at: dt.datetime,
        records: Mapping[str, Record],
        path: str,
        *,
        settings: Mapping[str, Any] | None = None,
    ) -> tuple[dict[str, Any], _Scope]:
        """Definition and scope of the effect step at ``path`` (for compensation)."""
        scope = _Scope(
            event,
            started_at,
            records,
            env=self.env_of(workflow),
            subflows=workflow.subflows,
            settings=self._settings(workflow, settings),
        )
        try:
            self._steps(workflow.spec["steps"], scope, "", stop_at=path)
        except _Found as found:
            return found.step, found.scope
        except (_Next, _End, PlanFailure):
            pass
        raise KeyError(path)

    # -- walk -----------------------------------------------------------------------

    def _steps(
        self, steps: list[dict[str, Any]], scope: _Scope, prefix: str, stop_at: str | None = None
    ) -> None:
        for step in steps:
            self._step(step, scope, f"{prefix}{step['id']}", stop_at)

    def _step(self, step: dict[str, Any], scope: _Scope, path: str, stop_at: str | None) -> None:
        try:
            self._step_body(step, scope, path, stop_at)
        except PlanFailure as failure:
            if failure.path:
                raise
            # An expression failed while this step was planned: name the step.
            raise PlanFailure(path, failure.error) from failure

    def _step_body(  # noqa: PLR0912 - one branch per step type
        self, step: dict[str, Any], scope: _Scope, path: str, stop_at: str | None
    ) -> None:
        if "when" in step and not self._truth(step["when"], scope):
            return
        kind = base_type(step["type"])
        sid = step["id"]
        if kind == "switch":
            for index, case in enumerate(step["cases"]):
                when = functools.partial(self._truth, case["when"], scope)
                if self._kept(scope, path, f"when[{index}]", when):
                    self._steps(case["steps"], scope, f"{path}[{index}]/", stop_at)
                    return
            if "default" in step:
                self._steps(step["default"], scope, f"{path}/default/", stop_at)
        elif kind == "for":
            self._for(step, scope, path, stop_at)
        elif kind == "repeat":
            self._repeat(step, scope, path, stop_at)
        elif kind == "parallel":
            self._parallel(step, scope, path, stop_at)
        elif kind == "try":
            self._try(step, scope, path, stop_at)
        elif kind == "block":
            self._steps(step["steps"], scope, f"{path}/", stop_at)
        elif kind == "set":
            output = self._kept(scope, path, "values", lambda: self._render(step["values"], scope))
            scope.steps[sid] = {"output": output}
        elif kind == "transform":
            local = scope.local
            if "input" in step:
                scope.local = self._kept(
                    scope, path, "input", lambda: self._render(step["input"], scope)
                )
            output = self._kept(scope, path, "output", lambda: self._render(step["output"], scope))
            scope.steps[sid] = {"output": output}
            scope.local = local
        elif kind == "data":
            output = self._kept(scope, path, "output", lambda: self._data(step, scope, path))
            scope.steps[sid] = {"output": output}
        elif kind == "llm.tools":
            self._llm_tools(step, scope, path, stop_at)
        elif kind == "validate":
            self._validate(step, scope, path)
        elif kind == "subflow":
            self._subflow(step, scope, path)
        elif kind == "batch":
            self._batch(step, scope, path)
        elif kind == "end":
            outcome = step["outcome"]
            if outcome == "failed":
                ended: dict[str, Any] = {"step": path, "outcome": "failed"}
                if "message" in step:
                    ended["message"] = str(self._render(step["message"], scope))
                raise _End("failed", ended)
            raise _End("succeeded", {"outcome": outcome})
        else:
            self._effect(step, scope, path, stop_at)

    def _data(self, step: dict[str, Any], scope: _Scope, path: str) -> Any:
        """The operations of a ``data`` step (ADR 0186) on its input. An
        expression of an operation sees the element at hand as ``item``; the
        ``item`` of an enclosing loop comes back afterwards."""
        outer = scope.item

        def key(expr: str, element: Any) -> Any:
            scope.item = element
            try:
                return self._value(expr, scope)
            finally:
                scope.item = outer

        try:
            return apply_data(
                self._value(step["input"], scope),
                step["ops"],
                key,
                lambda value: self._value(value, scope),
            )
        except DataError as failure:
            raise PlanFailure(
                path,
                {
                    "class": "invalid_input",
                    "detail": f"operation {failure.index}: {failure.detail}",
                },
            ) from failure

    def _llm_tools(
        self, step: dict[str, Any], scope: _Scope, path: str, stop_at: str | None
    ) -> None:
        """Rounds of a model with a fixed list of tools (ADR 0192). A round
        is the model call ``<path>[r]/model``; each call it asks for is
        checked against the list (:mod:`tool_rounds`) and made as a step of
        its own, ``<path>[r]/call[i]``, with an approval before it,
        ``<path>[r]/call[i]/approve``, when the tool writes or sends. What
        the model asked for is data: it is never rendered as an expression.
        The step ends when a round asks for no tool; past ``max_rounds``,
        or once its rounds used ``max_total_tokens``, it fails with
        ``tools_limit`` and the transcript. Each round may answer with no
        more tokens than are left of that budget."""
        sid = step["id"]
        if stop_at == path:
            # A trial run up to this step stops before its first round (ADR 0185).
            raise _Found(step, scope)
        rounds = int(step.get("max_rounds", 5))
        budget = step.get("max_total_tokens")
        transcript: list[dict[str, Any]] = []
        used = 0
        for r in range(rounds):
            model_path = f"{path}[{r}]/model"
            record = scope.records.get(model_path)
            if record is None:
                left = None if budget is None else int(budget) - used
                if left is not None and left <= 0:
                    raise PlanFailure(
                        path,
                        {
                            "class": "tools_limit",
                            "detail": {
                                "max_total_tokens": budget,
                                "used": used,
                                "transcript": transcript,
                            },
                        },
                    )
                raise _Next(self._tools_round(step, scope, model_path, transcript, left))
            if record.status != "succeeded":
                scope.steps[sid] = {"output": None, "error": record.error}
                if step.get("on_error") == "continue":
                    return
                raise PlanFailure(path, record.error)
            answer = record.output if isinstance(record.output, dict) else {}
            used += tool_rounds.tokens_of(answer)
            calls = tool_rounds.calls_of(answer)
            if not calls:
                scope.steps[sid] = {
                    "output": {
                        "text": answer.get("text"),
                        "data": answer.get("data"),
                        "rounds": r + 1,
                        "tokens": used,
                        "transcript": transcript,
                    }
                }
                return
            made = [self._tool_call(step, scope, f"{path}[{r}]", i, c) for i, c in enumerate(calls)]
            transcript.append({"text": answer.get("text"), "calls": made})
        raise PlanFailure(
            path,
            {"class": "tools_limit", "detail": {"max_rounds": rounds, "transcript": transcript}},
        )

    def _tools_round(
        self,
        step: dict[str, Any],
        scope: _Scope,
        path: str,
        transcript: list[dict[str, Any]],
        left: int | None,
    ) -> StepPlan:
        own: dict[str, Any] = {
            k: step[k]
            for k in ("model", "system", "prompt", "company_memory", "max_tokens")
            if k in step
        }
        if left is not None:
            # No round answers with more than is left of the budget of the step.
            own["max_tokens"] = min(int(own.get("max_tokens", left)), left)
        plan = self.plan_step({"id": "model", "type": step["type"], **own}, scope, path)
        config = {
            **plan.config,
            "tools": tool_rounds.offered(step["tools"]),
            "transcript": transcript,
        }
        return dataclasses.replace(plan, config=config)

    def _tool_call(
        self, step: dict[str, Any], scope: _Scope, prefix: str, index: int, call: Any
    ) -> dict[str, Any]:
        """One call a round asked for: refused, approved and made, or made."""
        entry: dict[str, Any] = {"id": call.ident, "name": call.name, "arguments": call.arguments}
        tool, refusal = tool_rounds.check(step["tools"], call, index)
        if tool is None:
            entry["refused"] = refusal
            return entry
        base = f"{prefix}/call[{index}]"
        if tool_rounds.writes(tool):
            if "assignees" not in step:
                raise PlanFailure(
                    base, {"class": "invalid_input", "detail": "a tool that writes needs assignees"}
                )
            decided = scope.records.get(base + "/approve")
            if decided is None:
                ask = {
                    "id": "approve",
                    "type": "approval@1",
                    "assignees": step["assignees"],
                    "outcomes": ["approve", "reject"],
                }
                plan = self.plan_step(ask, scope, base + "/approve")
                shown = {"tool": tool["name"], "arguments": call.arguments}
                form = {"schema": {"type": "object"}, "initial": shown}
                # A rejection or a lapsed approval only means: not called.
                raise _Next(
                    dataclasses.replace(
                        plan, config={**plan.config, "form": form}, on_failure="continue"
                    )
                )
            output = decided.output if isinstance(decided.output, dict) else {}
            if decided.status != "succeeded" or output.get("decision") != "approve":
                entry["refused"] = "not approved"
                return entry
        record = scope.records.get(base)
        if record is None:
            fixed = dict(tool.get("with") or {})
            # The declared type and name win over the fixed fields: the
            # release checks the declared type (ADR 0192), so a ``type`` in
            # ``with`` must not run another action than the one it approved.
            plan = self.plan_step({**fixed, "id": tool["name"], "type": tool["type"]}, scope, base)
            # The arguments go in as the model gave them, never rendered.
            config = {**plan.config, "input": call.arguments}
            raise _Next(dataclasses.replace(plan, config=config, on_failure="continue"))
        if record.status == "succeeded":
            entry["result"] = record.output
        else:
            entry["error"] = record.error
        return entry

    def _repeat(self, step: dict[str, Any], scope: _Scope, path: str, stop_at: str | None) -> None:
        """Rounds of ``repeat`` (FA-32). A round reads the steps of the body
        that ran in the round before as ``previous.<id>`` (ADR 0105); round 0
        has an empty ``previous``. ``steps.<id>`` keeps its meaning: the
        latest output of the step, from whichever round it last ran in."""
        body = nested_ids(step)
        outer = scope.previous
        scope.previous = {}
        try:
            for index in range(step["max"]):
                before = {k: scope.steps.get(k) for k in body}
                self._steps(step["steps"], scope, f"{path}[{index}]/", stop_at)
                if self._kept(
                    scope, f"{path}[{index}]", "until", lambda: self._truth(step["until"], scope)
                ):
                    scope.previous = outer
                    return
                # Every recorded step gets a fresh mapping, so identity tells
                # which steps ran in this round.
                scope.previous = {
                    k: scope.steps[k]
                    for k in body
                    if k in scope.steps and scope.steps[k] is not before[k]
                }
        except PlanFailure:
            scope.previous = outer
            raise
        scope.previous = outer
        raise PlanFailure(path, {"class": "repeat_limit", "detail": {"max": step["max"]}})

    def _for(self, step: dict[str, Any], scope: _Scope, path: str, stop_at: str | None) -> None:
        items = self._kept(scope, path, "items", lambda: self._value(step["items"], scope))
        if not isinstance(items, list):
            raise PlanFailure(path, {"class": "invalid_input", "detail": "items is not a list"})
        outer = scope.item
        start = 0
        body = nested_ids(step)
        if scope.kept is not None and (path, "done") in scope.kept:
            # Iterations walked to their end before: continue after them with
            # the step outputs of the body they left (ADR 0063).
            start, saved = scope.kept[(path, "done")]
            scope.steps.update(saved)
        for index in range(start, len(items)):
            scope.item = items[index]
            self._steps(step["steps"], scope, f"{path}[{index}]/", stop_at)
            if scope.kept is not None:
                saved = {k: scope.steps[k] for k in body if k in scope.steps}
                scope.kept[(path, "done")] = (index + 1, saved)
        scope.item = outer

    def _subflow(self, step: dict[str, Any], scope: _Scope, path: str) -> None:
        """Two plan steps (ADR 0064): ``<path>/start`` starts the child run of
        the pinned deployment in flow-control, ``<path>`` waits for its end.
        The output of the step is the output of the child run."""
        sid = step["id"]
        start = scope.records.get(f"{path}/start")
        if start is None:
            digest = scope.subflows.get(id(step))
            if digest is None:
                raise PlanFailure(path, {"class": "subflow_unresolved", "detail": None})
            plan = self.plan_step(step, scope, f"{path}/start")
            config = {"digest": digest, "input": plan.config.get("input") or {}}
            raise _Next(dataclasses.replace(plan, repeatability="at_most_once", config=config))
        if start.status != "succeeded":
            raise PlanFailure(path, start.error)
        child = start.output["run_id"]
        done = scope.records.get(path)
        if done is None:
            raise _Next(
                StepPlan(
                    id=path,
                    type=step["type"],
                    wait="signal",
                    wait_seconds=seconds(step["timeout"]) if "timeout" in step else None,
                    repeatability="safe",
                    config={"signal": SUBFLOW_SIGNAL, "correlation": str(child)},
                )
            )
        if done.status != "succeeded":
            raise PlanFailure(path, done.error)
        answer = done.output or {}
        if answer.get("outcome") != "succeeded":
            detail = {"run_id": child, "outcome": answer.get("outcome")}
            scope.steps[sid] = {"output": None, "error": {"class": "subflow_failed", **detail}}
            raise PlanFailure(path, {"class": "subflow_failed", "detail": detail})
        scope.steps[sid] = {"output": answer.get("output")}

    def _batch(self, step: dict[str, Any], scope: _Scope, path: str) -> None:
        """Two plan steps (ADR 0078): ``<path>/start`` hands the rows to
        flow-control, which runs them in chunks as runs of their own;
        ``<path>`` waits for the end of the batch. The output is the summary
        (total, processed, failed, the first errors)."""
        sid = step["id"]
        start = scope.records.get(f"{path}/start")
        if start is None:
            info = scope.batches[id(step)]
            frame: dict[str, Any] = {
                "steps": {k: v for k, v in scope.steps.items() if k in info.steps},
                "now": scope.now.isoformat(),
            }
            if info.trigger:
                frame["trigger"] = scope.trigger
            if info.input:
                frame["input"] = scope.local
            if scope.settings:
                # The chunks run with the values their parent is pinned to (ADR 0117).
                frame["settings"] = dict(scope.settings)
            if len(json.dumps(frame, default=str)) > BATCH_FRAME_MAX:
                raise PlanFailure(
                    path,
                    {
                        "class": "batch_frame_too_large",
                        "detail": "the body reads more than 64 KiB of earlier values",
                    },
                )
            config = {
                "pointer": info.pointer,
                "path": path,
                "items": self._value(step["items"], scope),
                "size": step.get("size", BATCH_SIZE),
                "parallel": step.get("parallel", BATCH_PARALLEL),
                "max_errors": step.get("max_errors"),
                "frame": frame,
            }
            raise _Next(
                StepPlan(
                    id=f"{path}/start",
                    type=step["type"],
                    repeatability="at_most_once",
                    max_attempts=1,
                    timeout_s=SYNC_STEP_MAX_S,
                    provider="batch",
                    config=config,
                    on_failure="continue"
                    if scope.catching or step.get("on_error") == "continue"
                    else "end",
                )
            )
        if start.status != "succeeded":
            scope.steps[sid] = {"output": None, "error": start.error}
            if step.get("on_error") == "continue":
                return
            raise PlanFailure(path, start.error)
        batch = start.output["batch_id"]
        done = scope.records.get(path)
        if done is None:
            raise _Next(
                StepPlan(
                    id=path,
                    type=step["type"],
                    wait="signal",
                    wait_seconds=seconds(step["timeout"]) if "timeout" in step else None,
                    repeatability="safe",
                    config={"signal": BATCH_SIGNAL, "correlation": str(batch)},
                )
            )
        if done.status != "succeeded":
            raise PlanFailure(path, done.error)
        answer = done.output or {}
        summary = answer.get("output") or {}
        if answer.get("outcome") != "succeeded":
            detail = {"batch_id": batch, **{k: summary.get(k) for k in ("failed", "skipped")}}
            error = {"class": "batch_failed", "detail": detail}
            scope.steps[sid] = {"output": summary, "error": error}
            if step.get("on_error") == "continue":
                return
            raise PlanFailure(path, error)
        scope.steps[sid] = {"output": summary}

    def _chunk(self, workflow: Workflow, event: dict[str, Any], scope: _Scope) -> None:
        """The run of one chunk of a batch (ADR 0078): the body once per row.
        A row that fails goes to the error list; the other rows go on. Paths
        carry the row number in the whole batch, so keys stay unique."""
        data = event.get("data") or {}
        step = workflow.batch_steps.get(str(data.get("pointer")))
        rows = data.get("rows")
        if step is None or not isinstance(rows, list):
            raise PlanFailure("", {"class": "batch_unknown", "detail": data.get("pointer")})
        path, offset = str(data["path"]), int(data["offset"])
        frame = data.get("frame") or {}
        scope.trigger = frame.get("trigger")
        scope.local = frame.get("input")
        scope.now = dt.datetime.fromisoformat(frame["now"]) if "now" in frame else scope.now
        if isinstance(frame.get("settings"), dict):
            scope.settings = self._settings(workflow, frame["settings"])
        outer = dict(frame.get("steps") or {})
        errors: list[dict[str, Any]] = []
        first = 0
        if scope.kept is not None and (path, "rows") in scope.kept:
            # Rows walked to their end before (ADR 0063).
            first, kept_errors = scope.kept[(path, "rows")]
            errors = list(kept_errors)
        for index in range(first, len(rows)):
            row = offset + index
            scope.item = rows[index]
            scope.steps = dict(outer)
            with self._catching(scope):
                try:
                    self._steps(step["steps"], scope, f"{path}[{row}]/")
                except PlanFailure as failure:
                    errors.append(
                        {"row": row, "step": failure.path, "error": _short(failure.error)}
                    )
            if scope.kept is not None:
                scope.kept[(path, "rows")] = (index + 1, list(errors))
        raise _End("succeeded", {"processed": len(rows) - len(errors), "errors": errors})

    def _parallel(
        self, step: dict[str, Any], scope: _Scope, path: str, stop_at: str | None
    ) -> None:
        # Branches run one after the other (ADR 0030). join: any ends with the
        # first branch that succeeds; a failed branch hands over to the next.
        branches = step["branches"]
        if step.get("join", "all") == "all":
            for index, branch in enumerate(branches):
                self._steps(branch["steps"], scope, f"{path}/{branch.get('id', index)}/", stop_at)
            return
        last: PlanFailure | None = None
        for index, branch in enumerate(branches):
            with self._catching(scope):
                try:
                    self._steps(
                        branch["steps"], scope, f"{path}/{branch.get('id', index)}/", stop_at
                    )
                except PlanFailure as failure:
                    last = failure
                    continue
            return
        assert last is not None  # noqa: S101 - at least two branches
        raise last

    def _try(self, step: dict[str, Any], scope: _Scope, path: str, stop_at: str | None) -> None:
        failure: PlanFailure | None = None
        with self._catching(scope):
            try:
                self._steps(step["steps"], scope, f"{path}/", stop_at)
            except PlanFailure as caught:
                failure = caught
        if failure is not None and "catch" in step:
            failure = None
            with self._catching(scope) if "finally" in step else _nothing():
                try:
                    self._steps(step["catch"], scope, f"{path}/catch/", stop_at)
                except PlanFailure as caught:
                    failure = caught
        if "finally" in step:
            self._steps(step["finally"], scope, f"{path}/finally/", stop_at)
        if failure is not None:
            raise failure

    def _validate(self, step: dict[str, Any], scope: _Scope, path: str) -> None:
        value = self._render(step["input"], scope)
        problems = [e.message for e in closed_schema.errors(step["schema"], value)]
        local = scope.local
        scope.local = value
        try:
            problems += [r for r in step.get("rules", []) if not self._truth(r, scope)]
        finally:
            scope.local = local
        if not problems:
            scope.steps[step["id"]] = {"output": {"valid": True, "value": value}}
            return
        if step["on_reject"] == "fail":
            raise PlanFailure(path, {"class": "invalid_input", "detail": problems})
        review = f"{path}/review"
        record = scope.records.get(review)
        if record is None:
            raise _Next(self._review(step, scope, review, problems, value))
        if record.status == "failed":
            # The review was not decided before its due time (ADR 0107).
            scope.steps[step["id"]] = {"output": None, "error": record.error}
            if step.get("on_error") == "continue":
                return
            raise PlanFailure(path, record.error)
        # flow-control delivers the decision of the task (ADR 0077).
        decision = record.output.get("decision") if isinstance(record.output, dict) else None
        if decision != "approve":
            raise PlanFailure(path, {"class": "invalid_input", "detail": problems})
        scope.steps[step["id"]] = {"output": {"valid": False, "approved": True, "value": value}}

    def _review(
        self, step: dict[str, Any], scope: _Scope, path: str, problems: list[str], value: Any
    ) -> StepPlan:
        """The review task of a rejected checked pass (AR-67, ADR 0094): an
        approval with the assignees, due time and escalation of ``review``
        and the outcomes ``approve`` and ``reject``."""
        review = step.get("review") or {}
        config: dict[str, Any] = {
            "reason": "validation",
            "problems": problems,
            "value": value,
            "assignees": self._render(review.get("assignees", {}), scope),
            "outcomes": list(REVIEW_OUTCOMES),
        }
        for key in ("due", "escalation"):
            if key in review:
                config[key] = self._render(review[key], scope)
        due = str(review.get("due", ""))
        return StepPlan(
            id=path,
            type="approval@1",
            wait="approval",
            wait_seconds=None if not due or is_business(due) else seconds(due),
            calendar=is_business(due) if due else False,
            repeatability="safe",
            config=config,
            on_failure=_on_failure(step, scope),
        )

    def _effect(self, step: dict[str, Any], scope: _Scope, path: str, stop_at: str | None) -> None:
        sid = step["id"]
        if stop_at == path:
            raise _Found(step, scope)
        record = scope.records.get(path)
        if record is None:
            raise _Next(self.plan_step(step, scope, path))
        if record.status == "succeeded":
            scope.steps[sid] = {"output": record.output}
            return
        if record.status == "failed":
            # catch steps and later steps read the error as steps.<id>.error.
            scope.steps[sid] = {"output": None, "error": record.error}
            if step.get("on_error") == "continue":
                return
            raise PlanFailure(path, record.error)
        # Steps are only planned when every earlier step is done.
        raise PlanFailure(path, {"class": "unexpected_state", "detail": record.status})

    # -- step plans -------------------------------------------------------------------

    def plan_step(self, step: dict[str, Any], scope: _Scope, path: str) -> StepPlan:
        kind = base_type(step["type"])
        # ``title`` is a field of every step and no part of the configuration,
        # but for an approval: it is what the person is asked, with the values
        # of the run; the task shows it and the decision's hash covers it (SE-48).
        shown = COMMON - {"title"} if kind == "approval" else COMMON
        config = {k: self._render(v, scope) for k, v in step.items() if k not in shown}
        timeout = seconds(step["timeout"]) if "timeout" in step else None
        if kind == "wait":
            if "duration" in step and is_business(step["duration"]):
                # Working time: flow-control sets the due time from the
                # calendar of the folder when the wait starts (ADR 0077).
                return StepPlan(
                    id=path,
                    type=step["type"],
                    wait="timer",
                    calendar=True,
                    repeatability="safe",
                    config=config,
                )
            if "duration" in step:
                delay = seconds(step["duration"])
            else:
                delay = self._until(step["until"], scope)
            return StepPlan(
                id=path,
                type=step["type"],
                wait="timer",
                wait_seconds=max(delay, 0.001),
                repeatability="safe",
                config=config,
            )
        if kind in ("wait_signal", "approval"):
            if kind == "approval" and "due" in step:
                # In working time the due time comes from the calendar (ADR 0077).
                timeout = None if is_business(step["due"]) else seconds(step["due"])
            return StepPlan(
                id=path,
                type=step["type"],
                wait="signal" if kind == "wait_signal" else "approval",
                wait_seconds=timeout,
                calendar=kind == "approval" and is_business(str(step.get("due", ""))),
                repeatability="safe",
                config=config,
                on_failure=_on_failure(step, scope),
            )
        retry = step.get("retry", {})
        key = self._text(step["idempotency_key"], scope) if "idempotency_key" in step else None
        if kind in SAFE:
            repeatability = "safe"
        elif key is not None:
            repeatability = "idempotent"
        else:
            repeatability = "at_most_once"
        provider, capability = _provider(step, config)
        initial = seconds(retry["initial"]) if "initial" in retry else None
        maximum = seconds(retry["max_interval"]) if "max_interval" in retry else None
        backoff: dict[str, Any] = {"backoff": retry.get("backoff", "exponential")}
        if initial is not None:
            backoff["backoff_initial_s"] = initial
        if maximum is not None:
            backoff["backoff_max_s"] = max(maximum, initial or 0.0)
        elif initial is not None:
            backoff["backoff_max_s"] = max(initial, 300.0)
        return StepPlan(
            id=path,
            type=step["type"],
            repeatability=repeatability,
            compensation=bool(step.get("compensate")),
            max_attempts=retry.get(
                "max_attempts", 1 if repeatability == "at_most_once" else DEFAULT_ATTEMPTS
            ),
            timeout_s=min(timeout or DEFAULT_STEP_TIMEOUT_S, SYNC_STEP_MAX_S),
            provider=provider,
            capability=capability,
            config=config,
            on_failure="continue"
            if scope.catching or step.get("on_error") == "continue"
            else "end",
            idempotency_key=key,
            connection=str(step["connection"]) if "connection" in step else None,
            model=self._text(step["model"], scope)
            if kind in ("llm", "llm.tools") and "model" in step
            else None,
            **backoff,
        )

    # -- expressions --------------------------------------------------------------------

    @contextmanager
    def _catching(self, scope: _Scope) -> Iterator[None]:
        scope.catching += 1
        try:
            yield
        finally:
            scope.catching -= 1

    @staticmethod
    def _kept(scope: _Scope, path: str, name: str, compute: Callable[[], Any]) -> Any:
        """A control value from the checkpoint, or computed and kept. A
        failure is never kept: it ends or redirects the walk anyway."""
        if scope.kept is None:
            return compute()
        key = (path, name)
        if key not in scope.kept:
            scope.kept[key] = compute()
        return scope.kept[key]

    def _value(self, text: Any, scope: _Scope) -> Any:
        return self._render(text, scope)

    def _until(self, text: Any, scope: _Scope) -> float:
        """Seconds to a ``wait@1`` until. Not a time, or one without its zone,
        fails the step (FLOW-WAIT-UNTIL-TIME catches a fixed value; the value
        of an expression is only known now)."""
        try:
            until = dt.datetime.fromisoformat(str(self._value(text, scope)))
            return (until - scope.now).total_seconds()
        except (ValueError, TypeError) as exc:
            raise PlanFailure(
                "",
                {
                    "class": "expression",
                    "code": ExpressionFailedError.code,
                    "detail": "until is no time with its zone",
                },
            ) from exc

    def _truth(self, text: str, scope: _Scope) -> bool:
        return self._value(text, scope) is True

    def _eval(self, expr: str, scope: _Scope) -> Any:
        try:
            return self.evaluator.evaluate(expr, scope.data())
        except ExpressionFailedError as exc:
            raise PlanFailure(
                "", {"class": "expression", "code": exc.code, "detail": str(exc)}
            ) from exc

    def _text(self, text: str, scope: _Scope) -> str:
        return str(self._render(text, scope))

    def _render(self, value: Any, scope: _Scope) -> Any:
        """Interpolation of AR-46: a lone ``${…}`` keeps its type, else text."""
        if isinstance(value, str):
            try:
                return interpolate(value, lambda expr: self._eval(expr, scope))
            except InterpolationError as exc:
                raise PlanFailure(
                    "", {"class": "expression", "code": exc.code, "detail": str(exc)}
                ) from exc
        if isinstance(value, dict):
            return {k: self._render(v, scope) for k, v in value.items()}
        if isinstance(value, list):
            return [self._render(v, scope) for v in value]
        return value


def _provider(step: dict[str, Any], config: dict[str, Any]) -> tuple[str, str | None]:
    """Provider and capability of a step, the scopes of the kill switch (AR-22)."""
    kind = base_type(step["type"])
    if "/" in kind:
        provider, capability = kind.split("/", 1)
        return provider, capability
    if kind == "mcp":
        # ADR 0075: the registry knows the server under its provider name.
        return provider_name(str(config.get("server"))), provider_name(str(config.get("tool")))
    return kind, None


@contextmanager
def _nothing() -> Iterator[None]:
    yield


def _is_chunk(event: Any) -> bool:
    return (
        isinstance(event, dict)
        and event.get("source") == BATCH_SOURCE
        and event.get("type") == "batch"
    )


def _short(error: Any) -> Any:
    """A row error for the error list: class and a short detail."""
    if not isinstance(error, dict):
        return {"class": "failed", "detail": str(error)[:ROW_ERROR_DETAIL_MAX]}
    detail = error.get("detail")
    if detail is not None and not isinstance(detail, (int, float, bool)):
        text = detail if isinstance(detail, str) else json.dumps(detail, default=str)
        detail = text[:ROW_ERROR_DETAIL_MAX]
    return {"class": error.get("class", "failed"), "detail": detail}


def _batches(refs: Any, expressions: Any) -> list[tuple[Any, BatchInfo]]:
    """For each batch step: what its body reads from outside (ADR 0078)."""
    out = []
    for ref in refs:
        if base_type(ref.type) != "batch":
            continue
        body = f"{ref.pointer}/steps/"
        inner = {r.id for r in refs if r.pointer.startswith(body)}
        steps: set[str] = set()
        trigger = local = False
        for info in expressions:
            if not info.path.startswith(body):
                continue
            for read in info.reads:
                parts = read.split(".")
                root = parts[0].split("[")[0]
                if root == "steps" and len(parts) > 1:
                    name = parts[1].split("[")[0]
                    if name not in inner:
                        steps.add(name)
                trigger = trigger or root == "trigger"
                local = local or root == "input"
        out.append((ref, BatchInfo(ref.pointer, frozenset(steps), trigger, local)))
    return out
