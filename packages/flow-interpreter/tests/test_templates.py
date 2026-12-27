"""Templates of the reference cases and their regression files (FA-03, FA-15).

Every template validates, uses no code step and replays all cases of its
regression file green; the replay itself is tested on small definitions.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import Any

import pytest
from interpreter_support import definition

from papaia_flow_definition.templates import Template, templates
from papaia_flow_definition.validator import validate_text
from papaia_flow_definition.walk import iter_steps
from papaia_flow_interpreter.evaluator import Evaluator
from papaia_flow_interpreter.planner import Interpreter
from papaia_flow_interpreter.regression import (
    FORMAT,
    RegressionFormatError,
    check,
)

# The values an installation sets in its environment; the templates read
# only these.
ENV = {"default_model": "local-small"}


@pytest.fixture(scope="module")
def interp() -> Iterator[Interpreter]:
    ev = Evaluator()
    try:
        yield Interpreter(ev, env=ENV)
    finally:
        ev.close()


TEMPLATES = templates()


@pytest.mark.parametrize("template", TEMPLATES, ids=lambda t: t.directory)
def test_template_validates_and_replays_green(template: Template, interp: Interpreter) -> None:
    report = validate_text(template.workflow)
    assert report.ok, report.issues
    results = check(interp, template.workflow, template.regression)
    assert [(r.name, r.problems) for r in results if not r.ok] == []
    assert len(results) >= 2  # noqa: PLR2004 - every template shows a second path


# What a model step returns (language_model.py, planner.py for tool rounds):
# fields of an output schema sit under ``data``, never at the top.
MODEL_OUTPUT = frozenset(
    {"text", "data", "model", "usage", "tool_calls", "standin", "rounds", "tokens", "transcript"}
)


@pytest.mark.parametrize("template", TEMPLATES, ids=lambda t: t.directory)
def test_template_reads_model_answers_under_data(template: Template, interp: Interpreter) -> None:
    workflow = interp.load(template.workflow)
    models = {r.id for r in iter_steps(workflow.data) if r.type in ("llm@1", "llm.tools@1")}
    read = {
        (sid, name)
        for sid in models
        for name in re.findall(rf"steps\.{re.escape(sid)}\.output\.(\w+)", template.workflow)
    }
    assert {r for r in read if r[1] not in MODEL_OUTPUT} == set()
    # A result is one answer, or a list of answers of a repeated step.
    stubbed = {
        (sid, name)
        for case in template.regression.get("cases", [])
        for sid, results in (case.get("results") or {}).items()
        if sid in models
        for result in (results if isinstance(results, list) else [results])
        if isinstance(result.get("output"), dict)
        for name in result["output"]
    }
    assert {s for s in stubbed if s[1] not in MODEL_OUTPUT} == set()


# Templates whose model steps may lack a test set: none, every shipped one has it.
WITHOUT_TEST_SET: frozenset[str] = frozenset()


@pytest.mark.parametrize(
    "template",
    [t for t in TEMPLATES if t.case.upper() not in WITHOUT_TEST_SET],
    ids=lambda t: t.directory,
)
def test_model_steps_of_a_template_can_be_released(template: Template, interp: Interpreter) -> None:
    """The release refuses a model step without a test set or with run data in
    its prompt (ADR 0083); a shipped template must not end there."""
    for ref in iter_steps(interp.load(template.workflow).data):
        if ref.type != "llm@1":
            continue
        assert len((ref.step.get("tests") or {}).get("cases") or []) >= 2, ref.id  # noqa: PLR2004
        assert "${" not in str(ref.step.get("system", "")) + str(ref.step.get("prompt", "")), ref.id


def _file(*cases: dict[str, Any]) -> dict[str, Any]:
    return {"format": FORMAT, "cases": list(cases)}


SAGA = definition(
    """
- id: reserve
  type: erp/reserve@1
  connection: erp-main
  compensate:
    - {id: release, type: erp/release@1, connection: erp-main,
       input: {ref: "${steps.reserve.output.ref}"}}
- {id: ship, type: erp/ship@1, connection: erp-main}
""",
    name="saga",
)


def test_a_failed_run_compensates_in_reverse_order(interp: Interpreter) -> None:
    (result,) = check(
        interp,
        SAGA,
        _file(
            {
                "name": "ship fails",
                "results": {
                    "reserve": {"output": {"ref": "R-1"}},
                    "ship": {"status": "failed", "error": {"class": "permanent"}},
                    "release": {"output": {}},
                },
                "expect": {
                    "steps": ["reserve", "ship", "reserve/compensate/release"],
                    "outcome": "compensated",
                },
            }
        ),
    )
    assert result.ok, result.problems


def test_a_failed_compensation_is_reported(interp: Interpreter) -> None:
    (result,) = check(
        interp,
        SAGA,
        _file(
            {
                "name": "release fails too",
                "results": {
                    "reserve": {"output": {"ref": "R-1"}},
                    "ship": {"status": "failed", "error": {"class": "permanent"}},
                    "release": {"status": "failed", "error": {"class": "permanent"}},
                },
                "expect": {"outcome": "compensation_failed"},
            }
        ),
    )
    assert result.ok, result.problems


def test_differences_and_missing_results_are_problems(interp: Interpreter) -> None:
    missing, wrong = check(
        interp,
        SAGA,
        _file(
            {"name": "no result", "results": {}, "expect": {"outcome": "succeeded"}},
            {
                "name": "wrong order",
                "results": {"reserve": {"output": {}}, "ship": {"output": {}}},
                "expect": {"steps": ["ship", "reserve"], "outcome": "succeeded", "output": 1},
            },
        ),
    )
    assert missing.problems[0] == "no result for step reserve"
    assert [p.split(":")[0] for p in wrong.problems] == ["steps", "output"]


def test_a_timer_elapses_on_the_virtual_clock(interp: Interpreter) -> None:
    text = definition(
        """
- {id: pause, type: wait@1, duration: 7d}
- {id: tell, type: notify@1, to: {roles: [ops]}, text: later}
""",
        name="pause",
    )
    (result,) = check(
        interp,
        text,
        _file(
            {
                "name": "a week",
                "results": {"tell": {"output": {}}},
                "expect": {"steps": ["pause", "tell"]},
            }
        ),
    )
    assert result.ok, result.problems


def test_the_rendered_configuration_of_a_step_is_compared(interp: Interpreter) -> None:
    text = definition(
        """
- {id: tell, type: notify@1, to: {roles: [ops]}, text: "${['a', 'b'].join(' and ')}"}
""",
        name="tell",
    )
    good, bad, absent = check(
        interp,
        text,
        _file(
            {
                "name": "rendered",
                "results": {"tell": {"output": {}}},
                "expect": {"config": {"tell": {"text": "a and b", "to": {"roles": ["ops"]}}}},
            },
            {
                "name": "different",
                "results": {"tell": {"output": {}}},
                "expect": {"config": {"tell": {"text": "a, b"}}},
            },
            {
                "name": "not planned",
                "results": {"tell": {"output": {}}},
                "expect": {"config": {"other": {"text": ""}}},
            },
        ),
    )
    assert good.ok, good.problems
    assert bad.problems == ["config: tell.text expected 'a, b', got 'a and b'"]
    assert absent.problems == ["config: step other was not planned"]


@pytest.mark.parametrize(
    "regression",
    [
        {"format": "other", "cases": [{}]},
        {"format": FORMAT, "cases": []},
        _file({"name": "x", "results": {"reserve": "ok"}}),
        _file({"name": "x", "results": {"reserve": {"status": "failed"}}}),
        _file({"name": "x", "expect": {"outcome": "done"}, "results": {"reserve": {}, "ship": {}}}),
        _file({"name": "x", "expect": {"config": []}, "results": {"reserve": {}, "ship": {}}}),
        _file(
            {"name": "x", "expect": {"config": {"ship": 1}}, "results": {"reserve": {}, "ship": {}}}
        ),
    ],
)
def test_malformed_regression_files_are_refused(
    regression: dict[str, Any], interp: Interpreter
) -> None:
    with pytest.raises(RegressionFormatError):
        check(interp, SAGA, regression)


def test_every_reference_case_has_a_template() -> None:
    # WP12 demo installation: R1-R8, A1-A12 and X1 (FA-03, ADR 0093); S1 and S2 show
    # failure handler, notifications, settings and links together (ADR 0118).
    # S3 shows the answer of a run to the caller of its webhook (ADR 0121).
    # S4 shows a run started by an event that writes as an add-on's own
    # account and reads nothing (ADR 0123). S5 reads a document of the
    # knowledge base as the service identity of its run (ADR 0197).
    # S6 fills a Word template and binds the release to the file (ADR 0216).
    want = {f"r{i}" for i in range(1, 9)} | {f"a{i}" for i in range(1, 13)}
    want |= {"x1", "s1", "s2", "s3", "s4", "s5", "s6", "s7"}
    assert {t.case.lower() for t in templates()} == want
