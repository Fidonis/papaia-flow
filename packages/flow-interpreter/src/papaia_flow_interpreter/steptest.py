"""Test of one step from samples (FA-15, ADR 0117).

An author checks one step without a run: the samples give the trigger event
and the outputs of the steps before it, in the format of a regression case
without ``expect`` (:mod:`papaia_flow_interpreter.regression`), optionally
with the loop ``item``, the ``input`` of a transform and ``settings`` values.

* A step without effect (``set``, ``transform``, ``data``, ``switch``, ``validate``)
  is computed: the answer holds its output.
* A step with an effect or a wait is only rendered: the answer holds the
  call as the execution layer would get it and the sample output of the step.
  Nothing is called.

Steps that only hold other steps (``for``, ``repeat``, ``parallel``, ``try``,
``block``, ``batch``, ``subflow``) and ``end`` have no test of their own;
their inner steps are tested one by one, or the whole definition is replayed.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from papaia_flow_definition import settings as setting_rules
from papaia_flow_definition.walk import iter_steps
from papaia_flow_engine.interface import StepPlan
from papaia_flow_interpreter.planner import (
    Interpreter,
    PlanFailure,
    Workflow,
    _Next,
    _Scope,
    base_type,
)
from papaia_flow_interpreter.regression import RegressionFormatError, _record, _start

COMPUTED = frozenset({"set", "transform", "data", "validate"})
UNTESTABLE = frozenset({"for", "repeat", "parallel", "try", "block", "batch", "subflow", "end"})


class StepTestError(ValueError):
    """The request is outside the contract of the single-step test."""


class UnknownStepError(StepTestError):
    """The definition has no step with this id."""


def scope_of(interpreter: Interpreter, workflow: Workflow, samples: Mapping[str, Any]) -> _Scope:
    """The values a step reads, from the samples and nothing else."""
    results = samples.get("results", {})
    if not isinstance(results, Mapping):
        raise StepTestError("results of the samples must be a mapping by step")
    try:
        started_at = _start(samples)
    except (RegressionFormatError, ValueError) as exc:
        raise StepTestError(f"started_at: {exc}") from exc
    given = samples.get("settings", {})
    if not isinstance(given, Mapping):
        raise StepTestError("settings of the samples must be a mapping by name")
    found = setting_rules.problems(setting_rules.declared(workflow.data), given)
    if found:
        raise StepTestError(f"settings: {'; '.join(found)}")
    scope = _Scope(
        samples.get("event") or {"id": "e-1", "data": {}},
        started_at,
        {},
        env=interpreter.env_of(workflow),
        subflows=workflow.subflows,
        batches=workflow.batches,
        settings=interpreter._settings(workflow, given),
    )
    for key, value in results.items():
        step_id = str(key).rsplit("/", 1)[-1].split("[", 1)[0]
        last = value[-1] if isinstance(value, list) and value else value
        try:
            record = _record(last, str(key))
        except RegressionFormatError as exc:
            raise StepTestError(str(exc)) from exc
        scope.steps[step_id] = (
            {"output": record.output}
            if record.status == "succeeded"
            else {"output": None, "error": record.error}
        )
    scope.item = samples.get("item")
    scope.local = samples.get("input")
    return scope


def _call(plan: StepPlan) -> dict[str, Any]:
    if plan.wait is not None:
        call: dict[str, Any] = {"wait": plan.wait}
        if plan.wait_seconds is not None:
            call["wait_seconds"] = plan.wait_seconds
        return call | {"config": plan.config}
    parts = {
        "provider": plan.provider,
        "capability": plan.capability,
        "connection": plan.connection,
        "idempotency_key": plan.idempotency_key,
        "model": plan.model,
    }
    return {k: v for k, v in parts.items() if v is not None} | {"config": plan.config}


def run(
    interpreter: Interpreter, workflow: Workflow, step_id: str, samples: Mapping[str, Any]
) -> dict[str, Any]:
    """Evaluate the step ``step_id`` of ``workflow`` over ``samples``."""
    ref = next((r for r in iter_steps(workflow.data) if r.id == step_id), None)
    if ref is None:
        raise UnknownStepError(f"unknown step {step_id!r}")
    step, kind = ref.step, base_type(ref.type)
    if kind in UNTESTABLE:
        raise StepTestError(f"a step of type {ref.type} has no single-step test")
    scope = scope_of(interpreter, workflow, samples)
    sample = scope.steps.pop(step_id, None)
    effect = kind not in COMPUTED and kind != "switch"
    out: dict[str, Any] = {"step": step_id, "type": ref.type, "effect": effect, "ok": True}
    try:
        if "when" in step:
            out["when"] = interpreter._truth(step["when"], scope)
        if kind == "switch":
            out["output"] = {"case": _case(interpreter, step, scope)}
        elif kind in COMPUTED:
            # The walk of a run computes the step; a review task of a
            # rejected checked pass is the only thing it can plan.
            interpreter._step(dict(step, when="${true}"), scope, step_id, None)
            out["output"] = (scope.steps.get(step_id) or {}).get("output")
        else:
            out["call"] = _call(interpreter.plan_step(step, scope, step_id))
            out["sample"] = _sample(sample)
    except _Next as planned:
        out |= {"effect": True, "call": _call(planned.step), "sample": _sample(sample)}
    except PlanFailure as failure:
        out |= {"ok": False, "error": failure.error}
    return out


def _case(interpreter: Interpreter, step: dict[str, Any], scope: _Scope) -> Any:
    for index, case in enumerate(step["cases"]):
        if interpreter._truth(case["when"], scope):
            return index
    return "default" if "default" in step else None


def _sample(sample: dict[str, Any] | None) -> dict[str, Any] | None:
    if sample is None:
        return None
    if "error" in sample:
        return {"status": "failed", "error": sample["error"]}
    return {"status": "succeeded", "output": sample["output"]}
