"""Building and testing a workflow without risk (FA-29, FA-15; ADR 0117).

Operations of the API for authors. None of them starts a run, calls a
provider or changes anything:

* ``POST /expressions/evaluate`` previews an expression or a template
  against a sample context (:mod:`papaia_flow_interpreter.preview`).
* ``POST /workflows/test`` and ``POST /workflows/{name}/test`` replay the
  cases of a regression file, or one set of samples, as ``flow workflow test
  --regression`` does (:mod:`papaia_flow_interpreter.regression`): the
  planner decides, the file answers every step with an effect, and the
  answer carries the trace.
* ``POST /workflows/{name}/steps/{step}/test`` evaluates one step from
  samples (:mod:`papaia_flow_interpreter.steptest`).
* ``POST /runs/{run_id}/samples`` turns the recorded step outputs of a
  finished run into a regression file with one case and no expectation. Only
  who may read the payload of the run gets it; when the data class of the
  workflow is above ``internal`` every value is replaced by a placeholder of
  its type.

Samples are a regression case without ``expect``; there is no second format.
The operations are registered in :mod:`papaia_flow_services.api`.

What these operations evaluate is written by the caller. It therefore runs
in a thread of its own small pool, never on the event loop of the process,
behind a ceiling of evaluations and a deadline for the whole call
(``FLOW-AUTHORING-LIMIT``). A definition that is not stored reads no value
of the installation (``env.*`` is empty); a stored one reads the values
pinned in its lock file, which whoever may see the workflow may read.
"""

from __future__ import annotations

import asyncio
import dataclasses
import time
from collections.abc import Awaitable, Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING, Any

from papaia_flow_access.matrix import Action
from papaia_flow_definition.schema import DATA_CLASSES
from papaia_flow_definition.strict_yaml import load
from papaia_flow_interpreter import evaluation, preview, regression, steptest
from papaia_flow_interpreter.evaluator import Evaluator
from papaia_flow_interpreter.planner import DefinitionNotRunnableError, Interpreter
from papaia_flow_release.lock import pinned_env
from papaia_flow_services import llm_control, versions, webhook_answers, workflows
from papaia_flow_services.guard import payload_view
from papaia_flow_services.problems import ApiError

if TYPE_CHECKING:
    from papaia_flow_services.api import Call, FlowApi

# Cases of one test call; a shipped template has fewer than ten.
MAX_CASES = 50
# Expressions one call may evaluate, and the time it may take in all. The
# regression file of every shipped template needs less than a tenth of the
# ceiling (test_authoring.py counts them).
MAX_EVALUATIONS = 2000
DEADLINE_S = 10.0
# The calls of authors share two threads: they wait for each other, never
# for the event loop and never in the pool the rest of the process uses.
_WORKERS = ThreadPoolExecutor(max_workers=2, thread_name_prefix="flow-authoring")
# Highest data class whose run values leave a capture as they are.
OPEN_CLASS = "internal"
PLACEHOLDER = "<string>"

_TEXT = {"type": "string"}
_SAMPLES = {
    "type": "object",
    "description": "a regression case without expect: event, results by step, started_at",
}
_REGRESSION = {"type": "object", "description": "regression file (flow.regression/1)"}


def _body(required: list[str], **props: Any) -> dict[str, Any]:
    return {"type": "object", "required": required, "properties": props}


# Keyword arguments of the operations (``papaia_flow_services.api.Op``).
OPERATIONS: tuple[dict[str, Any], ...] = (
    {
        "method": "POST",
        "path": "/expressions/evaluate",
        "name": "evaluate_expression",
        "resource": "workflows",
        "summary": "Preview an expression or a template against a sample context (FA-29)",
        "action": Action.EDIT_DRAFT,
        "body": _body([], expression=_TEXT, template=_TEXT, context={"type": "object"}),
    },
    {
        "method": "POST",
        "path": "/workflows/test",
        "name": "test_definition",
        "resource": "workflows",
        "summary": "Dry run of a definition: replay a regression file or samples, with the trace",
        "action": Action.EDIT_DRAFT,
        "body": _body(["definition"], definition=_TEXT, regression=_REGRESSION, samples=_SAMPLES),
    },
    {
        "method": "POST",
        "path": "/workflows/{name}/test",
        "name": "test_workflow",
        "resource": "workflows",
        "summary": "Dry run of a stored workflow: replay a regression file or samples",
        "action": Action.EDIT_DRAFT,
        "body": _body([], regression=_REGRESSION, samples=_SAMPLES),
    },
    {
        "method": "POST",
        "path": "/workflows/{name}/steps/{step}/test",
        "name": "test_step",
        "resource": "workflows",
        "summary": "Evaluate one step from samples; a step with an effect is only rendered",
        "action": Action.EDIT_DRAFT,
        "body": _body(["samples"], samples=_SAMPLES),
    },
    {
        "method": "POST",
        "path": "/runs/{run_id}/samples",
        "name": "capture_samples",
        "resource": "runs",
        "summary": "Samples from the step outputs of a finished run (payload readers only)",
        "action": Action.VIEW_RUN_METADATA,
        "no_store": True,
    },
    {
        "method": "GET",
        "path": "/workflows/{name}/versions/{version}/evaluation",
        "name": "evaluate_version",
        "resource": "workflows",
        "summary": "Run the evaluation cases of this version on it and, with 'against', on"
        " another version: per case both results and whether it got better or worse"
        " (ADR 0191)",
        "action": Action.VIEW_WORKFLOW,
        "query": ("against",),
    },
)


class LimitError(Exception):
    """A call evaluated more than its ceiling or ran past its deadline."""


class _Meter(Evaluator):
    """The evaluator of the process behind the ceiling and the deadline of
    one call. It owns no helper process."""

    def __init__(self, evaluator: Evaluator, limit: int, deadline: float) -> None:
        self._inner = evaluator
        self._left = limit
        self._deadline = deadline

    def evaluate(self, expr: str, data: dict[str, Any], *, checked: bool = True) -> Any:
        self._left -= 1
        if self._left < 0:
            raise LimitError("evaluations")
        if time.monotonic() > self._deadline:
            raise LimitError("deadline")
        return self._inner.evaluate(expr, data, checked=checked)

    def close(self) -> None:
        """The helper process belongs to the evaluator of the process."""


async def bounded[T](api: FlowApi, work: Callable[[Evaluator], T]) -> T:
    """``work`` in a thread, with an evaluator that stops at the ceiling of
    evaluations and at the deadline. When the deadline passes the call is
    answered at once; the thread ends at its next evaluation."""
    limit_s = DEADLINE_S
    meter = _Meter(api.interpreter.evaluator, MAX_EVALUATIONS, time.monotonic() + limit_s)
    future = asyncio.get_running_loop().run_in_executor(_WORKERS, work, meter)
    try:
        return await asyncio.wait_for(future, limit_s)
    except LimitError as exc:
        raise ApiError("FLOW-AUTHORING-LIMIT", str(exc)) from exc
    except TimeoutError as exc:
        raise ApiError("FLOW-AUTHORING-LIMIT", "deadline") from exc


async def evaluate_expression(api: FlowApi, call: Call) -> tuple[int, Any]:
    body = call.body
    unknown = sorted(set(body) - {"expression", "template", "context"})
    if unknown:
        raise ApiError("FLOW-API-INVALID-REQUEST", f"unknown field {unknown[0]}")

    def work(evaluator: Evaluator) -> dict[str, Any]:
        return preview.evaluate(
            evaluator,
            expression=body.get("expression"),
            template=body.get("template"),
            context=body.get("context"),
        )

    try:
        return 200, await bounded(api, work)
    except preview.PreviewRequestError as exc:
        raise ApiError("FLOW-API-INVALID-REQUEST", str(exc)) from exc


def _interpreter(api: FlowApi, evaluator: Evaluator, env: Mapping[str, Any]) -> Interpreter:
    """A planner of its own on the evaluator of the call: a tested
    definition never enters the workflows the API starts runs from. ``env``
    is what the definition may read as ``env.*``: nothing for a definition
    that is not stored, the pinned values of a stored one. The rules of the
    check are those of the installation (addendum to ADR 0137)."""
    return Interpreter(evaluator, env=env, validation=workflows.checks(api.environment))


async def stored(api: FlowApi, call: Call) -> tuple[str, dict[str, Any]]:
    """The definition of the workflow in the path with the values pinned in
    its lock file: the active deployment, else the newest one (a draft)."""
    name = call.params["name"]
    history = await api.deployments.history(name)
    if not history:
        raise ApiError("FLOW-API-NOT-FOUND")
    for folder in sorted({h["folder"] for h in history}):
        call.guard.visible(Action.VIEW_WORKFLOW, api._wf(folder))
    found = await api.deployments.active(name) or await api.deployments.get(history[0]["id"])
    if found is None:  # pragma: no cover - the history named it
        raise ApiError("FLOW-API-NOT-FOUND")
    return str(found["definition"]), pinned_env(found.get("lock")) or {}


def _file(body: dict[str, Any]) -> dict[str, Any]:
    doc, samples = body.get("regression"), body.get("samples")
    if (doc is None) == (samples is None):
        raise ApiError("FLOW-API-INVALID-REQUEST", "give either regression or samples")
    if samples is not None:
        if not isinstance(samples, dict):
            raise ApiError("FLOW-API-INVALID-REQUEST", "samples must be an object")
        doc = {"format": regression.FORMAT, "cases": [{"name": "samples", **samples}]}
    if not isinstance(doc, dict):
        raise ApiError("FLOW-API-INVALID-REQUEST", "regression must be an object")
    cases = doc.get("cases")
    if isinstance(cases, list) and len(cases) > MAX_CASES:
        raise ApiError("FLOW-API-INVALID-REQUEST", f"at most {MAX_CASES} cases")
    if isinstance(cases, list) and not all(isinstance(c, dict) for c in cases):
        raise ApiError("FLOW-API-INVALID-REQUEST", "a case must be an object")
    return doc


async def replay(
    api: FlowApi, text: str, body: dict[str, Any], env: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """Replay the regression file or the samples of ``body`` against ``text``."""
    doc = _file(body)

    def work(evaluator: Evaluator) -> list[regression.CaseResult]:
        return regression.check(_interpreter(api, evaluator, env or {}), text, doc)

    try:
        results = await bounded(api, work)
    except DefinitionNotRunnableError as exc:
        raise ApiError("FLOW-API-NOT-RUNNABLE", str(exc)) from exc
    except regression.RegressionFormatError as exc:
        raise ApiError("FLOW-API-INVALID-REQUEST", str(exc)) from exc
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        raise ApiError("FLOW-API-INVALID-REQUEST", f"malformed case: {exc}") from exc
    return {"ok": all(r.ok for r in results), "cases": [case_report(r) for r in results]}


def case_report(result: regression.CaseResult) -> dict[str, Any]:
    out: dict[str, Any] = {
        "name": result.name,
        "ok": result.ok,
        "started": result.started,
        "steps": result.steps,
        "outcome": result.outcome,
        "output": result.output,
        "problems": result.problems,
        "trace": result.trace,
        "decisions": result.decisions,
        "values": result.values,
    }
    if result.signal is not None:
        out["signal"] = dict(zip(("name", "correlation"), result.signal, strict=True))
    return out


async def test_definition(api: FlowApi, call: Call) -> tuple[int, Any]:
    text = call.body.get("definition")
    if not isinstance(text, str):
        raise ApiError("FLOW-API-INVALID-REQUEST", "definition must be a string")
    # Not stored: the role of an author is no right to read ``env.*``.
    return 200, await replay(api, text, call.body)


async def test_workflow(api: FlowApi, call: Call) -> tuple[int, Any]:
    text, env = await stored(api, call)
    return 200, await replay(api, text, call.body, env)


async def test_step(api: FlowApi, call: Call) -> tuple[int, Any]:
    samples = call.body.get("samples")
    if not isinstance(samples, dict):
        raise ApiError("FLOW-API-INVALID-REQUEST", "samples must be an object")
    text, env = await stored(api, call)

    def work(evaluator: Evaluator) -> dict[str, Any]:
        interpreter = _interpreter(api, evaluator, env)
        tested = steptest.run(interpreter, interpreter.load(text), call.params["step"], samples)
        # The answer a webhook caller would get (ADR 0121).
        return webhook_answers.preview(tested)

    try:
        return 200, await bounded(api, work)
    except DefinitionNotRunnableError as exc:
        raise ApiError("FLOW-API-NOT-RUNNABLE", str(exc)) from exc
    except steptest.UnknownStepError as exc:
        raise ApiError("FLOW-API-NOT-FOUND", str(exc)) from exc
    except steptest.StepTestError as exc:
        raise ApiError("FLOW-API-INVALID-REQUEST", str(exc)) from exc


# -- capture ------------------------------------------------------------------------


def placeholder(value: Any) -> Any:  # noqa: PLR0911 - one placeholder per type
    """``value`` with every leaf replaced by a placeholder of its type; the
    structure stays, so the sample still renders and type-checks."""
    if isinstance(value, dict):
        return {str(k): placeholder(v) for k, v in value.items()}
    if isinstance(value, list):
        return [placeholder(v) for v in value]
    if value is None:
        return None
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return 0
    if isinstance(value, float):
        return 0.0
    return PLACEHOLDER


def samples_of(view: Any, *, masked: bool) -> dict[str, Any]:
    """A regression case without expectation from the run ``view``."""
    keep: Callable[[Any], Any] = placeholder if masked else (lambda v: v)
    event = dict(view.input) if isinstance(view.input, dict) else {"data": view.input}
    if "data" in event:
        event["data"] = keep(event["data"])
    if masked:
        event.pop("started_by", None)  # a person id is personal data
    results: dict[str, Any] = {}
    for step in view.steps:
        if step.status == "succeeded":
            results[step.id] = {"output": keep(step.output)}
        elif step.status == "failed":
            error = step.error if isinstance(step.error, dict) else {}
            results[step.id] = {
                "status": "failed",
                "error": {
                    "class": str(error.get("class", "failed")),
                    "detail": keep(error.get("detail")),
                },
            }
    case: dict[str, Any] = {"name": f"run {view.run_id}", "event": event, "results": results}
    prefix = f"urn:papaia:flow:{view.workflow}:"
    source = str(event.get("source") or "")
    if source.startswith(prefix):
        case["trigger"] = source[len(prefix) :]
    if view.started_at is not None:
        case["started_at"] = view.started_at.isoformat()
    return case


async def capture_samples(api: FlowApi, call: Call) -> tuple[int, Any]:
    view = await api._visible_run(call)
    # The regular right to the payload; break-glass and support views show a
    # run, they do not export it.
    if view.restricted or payload_view(call.guard, api._run(view), breakglass=False) != "full":
        raise ApiError("FLOW-API-FORBIDDEN", "the payload of this run is not yours to read")
    if not view.finished:
        raise ApiError("FLOW-API-CONFLICT", "the run has not finished")
    if view.erased_at is not None:
        raise ApiError("FLOW-API-CONFLICT", "the payload of the run was erased")
    data_class = await api._run_data_class(view)
    masked = DATA_CLASSES.index(data_class) > DATA_CLASSES.index(OPEN_CLASS)
    return 200, {
        "format": regression.FORMAT,
        "workflow": view.workflow,
        "deployment_digest": view.deployment_digest,
        "data_class": data_class,
        "masked": masked,
        "cases": [samples_of(view, masked=masked)],
    }


Handler = Callable[["FlowApi", "Call"], Awaitable[tuple[int, Any]]]


async def evaluate_version(api: FlowApi, call: Call) -> tuple[int, Any]:
    """ADR 0191: the cases of this version, replayed on it and on ``against``.
    No system is called and nothing is stored; a judged check takes the
    verdict the worker gave before, or counts as not run."""
    body, _new, _pending = await evaluated(api, call)
    return 200, body


async def evaluated(
    api: FlowApi, call: Call
) -> tuple[dict[str, Any], dict[str, Any], list[dict[str, Any]]]:
    """The comparison of :func:`evaluate_version`, the version in the path
    and the judged checks of both versions without a verdict."""
    new = await api._version(call)  # noqa: SLF001 - the same reading as a version
    against = call.query.get("against")
    old = None
    if against:
        params = {**call.params, "version": str(against)}
        old = await api._version(dataclasses.replace(call, params=params))  # noqa: SLF001
    try:
        cases = evaluation.cases_of(load(str(new["definition"])).data)
    except evaluation.EvaluationFormatError as exc:
        raise ApiError("FLOW-API-INVALID-REQUEST", str(exc)) from exc
    # Each version reads the env.* values pinned in its own lock file, as
    # its runs do.
    pool = api.versions.pool
    new_env = await versions.pinned_values(pool, new["workflow"], str(new["version"]))
    old_env = (
        {}
        if old is None
        else await versions.pinned_values(pool, old["workflow"], str(old["version"]))
    )
    known = await llm_control.verdicts(pool, str(new["workflow"]))
    waiting: list[dict[str, Any]] = []

    def work(evaluator: Evaluator) -> dict[str, Any]:
        after = evaluation.run(
            _interpreter(api, evaluator, new_env), str(new["definition"]), cases, known
        )
        before = (
            []
            if old is None
            else evaluation.run(
                _interpreter(api, evaluator, old_env), str(old["definition"]), cases, known
            )
        )
        waiting.extend(evaluation.pending(after, before))
        todo = len(waiting)
        return {
            "version": new["version"],
            "against": None if old is None else old["version"],
            "passed": sum(1 for c in after if c.passed),
            # Judged checks without a verdict: a request queues them.
            "pending": todo,
            "cases": evaluation.compare(before, after)
            if old is not None
            else [
                {"name": c.name, "change": "new", "before": None, "after": c.report()}
                for c in after
            ],
        }

    try:
        body = await bounded(api, work)
    except DefinitionNotRunnableError as exc:
        raise ApiError("FLOW-API-NOT-RUNNABLE", str(exc)) from exc
    except (evaluation.EvaluationFormatError, regression.RegressionFormatError) as exc:
        raise ApiError("FLOW-API-INVALID-REQUEST", str(exc)) from exc
    return body, new, waiting


HANDLERS: dict[str, Handler] = {
    "evaluate_version": evaluate_version,
    "evaluate_expression": evaluate_expression,
    "test_definition": test_definition,
    "test_workflow": test_workflow,
    "test_step": test_step,
    "capture_samples": capture_samples,
}
