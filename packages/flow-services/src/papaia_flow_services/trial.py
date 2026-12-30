"""The test run of the console (FL-05, FLO-06; ADR 0163).

``POST /workflows/test-run`` (a definition of the editor) and ``POST
/workflows/{name}/test-run`` (the stored one: the active deployment, else the
newest) walk a workflow once with an input the author gives. The planner
decides as in a real run; nothing is executed:

* a step that writes, sends or deletes (the declared effect of its
  capability, :func:`papaia_flow_services.run_view.writing`) is not called.
  It is reported as ``would_send`` with the input it would have been called
  with (FLO-06-A1); its output is the sample the author gives, else empty;
* a step the author keeps test data for (a sample, ``fixed``) is answered by
  it, also when the test run reads live; the console sends the test data of
  the draft (``ui.test_output`` of a step, outside the behaviour digest);
* a step that reads is answered by the sample of the author; without one the
  walk stops there (``no_sample``). Real reads under the identity of the
  person need the silent token of FL-15, which is not proven yet (EF-01);
  in a live test run a model step (``llm@1``) asks the model on a worker
  like a reading step (ADR 0222);
* an approval is decided as the author chose (``approved`` or ``rejected``);
  a timer elapses at once;
* ``until`` names a step: the walk stops after it (a partial test run, the
  answer names it); the steps after it are ``not_reached``;
* a step the planner cannot plan (an expression that fails, a missing value)
  is ``failed`` with the plain code ``FLOW-STEP-FAILED`` and its error class;
  every step of the definition the walk did not reach is listed as
  ``not_reached`` (FLO-06-A2).

``GET /workflows/{name}/test-run/sample`` gives the input the console fills
the form with (FL-05 after FL-04, UXA-P10 Nr. 5): the fields of the input
schema of the trigger, each with ``examples[0]``, else its ``default``,
``const`` or first ``enum`` value, else a placeholder of its type such as
``2026-05-12``; ``placeholders`` names the fields that carry one.

The answer carries ``mode: test``. A test run is no run: it never enters the
run list and never counts as a run of the active version (FLO-06-A3).
flow-control records it in the governance chain as ``workflow.test_run`` with
``mode: test``, so the audit trail shows it as what it is.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import secrets
import time
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

from papaia_flow_access.matrix import Action
from papaia_flow_definition.mcp import provider_name
from papaia_flow_definition.sections import step_mode
from papaia_flow_definition.strict_yaml import load
from papaia_flow_definition.walk import iter_steps
from papaia_flow_engine.interface import Complete, Extend, StepPlan
from papaia_flow_interpreter.evaluator import Evaluator
from papaia_flow_interpreter.planner import (
    CONTROL,
    DefinitionNotRunnableError,
    Interpreter,
    Record,
    base_type,
)
from papaia_flow_services import authoring, run_view, workflows
from papaia_flow_services.guard import payload_view, run_target, shape
from papaia_flow_services.problems import ApiError
from papaia_flow_services.trial_reads import READ_FAILED, READ_REFUSED, READ_TIMEOUT
from papaia_flow_services.trial_sign_in import TRIAL_ID

if TYPE_CHECKING:
    from papaia_flow_services.api import Call, FlowApi

MODE = "test"
APPROVALS = ("approved", "rejected")
STEP_FAILED = run_view.STEP_FAILED
# Bounds of what the author sends; the definition is bounded by the API.
MAX_INPUT_BYTES = 64 * 1024
MAX_SAMPLES = 200
MAX_SAMPLE_BYTES = 256 * 1024
MAX_STEP_KEY = 300
MAX_STEPS = 500
FIELDS = frozenset({"input", "approval", "samples", "until"})
# The step a partial test run stops after (FL-05, #63).
UNTIL = re.compile(r"^[a-z][a-z0-9_-]{0,62}$")
# The test run whose token flow-control holds (ADR 0179). The console's
# callback names it; the API takes it from any test-run call of a person
# (``FIELDS`` is the form of the page, ``TRIAL`` an extra of the route). The
# control is flow-control's custody: it reads only for the person who holds
# the token of that test run, as themselves or as an account of their rights
# of use (ADR 0180), so naming a trial id reaches no one else's token.
TRIAL = "trial"
# A wait for a read at flow-control, below the timeout of a command (30 s),
# and what is waited for beyond the deadline flow-control named.
READ_WAIT_S = 25.0
READ_GRACE_S = 2.0
_CLASS = re.compile(r"[a-z][a-z_]{0,39}")
# A schema nests at most this deep in the sample; deeper objects stay empty.
MAX_SAMPLE_DEPTH = 8
# Placeholders by format, else by type (FL-04: "typgerechter Platzhalter").
_BY_FORMAT: dict[str, str] = {
    "date": "2026-05-12",
    "date-time": "2026-05-12T09:00:00Z",
    "time": "09:00:00",
    "email": "name@example.org",
    "uri": "https://example.org/",
}
_BY_TYPE: dict[str, Any] = {"string": "", "integer": 0, "number": 0, "boolean": False}

_PROPERTIES: dict[str, Any] = {
    "input": {"type": "object", "description": "the trigger data of the test run"},
    "approval": {"enum": list(APPROVALS)},
    "samples": {"type": "object", "description": "{step: {output: ...}} for reading steps"},
    "until": {"type": "string", "description": "id of the step the test run stops after"},
    "trial": {
        "type": "string",
        "description": "the test run whose token flow-control holds; set by the console only",
    },
}
_BODY: dict[str, Any] = {"type": "object", "properties": _PROPERTIES}

OPERATIONS: tuple[dict[str, Any], ...] = (
    {
        "method": "GET",
        "path": "/workflows/{name}/test-run/sample",
        "name": "test_run_sample",
        "resource": "workflows",
        "summary": "The input a test run of the stored workflow is prefilled with (FL-05)",
        "action": Action.EDIT_DRAFT,
    },
    {
        "method": "POST",
        "path": "/workflows/test-run",
        "name": "test_run_definition",
        "resource": "workflows",
        "summary": "Test run of a definition: nothing is written or sent (FL-05)",
        "action": Action.EDIT_DRAFT,
        "writes": True,
        "body": {
            "type": "object",
            "required": ["definition"],
            "properties": {**_PROPERTIES, "definition": {"type": "string"}},
        },
    },
    {
        "method": "POST",
        "path": "/workflows/{name}/test-run",
        "name": "test_run_workflow",
        "resource": "workflows",
        "summary": "Test run of the stored workflow: nothing is written or sent (FL-05)",
        "action": Action.EDIT_DRAFT,
        "writes": True,
        "body": _BODY,
    },
)


def _size(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False, default=str).encode())


def _samples(samples: Any) -> dict[str, Any]:
    """The checked samples of a test run: ``{step: {output: ...}}``."""
    if not isinstance(samples, dict) or len(samples) > MAX_SAMPLES:
        raise ApiError("FLOW-API-INVALID-REQUEST", f"samples: an object of at most {MAX_SAMPLES}")
    for key, sample in samples.items():
        if not key or len(key) > MAX_STEP_KEY or not isinstance(sample, dict):
            raise ApiError("FLOW-API-INVALID-REQUEST", "a sample is {output: ...} by step")
        if set(sample) - {"output"}:
            raise ApiError("FLOW-API-INVALID-REQUEST", "a sample has only output")
    if _size(samples) > MAX_SAMPLE_BYTES:
        raise ApiError("FLOW-API-INVALID-REQUEST", f"samples above {MAX_SAMPLE_BYTES} bytes")
    return samples


def request(body: Mapping[str, Any], *, extra: frozenset[str] = frozenset()) -> dict[str, Any]:
    """The checked request of a test run: input, approval choice, samples."""
    unknown = sorted(set(body) - FIELDS - extra)
    if unknown:
        raise ApiError("FLOW-API-INVALID-REQUEST", f"unknown field {unknown[0]}")
    data = body.get("input", {})
    if not isinstance(data, dict):
        raise ApiError("FLOW-API-INVALID-REQUEST", "input must be an object")
    if _size(data) > MAX_INPUT_BYTES:
        raise ApiError("FLOW-API-INVALID-REQUEST", f"input above {MAX_INPUT_BYTES} bytes")
    approval = body.get("approval", APPROVALS[0])
    if approval not in APPROVALS:
        raise ApiError("FLOW-API-INVALID-REQUEST", "approval must be approved or rejected")
    samples = _samples(body.get("samples", {}))
    checked: dict[str, Any] = {"input": data, "approval": approval, "samples": samples}
    if "until" in body:
        until = body["until"]
        if not isinstance(until, str) or not UNTIL.fullmatch(until):
            raise ApiError("FLOW-API-INVALID-REQUEST", "until must name a step")
        checked["until"] = until
    if TRIAL in extra and body.get(TRIAL) is not None:
        trial_id = body[TRIAL]
        if not isinstance(trial_id, str) or not TRIAL_ID.fullmatch(trial_id):
            raise ApiError("FLOW-API-INVALID-REQUEST", "trial must name a test run")
        checked[TRIAL] = trial_id
    return checked


def _given(schema: Mapping[str, Any]) -> tuple[bool, Any]:
    """The value the schema itself names for a field, if any."""
    examples = schema.get("examples")
    if isinstance(examples, list) and examples:
        return True, examples[0]
    for key in ("default", "const"):
        if key in schema:
            return True, schema[key]
    choices = schema.get("enum")
    if isinstance(choices, list) and choices:
        return True, choices[0]
    return False, None


def _example(  # noqa: PLR0911 - one answer per kind of schema
    schema: Any, path: str, placeholders: list[str], depth: int
) -> Any:
    if not isinstance(schema, Mapping):
        placeholders.append(path)
        return ""
    found, value = _given(schema)
    if found:
        return value
    kind = schema.get("type")
    if isinstance(kind, list):
        kind = next((k for k in kind if k != "null"), None)
    properties = schema.get("properties")
    if kind == "object" or (kind is None and isinstance(properties, Mapping)):
        if depth >= MAX_SAMPLE_DEPTH or not isinstance(properties, Mapping):
            return {}
        prefix = f"{path}." if path else ""
        return {
            str(name): _example(sub, f"{prefix}{name}", placeholders, depth + 1)
            for name, sub in properties.items()
        }
    placeholders.append(path)
    if kind == "array":
        return []
    if kind in {"integer", "number"}:
        low = schema.get("minimum")
        return low if isinstance(low, int | float) and not isinstance(low, bool) else 0
    fmt = schema.get("format")
    if kind == "string" and isinstance(fmt, str) and fmt in _BY_FORMAT:
        return _BY_FORMAT[fmt]
    return _BY_TYPE.get(str(kind), "")


def sample_of_schema(schema: Any) -> Any:
    """A sample value of ``schema``; see :func:`sample_input`."""
    return _example(schema, "", [], 0)


def sample_input(data: Mapping[str, Any]) -> dict[str, Any]:
    """The prefilled input of a test run of the definition ``data``: from the
    first trigger with an input schema, else the first trigger and ``{}``."""
    spec = data.get("spec") if isinstance(data.get("spec"), Mapping) else {}
    assert isinstance(spec, Mapping)  # noqa: S101 - narrowed above
    triggers = [t for t in spec.get("triggers") or [] if isinstance(t, Mapping)]
    chosen = next((t for t in triggers if isinstance(t.get("input_schema"), Mapping)), None)
    if chosen is None:
        first = str(triggers[0].get("id", "")) if triggers else ""
        return {"trigger": first, "input": {}, "placeholders": []}
    placeholders: list[str] = []
    value = _example(chosen["input_schema"], "", placeholders, 0)
    return {
        "trigger": str(chosen.get("id", "")),
        "input": value if isinstance(value, dict) else {},
        "placeholders": sorted(p for p in placeholders if p),
    }


def providers_of(data: Mapping[str, Any]) -> set[str]:
    """The providers whose manifests tell the effects of the steps of ``data``."""
    out: set[str] = set()
    for ref in iter_steps(dict(data)):
        kind = ref.type.split("@", 1)[0]
        if "/" in kind:
            out.add(kind.split("/", 1)[0])
        elif kind == "mcp" and isinstance(ref.step.get("server"), str):
            out.add(provider_name(ref.step["server"]))
    return out


def _sample(samples: Mapping[str, Any], path: str) -> dict[str, Any] | None:
    for key in (path, _step_id(path)):
        if key in samples:
            found: dict[str, Any] = samples[key]
            return found
    return None


def _input(config: Any) -> Any:
    """What a step is called with: the rendered ``input`` of a provider
    step, else its whole rendered configuration."""
    if isinstance(config, dict) and isinstance(config.get("input"), dict):
        return config["input"]
    return config


def _approval(plan: StepPlan, choice: str, person: str) -> dict[str, Any]:
    """The decision of an approval as the author chose it: the first outcome
    the step offers for ``approved``, the last one for ``rejected``."""
    config = plan.config if isinstance(plan.config, dict) else {}
    outcomes = [str(o) for o in config.get("outcomes") or [] if isinstance(o, str)]
    if not outcomes:
        outcomes = list(APPROVALS)
    decision = outcomes[0] if choice == APPROVALS[0] else outcomes[-1]
    return {"decision": decision, "decided_by": [person] if person else [], "form": {}}


class Walk:
    """One test run, step by step. :meth:`advance` plans on until the walk
    ends or, when it reads ``live``, until a reading step waits for its read
    (:meth:`read` or :meth:`fail` answers it). Pure: it calls nobody."""

    def __init__(  # noqa: PLR0913 - the facts of one test run
        self,
        text: str,
        *,
        data: Mapping[str, Any],
        approval: str,
        samples: Mapping[str, Any],
        writes: Callable[[StepPlan], bool],
        person: str = "",
        started_at: dt.datetime | None = None,
        live: bool = False,
        until: str = "",
    ) -> None:
        self.text = text
        self.until = until
        stoppable(text, until)
        self.stopped = False
        self.event: dict[str, Any] = {"id": "test-run", "data": dict(data)}
        if person:
            self.event["started_by"] = person
        self.at = started_at or dt.datetime.now(dt.UTC)
        self.approval = approval
        self.samples = samples
        self.writes = writes
        self.person = person
        self.live = live
        self.records: dict[str, Record] = {}
        self.kept: dict[tuple[str, str], Any] = {}
        self.steps: list[dict[str, Any]] = []
        self.outcome = "stopped"
        self.output: Any = None
        self.data: Mapping[str, Any] = {}
        self.digest = ""
        self.reads = 0
        self._planned = 0
        self._done = False

    def advance(self, interpreter: Interpreter) -> StepPlan | None:
        """Plan on; the reading step that waits for its read, or None at the end."""
        workflow = interpreter.load(self.text)
        self.data, self.digest = workflow.data, workflow.digest
        while not self._done and self._planned < MAX_STEPS:
            self._planned += 1
            decision = interpreter.decide(
                workflow, self.event, self.at, self.records, kept=self.kept
            )
            if isinstance(decision, Complete):
                self._complete(decision)
                return None
            assert isinstance(decision, Extend)  # noqa: S101 - the planner returns one of both
            plan = decision.steps[0]
            if self._step(plan):
                return plan
        self._done = True
        return None

    def _complete(self, decision: Complete) -> None:
        self._done = True
        self.outcome, self.output = decision.outcome, decision.output
        output = decision.output
        if self.outcome == "failed" and isinstance(output, dict) and "step" in output:
            error = output.get("error")
            self.steps.append(
                {
                    "step": str(output["step"]),
                    "state": "failed",
                    "writes": False,
                    "input": None,
                    "output": None,
                    "problem": {
                        "code": STEP_FAILED,
                        "class": str(error.get("class", "failed"))
                        if isinstance(error, dict)
                        else "failed",
                        # The message of an end step that fails on purpose (#63).
                        **(
                            {"message": output["message"]}
                            if isinstance(output.get("message"), str)
                            else {}
                        ),
                    },
                }
            )
            self.output = None

    def _step(self, plan: StepPlan) -> bool:
        """Answer the step from the test run; True: it waits for a live read."""
        entry: dict[str, Any] = {
            "step": plan.id,
            "type": plan.type,
            "state": "succeeded",
            "writes": False,
            "input": _input(plan.config),
            "output": None,
            "problem": None,
        }
        self.steps.append(entry)
        if plan.wait == "timer":
            result: Any = None
        elif plan.wait == "approval":
            result = _approval(plan, self.approval, self.person)
            entry["approval"] = self.approval
        elif self.writes(plan):
            # Never called: the step shows what it would send (FLO-06-A1).
            entry["writes"] = True
            entry["state"] = "would_send"
            sample = _sample(self.samples, plan.id)
            result = sample.get("output") if sample is not None else {}
        elif (sample := _sample(self.samples, plan.id)) is not None:
            # Test data the author keeps for the step wins over a read (FL-05, #63).
            entry["fixed"] = True
            result = sample.get("output")
        elif self.live and plan.provider:
            # Read under the person on a worker (EF-01, ADR 0180).
            entry["read"] = True
            return True
        else:
            entry["state"] = "no_sample"
            self._done = True
            return False
        entry["output"] = result
        self.records[plan.id] = Record("succeeded", result, None)
        self._stop_at(plan.id)
        return False

    def _stop_at(self, path: str) -> None:
        """A partial test run ends after the step it names."""
        if self.until and _step_id(path) == self.until:
            self._done = self.stopped = True

    def read(self, plan: StepPlan, output: Any, shown: Any) -> None:
        """The output of the live read of ``plan``; ``shown`` is what the page sees."""
        self.reads += 1
        self.steps[-1]["output"] = shown
        if shown is None and output is not None:
            # The step answered, but the person's role sees no payloads
            # (ADR 0042, point 6): the page says so instead of "no values".
            self.steps[-1]["withheld"] = True
        self.records[plan.id] = Record("succeeded", output, None)
        self._stop_at(plan.id)

    def fail(self, code: str, cls: str) -> None:
        """The live read failed: the step is red in plain words, the rest not reached."""
        self.steps[-1].update(state="failed", output=None, problem={"code": code, "class": cls})
        self.outcome, self.output, self._done = "failed", None, True

    def result(self) -> dict[str, Any]:
        return {
            "mode": MODE,
            "outcome": self.outcome,
            "output": self.output,
            "steps": self.steps,
            "not_reached": _not_reached(self.data, self.steps)
            if self.outcome != "succeeded"
            else [],
            # Named only when the walk stopped there, not when the step was never reached.
            **({"until": self.until} if self.stopped else {}),
        }


def walk(  # noqa: PLR0913 - the facts of one test run
    interpreter: Interpreter,
    text: str,
    *,
    data: Mapping[str, Any],
    approval: str,
    samples: Mapping[str, Any],
    writes: Callable[[StepPlan], bool],
    person: str = "",
    started_at: dt.datetime | None = None,
    until: str = "",
) -> dict[str, Any]:
    """One test run of ``text`` with samples; see the module text. Pure: it calls nobody."""
    walker = Walk(
        text,
        data=data,
        approval=approval,
        samples=samples,
        writes=writes,
        person=person,
        started_at=started_at,
        until=until,
    )
    walker.advance(interpreter)
    return walker.result()


def stoppable(text: str, until: str) -> None:
    """Refuses a step to stop after that the walk never answers one by one:
    none of the definition, or one the planner runs inline (a section,
    ``set``, ``transform``, ``validate``, ``end`` ...), #63."""
    if not until:
        return
    ref = next((r for r in iter_steps(dict(load(text).data)) if r.id == until), None)
    if ref is None or base_type(ref.type) in CONTROL | {"subflow", "batch"}:
        raise ApiError(
            "FLOW-API-INVALID-REQUEST",
            "until names no step a test run stops after: a step that calls a system or waits",
        )


def _step_id(path: str) -> str:
    return path.rsplit("/", 1)[-1].split("[", 1)[0]


def _not_reached(data: Mapping[str, Any], steps: list[dict[str, Any]]) -> list[str]:
    """Steps after the one the walk ended at, in document order, that it did
    not reach; compensations are no steps of their own here."""
    refs = [ref for ref in iter_steps(dict(data)) if ref.compensation_of is None]
    reached = {_step_id(s["step"]) for s in steps}
    last = _step_id(steps[-1]["step"]) if steps else ""
    after = next((i for i, ref in enumerate(refs) if ref.id == last), -1)
    return list(dict.fromkeys(r.id for r in refs[after + 1 :] if r.id not in reached))


async def _effects(api: FlowApi, text: str) -> dict[str, str]:
    return await run_view.provider_effects(providers_of(load(text).data), api._manifest)


def _command() -> str:
    return secrets.token_hex(32)


def _accounts(api: FlowApi, call: Call, text: str) -> list[str]:
    """The service accounts the caller may let a step of ``text`` read as
    (FLO-27-A5, as for a draft): the caller's declared rights of use, and
    none when the definition names an account outside them."""
    try:
        api._account_selectable(call, text)  # noqa: SLF001 - the check of a draft
    except ApiError:
        return []
    return sorted(api._usable_accounts(call))  # noqa: SLF001 - the check of a draft


async def _read(  # noqa: PLR0913 - the facts of one read
    api: FlowApi,
    walker: Walk,
    plan: StepPlan,
    *,
    trial_id: str,
    subject: str,
    name: str,
    accounts: list[str],
) -> dict[str, Any]:
    """The live read of ``plan`` on a worker under the test run's person
    (ADR 0180): queued at flow-control, waited for within the step's timeout,
    at most the rest of the token's life. A step of a service account is read
    only with the caller's right of use of that account (``accounts``,
    FLO-27-A5); flow-control checks it again. Every refusal, timeout or error
    of the target is a failed step with a plain code and class."""
    mode = step_mode(dict(walker.data), plan.id)
    if mode.get("mode") == "caller":
        kind, identity = "person", subject
    else:
        kind, identity = "service", str(mode.get("identity") or "")
        if mode.get("mode") != "service" or identity not in accounts:
            # Never queued: no exchange, no call of the target.
            return {"state": "failed", "code": READ_REFUSED, "class": "identity"}
    spec = walker.data.get("spec")
    data_class = spec.get("data_class") if isinstance(spec, Mapping) else None
    args = {
        "trial": trial_id,
        "subject": subject,
        "workflow": name,
        "digest": walker.digest,
        "step": plan.id,
        "type": plan.type,
        "config": plan.config if isinstance(plan.config, dict) else {},
        "provider": plan.provider,
        "capability": plan.capability,
        "connection": plan.connection,
        "data_class": str(data_class or "internal"),
        "identity_kind": kind,
        "identity": identity,
        "timeout_s": float(plan.timeout_s),
        "service_accounts": accounts,
    }
    try:
        queued = await api.control.send("trial_read", args, _command())
        ends = time.monotonic() + float(queued["wait_s"]) + READ_GRACE_S
        while True:
            left = max(0.0, ends - time.monotonic())
            answer = await api.control.send(
                "trial_read_wait",
                {"read": queued["read"], "subject": subject, "wait": min(READ_WAIT_S, left)},
                _command(),
            )
            if isinstance(answer, dict) and answer.get("state") != "pending":
                return answer
            if left <= 0:
                return {"state": "failed", "code": READ_TIMEOUT, "class": "timeout"}
    except ApiError as exc:
        cls = exc.detail if _CLASS.fullmatch(exc.detail) else "refused"
        return {"state": "failed", "code": exc.code, "class": cls}


# What a running test run did so far, by the id of the test run, for the page
# that follows it live (ADR 0226). The console runs the API in its own
# process (ADR 0179), so the page's reads find it here; the console forgets
# an entry when the test run has answered.
_PROGRESS: dict[str, dict[str, Any]] = {}
PROGRESS_MAX = 64


def progress(trial_id: str) -> dict[str, Any] | None:
    """The steps of the running test run so far; the waiting one is ``running``."""
    found = _PROGRESS.get(trial_id)
    return None if found is None else {**found, "steps": [dict(s) for s in found["steps"]]}


def forget(trial_id: str) -> None:
    _PROGRESS.pop(trial_id, None)


def _report(trial_id: str, walker: Walk, waiting: StepPlan | None) -> None:
    steps = [dict(s) for s in walker.steps]
    if waiting is not None and steps:
        steps[-1]["state"] = "running"
    _PROGRESS.pop(trial_id, None)
    while len(_PROGRESS) >= PROGRESS_MAX:
        del _PROGRESS[next(iter(_PROGRESS))]
    _PROGRESS[trial_id] = {
        "mode": MODE,
        "outcome": "running",
        "output": None,
        "steps": steps,
        "not_reached": [],
    }


async def _live(  # noqa: PLR0913 - the facts of one test run
    api: FlowApi,
    call: Call,
    text: str,
    *,
    env: Mapping[str, Any],
    asked: Mapping[str, Any],
    writes: Callable[[StepPlan], bool],
    trial_id: str,
) -> dict[str, Any]:
    """The test run with live reads under the person; writes stay simulated."""
    person = call.principal.person_id or ""
    walker = Walk(
        text,
        data=asked["input"],
        approval=asked["approval"],
        samples=asked["samples"],
        writes=writes,
        person=person,
        live=True,
        until=asked.get("until", ""),
    )
    name = workflows.workflow_name(text) or ""
    # Shown as the person's own run would be shown to them (data class, SE-55).
    target = run_target(
        workflows.metadata(text)["folder"], person, "caller", api.environment.name, name
    )
    view = payload_view(call.guard, target)
    accounts = _accounts(api, call, text)
    checks = workflows.checks(api.environment)
    while True:
        plan = await authoring.bounded(
            api,
            lambda evaluator: walker.advance(Interpreter(evaluator, env=env, validation=checks)),
        )
        if plan is None:
            return walker.result()
        _report(trial_id, walker, plan)
        answer = await _read(
            api,
            walker,
            plan,
            trial_id=trial_id,
            subject=call.principal.subject,
            name=name,
            accounts=accounts,
        )
        if answer.get("state") == "succeeded":
            output = answer.get("output")
            walker.read(plan, output, shape(output, view))
        else:
            code = str(answer.get("code") or READ_FAILED)
            cls = str(answer.get("class") or "failed")
            walker.fail(code, cls if _CLASS.fullmatch(cls) else "failed")
        _report(trial_id, walker, None)


async def _run(api: FlowApi, call: Call, text: str, env: Mapping[str, Any]) -> tuple[int, Any]:
    asked = request(call.body, extra=frozenset({"definition", TRIAL}))
    effects = await _effects(api, text)
    person = call.principal.person_id or ""

    def writes(plan: StepPlan) -> bool:
        return run_view.writing(plan.provider, plan.type, plan.capability, effects)

    def work(evaluator: Evaluator) -> dict[str, Any]:
        return walk(
            Interpreter(evaluator, env=env, validation=workflows.checks(api.environment)),
            text,
            data=asked["input"],
            approval=asked["approval"],
            samples=asked["samples"],
            writes=writes,
            person=person,
            until=asked.get("until", ""),
        )

    try:
        if asked.get(TRIAL) is not None:
            result = await _live(
                api, call, text, env=env, asked=asked, writes=writes, trial_id=asked[TRIAL]
            )
        else:
            result = await authoring.bounded(api, work)
    except DefinitionNotRunnableError as exc:
        raise ApiError("FLOW-API-NOT-RUNNABLE", str(exc)) from exc
    name = workflows.workflow_name(text) or ""
    result["workflow"] = name
    # The audit trail names the test run as one (FLO-06-A3); no value of it.
    args = {
        "workflow": name,
        "actor": api._actor(call),
        "outcome": result["outcome"],
        "steps": len(result["steps"]),
        "reads": sum(1 for s in result["steps"] if s.get("read")),
    }
    await api.control.send("record_test_run", args, call.command)
    return 200, result


async def test_run_definition(api: FlowApi, call: Call) -> tuple[int, Any]:
    text = call.body.get("definition")
    if not isinstance(text, str) or not workflows.workflow_name(text):
        raise ApiError("FLOW-API-INVALID-REQUEST", "definition must be a workflow")
    folder = workflows.metadata(text)["folder"]
    folders = {folder} | {
        h["folder"] for h in await api.deployments.history(workflows.workflow_name(text) or "")
    }
    for each in sorted(folders):
        call.guard.require(Action.EDIT_DRAFT, api._wf(each))
    # Not stored: the role of an author is no right to read ``env.*``.
    return await _run(api, call, text, {})


async def test_run_workflow(api: FlowApi, call: Call) -> tuple[int, Any]:
    text, env = await authoring.stored(api, call)
    history = await api.deployments.history(call.params["name"])
    for each in sorted({h["folder"] for h in history}):
        call.guard.require(Action.EDIT_DRAFT, api._wf(each))
    return await _run(api, call, text, env)


async def test_run_sample(api: FlowApi, call: Call) -> tuple[int, Any]:
    """Who may test the workflow reads its sample input; nothing is run."""
    text, _ = await authoring.stored(api, call)
    history = await api.deployments.history(call.params["name"])
    for each in sorted({h["folder"] for h in history}):
        call.guard.require(Action.EDIT_DRAFT, api._wf(each))
    return 200, {"workflow": call.params["name"], **sample_input(load(text).data)}


HANDLERS = {
    "test_run_sample": test_run_sample,
    "test_run_definition": test_run_definition,
    "test_run_workflow": test_run_workflow,
}
