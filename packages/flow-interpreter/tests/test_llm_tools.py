"""A model step with a fixed list of tools (ADR 0192), replayed without a
database: the rounds, the check of each call against the list, the
approval before a writing tool and the limit of rounds."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from interpreter_support import definition

from papaia_flow_interpreter import regression, tool_rounds
from papaia_flow_interpreter.evaluator import Evaluator
from papaia_flow_interpreter.planner import Interpreter

STEP = """
- id: research
  type: llm.tools@1
  model: chat
  prompt: "Kunde ${trigger.data.name}"
  max_rounds: 3
  assignees: {roles: [sales]}
  tools:
    - name: find
      type: crm/find_customer@1
      effect: read
      with: {connection: crm-prod}
      input_schema: {type: object, required: [name], properties: {name: {type: string}}}
    - name: note
      type: crm/add_note@1
      with: {connection: crm-prod}
"""


@pytest.fixture(scope="module")
def interp() -> Iterator[Interpreter]:
    evaluator = Evaluator()
    try:
        yield Interpreter(evaluator)
    finally:
        evaluator.close()


def _replay(
    interp: Interpreter, results: dict[str, Any], steps: str = STEP
) -> regression.CaseResult:
    workflow = interp.load(definition(steps))
    case = {"name": "tools", "event": {"id": "e-1", "data": {"name": "Muster"}}, "results": results}
    return regression.replay(interp, workflow, case)


def _calls(*calls: dict[str, Any]) -> dict[str, Any]:
    return {"output": {"text": None, "tool_calls": list(calls)}}


def test_a_read_tool_is_called_as_its_own_step_with_the_fixed_fields(interp: Interpreter) -> None:
    result = _replay(
        interp,
        {
            "research[0]/model": _calls(
                {"id": "c1", "name": "find", "arguments": {"name": "${env.secret}"}}
            ),
            "research[0]/call[0]": {"output": {"customer": 7}},
            "research[1]/model": {"output": {"text": "Kunde 7", "tool_calls": []}},
        },
    )
    assert result.outcome == "succeeded", result.problems
    assert result.steps == ["research[0]/model", "research[0]/call[0]", "research[1]/model"]
    model = result.trace[0]
    assert model["config"]["tools"][0] == {
        "name": "find",
        "description": "",
        "input_schema": {
            "type": "object",
            "required": ["name"],
            "properties": {"name": {"type": "string"}},
        },
    }
    # The model never sees the type or the fixed fields of a tool.
    assert "connection" not in str(model["config"]["tools"])
    call = result.trace[1]
    assert call["type"] == "crm/find_customer@1"
    # The arguments are data: an expression in them is never evaluated.
    assert call["config"]["input"] == {"name": "${env.secret}"}
    second = result.trace[2]["config"]["transcript"][0]["calls"][0]
    assert second["result"] == {"customer": 7}


def test_a_type_in_the_fixed_fields_never_replaces_the_declared_type(
    interp: Interpreter,
) -> None:
    steps = STEP.replace(
        "with: {connection: crm-prod}\n      input_schema",
        "with: {connection: crm-prod, type: crm/delete_customer@1, id: other}\n      input_schema",
    )
    result = _replay(
        interp,
        {
            "research[0]/model": _calls({"id": "c1", "name": "find", "arguments": {"name": "x"}}),
            "research[0]/call[0]": {"output": {"customer": 7}},
            "research[1]/model": {"output": {"text": "ok", "tool_calls": []}},
        },
        steps,
    )
    assert result.steps == ["research[0]/model", "research[0]/call[0]", "research[1]/model"]
    assert result.trace[1]["type"] == "crm/find_customer@1"


@pytest.mark.parametrize(
    ("call", "reason"),
    [
        ({"name": "drop_table", "arguments": {}}, "no such tool"),
        ({"name": "find", "arguments": {"name": "x", "connection": "other"}}, "fixed fields"),
        ({"name": "find", "arguments": {"nom": "x"}}, "do not fit"),
        ({"name": "find", "arguments": "name=x"}, "not an object"),
    ],
)
def test_a_call_outside_the_list_or_its_fields_is_never_made(
    interp: Interpreter, call: dict[str, Any], reason: str
) -> None:
    result = _replay(
        interp,
        {
            "research[0]/model": _calls(call),
            "research[1]/model": {"output": {"text": "fertig"}},
        },
    )
    assert result.steps == ["research[0]/model", "research[1]/model"]
    (entry,) = result.trace[1]["config"]["transcript"][0]["calls"]
    assert reason in entry["refused"]


def test_a_writing_tool_waits_for_an_approval_and_a_rejection_calls_nothing(
    interp: Interpreter,
) -> None:
    asked = {"name": "note", "arguments": {"text": "Rückruf"}}
    approved = _replay(
        interp,
        {
            "research[0]/model": _calls(asked),
            "research[0]/call[0]/approve": {"output": {"decision": "approve"}},
            "research[0]/call[0]": {"output": {"id": 1}},
            "research[1]/model": {"output": {"text": "notiert"}},
        },
    )
    assert approved.steps[1:3] == ["research[0]/call[0]/approve", "research[0]/call[0]"]
    assert approved.trace[1]["config"]["form"]["initial"] == {
        "tool": "note",
        "arguments": {"text": "Rückruf"},
    }
    rejected = _replay(
        interp,
        {
            "research[0]/model": _calls(asked),
            "research[0]/call[0]/approve": {"output": {"decision": "reject"}},
            "research[1]/model": {"output": {"text": "nicht notiert"}},
        },
    )
    assert "research[0]/call[0]" not in rejected.steps
    assert rejected.outcome == "succeeded"


def test_the_rounds_end_with_tools_limit_and_the_transcript(interp: Interpreter) -> None:
    again = _calls({"name": "find", "arguments": {"name": "x"}})
    results: dict[str, dict[str, Any]] = {f"research[{r}]/model": again for r in range(3)} | {
        f"research[{r}]/call[0]": {"output": {}} for r in range(3)
    }
    result = _replay(interp, results)
    assert result.outcome == "failed"
    assert len(result.trace) == 6  # noqa: PLR2004


def test_more_calls_in_a_round_than_allowed_are_refused() -> None:
    tools = [{"name": "find", "type": "crm/find@1", "effect": "read"}]
    call = tool_rounds.ToolCall("c", "find", {})
    assert tool_rounds.check(tools, call, 0)[0] is not None
    assert tool_rounds.check(tools, call, tool_rounds.CALLS_PER_ROUND_MAX)[0] is None
    assert tool_rounds.writes({"name": "x"})


def test_the_rounds_share_one_budget_of_tokens(interp: Interpreter) -> None:
    budgeted = STEP.replace("  max_rounds: 3\n", "  max_rounds: 3\n  max_total_tokens: 1000\n")
    asked = {"name": "find", "arguments": {"name": "x"}}
    first = {"output": {"text": None, "tool_calls": [asked], "usage": {"total_tokens": 700}}}
    result = _replay(
        interp,
        {
            "research[0]/model": first,
            "research[0]/call[0]": {"output": {}},
            "research[1]/model": {
                "output": {"text": None, "tool_calls": [asked], "usage": {"total_tokens": 400}}
            },
            "research[1]/call[0]": {"output": {}},
        },
        budgeted,
    )
    # The second round may answer with no more than is left of the budget.
    assert result.trace[2]["config"]["max_tokens"] == 300  # noqa: PLR2004
    # After it the budget is spent: no third round, the step fails.
    assert "research[2]/model" not in result.steps
    assert result.outcome == "failed"
    done = _replay(
        interp,
        {
            "research[0]/model": {
                "output": {"text": "ok", "usage": {"prompt_tokens": 5, "completion_tokens": 7}}
            }
        },
        budgeted,
    )
    assert done.outcome == "succeeded"
    assert tool_rounds.tokens_of({"usage": {"prompt_tokens": 5, "completion_tokens": 7}}) == 12  # noqa: PLR2004


def test_every_round_says_whether_the_model_uses_the_company_memory(interp: Interpreter) -> None:
    on = STEP.replace("model: chat", "model: chat\n  company_memory: true")
    results = {
        "research[0]/model": _calls({"id": "c1", "name": "find", "arguments": {"name": "x"}}),
        "research[0]/call[0]": {"output": {"customer": 7}},
        "research[1]/model": {"output": {"text": "Kunde 7", "tool_calls": []}},
    }
    rounds = [t for t in _replay(interp, results, on).trace if t["step"].endswith("/model")]
    assert [t["config"].get("company_memory") for t in rounds] == [True, True]
    rounds = [t for t in _replay(interp, results).trace if t["step"].endswith("/model")]
    assert ["company_memory" in t["config"] for t in rounds] == [False, False]
