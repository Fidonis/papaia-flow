"""The test run of the console without a database (FL-05, FLO-06; ADR 0163).

The walk plans as a real run does and calls nobody: a step that writes shows
what it would send, a reading step is answered by the author's sample, an
approval is decided as the author chose, a step that cannot be planned is
failed in plain words and the steps after it are not reached.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterator
from typing import Any

import pytest

from papaia_flow_definition.strict_yaml import load
from papaia_flow_engine.interface import StepPlan
from papaia_flow_interpreter.evaluator import Evaluator
from papaia_flow_interpreter.planner import Interpreter
from papaia_flow_services import run_view, trial
from papaia_flow_services.problems import ApiError

INVOICES = """\
apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata: {name: invoices, folder: demo}
spec:
  data_class: internal
  run_as: {mode: service, identity: svc-flow-demo}
  triggers:
    - {id: start, type: manual@1}
  steps:
    - id: fetch
      type: erp/order@1
      connection: erp-main
      input: {number: "${trigger.data.number}"}
    - id: check
      type: approval@1
      title: "Invoice ${trigger.data.number}"
      assignees: {groups: [accounting]}
      outcomes: [approve, reject]
    - id: declined
      type: end@1
      when: "${steps.check.output.decision == 'reject'}"
      outcome: succeeded
    - id: file
      type: archive/file@1
      connection: archive-main
      input: {title: "Invoice ${trigger.data.number}", total: "${steps.fetch.output.total}"}
    - {id: done, type: end@1, outcome: succeeded}
"""
SAMPLES = {"fetch": {"output": {"total": 119.0}}}
AT = dt.datetime(2026, 11, 22, 9, 0, tzinfo=dt.UTC)


def _writes(plan: StepPlan) -> bool:
    return plan.type == "archive/file@1"


@pytest.fixture
def interpreter() -> Iterator[Interpreter]:
    evaluator = Evaluator()
    try:
        yield Interpreter(evaluator)
    finally:
        evaluator.close()


def _walk(interpreter: Interpreter, text: str = INVOICES, **extra: Any) -> dict[str, Any]:
    args: dict[str, Any] = {
        "data": {"number": "R-7"},
        "approval": "approved",
        "samples": SAMPLES,
        "writes": _writes,
        "person": "p-anna",
        "started_at": AT,
        **extra,
    }
    return trial.walk(interpreter, text, **args)


def _states(result: dict[str, Any]) -> list[tuple[str, str]]:
    return [(s["step"], s["state"]) for s in result["steps"]]


def test_a_writing_step_is_not_called_and_shows_what_it_would_send(
    interpreter: Interpreter,
) -> None:
    calls: list[str] = []

    def writes(plan: StepPlan) -> bool:
        calls.append(plan.id)
        return _writes(plan)

    result = _walk(interpreter, writes=writes)
    assert result["mode"] == "test"
    assert result["outcome"] == "succeeded"
    assert _states(result) == [
        ("fetch", "succeeded"),
        ("check", "succeeded"),
        ("file", "would_send"),
    ]
    fetch, check, file = result["steps"]
    # Every step shows input and output (FLO-06-A1).
    assert fetch["input"] == {"number": "R-7"} and fetch["output"] == {"total": 119.0}
    assert check["approval"] == "approved"
    assert check["output"]["decision"] == "approve"
    assert check["output"]["decided_by"] == ["p-anna"]
    # The writing step was asked whether it writes, and never called.
    assert file["writes"] is True
    assert file["input"] == {"title": "Invoice R-7", "total": 119.0}
    assert "file" in calls
    assert result["not_reached"] == []


def test_a_rejection_chosen_for_the_test_run_takes_the_rejecting_way(
    interpreter: Interpreter,
) -> None:
    result = _walk(interpreter, approval="rejected")
    assert _states(result) == [("fetch", "succeeded"), ("check", "succeeded")]
    assert result["steps"][1]["output"]["decision"] == "reject"
    assert result["outcome"] == "succeeded"


def test_a_failing_step_is_red_in_plain_words_and_the_rest_not_reached(
    interpreter: Interpreter,
) -> None:
    # Step 3 reads a value step 1 does not give (FLO-06-A2).
    broken = INVOICES.replace("${steps.fetch.output.total}", "${steps.fetch.output.sum.net}")
    result = _walk(interpreter, broken, approval="approved")
    assert result["outcome"] == "failed"
    assert _states(result)[:2] == [("fetch", "succeeded"), ("check", "succeeded")]
    failed = result["steps"][-1]
    assert failed["step"] == "file" and failed["state"] == "failed"
    assert failed["problem"]["code"] == "FLOW-STEP-FAILED"
    # Plain code and class only: no raw message reaches the console.
    assert set(failed["problem"]) == {"code", "class"}
    assert result["not_reached"] == ["done"]


def test_a_reading_step_without_a_sample_stops_the_test_run(interpreter: Interpreter) -> None:
    result = _walk(interpreter, samples={})
    assert _states(result) == [("fetch", "no_sample")]
    assert result["outcome"] == "stopped"
    assert result["not_reached"] == ["check", "declined", "file", "done"]


def test_the_request_is_checked_at_the_boundary() -> None:
    assert trial.request({}) == {"input": {}, "approval": "approved", "samples": {}}
    for body, word in (
        ({"input": []}, "input"),
        ({"approval": "maybe"}, "approval"),
        ({"samples": {"fetch": {"output": 1, "status": "failed"}}}, "only output"),
        ({"samples": {"fetch": 3}}, "sample"),
        ({"samples": {"": {"output": 1}}}, "sample"),
        ({"run_id": 7}, "unknown field run_id"),
        ({"input": {"x": "y" * trial.MAX_INPUT_BYTES}}, "input above"),
    ):
        with pytest.raises(ApiError) as caught:
            trial.request(body)
        assert caught.value.code == "FLOW-API-INVALID-REQUEST"
        assert word in caught.value.detail


def test_the_providers_of_a_definition_tell_the_effects() -> None:
    assert trial.providers_of(load(INVOICES).data) == {"erp", "archive"}


@pytest.mark.parametrize(
    ("provider", "type_name", "capability", "expected"),
    [
        (None, "set@1", None, False),
        ("erp", "erp/order@1", "order@1", False),
        ("archive", "archive/file@1", "file@1", True),
        ("crm", "crm/note@1", "note@1", True),  # undeclared counts as writing (SE-70)
        ("llm", "llm@1", None, False),
        ("notify", "notify@1", None, True),
        ("files", "mcp@1", "read_file", False),
        ("files", "mcp@1", "delete_file", True),
    ],
)
def test_writing_follows_the_declared_effect(
    provider: str | None, type_name: str, capability: str | None, expected: bool
) -> None:
    effects = {
        "erp/order@1": "read",
        "archive/file@1": "write",
        "files/read_file@1": "read",
        "files/delete_file@1": "write",
    }
    assert run_view.writing(provider, type_name, capability, effects) is expected


SCHEMA_FLOW = """\
apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata: {name: hire, folder: demo}
spec:
  data_class: internal
  run_as: {mode: service, identity: svc-flow-demo}
  triggers:
    - id: nightly
      type: schedule@1
      config: {cron: "0 2 * * *"}
    - id: hire
      type: form@1
      input_schema:
        type: object
        required: [personnel_no, start_date]
        properties:
          personnel_no: {type: string, pattern: "^[0-9]{4,8}$", examples: ["0815"]}
          given_name: {type: string, default: Anna}
          start_date: {type: string, format: date}
          created: {type: string, format: date-time}
          mail: {type: string, format: email}
          kind: {enum: [full, part]}
          hours: {type: integer, minimum: 10}
          rate: {type: number}
          laptop: {type: boolean}
          tags: {type: array, items: {type: string}}
          desk: {type: object, properties: {room: {type: string, const: "B-12"}}}
          note: {type: string}
  steps:
    - {id: done, type: end@1, outcome: succeeded}
"""


def test_the_input_of_a_test_run_is_prefilled_from_the_trigger_schema() -> None:
    """FL-05, FL-04 (UXA-P10 Nr. 5): examples[0] of a field, else its default,
    const or first enum value, else a placeholder of its type; marked which
    fields carry a placeholder."""
    sample = trial.sample_input(load(SCHEMA_FLOW).data)
    assert sample["trigger"] == "hire"
    assert sample["input"] == {
        "personnel_no": "0815",
        "given_name": "Anna",
        "start_date": "2026-05-12",
        "created": "2026-05-12T09:00:00Z",
        "mail": "name@example.org",
        "kind": "full",
        "hours": 10,
        "rate": 0,
        "laptop": False,
        "tags": [],
        "desk": {"room": "B-12"},
        "note": "",
    }
    assert sample["placeholders"] == sorted(
        ["start_date", "created", "mail", "hours", "rate", "laptop", "tags", "note"]
    )


def test_a_workflow_without_an_input_schema_is_prefilled_with_an_empty_object() -> None:
    data = load(SCHEMA_FLOW.replace("      input_schema:", "      ui_schema:")).data
    data["spec"]["triggers"][1].pop("ui_schema")
    assert trial.sample_input(data) == {"trigger": "nightly", "input": {}, "placeholders": []}
    deep: dict[str, Any] = {"type": "object", "properties": {}}
    node = deep
    for _ in range(20):
        child: dict[str, Any] = {"type": "object", "properties": {}}
        node["properties"]["x"] = child
        node = child
    shallow = trial.sample_of_schema(deep)
    depth = 0
    while isinstance(shallow, dict) and "x" in shallow:
        shallow, depth = shallow["x"], depth + 1
    assert depth <= trial.MAX_SAMPLE_DEPTH


def test_a_test_run_up_to_a_step_stops_after_it(interpreter: Interpreter) -> None:
    """Partial test run: the steps after the named one are not reached."""
    result = _walk(interpreter, until="fetch")
    assert [s["step"] for s in result["steps"]] == ["fetch"]
    assert result["outcome"] == "stopped"
    assert result["until"] == "fetch"
    assert result["not_reached"] == ["check", "declined", "file", "done"]


def test_a_stop_at_a_step_the_walk_never_reaches_is_not_claimed(
    interpreter: Interpreter,
) -> None:
    result = _walk(interpreter, until="file", approval="rejected")
    assert result["outcome"] == "succeeded"
    assert "until" not in result
    assert "file" not in [s["step"] for s in result["steps"]]


def test_a_stop_at_a_step_the_planner_runs_inline_is_refused(interpreter: Interpreter) -> None:
    """end@1, set@1 and sections never reach the walk one by one (#63)."""
    for inline in ("declined", "done", "nowhere"):
        with pytest.raises(ApiError):
            _walk(interpreter, until=inline)
    assert _walk(interpreter, until="check")["until"] == "check"


def test_the_step_to_stop_after_is_checked_at_the_boundary() -> None:
    assert trial.request({"until": "fetch"})["until"] == "fetch"
    assert "until" not in trial.request({})
    for wrong in ("", "Fetch!", 7, "x" * 64):
        with pytest.raises(ApiError):
            trial.request({"until": wrong})


def test_fixed_test_data_of_a_step_is_marked_and_wins_over_a_live_read() -> None:
    """A step with test data the author keeps is answered by it, also when
    the test run reads live: the read is not queued (it answers nothing)."""
    walker = trial.Walk(
        INVOICES,
        data={"number": "R-7"},
        approval="approved",
        samples=SAMPLES,
        writes=_writes,
        person="p-anna",
        started_at=AT,
        live=True,
    )
    evaluator = Evaluator()
    try:
        waiting = walker.advance(Interpreter(evaluator))
    finally:
        evaluator.close()
    assert waiting is None
    fetched = walker.result()["steps"][0]
    assert fetched["step"] == "fetch"
    assert fetched["fixed"] is True
    assert fetched["output"] == {"total": 119.0}


def test_an_end_that_fails_on_purpose_shows_its_message(interpreter: Interpreter) -> None:
    text = INVOICES.replace(
        "    - {id: done, type: end@1, outcome: succeeded}",
        "    - {id: done, type: end@1, outcome: failed,"
        ' message: "Rechnung ${trigger.data.number} fehlt"}',
    )
    result = _walk(interpreter, text)
    assert result["outcome"] == "failed"
    assert result["steps"][-1]["problem"]["message"] == "Rechnung R-7 fehlt"


def test_a_read_the_role_may_not_see_is_marked_withheld() -> None:
    """A role without payloads (flow-admin, ADR 0042 point 6) sees that the
    step answered and that its answer is hidden, not an empty output."""
    walker = trial.Walk(
        INVOICES,
        data={"number": "R-7"},
        approval="approved",
        samples={},
        writes=_writes,
        person="p-anna",
        started_at=AT,
        live=True,
    )
    walker.steps.append({"step": "llm", "output": None})
    plan = type("Plan", (), {"id": "llm"})()
    walker.read(plan, {"text": "Weil sie zur Sonne wächst."}, None)
    assert walker.steps[-1]["withheld"] is True
    assert walker.steps[-1]["output"] is None
    walker.steps.append({"step": "seen", "output": None})
    seen = type("Plan", (), {"id": "seen"})()
    walker.read(seen, {"title": "R-7"}, {"title": "R-7"})
    assert "withheld" not in walker.steps[-1]


def test_the_progress_of_a_live_walk_names_the_waiting_step_running() -> None:
    """ADR 0226: the steps so far for the page that follows the test run."""
    walker = trial.Walk(
        INVOICES,
        data={"number": "R-7"},
        approval="approved",
        samples={},
        writes=_writes,
        person="p-anna",
        started_at=AT,
        live=True,
    )
    walker.steps.append({"step": "ask", "state": "succeeded", "output": {"a": 1}})
    walker.steps.append({"step": "llm", "state": "succeeded", "output": None})
    plan = type("Plan", (), {"id": "llm"})()
    trial._report("t-1", walker, plan)  # noqa: SLF001
    seen = trial.progress("t-1")
    assert seen is not None
    assert [(s["step"], s["state"]) for s in seen["steps"]] == [
        ("ask", "succeeded"),
        ("llm", "running"),
    ]
    assert seen["outcome"] == "running"
    # The walk's own steps are untouched; a copy is handed out.
    assert walker.steps[-1]["state"] == "succeeded"
    seen["steps"][0]["state"] = "x"
    assert trial.progress("t-1")["steps"][0]["state"] == "succeeded"  # type: ignore[index]
    trial._report("t-1", walker, None)  # noqa: SLF001
    assert [s["state"] for s in trial.progress("t-1")["steps"]] == ["succeeded", "succeeded"]  # type: ignore[index]
    trial.forget("t-1")
    assert trial.progress("t-1") is None
