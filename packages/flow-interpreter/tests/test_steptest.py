"""Trace of a replay and the test of one step from samples (FA-15, ADR 0117)."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from interpreter_support import definition

from papaia_flow_interpreter import steptest
from papaia_flow_interpreter.evaluator import Evaluator
from papaia_flow_interpreter.planner import Interpreter
from papaia_flow_interpreter.regression import FORMAT, check

ORDER = definition(
    """
- id: fetch
  type: erp/order@1
  connection: erp-main
  input: {number: "${trigger.data.number}"}
- id: sum
  type: transform@1
  output:
    count: "${size(steps.fetch.output.lines)}"
    first: "${steps.fetch.output.lines[0].sku}"
- id: route
  type: switch@1
  cases:
    - when: "${steps.sum.output.count > 1}"
      steps:
        - id: big
          type: erp/reserve@1
          connection: erp-main
          input: {sku: "${steps.sum.output.first}"}
  default:
    - {id: small, type: set@1, values: {note: "single line"}}
- id: checked
  type: validate@1
  input: {count: "${steps.sum.output.count}"}
  schema: {type: object, properties: {count: {type: integer}}}
  rules: ["${input.count > 0}"]
  on_reject: fail
- {id: pause, type: wait@1, duration: 2h}
- id: each
  type: for@1
  items: "${steps.fetch.output.lines}"
  steps:
    - {id: line, type: set@1, values: {sku: "${item.sku}"}}
""",
    name="order",
)
SAMPLES: dict[str, Any] = {
    "event": {"id": "e-1", "data": {"number": "A-7"}},
    "results": {
        "fetch": {"output": {"lines": [{"sku": "x"}, {"sku": "y"}]}},
        "sum": {"output": {"count": 2, "first": "x"}},
        "big": {"output": {"ref": "R-1"}},
    },
}


@pytest.fixture(scope="module")
def interp() -> Iterator[Interpreter]:
    ev = Evaluator()
    try:
        yield Interpreter(ev)
    finally:
        ev.close()


def test_a_replay_returns_inputs_decisions_and_computed_values(interp: Interpreter) -> None:
    (result,) = check(interp, ORDER, {"format": FORMAT, "cases": [dict(SAMPLES, name="two lines")]})
    assert result.ok and result.outcome == "succeeded"
    assert [(t["step"], t["type"]) for t in result.trace] == [
        ("fetch", "erp/order@1"),
        ("route[0]/big", "erp/reserve@1"),
        ("pause", "wait@1"),
    ]
    fetch, big, pause = result.trace
    assert fetch["config"] == {"connection": "erp-main", "input": {"number": "A-7"}}
    assert fetch["result"] == {
        "status": "succeeded",
        "output": SAMPLES["results"]["fetch"]["output"],
    }
    assert big["config"]["input"] == {"sku": "x"}
    assert pause["result"] == {"status": "succeeded", "output": None}
    assert {"step": "route", "field": "when[0]", "value": True} in result.decisions
    assert {"step": "sum", "field": "output", "value": {"count": 2, "first": "x"}} in result.values


def test_a_step_without_effect_is_computed_from_the_samples(interp: Interpreter) -> None:
    workflow = interp.load(ORDER)
    out = steptest.run(interp, workflow, "sum", SAMPLES)
    assert out == {
        "step": "sum",
        "type": "transform@1",
        "effect": False,
        "ok": True,
        "output": {"count": 2, "first": "x"},
    }
    route = steptest.run(interp, workflow, "route", SAMPLES)
    assert route["output"] == {"case": 0} and route["effect"] is False
    one = dict(SAMPLES, results={"sum": {"output": {"count": 1, "first": "x"}}})
    assert steptest.run(interp, workflow, "route", one)["output"] == {"case": "default"}
    checked = steptest.run(interp, workflow, "checked", SAMPLES)
    assert checked["output"] == {"valid": True, "value": {"count": 2}}
    line = steptest.run(interp, workflow, "line", dict(SAMPLES, item={"sku": "z"}))
    assert line["output"] == {"sku": "z"}


def test_a_step_with_effect_returns_the_rendered_call_and_the_sample(interp: Interpreter) -> None:
    workflow = interp.load(ORDER)
    out = steptest.run(interp, workflow, "big", SAMPLES)
    assert out == {
        "step": "big",
        "type": "erp/reserve@1",
        "effect": True,
        "ok": True,
        "call": {
            "provider": "erp",
            "capability": "reserve",
            "connection": "erp-main",
            "config": {"connection": "erp-main", "input": {"sku": "x"}},
        },
        "sample": {"status": "succeeded", "output": {"ref": "R-1"}},
    }
    # Without a sample of its own the call is still rendered.
    fetch = steptest.run(interp, workflow, "fetch", {"event": SAMPLES["event"]})
    assert fetch["call"]["config"]["input"] == {"number": "A-7"} and fetch["sample"] is None
    pause = steptest.run(interp, workflow, "pause", {})
    assert pause["effect"] is True and pause["call"]["wait"] == "timer"


def test_a_failed_expression_or_check_is_reported_not_raised(interp: Interpreter) -> None:
    workflow = interp.load(ORDER)
    missing = steptest.run(interp, workflow, "sum", {})
    assert missing["ok"] is False and missing["error"]["class"] == "expression"
    bad = dict(SAMPLES, results={"sum": {"output": {"count": 0}}})
    rejected = steptest.run(interp, workflow, "checked", bad)
    assert rejected["ok"] is False and rejected["error"]["class"] == "invalid_input"


def test_requests_outside_the_contract_are_refused(interp: Interpreter) -> None:
    workflow = interp.load(ORDER)
    with pytest.raises(steptest.StepTestError, match="unknown step"):
        steptest.run(interp, workflow, "nope", SAMPLES)
    with pytest.raises(steptest.StepTestError, match="for@1"):
        steptest.run(interp, workflow, "each", SAMPLES)
    with pytest.raises(steptest.StepTestError, match="results"):
        steptest.run(interp, workflow, "sum", {"results": []})
