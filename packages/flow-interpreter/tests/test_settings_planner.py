"""Settings in the planner (ADR 0117): defaults, pinned values, batches."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator, Mapping
from typing import Any

import pytest
from interpreter_support import STARTED, Replay, definition

from papaia_flow_engine.interface import Extend, PlanContext, StepRecord
from papaia_flow_interpreter import steptest
from papaia_flow_interpreter.evaluator import Evaluator
from papaia_flow_interpreter.planner import BATCH_SOURCE, Interpreter, Workflow
from papaia_flow_interpreter.regression import FORMAT, check

SETTINGS = """
settings:
  approver_role: {type: role, default: sales-lead}
  limit: {type: integer, default: 1000}
"""
OFFER = definition(
    """
- id: ask
  type: approval@1
  assignees: {roles: ["${settings.approver_role}"]}
  outcomes: [approve, reject]
- id: book
  type: erp/book@1
  connection: erp-main
  input: {limit: "${settings.limit}", by: "${settings.approver_role}"}
  compensate:
    - {id: undo, type: erp/undo@1, connection: erp-main, input: {by: "${settings.approver_role}"}}
- {id: ship, type: erp/ship@1, connection: erp-main}
""",
    spec=SETTINGS,
    name="offer",
)
ROWS = definition(
    """
- id: rows
  type: batch@1
  items: "${trigger.data.rows}"
  steps:
    - id: put
      type: erp/put@1
      connection: erp-main
      idempotency_key: "${item.id}"
      input: {limit: "${settings.limit}"}
""",
    spec=SETTINGS,
    name="rows",
)


@pytest.fixture(scope="module")
def interp() -> Iterator[Interpreter]:
    ev = Evaluator()
    try:
        yield Interpreter(ev)
    finally:
        ev.close()


def test_a_run_without_values_reads_the_defaults(interp: Interpreter) -> None:
    replay = Replay(interp, OFFER)
    assert replay.done({"outcome": "approve"}).config["assignees"] == {"roles": ["sales-lead"]}
    assert replay.step().config["input"] == {"limit": 1000, "by": "sales-lead"}


def test_given_values_replace_the_defaults_of_declared_settings_only(interp: Interpreter) -> None:
    workflow = interp.load(OFFER)
    decision = interp.decide(
        workflow, {"data": {}}, STARTED, {}, settings={"approver_role": "head", "other": 1}
    )
    assert isinstance(decision, Extend)
    assert decision.steps[0].config["assignees"] == {"roles": ["head"]}


def _context(workflow: Workflow, run_id: int, *steps: StepRecord, event: Any = None) -> PlanContext:
    return PlanContext(
        run_id=run_id,
        workflow=workflow.name,
        folder=workflow.folder,
        deployment_digest=workflow.digest,
        input=event if event is not None else {"data": {}},
        started_at=STARTED,
        steps=steps,
    )


def test_a_run_pins_the_values_of_its_first_decision() -> None:
    ev = Evaluator()
    try:
        interp = Interpreter(ev)
        workflow = interp.load(OFFER)
        values = {"approver_role": "head", "limit": 5}
        asked: list[int] = []

        async def pinned(
            run_id: int, _workflow: Workflow, _origin: int | None = None
        ) -> Mapping[str, Any]:
            asked.append(run_id)
            return dict(values)

        interp.settings = pinned
        first = asyncio.run(interp.next(_context(workflow, 7)))
        assert isinstance(first, Extend)
        assert first.steps[0].config["assignees"] == {"roles": ["head"]}
        # The installation changes its values: the waiting run keeps its own
        # (the store answers the pinned row; here the planner does not even ask).
        values["approver_role"] = "board"
        done = StepRecord(first.steps[0], "succeeded", {"outcome": "approve"}, None)
        second = asyncio.run(interp.next(_context(workflow, 7, done)))
        assert isinstance(second, Extend)
        assert second.steps[0].config["input"] == {"limit": 5, "by": "head"}
        assert asked == [7]
        # The next run starts with the new values.
        other = asyncio.run(interp.next(_context(workflow, 8)))
        assert isinstance(other, Extend)
        assert other.steps[0].config["assignees"] == {"roles": ["board"]}
        # A workflow without settings never asks.
        plain = interp.load(definition("- {id: a, type: erp/a@1, connection: erp-main}"))
        asyncio.run(interp.next(_context(plain, 9)))
        assert asked == [7, 8]
    finally:
        ev.close()


def test_the_chunks_of_a_batch_take_the_values_of_their_parent() -> None:
    ev = Evaluator()
    try:
        interp = Interpreter(ev)
        workflow = interp.load(ROWS)

        async def pinned(
            run_id: int, _workflow: Workflow, _origin: int | None = None
        ) -> Mapping[str, Any]:
            return {"limit": 5} if run_id == 1 else {"limit": 99}

        interp.settings = pinned
        event = {"data": {"rows": [{"id": "r-1"}]}}
        start = asyncio.run(interp.next(_context(workflow, 1, event=event)))
        assert isinstance(start, Extend)
        frame = start.steps[0].config["frame"]
        assert frame["settings"] == {"approver_role": "sales-lead", "limit": 5}
        chunk = {
            "source": BATCH_SOURCE,
            "type": "batch",
            "data": {
                "pointer": start.steps[0].config["pointer"],
                "path": "rows",
                "offset": 0,
                "rows": [{"id": "r-1"}],
                "frame": frame,
            },
        }
        row = asyncio.run(interp.next(_context(workflow, 2, event=chunk)))
        assert isinstance(row, Extend)
        assert row.steps[0].config["input"] == {"limit": 5}
    finally:
        ev.close()


def test_a_regression_case_and_a_step_test_may_give_values(interp: Interpreter) -> None:
    case = {
        "name": "another approver",
        "settings": {"approver_role": "head"},
        "results": {
            "ask": {"output": {"outcome": "approve"}},
            "book": {"output": {}},
            "ship": {"status": "failed", "error": {"class": "permanent"}},
            "undo": {"output": {}},
        },
        "expect": {
            "outcome": "compensated",
            "config": {
                "ask": {"assignees": {"roles": ["head"]}},
                "book": {"input": {"limit": 1000, "by": "head"}},
                "book/compensate/undo": {"input": {"by": "head"}},
            },
        },
    }
    (result,) = check(interp, OFFER, {"format": FORMAT, "cases": [case]})
    assert result.ok, result.problems
    workflow = interp.load(OFFER)
    out = steptest.run(interp, workflow, "book", {"settings": {"limit": 7}})
    assert out["call"]["config"]["input"] == {"limit": 7, "by": "sales-lead"}
    with pytest.raises(steptest.StepTestError, match="settings"):
        steptest.run(interp, workflow, "book", {"settings": {"limit": "many"}})
