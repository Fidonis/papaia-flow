"""Evaluation cases of a workflow and the comparison of versions (ADR 0191)."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from interpreter_support import definition

from papaia_flow_definition.strict_yaml import load
from papaia_flow_interpreter import evaluation
from papaia_flow_interpreter.evaluator import Evaluator
from papaia_flow_interpreter.planner import Interpreter


@pytest.fixture(scope="module")
def interp() -> Iterator[Interpreter]:
    evaluator = Evaluator()
    try:
        yield Interpreter(evaluator)
    finally:
        evaluator.close()


def _version(limit: int) -> str:
    return definition(
        f"""
        - {{id: mail, type: notify@1, to: {{roles: [ops]}}, text: "Summe ${{trigger.data.sum}}"}}
        - id: decide
          type: switch@1
          cases:
            - when: "${{trigger.data.sum <= {limit}}}"
              steps: [{{id: ok, type: set@1, values: {{approved: true}}}}]
          default: [{{id: no, type: set@1, values: {{approved: false}}}}]
        """
    )


CASES: list[dict[str, Any]] = [
    {
        "name": "small sum",
        "input": {"sum": 120},
        "results": {"mail": {"output": {"notification": 1}}},
        "checks": [
            {"kind": "contains", "target": "config.mail", "value": {"text": "Summe 120"}},
            {
                "kind": "schema",
                "target": "steps.mail",
                "schema": {"type": "object", "required": ["notification"]},
            },
            {"kind": "exact", "target": "steps.ok", "value": {"approved": True}},
            {"kind": "judged", "target": "output", "criterion": "polite"},
        ],
    },
    {
        "name": "large sum",
        "input": {"sum": 900},
        "results": {"mail": {"output": {"notification": 2}}},
        "checks": [{"kind": "exact", "target": "steps.no", "value": {"approved": False}}],
    },
]


def test_checks_pass_fail_and_a_judge_is_not_run_here(interp: Interpreter) -> None:
    small, large = evaluation.run(interp, _version(500), CASES)
    assert small.passed and large.passed
    kinds = [(c.kind, c.passed) for c in small.checks]
    assert kinds == [("contains", True), ("schema", True), ("exact", True), ("judged", None)]
    # A step the run does not reach fails its check.
    (missed,) = evaluation.run(
        interp,
        _version(500),
        [{**CASES[1], "input": {"sum": 1}}],
    )
    assert not missed.passed
    assert missed.checks[0].reason == "steps.no was not reached"


def test_two_versions_are_compared_case_by_case(interp: Interpreter) -> None:
    before = evaluation.run(interp, _version(500), CASES)
    after = evaluation.run(interp, _version(100), CASES)
    rows = evaluation.compare(before, after)
    assert [(r["name"], r["change"]) for r in rows] == [
        ("small sum", "worse"),
        ("large sum", "same"),
    ]
    assert rows[0]["after"]["checks"][2]["reason"] == "steps.ok was not reached"
    assert [r["change"] for r in evaluation.compare([], after)] == ["new", "new"]


def test_the_cases_are_read_from_the_definition_and_checked() -> None:
    data = load(_version(500)).data
    assert evaluation.cases_of(data) == []
    data["spec"]["ui"] = {"evaluations": CASES}
    assert evaluation.cases_of(data) == CASES
    for broken in (
        [{"name": "x", "checks": []}],
        [{"name": "x", "checks": [{"kind": "guess", "target": "output"}]}],
        [{"name": "x", "checks": [{"kind": "exact", "target": "output"}]}],
        [CASES[1], CASES[1]],
        [CASES[1]] * (evaluation.CASES_MAX + 1),
    ):
        data["spec"]["ui"] = {"evaluations": broken}
        with pytest.raises(evaluation.EvaluationFormatError):
            evaluation.cases_of(data)


JUDGED: list[dict[str, Any]] = [
    {
        "name": "polite",
        "input": {"sum": 120},
        "results": {"mail": {"output": {"notification": 1}}},
        "checks": [
            {"kind": "judged", "target": "steps.ok", "criterion": "approves", "model": "m"},
            {"kind": "judged", "target": "steps.no", "criterion": "refuses", "model": "m"},
        ],
    }
]


def test_a_judged_check_waits_for_its_verdict_and_then_counts(interp: Interpreter) -> None:
    (waiting,) = evaluation.run(interp, _version(500), JUDGED)
    approves, refuses = waiting.checks
    # A step the run does not reach fails without a judge.
    assert (refuses.passed, refuses.reason) == (False, "steps.no was not reached")
    assert (approves.passed, approves.reason) == (None, "not judged yet")
    assert approves.report()["pending"] is True
    (item,) = evaluation.pending([waiting], [waiting])
    assert item == {
        "key": evaluation.judged_key("m", "approves", {"approved": True}),
        "model": "m",
        "criterion": "approves",
        "value": {"approved": True},
    }
    (met,) = evaluation.run(interp, _version(500), JUDGED, {item["key"]: True})
    assert met.checks[0].passed is True
    assert met.checks[0].pending is None
    (unmet,) = evaluation.run(interp, _version(500), JUDGED, {item["key"]: False})
    assert (unmet.checks[0].passed, unmet.checks[0].reason) == (False, "judged as not met")
    # Another value is another judgement.
    assert evaluation.judged_key("m", "approves", {"approved": False}) != item["key"]


def test_a_judged_check_names_its_model_and_a_criterion() -> None:
    def case(check: dict[str, Any]) -> dict[str, Any]:
        return {"name": "c", "checks": [{"kind": "judged", "target": "output", **check}]}

    for bad in ({"criterion": " ", "model": "m"}, {"criterion": "ok", "model": 3}):
        with pytest.raises(evaluation.EvaluationFormatError):
            evaluation.cases_of({"spec": {"ui": {"evaluations": [case(bad)]}}})
    evaluation.cases_of({"spec": {"ui": {"evaluations": [case({"criterion": "ok"})]}}})
