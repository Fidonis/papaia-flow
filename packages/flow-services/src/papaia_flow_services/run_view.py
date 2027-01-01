"""What the run view of the console shows per step (FL-07; FLO-08, D-06).

``GET /runs/{run_id}`` adds to every step

* ``identity``: who the step acted as, the person (display name of the
  directory, never a mail address) or the declared service account. Every
  step of a run acts as the identity of the run record (FL-14, ADR 0133,
  ADR 0152); Flow never switches identity within a run;
* ``duration_s``: seconds between the start and the end of the step, None
  while it runs or when it never ran in this run;
* ``writes``: the step may change or send something. A provider step has
  the declared effect of its capability (``provider/name@N``), an ``mcp``
  step the declared effect of its tool (``server/tool@1``, the capability
  type of the planner); ``write`` and ``send`` write. Of the built-in steps
  ``llm``, ``state.get`` and ``artifact.get`` read, every other one writes.
  An undeclared effect, also one the catalogue could not tell, counts as
  writing (SE-70). A control step (``set``, ``switch``) calls nobody;
* ``problem``: the plain error of a failed step (pattern 8 of the kit):
  a code of the error catalogue, the number of attempts and the next action
  (``resume``, ``ask_target_owner``, ``ask_connection_owner``,
  ``submit_version`` or ``ask_operator``). It never carries a message, detail or trace; those stay
  in ``error``, shaped by the payload rights (SE-55), and the console does
  not show them in its default view. A run paused before a step because its
  connection is no longer shared (FLO-33-A2, ADR 0158) has the plain error
  ``FLOW-CONNECTION-WITHDRAWN`` at the step it waits before.

and to the run its ``identity``, its ``origin`` (trigger and the client that
started it), the ``problem`` of its failed step and the ``actions`` the
caller may take on it. The actions are display only: every action is
checked again by its own endpoint.

``tree`` is the block structure of the version the run started on, which the
console draws on the computed canvas of the editor (FLOW-066): the triggers
and steps with their ids, types and titles and the nesting of their step
lists, never the settings of a step (inputs, conditions, configuration).

``waiting_step`` names the step a waiting run waits at, for callers outside
Flow such as a Studio app (issue 291, ADR 0236): its id in the run, its
display name and what it waits for, never its settings or values.

``details`` are the "Technische Angaben" of ``GET /runs/{run_id}/details``
for ``flow-admin`` (FLO-08-A2): ids, attempts, timings and error codes of
the run and its steps. They never carry payload: no input, output, message
or trace, and a code or class that is not a plain token is left out.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Awaitable, Callable, Iterable, Mapping
from typing import Any, Protocol

from papaia_flow_definition.errors import DefinitionError
from papaia_flow_definition.strict_yaml import load
from papaia_flow_definition.walk import NESTED_STEP_LISTS, iter_steps
from papaia_flow_engine.interface import RunView, StepView
from papaia_flow_release.registry import descriptors_from_manifest
from papaia_flow_services.batches import is_chunk_run
from papaia_flow_services.me_settings import display_of
from papaia_flow_services.recovery import RETRYABLE_STATES

log = logging.getLogger(__name__)

__all__ = [
    "ACTIONS",
    "CONNECTION_WITHDRAWN",
    "EXPRESSION_TIMEOUT",
    "STEP_FAILED",
    "STEP_UNAPPROVED",
    "TARGET_FORBIDDEN",
    "TARGET_UNREACHABLE",
    "TREE_MAX",
    "declared",
    "decorate",
    "details",
    "effects",
    "persons",
    "problem",
    "provider_effects",
    "resumable",
    "tree",
    "waiting_step",
    "writing",
]

TARGET_UNREACHABLE = "FLOW-TARGET-UNREACHABLE"
TARGET_FORBIDDEN = "FLOW-TARGET-FORBIDDEN"
STEP_FAILED = "FLOW-STEP-FAILED"
EXPRESSION_TIMEOUT = "FLOW-EXPR-TIMEOUT"
# "Verbindung nicht mehr freigegeben" (FLO-33-A2, ADR 0158): the cause of the
# hold, and the class of a step that sharing again cannot help.
CONNECTION_WITHDRAWN = "FLOW-CONNECTION-WITHDRAWN"
_WITHDRAWN = "connection_withdrawn"
# The capability of the step is no longer the one the version was approved
# with (SE-11, ADR 0066): the run halts before the step until a new version
# is released; resuming alone halts again.
STEP_UNAPPROVED = "FLOW-STEP-UNAPPROVED"
_UNAPPROVED = "unapproved"
# Error classes of a step (papaia_flow_engine.retry.Outcome) that say the
# target did not answer or did not answer in time. ``retryable`` is among
# them by decision: the providers report a refused or lost connection as
# ``retryable`` (http, mqtt, modbus, mail, MCP and link bridges), and the
# class does not tell it from a server error (HTTP 5xx) of a target that did
# answer. For the person both mean the same: the target cannot do the step
# now, and resuming later may help. ``rate_limited`` likewise.
_UNREACHABLE = frozenset({"not_sent", "unknown_outcome", "retryable", "rate_limited"})
_FORBIDDEN = frozenset({"forbidden"})
# A step that got values it cannot work with: running it again with the
# same values cannot help, the draft or the start values have to change.
_INVALID_INPUT = "invalid_input"
# A run an end step stopped with "failed" on purpose (end@1, #63).
_ENDED_FAILED = "ended_failed"
WRITING_EFFECTS = frozenset({"write", "send"})
# Built-in effect steps that only read; every other built-in one writes.
READING_BUILTINS = frozenset({"llm", "llm.tools", "state.get", "artifact.get"})
# Actions of the run view, in the order the console offers them.
ACTIONS = ("resume", "cancel")


class Started(Protocol):
    """What a run view and a line of the run list tell of who started a run."""

    @property
    def identity(self) -> dict[str, Any] | None: ...
    @property
    def run_mode(self) -> str: ...
    @property
    def started_by(self) -> str: ...


def _identity(view: Started) -> tuple[str, str] | None:
    """``(kind, subject)`` of the run; for a run started before runs carried
    a named identity, its person when it ran as the caller, else unknown."""
    record = view.identity
    if record is not None:
        return str(record["identity_kind"]), str(record["subject"])
    if view.run_mode == "caller" and view.started_by:
        return "person", view.started_by
    return None


def persons(view: Started) -> set[str]:
    """The persons whose display names the view of ``view`` needs."""
    found = _identity(view)
    return {found[1]} if found is not None and found[0] == "person" else set()


def persons_of(runs: Iterable[Started]) -> set[str]:
    """The persons whose display names a page of the run list needs."""
    return set().union(*(persons(r) for r in runs))


def who(run: Started, names: Mapping[str, str]) -> dict[str, Any] | None:
    """Who ``run`` ran as, ``{kind, subject, name}`` as the run view shows
    it; the run list shows the same (FLOW-052)."""
    return _named(_identity(run), names)


def _named(found: tuple[str, str] | None, names: Mapping[str, str]) -> dict[str, Any] | None:
    if found is None:
        return None
    kind, subject = found
    if kind == "person":
        return {"kind": kind, "subject": subject, "name": display_of(names.get(subject), subject)}
    return {"kind": kind, "subject": subject, "name": subject}


def _origin(view: RunView) -> dict[str, Any] | None:
    record = view.identity
    if record is None:
        return None
    initiator = record.get("initiator") or {}
    return {"trigger": record["trigger"], "module": initiator.get("module_azp")}


def _duration(step: StepView) -> float | None:
    if step.started_at is None or step.finished_at is None:
        return None
    return round(max((step.finished_at - step.started_at).total_seconds(), 0.0), 1)


def _kind(type_name: str) -> str:
    return type_name.split("@", 1)[0]


def declared(step: StepView) -> tuple[str, str] | None:
    """``(provider, capability type)`` whose declared effect ``step`` has, or
    None for a built-in or a control step."""
    if not step.type or not step.provider:
        return None
    kind = _kind(step.type)
    if "/" in kind:
        return step.provider, step.type
    if kind == "mcp" and step.capability:
        # The planner names server and tool by their provider names, the
        # registry the tool by capability_type(server, tool).
        return step.provider, f"{step.provider}/{step.capability}@1"
    return None


def writing(
    provider: str | None, type_name: str | None, capability: str | None, effects: Mapping[str, str]
) -> bool:
    """Whether a step of ``provider``, ``type_name`` and ``capability`` may
    change or send something (see the module text); the run view and the
    test run (FL-05) decide alike."""
    if not provider:
        return False  # a control step: the planner gives it no provider
    kind = _kind(type_name or "")
    if "/" in kind:
        found = type_name or ""
    elif kind == "mcp" and capability:
        found = f"{provider}/{capability}@1"
    else:
        return kind not in READING_BUILTINS
    effect = effects.get(found)
    return effect is None or effect in WRITING_EFFECTS


def _writes(step: StepView, effects: Mapping[str, str]) -> bool:
    return writing(step.provider, step.type, step.capability, effects)


async def effects(
    view: RunView, manifest_of: Callable[[str], Awaitable[dict[str, Any]]]
) -> dict[str, str]:
    """Declared effect per capability type of the steps of ``view``, read
    from the manifests of their providers only. A provider the catalogue
    cannot tell leaves its types undeclared: they count as writing (SE-70)
    and the run view still opens."""
    wanted: dict[str, set[str]] = {}
    for step in view.steps:
        found = declared(step)
        if found is not None:
            wanted.setdefault(found[0], set()).add(found[1])
    known = await provider_effects(wanted, manifest_of)
    return {t: e for t, e in known.items() if any(t in types for types in wanted.values())}


async def provider_effects(
    providers: Iterable[str], manifest_of: Callable[[str], Awaitable[dict[str, Any]]]
) -> dict[str, str]:
    """Declared effect per action type of ``providers``. A provider the
    catalogue cannot tell leaves its types undeclared: they count as writing
    (SE-70)."""
    out: dict[str, str] = {}
    for provider in sorted(providers):
        try:
            descriptors = descriptors_from_manifest(await manifest_of(provider))
        except Exception as exc:  # noqa: BLE001 - shown as writing instead
            log.warning("run view: no manifest of provider %s (%s)", provider, type(exc).__name__)
            continue
        for descriptor in descriptors:
            if descriptor.kind == "action":
                out[descriptor.type_name] = descriptor.effect
    return out


def resumable(view: RunView, *, person: str | None, service: bool) -> bool:
    """The run state allows resuming ``view`` at its failed step by this
    caller: the conditions of ``retry_run`` with ``from: failed_step``,
    without the right, which the guard checks. A held run (FL-41) is
    continued in place (``continue_run``) unless its processing is
    restricted."""
    if view.held:
        return view.erased_at is None and not view.restricted
    if not (
        view.finished
        and view.state in RETRYABLE_STATES
        and view.failed_step is not None
        and view.erased_at is None
        and not view.restricted
        and not is_chunk_run(view.input)
    ):
        return False
    # A run as the caller continues as a person (FLOW-IDENTITY-SUBJECT-REFUSED).
    return view.run_mode != "caller" or (not service and bool(person))


def problem(step: StepView, actions: Iterable[str]) -> dict[str, Any] | None:
    """The plain error of ``step``, or None when it did not fail."""
    if step.status != "failed":
        return None
    cls = step.error.get("class") if isinstance(step.error, dict) else None
    if cls == _WITHDRAWN:
        return _withdrawn(step)
    if cls == _UNAPPROVED:
        return _unapproved(step)
    if cls in _FORBIDDEN:
        # Flow never repeats a step under another identity (FLO-27-A3):
        # only the target system can grant the right.
        return {"code": TARGET_FORBIDDEN, "attempts": step.attempts, "next": "ask_target_owner"}
    code = TARGET_UNREACHABLE if cls in _UNREACHABLE else STEP_FAILED
    if cls == _INVALID_INPUT:
        return {"code": code, "attempts": step.attempts, "next": "check_input"}
    following = "resume" if "resume" in actions else "ask_operator"
    return {"code": code, "attempts": step.attempts, "next": following}


def _withdrawn(step: StepView) -> dict[str, Any]:
    """Only the owner of the connection can share it again."""
    return {"code": CONNECTION_WITHDRAWN, "attempts": step.attempts, "next": "ask_connection_owner"}


def _unapproved(step: StepView) -> dict[str, Any]:
    """Only a new version of the workflow lets the step run again."""
    return {"code": STEP_UNAPPROVED, "attempts": step.attempts, "next": "submit_version"}


_BEFORE_STEP = {_WITHDRAWN: _withdrawn, _UNAPPROVED: _unapproved}


def _halted_before(view: RunView) -> tuple[int, dict[str, Any]] | None:
    """The step a run waits before, with its plain error, because its
    connection is no longer shared or its capability is no longer the
    approved one; None for every other run. A run held after the retries
    of its step (ADR 0157) shows that problem instead, never this one."""
    said = _BEFORE_STEP.get(view.hold_cause or "")
    if view.state != "paused" or view.held or said is None:
        return None
    if not 0 <= view.position < len(view.steps):
        return None
    return view.position, said(view.steps[view.position])


def _held(view: RunView, step: StepView, actions: Iterable[str]) -> dict[str, Any] | None:
    """The plain error of the step a held run waits at (FL-41, ADR 0157)."""
    if not view.held or step.id != view.failed_step:
        return None
    following = "resume" if "resume" in actions else "ask_operator"
    return {"code": TARGET_UNREACHABLE, "attempts": step.attempts, "next": following}


def _expression(view: RunView, actions: Iterable[str]) -> dict[str, Any] | None:
    """The plain error of a run that ended at an expression, with the step the
    expression belongs to and the reason (#242). That step was never started,
    so no row of the steps names it. Only the time limit can pass by itself:
    the same expression over the same values fails again for any other reason."""
    code = view.error_code or ""
    if view.state != "failed" or view.error_class != "expression" or view.failed_step is None:
        return None
    if not code.startswith("FLOW-EXPR-"):
        return None  # a run that ended before the reason was stored
    following = "check_input"
    if code == EXPRESSION_TIMEOUT:
        following = "resume" if "resume" in actions else "ask_operator"
    return {
        "code": STEP_FAILED,
        "attempts": 0,
        "next": following,
        "step": view.failed_step,
        "reason": _token(code),
    }


def decorate(
    out: dict[str, Any],
    view: RunView,
    *,
    names: Mapping[str, str],
    effects: Mapping[str, str],
    actions: Iterable[str],
) -> dict[str, Any]:
    """``out`` (the plain run of ``view``) with what the run view shows."""
    allowed = [a for a in ACTIONS if a in set(actions)]
    who = _named(_identity(view), names)
    failed: dict[str, Any] | None = None
    halted = _halted_before(view)
    for index, (row, step) in enumerate(zip(out["steps"], view.steps, strict=True)):
        row["identity"] = who
        row["duration_s"] = _duration(step)
        row["writes"] = _writes(step, effects)
        if halted is not None and index == halted[0]:
            row["problem"] = halted[1]
        else:
            row["problem"] = problem(step, allowed) or _held(view, step, allowed)
        if row["problem"] is not None and (failed is None or step.id == view.failed_step):
            failed = row["problem"] | {"step": step.id}
    failed = _expression(view, allowed) or failed
    if failed is None and view.state == "failed" and view.error_class == _ENDED_FAILED:
        # An end step stopped the run with "failed" as the workflow says;
        # it may stand in a branch (``check[0]/too-high``), so no row of
        # the steps names it. Nothing broke; resuming would end it again.
        failed = {
            "code": STEP_FAILED,
            "attempts": 0,
            "next": "ended",
            "step": view.failed_step or "",
        }
    if failed is None and view.state == "failed":
        # A run that failed before any step failed (an identity refused at
        # the start, a definition that could not be planned): the page names
        # it all the same, with the code of the run and without a step.
        failed = {
            "code": STEP_FAILED,
            "attempts": 0,
            "next": "ask_operator",
            "step": "",
            "reason": _token(view.error_code),
        }
    out["identity"] = who
    out["origin"] = _origin(view)
    out["problem"] = failed
    out["actions"] = allowed
    return out


# -- the run tree (FLOW-066) ---------------------------------------------------------

# Steps and triggers of a tree at most; a larger definition has no tree.
TREE_MAX = 500
_TITLE_MAX = 120
_TREE_ID = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
_TREE_TYPE = re.compile(r"^[a-z][a-z0-9_.-]{0,62}(/[a-z][a-z0-9_-]{0,62})?@[1-9][0-9]{0,3}$")


class _TooLargeError(Exception):
    pass


def _node(item: Mapping[str, Any], seen: list[int]) -> dict[str, Any] | None:
    """Id, type and title of a step or trigger; None when its id or type is
    not one the definition schema allows."""
    sid, kind, title = item.get("id"), item.get("type"), item.get("title")
    if not isinstance(sid, str) or not _TREE_ID.fullmatch(sid):
        return None
    if not isinstance(kind, str) or not _TREE_TYPE.fullmatch(kind):
        return None
    seen[0] += 1
    if seen[0] > TREE_MAX:
        raise _TooLargeError
    out: dict[str, Any] = {"id": sid, "type": kind}
    if isinstance(title, str) and 0 < len(title.strip()) <= _TITLE_MAX:
        out["title"] = " ".join(title.split())
    return out


def _skeleton(items: Any, seen: list[int]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, Mapping):
            continue
        node = _node(item, seen)
        if node is None:
            continue
        for spec in NESTED_STEP_LISTS:
            _nest(item, node, spec, seen)
        out.append(node)
    return out


def _nest(
    item: Mapping[str, Any], node: dict[str, Any], spec: tuple[str, ...], seen: list[int]
) -> None:
    """Copy the nested step list ``spec`` of ``item`` into ``node``: a plain
    list (``steps``, ``catch``, ...) or a list of cases or branches, each
    with only its ``steps``."""
    head = spec[0]
    if head not in item:
        return
    if len(spec) == 1:
        node[head] = _skeleton(item[head], seen)
        return
    parts = item[head] if isinstance(item[head], list) else []
    node[head] = [
        {"steps": _skeleton(part.get("steps"), seen)} for part in parts if isinstance(part, Mapping)
    ]


def tree(definition: str) -> dict[str, Any] | None:
    """The block structure of ``definition`` (see the module text), or None
    when it does not load or exceeds ``TREE_MAX`` steps and triggers."""
    try:
        data = load(definition).data
    except (DefinitionError, ValueError, TypeError):
        return None
    spec = data.get("spec")
    if not isinstance(spec, Mapping):
        return None
    listed = spec.get("triggers")
    seen = [0]
    try:
        triggers = [
            node
            for item in (listed if isinstance(listed, list) else [])
            if isinstance(item, Mapping) and (node := _node(item, seen)) is not None
        ]
        steps = _skeleton(spec.get("steps"), seen)
    except _TooLargeError:
        return None
    return {"triggers": triggers, "steps": steps}


# -- the waiting step (issue 291, ADR 0236) ------------------------------------------

# What a run waits for, by the wait reason of the engine (WAIT_REASONS); an
# approval whose step has a form is a form to fill in, as ``GET /tasks/{task}``
# names it. A reason the list does not know is ``other``.
WAIT_KINDS: Mapping[str, str] = {
    "approval": "approval",
    "signal": "signal",
    "timer": "timer",
    "backoff": "retry",
}


def definition_step(data: Any, step_id: str) -> Mapping[str, Any] | None:
    """The step of a definition that the step ``step_id`` of a run stands
    for. A run names a step inside a branch, a loop or a sub-flow by its path
    (``route[0]/tell``); the definition by its last part (``tell``)."""
    if not isinstance(data, Mapping) or not step_id:
        return None
    found: dict[str, Mapping[str, Any]] = {}
    for ref in iter_steps(data):
        if isinstance(ref.step.get("id"), str):
            found.setdefault(ref.step["id"], ref.step)
    return found.get(step_id) or found.get(step_id.rsplit("/", 1)[-1])


def step_title(step: Mapping[str, Any] | None) -> str | None:
    """The display name of a step of the definition, in one line, as the run
    tree shows it; None without one."""
    title = step.get("title") if step is not None else None
    if isinstance(title, str) and 0 < len(title.strip()) <= _TITLE_MAX:
        return " ".join(title.split())
    return None


def waiting_step(view: RunView, definition: str | None) -> dict[str, Any] | None:
    """The step a waiting run waits at, for callers outside Flow: its id in
    the run, its display name (the id of its step in the definition without
    one) and what it waits for. Metadata of the version, never payload: no
    input, assignee, form field or value. None unless the run waits."""
    if view.state != "waiting" or not 0 <= view.position < len(view.steps):
        return None
    run_id = view.steps[view.position].id
    data: Any = None
    if definition:
        try:
            data = load(definition).data
        except (DefinitionError, ValueError, TypeError):
            data = None
    step = definition_step(data, run_id)
    kind = WAIT_KINDS.get(view.wait_reason or "", "other")
    if kind == "approval" and step is not None and isinstance(step.get("form"), Mapping):
        kind = "form"
    fallback = str(step.get("id")) if step is not None else run_id
    return {"id": run_id, "title": step_title(step) or fallback, "kind": kind}


# -- technical details for flow-admin (FLO-08-A2, FLOW-066) --------------------------

# A code or class of the error catalogue, a provider or the engine: one token
# without spaces, "@" or other signs of a value; anything else is left out.
_TOKEN = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]{0,63}$")
_CORRELATION = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
_TRACEPARENT = re.compile(r"^[0-9a-f]{2}-([0-9a-f]{32})-[0-9a-f]{16}-[0-9a-f]{2}$")


def _token(value: Any) -> str | None:
    return value if isinstance(value, str) and _TOKEN.fullmatch(value) else None


def _when(value: Any) -> str | None:
    return value.isoformat() if value is not None else None


# A reason code of a provider's refusal (FLOW-112): lower case, no value.
_REASON = re.compile(r"^[a-z][a-z0-9_]{1,63}$")


def _reason(error: Any) -> str | None:
    """The reason code of a refused step: the worker keeps it in the detail
    of the error (the provider's answer), never free text."""
    if not isinstance(error, Mapping):
        return None
    detail = error.get("detail")
    found = error.get("reason")
    if found is None and isinstance(detail, Mapping):
        found = detail.get("reason")
    return found if isinstance(found, str) and _REASON.fullmatch(found) else None


def _step_details(step: StepView) -> dict[str, Any]:
    error = step.error if isinstance(step.error, Mapping) else {}
    return {
        "id": step.id,
        "status": step.status,
        "type": step.type if step.type and _TREE_TYPE.fullmatch(step.type) else None,
        "provider": _token(step.provider),
        "capability": _token(step.capability),
        "attempts": step.attempts,
        "not_sent": step.not_sent,
        "started_at": _when(step.started_at),
        "finished_at": _when(step.finished_at),
        "duration_s": _duration(step),
        "error_class": _token(error.get("class")),
        "error_code": _token(error.get("code")),
        "error_reason": _reason(error),
    }


def details(view: RunView) -> dict[str, Any]:
    """The "Technische Angaben" of ``view`` (see the module text)."""
    trace = _TRACEPARENT.fullmatch(view.own_trace or view.traceparent or "")
    correlation = view.correlation_id or ""
    return {
        "run_id": view.run_id,
        "workflow": view.workflow,
        "folder": view.folder,
        "deployment_digest": view.deployment_digest,
        "state": view.state,
        "position": view.position,
        "wait_reason": _token(view.wait_reason),
        "queue_state": _token(view.queue_state),
        "leased": view.leased,
        "finished": view.finished,
        "held": view.held,
        "hold_cause": _token(view.hold_cause),
        "stuck_reason": _token(view.stuck_reason),
        "retry_of": view.retry_of,
        "origin_run": view.origin_run,
        "failed_step": view.failed_step,
        "error_class": _token(view.error_class),
        "error_code": _token(view.error_code),
        "error_reason": next(
            (_reason(s.error) for s in view.steps if s.id == view.failed_step), None
        ),
        "correlation_id": correlation if _CORRELATION.fullmatch(correlation) else None,
        "trace_id": trace.group(1) if trace else None,
        "started_at": _when(view.started_at),
        "steps": [_step_details(step) for step in view.steps],
    }
