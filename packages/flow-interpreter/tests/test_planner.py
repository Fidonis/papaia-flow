"""Replay planner over definitions (AR-11, AR-46, FA-04, FA-32, AR-17 paths).

Pure tests without a database: each record is the result the execution layer
would hand back; the planner must give the next step or the end of the run.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from interpreter_support import STARTED, Replay, definition

from papaia_flow_engine.interface import Complete, Extend
from papaia_flow_engine.run_identity import RunIdentityError
from papaia_flow_interpreter.evaluator import Evaluator, ExpressionTimeoutError
from papaia_flow_interpreter.planner import (
    BATCH_SIGNAL,
    BATCH_SOURCE,
    DefinitionNotRunnableError,
    Interpreter,
    Record,
    seconds,
    trigger_kind,
)


@pytest.fixture(scope="module")
def interp() -> Iterator[Interpreter]:
    evaluator = Evaluator()
    try:
        yield Interpreter(evaluator)
    finally:
        evaluator.close()


NOTIFY = "type: notify@1, to: {roles: [ops]}"


def test_linear_steps_then_success(interp: Interpreter) -> None:
    r = Replay(
        interp,
        definition(f"""
        - {{id: a, {NOTIFY}, text: one}}
        - {{id: b, {NOTIFY}, text: two}}
        """),
    )
    first = r.done()
    assert (first.id, first.type, first.config) == (
        "a",
        "notify@1",
        {"to": {"roles": ["ops"]}, "text": "one"},
    )
    assert r.done().id == "b"
    assert r.end().outcome == "succeeded"


def test_a_draft_with_its_trigger_alone_ends_at_once(interp: Interpreter) -> None:
    # The editor saves and tests a new draft before its first step.
    text = definition("- {id: a, type: set@1, values: {}}").replace(
        "  steps:\n    - {id: a, type: set@1, values: {}}\n", "  steps: []\n"
    )
    assert "steps: []" in text
    assert Replay(interp, text).end().outcome == "succeeded"


def test_interpolation_keeps_types_or_forms_text(interp: Interpreter) -> None:
    # AR-46: a lone ${...} keeps its type; mixed text follows the text rules.
    r = Replay(
        interp,
        definition("""
        - id: values
          type: set@1
          values:
            n: "${trigger.data.n}"
            flag: "${trigger.data.n > 1}"
            list: "${trigger.data.list}"
            text: "n=${trigger.data.n}, list=${trigger.data.list}, none=${trigger.data.none}"
        - id: send
          type: erp/put@1
          connection: erp-main
          input: {copy: "${steps.values.output}"}
        """),
        {"id": "e-1", "data": {"n": 2, "list": [1, "a"], "none": None}},
    )
    step = r.step()
    assert step.config["input"]["copy"] == {
        "n": 2,
        "flag": True,
        "list": [1, "a"],
        "text": 'n=2, list=[1,"a"], none=',
    }


def test_when_skips_a_step(interp: Interpreter) -> None:
    r = Replay(
        interp,
        definition(f"""
        - {{id: a, {NOTIFY}, text: x, when: "${{trigger.data.go}}"}}
        - {{id: b, {NOTIFY}, text: y}}
        """),
        {"id": "e", "data": {"go": False}},
    )
    assert r.paths(None) == ["b"]
    assert r.end().outcome == "succeeded"


def test_for_loop_paths_carry_the_iteration(interp: Interpreter) -> None:
    r = Replay(
        interp,
        definition(f"""
        - id: each
          type: for@1
          items: "${{trigger.data.list}}"
          steps:
            - {{id: send, {NOTIFY}, text: "item ${{item}}"}}
        """),
        {"id": "e", "data": {"list": ["a", "b", "c"]}},
    )
    texts = []
    for _ in range(3):
        step = r.done()
        texts.append((step.id, step.config["text"]))
    assert texts == [
        ("each[0]/send", "item a"),
        ("each[1]/send", "item b"),
        ("each[2]/send", "item c"),
    ]
    assert r.end().outcome == "succeeded"


def test_repeat_until_and_upper_bound(interp: Interpreter) -> None:
    # FA-32 / GW-17.
    text = definition("""
        - id: poll
          type: repeat@1
          until: "${steps.check.output.done}"
          max: 3
          steps:
            - {id: check, type: erp/status@1, connection: erp-main}
        """)
    r = Replay(interp, text)
    assert r.paths({"done": False}, {"done": True}) == ["poll[0]/check", "poll[1]/check"]
    assert r.end().outcome == "succeeded"
    r = Replay(interp, text)
    r.paths({"done": False}, {"done": False}, {"done": False})
    end = r.end()
    assert (end.outcome, end.output["error"]["class"]) == ("failed", "repeat_limit")


def test_a_round_reads_the_round_before_as_previous(interp: Interpreter) -> None:
    # ADR 0105: previous.<id> is the step of the round before; empty in round 0.
    text = definition("""
        - id: ask
          type: repeat@1
          until: "${steps.answer.output.ok}"
          max: 3
          steps:
            - id: send
              type: notify@1
              to: {roles: [ops]}
              text: "${'answer' in previous ? previous.answer.output.next : 'first question'}"
            - {id: answer, type: erp/status@1, connection: erp-main}
            - id: note
              type: notify@1
              when: "${!steps.answer.output.ok && steps.answer.output.next == 'skip'}"
              to: {roles: [ops]}
              text: "noted ${has(previous.note) ? 'again' : 'once'}"
        - {id: after, type: notify@1, to: {roles: [ops]}, text: "note ${'note' in steps}"}
        """)
    r = Replay(interp, text)
    assert r.done().config["text"] == "first question"
    r.done({"ok": False, "next": "skip"})
    assert r.done().config["text"] == "noted once"
    assert r.done().config["text"] == "skip"
    r.done({"ok": False, "next": "third question"})
    # `note` did not run in round 1, so round 2 does not see the one of round 0.
    assert r.done().config["text"] == "third question"
    r.done({"ok": True, "next": ""})
    # steps.<id> keeps the latest output of a step, from any round.
    assert r.done().config["text"] == "note true"
    assert r.end().outcome == "succeeded"


def test_nested_repeats_keep_their_own_rounds(interp: Interpreter) -> None:
    text = definition("""
        - id: outer
          type: repeat@1
          until: "${steps.o.output.ok}"
          max: 2
          steps:
            - id: inner
              type: repeat@1
              until: "${steps.i.output.ok}"
              max: 2
              steps:
                - id: i
                  type: erp/status@1
                  connection: erp-main
                  input: {seen: "${has(previous.i) ? previous.i.output.n : 0}"}
            - id: o
              type: erp/status@1
              connection: erp-main
              input: {seen: "${has(previous.o) ? previous.o.output.n : 0}"}
        """)
    r = Replay(interp, text)
    outputs = [
        {"ok": False, "n": 1},
        {"ok": True, "n": 2},
        {"ok": False, "n": 3},
        {"ok": True, "n": 4},
        {"ok": True, "n": 5},
    ]
    seen = [(plan.id, plan.config["input"]["seen"]) for plan in map(r.done, outputs)]
    # The inner repeat starts without a round before in every outer round.
    assert seen == [
        ("outer[0]/inner[0]/i", 0),
        ("outer[0]/inner[1]/i", 1),
        ("outer[0]/o", 0),
        ("outer[1]/inner[0]/i", 0),
        ("outer[1]/o", 3),
    ]
    assert r.end().outcome == "succeeded"


def test_switch_takes_the_first_true_case_or_default(interp: Interpreter) -> None:
    text = definition(f"""
        - id: route
          type: switch@1
          cases:
            - when: "${{trigger.data.kind == 'a'}}"
              steps: [{{id: on_a, {NOTIFY}, text: a}}]
            - when: "${{trigger.data.kind != 'z'}}"
              steps: [{{id: on_b, {NOTIFY}, text: b}}]
          default: [{{id: other, {NOTIFY}, text: z}}]
        """)
    assert Replay(interp, text, {"data": {"kind": "a"}}).step().id == "route[0]/on_a"
    assert Replay(interp, text, {"data": {"kind": "b"}}).step().id == "route[1]/on_b"
    assert Replay(interp, text, {"data": {"kind": "z"}}).step().id == "route/default/other"


def test_try_catch_finally(interp: Interpreter) -> None:
    text = definition(f"""
        - id: guard
          type: try@1
          steps:
            - {{id: move, type: files/move_file@1, connection: share}}
          catch:
            - {{id: report, {NOTIFY}, text: "failed: ${{steps.move.error.class}}"}}
          finally:
            - {{id: tidy, {NOTIFY}, text: done}}
        """)
    r = Replay(interp, text)
    move = r.fail("not_found")
    assert move.on_failure == "continue"
    report = r.done()
    assert (report.id, report.config["text"]) == ("guard/catch/report", "failed: not_found")
    assert report.on_failure == "continue"  # a finally block follows
    assert r.done().id == "guard/finally/tidy"
    assert r.end().outcome == "succeeded"
    r = Replay(interp, text)
    r.done()
    assert r.done().id == "guard/finally/tidy"
    assert r.end().outcome == "succeeded"


def test_try_without_catch_runs_finally_and_fails(interp: Interpreter) -> None:
    r = Replay(
        interp,
        definition(f"""
        - id: guard
          type: try@1
          steps: [{{id: move, type: files/move_file@1, connection: share}}]
          finally: [{{id: tidy, {NOTIFY}, text: done}}]
        - {{id: after, {NOTIFY}, text: never}}
        """),
    )
    r.fail()
    assert r.done().id == "guard/finally/tidy"
    end = r.end()
    assert (end.outcome, end.output["step"]) == ("failed", "guard/move")


def test_step_outside_try_ends_the_run_in_the_execution_layer(interp: Interpreter) -> None:
    r = Replay(interp, definition("- {id: move, type: files/move_file@1, connection: share}"))
    assert r.step().on_failure == "end"


def test_on_error_continue(interp: Interpreter) -> None:
    r = Replay(
        interp,
        definition(f"""
        - {{id: move, type: files/move_file@1, connection: share, on_error: continue}}
        - {{id: next, {NOTIFY}, text: "${{steps.move.error.class}}"}}
        """),
    )
    assert r.fail("forbidden").on_failure == "continue"
    assert r.step().config["text"] == "forbidden"


def test_parallel_join_all_and_any(interp: Interpreter) -> None:
    def text(join: str) -> str:
        return definition(f"""
        - id: fan
          type: parallel@1
          join: {join}
          branches:
            - {{id: left, steps: [{{id: a, type: erp/a@1, connection: erp-main}}]}}
            - {{id: right, steps: [{{id: b, type: erp/b@1, connection: erp-main}}]}}
        """)

    r = Replay(interp, text("all"))
    assert r.paths(None, None) == ["fan/left/a", "fan/right/b"]
    assert r.end().outcome == "succeeded"
    r = Replay(interp, text("any"))
    assert r.done().id == "fan/left/a"
    assert r.end().outcome == "succeeded"
    r = Replay(interp, text("any"))
    assert r.fail().on_failure == "continue"
    assert r.done().id == "fan/right/b"
    assert r.end().outcome == "succeeded"


def test_end_step(interp: Interpreter) -> None:
    for outcome, want in (
        ("succeeded", "succeeded"),
        ("skipped", "succeeded"),
        ("failed", "failed"),
    ):
        r = Replay(
            interp,
            definition(f"""
            - {{id: stop, type: end@1, outcome: {outcome}}}
            - {{id: never, {NOTIFY}, text: x}}
            """),
        )
        assert r.end().outcome == want


def test_transform_and_validate(interp: Interpreter) -> None:
    text = definition("""
        - id: shape
          type: transform@1
          input: "${trigger.data}"
          output: {total: "${trigger.data.a + trigger.data.b}"}
        - id: check
          type: validate@1
          input: {total: "${steps.shape.output.total}"}
          schema: {type: object, required: [total]}
          rules: ["${input.total < 10}"]
          on_reject: fail
        - id: send
          type: erp/put@1
          connection: erp-main
          input: {total: "${steps.check.output.value.total}"}
        """)
    r = Replay(interp, text, {"data": {"a": 2, "b": 3}})
    assert r.step().config["input"] == {"total": 5}
    end = Replay(interp, text, {"data": {"a": 20, "b": 3}}).end()
    assert (end.outcome, end.output["error"]["class"]) == ("failed", "invalid_input")


def test_validate_with_approval_on_reject(interp: Interpreter) -> None:
    text = definition("""
        - id: check
          type: validate@1
          input: {iban: "${trigger.data.iban}"}
          schema: {type: object, properties: {iban: {type: string}}}
          on_reject: approval
          review: {assignees: {roles: [accounting]}, due: 2h}
        - {id: book, type: erp/book@1, connection: erp-main}
        """)
    r = Replay(interp, text, {"data": {"iban": None}})
    review = r.done({"decision": "approve", "decided_by": ["p-1"]})
    assert (review.id, review.wait, review.wait_seconds) == ("check/review", "approval", 7200)
    # A task flow-control can open: assignees and outcomes (ADR 0094).
    assert review.config["assignees"] == {"roles": ["accounting"]}
    assert review.config["outcomes"] == ["approve", "reject"]
    assert r.step().id == "book"
    refused = Replay(interp, text, {"data": {"iban": None}})
    refused.done({"decision": "reject", "decided_by": ["p-1"]})
    assert refused.end().outcome == "failed"
    r = Replay(interp, text, {"data": {"iban": None}})
    r.done({"outcome": "reject"})
    assert r.end().outcome == "failed"


def test_waits_in_working_time_get_their_due_time_from_the_calendar(
    interp: Interpreter,
) -> None:
    # ADR 0077: the planner does not know when the wait starts, so a duration
    # in working time sets no timer here; flow-control sets it from the
    # calendar of the folder.
    r = Replay(
        interp,
        definition("""
        - {id: pause, type: wait@1, duration: 2bd}
        - id: ok
          type: approval@1
          assignees: {roles: [lead]}
          outcomes: [approve]
          due: 4bh
        """),
    )
    pause = r.done()
    assert (pause.wait, pause.wait_seconds, pause.calendar) == ("timer", None, True)
    assert pause.config["duration"] == "2bd"
    ok = r.step()
    assert (ok.wait, ok.wait_seconds, ok.calendar, ok.config["due"]) == (
        "approval",
        None,
        True,
        "4bh",
    )


def test_waits(interp: Interpreter) -> None:
    r = Replay(
        interp,
        definition("""
        - {id: pause, type: wait@1, duration: 90s}
        - id: later
          type: wait@1
          until: "${now + duration('1h')}"
        - id: answer
          type: wait_signal@1
          signal: reply
          correlation: "${trigger.data.key}"
          timeout: 2h
        - id: ok
          type: approval@1
          assignees: {roles: [lead]}
          outcomes: [approve, reject]
          due: 1d
        """),
        {"data": {"key": "c-7"}},
    )
    pause = r.done()
    assert (pause.wait, pause.wait_seconds) == ("timer", 90.0)
    later = r.done()
    assert (later.wait, later.wait_seconds) == ("timer", 3600.0)
    answer = r.done({"text": "yes"})
    assert (answer.wait, answer.wait_seconds) == ("signal", 7200.0)
    assert answer.config == {"signal": "reply", "correlation": "c-7"}
    ok = r.step()
    assert (ok.wait, ok.wait_seconds, ok.config["outcomes"]) == (
        "approval",
        86400.0,
        ["approve", "reject"],
    )


def test_step_attributes(interp: Interpreter) -> None:
    # FA-04: retry, timeout, on_error, idempotency_key, compensate.
    r = Replay(
        interp,
        definition("""
        - id: book
          type: erp/book@1
          connection: erp-main
          retry: {max_attempts: 5, backoff: fixed, initial: 2s, max_interval: 10s}
          timeout: 2m
          idempotency_key: "order-${trigger.data.order}"
          compensate:
            - {id: undo, type: erp/cancel@1, connection: erp-main}
        - {id: read, type: llm@1, model: small, prompt: hi}
        - {id: send, type: notify@1, to: {roles: [ops]}, text: x}
        """),
        {"data": {"order": 7}},
    )
    book = r.done()
    assert (book.max_attempts, book.backoff, book.backoff_initial_s, book.backoff_max_s) == (
        5,
        "fixed",
        2.0,
        10.0,
    )
    assert (book.timeout_s, book.idempotency_key, book.repeatability) == (
        120.0,
        "order-7",
        "idempotent",
    )
    assert (book.compensation, book.provider, book.capability) == (True, "erp", "book")
    # GW-19 limit keys (WP8).
    assert book.limit_keys() == ("provider:erp", "connection:erp-main")
    read = r.done()
    assert (read.repeatability, read.max_attempts, read.provider) == ("safe", 3, "llm")
    assert read.limit_keys() == ("provider:llm", "model:small")
    send = r.step()
    assert (send.repeatability, send.max_attempts, send.compensation) == ("at_most_once", 1, False)


def test_the_test_set_of_an_llm_step_stays_out_of_the_call(interp: Interpreter) -> None:
    """ADR 0083: the test set is checked at release; a run never sends it."""
    r = Replay(
        interp,
        definition("""
        - id: read
          type: llm@1
          model: small
          prompt: hi
          max_tokens: 50
          tests: {cases: [{input: {}, expect: {contains: [hi]}}]}
        """),
    )
    read = r.done()
    assert read.config == {"model": "small", "prompt": "hi", "max_tokens": 50}


def test_workflow_attributes_map_to_the_start(interp: Interpreter) -> None:
    # FA-04: timeout and concurrency per workflow.
    workflow = interp.load(
        definition(
            f"- {{id: a, {NOTIFY}, text: x}}",
            spec="""
            timeout: 30m
            concurrency: {key: "${trigger.data.thread}", max: 2, on_conflict: reject}
            """,
            name="attrs",
        )
    )
    start = interp.run_start(workflow, {"data": {"thread": "t-9"}}, trigger="manual")
    assert (
        start.run_timeout_s,
        start.concurrency_key,
        start.concurrency_max,
        start.on_conflict,
    ) == (
        1800.0,
        "attrs:t-9",
        2,
        "reject",
    )
    assert (start.workflow, start.folder, start.deployment_digest) == (
        "attrs",
        "ops",
        workflow.digest,
    )


def test_now_is_the_start_of_the_run(interp: Interpreter) -> None:
    r = Replay(
        interp,
        definition("- {id: a, type: erp/put@1, connection: erp-main, input: {at: '${now}'}}"),
    )
    assert r.step().config["input"]["at"] == STARTED.isoformat().replace("+00:00", "Z")


def test_expression_failure_fails_the_run(interp: Interpreter) -> None:
    r = Replay(interp, definition(f"- {{id: a, {NOTIFY}, text: '${{trigger.data.missing}}'}}"))
    end = r.end()
    assert (end.outcome, end.output["error"]["class"]) == ("failed", "expression")
    assert end.output["error"]["code"] == "FLOW-EXPR-FAILED"
    assert end.output["step"] == "a"


def test_the_run_and_the_log_name_why_an_expression_ended_it(
    interp: Interpreter, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    # #242: the code of the reason, never the message, which can hold data of the run.
    def late(expr: str, data: Any) -> Any:
        raise ExpressionTimeoutError(56.7)

    monkeypatch.setattr(interp.evaluator, "evaluate", late)
    workflow = interp.load(definition(f"- {{id: a, {NOTIFY}, text: '${{trigger.data.missing}}'}}"))
    with caplog.at_level("WARNING", "papaia.flow.planner"):
        end = interp.decide(workflow, {"data": {}}, STARTED, {}, run=("digest", 7))
        interp.decide(workflow, {"data": {}}, STARTED, {})  # a test run logs nothing
    assert isinstance(end, Complete)
    assert end.output["step"] == "a"
    assert end.output["error"]["code"] == "FLOW-EXPR-TIMEOUT"
    assert caplog.messages == ["run 7 fails at step a: FLOW-EXPR-TIMEOUT"]


def test_a_wait_until_without_a_zone_fails_the_run(interp: Interpreter) -> None:
    # A Python error once (naive minus aware); now a failed run that says why.
    for value in ("${trigger.data.at}", "${'tomorrow'}"):
        r = Replay(
            interp,
            definition(f'- {{id: w, type: wait@1, until: "{value}"}}'),
            {"data": {"at": "2027-01-04T08:00:00"}},
        )
        end = r.end()
        assert (end.outcome, end.output["error"]["class"]) == ("failed", "expression"), value
        assert end.output["step"] == "w"


def test_env_values_reach_expressions(interp: Interpreter) -> None:
    with_env = Interpreter(interp.evaluator, env={"region": "eu"})
    r = Replay(with_env, definition(f"- {{id: a, {NOTIFY}, text: '${{env.region}}'}}"))
    assert r.step().config["text"] == "eu"


def test_expression_failure_in_a_nested_step_names_that_step(interp: Interpreter) -> None:
    text = definition(
        f"""
        - id: outer
          type: block@1
          steps:
            - {{id: inner, {NOTIFY}, text: '${{trigger.data.missing}}'}}
        """
    )
    end = Replay(interp, text).end()
    assert end.output["step"].endswith("inner")


def test_invalid_definition_is_refused(interp: Interpreter) -> None:
    with pytest.raises(DefinitionNotRunnableError, match="invalid"):
        interp.load(definition("- {id: a, type: notify@1}"))


def test_durations() -> None:
    assert [seconds(d) for d in ("200ms", "3s", "2m", "1h", "1d", "1bh", "1bd")] == [
        0.2,
        3,
        120,
        3600,
        86400,
        3600,
        86400,
    ]
    with pytest.raises(ValueError):
        seconds("1y")


def test_start_carries_the_run_mode_and_the_starting_person(interp: Interpreter) -> None:
    workflow = interp.load(definition(f"- {{id: a, {NOTIFY}, text: x}}", name="who"))
    start = interp.run_start(workflow, {"data": {}}, trigger="manual", started_by="P-1001")
    assert (start.started_by, start.run_mode) == ("P-1001", "service")
    assert interp.run_start(workflow, {"data": {}}, trigger="manual").started_by == ""


def test_a_service_run_acts_as_its_declared_account(interp: Interpreter) -> None:
    # FL-14, D-06: the person who started a service run is the initiator,
    # never the identity.
    workflow = interp.load(definition(f"- {{id: a, {NOTIFY}, text: x}}", name="svc"))
    start = interp.run_start(workflow, {"data": {}}, trigger="manual", started_by="P-1001")
    assert start.identity is not None
    assert start.identity.as_record() == {
        "trigger": "manual",
        "identity_kind": "service",
        "subject": "svc-flow-ops",
        "initiator": {"module_azp": "", "sub": "P-1001"},
    }


def test_a_caller_run_acts_as_the_person_and_names_the_module(interp: Interpreter) -> None:
    text = definition(f"- {{id: a, {NOTIFY}, text: x}}", name="mine").replace(
        "{mode: service, identity: svc-flow-ops}", "{mode: caller}"
    )
    workflow = interp.load(text)
    start = interp.run_start(
        workflow,
        {"data": {}},
        trigger="module",
        started_by="P-1001",
        initiator_azp="papaia-studio-gateway",
    )
    assert start.identity is not None
    assert (start.identity.identity_kind, start.identity.subject) == ("person", "P-1001")
    assert start.identity.initiator_azp == "papaia-studio-gateway"


def test_a_person_webhook_starts_a_run_of_that_person(interp: Interpreter) -> None:
    # FLO-28-A4 (a): trigger webhook, identity the person of the token.
    text = (
        definition(f"- {{id: a, {NOTIFY}, text: x}}", name="hooked")
        .replace("{mode: service, identity: svc-flow-ops}", "{mode: caller}")
        .replace("type: manual@1", "type: webhook@1")
    )
    workflow = interp.load(text)
    assert trigger_kind("webhook@1") == "webhook"
    start = interp.run_start(workflow, {"data": {}}, trigger="webhook", started_by="P-1001")
    assert start.identity is not None
    assert start.identity.as_record()["trigger"] == "webhook"
    assert (start.identity.identity_kind, start.identity.subject) == ("person", "P-1001")
    with pytest.raises(RunIdentityError):
        interp.run_start(workflow, {"data": {}}, trigger="webhook")


def test_a_caller_run_without_a_person_is_refused(interp: Interpreter) -> None:
    text = definition(f"- {{id: a, {NOTIFY}, text: x}}", name="nobody").replace(
        "{mode: service, identity: svc-flow-ops}", "{mode: caller}"
    )
    workflow = interp.load(text)
    with pytest.raises(RunIdentityError) as caught:
        interp.run_start(workflow, {"data": {}}, trigger="manual")
    assert caught.value.text_de == (
        "Dieser Lauf hat keine benannte Identität und wird nicht gestartet."
    )


def test_pinned_values_win_over_the_process(interp: Interpreter) -> None:
    # Spec change 32: a deployment reads env.* from its lock file.
    process = Interpreter(interp.evaluator, env={"region": "eu"})
    text = definition(f"- {{id: a, {NOTIFY}, text: '${{env.region}}'}}")
    pinned = process.load(text, digest="sha256:" + "1" * 64, env={"region": "us"})
    legacy = process.load(text)
    assert pinned.digest == "sha256:" + "1" * 64 and legacy.digest != pinned.digest
    for workflow, value in ((pinned, "us"), (legacy, "eu")):
        decision = process.decide(workflow, {"id": "e", "data": {}}, STARTED, {})
        assert decision.steps[0].config["text"] == value  # type: ignore[union-attr]


def test_unknown_digest_is_loaded_once_by_the_loader(interp: Interpreter) -> None:
    text = definition(f"- {{id: a, {NOTIFY}, text: x}}")
    asked: list[str] = []

    async def loader(digest: str) -> None:
        asked.append(digest)
        interp.load(text, digest=digest, env={})

    interp.loader = loader
    digest = "sha256:" + "2" * 64
    assert asyncio.run(interp.workflow(digest)).digest == digest
    assert asyncio.run(interp.workflow(digest)).digest == digest
    assert asked == [digest]


CHECKPOINTED = definition(
    f"""
    - id: outer
      type: for@1
      items: "${{trigger.data.list}}"
      steps:
        - {{id: pick, type: set@1, values: {{v: "${{item}}"}}}}
        - id: way
          type: switch@1
          cases:
            - when: "${{steps.pick.output.v == 'b'}}"
              steps:
                - id: guard
                  type: try@1
                  steps: [{{id: move, type: files/move_file@1, connection: share}}]
                  catch: [{{id: report, {NOTIFY}, text: "failed ${{item}}"}}]
          default: [{{id: send, {NOTIFY}, text: "item ${{steps.pick.output.v}}"}}]
        - id: poll
          type: repeat@1
          until: "${{steps.check.output.done}}"
          max: 3
          steps: [{{id: check, type: erp/status@1, connection: erp-main}}]
    - {{id: last, {NOTIFY}, text: "${{steps.pick.output.v}}"}}
    """
)


def test_checkpoint_gives_the_same_decisions_as_a_full_replay(interp: Interpreter) -> None:
    # ADR 0063: the checkpoint only saves work; every decision is the same.
    event = {"id": "e", "data": {"list": ["a", "b", "c"]}}
    plain = Replay(interp, CHECKPOINTED, event)
    kept = Replay(interp, CHECKPOINTED, event)
    outputs = {"check": [{"done": False}, {"done": True}]}
    decisions = 0
    while True:
        a = plain.next()
        b = interp.decide(kept.workflow, event, STARTED, kept.records, run=("t", 1))
        assert a == b
        decisions += 1
        if not isinstance(a, Extend):
            break
        (step,) = a.steps
        name = step.id.rsplit("/", 1)[-1]
        if name == "move":
            record = Record("failed", None, {"class": "permanent", "detail": None})
        elif name == "check":
            record = Record("succeeded", outputs["check"][len(plain.records) % 2], None)
        else:
            record = Record("succeeded", {"ok": True}, None)
        plain.records[step.id] = kept.records[step.id] = record
    assert isinstance(a, Complete)
    assert decisions >= 8
    assert ("t", 1) in interp.checkpoints


def test_checkpoint_keeps_the_rounds_of_a_repeat_with_a_loop(interp: Interpreter) -> None:
    # ADR 0063 with ADR 0105: a skipped iteration of a checkpoint does not
    # make a step of an older round look like one of the round before.
    text = definition("""
        - id: ask
          type: repeat@1
          until: "${steps.check.output.done}"
          max: 3
          steps:
            - id: each
              type: for@1
              items: "${['a', 'b']}"
              steps: [{id: put, type: erp/put@1, connection: erp-main}]
            - id: once
              type: notify@1
              when: "${!has(previous.check)}"
              to: {roles: [ops]}
              text: first round
            - id: check
              type: erp/status@1
              connection: erp-main
              input: {before: "${'once' in previous}"}
        """)
    event = {"id": "e", "data": {}}
    plain = Replay(interp, text, event)
    kept = Replay(interp, text, event)
    plans = []
    while True:
        a = plain.next()
        assert a == interp.decide(kept.workflow, event, STARTED, kept.records, run=("t", 2))
        if not isinstance(a, Extend):
            break
        (step,) = a.steps
        plans.append((step.id, step.config.get("input")))
        output = {"done": step.id.startswith("ask[2]")}
        plain.records[step.id] = kept.records[step.id] = Record("succeeded", output, None)
    checks = [config for path, config in plans if path.endswith("/check")]
    assert checks == [{"before": False}, {"before": True}, {"before": False}]


CHILD = "sha256:" + "c" * 64


def test_subflow_starts_the_pinned_child_and_takes_its_output(interp: Interpreter) -> None:
    # ADR 0064: the channel is resolved in the lock file; start, then wait.
    text = definition(
        f"""
        - {{id: sub, type: subflow@1, workflow: other, channel: stable,
            input: {{n: "${{trigger.data.n}}"}}}}
        - {{id: after, {NOTIFY}, text: "${{steps.sub.output.total}}"}}
        """
    )
    workflow = interp.load(text, subflows={"/spec/steps/0": CHILD})
    records: dict[str, Record] = {}
    event = {"id": "e", "data": {"n": 2}}
    start = interp.decide(workflow, event, STARTED, records)
    assert isinstance(start, Extend)
    (plan,) = start.steps
    assert plan.id == "sub/start" and plan.wait is None
    assert plan.config == {"digest": CHILD, "input": {"n": 2}}
    assert plan.repeatability == "at_most_once"
    records["sub/start"] = Record("succeeded", {"run_id": 42}, None)
    wait = interp.decide(workflow, event, STARTED, records)
    assert isinstance(wait, Extend)
    (plan,) = wait.steps
    assert (plan.id, plan.wait) == ("sub", "signal")
    assert plan.config == {"signal": "subflow.done", "correlation": "42"}
    records["sub"] = Record("succeeded", {"outcome": "succeeded", "output": {"total": 7}}, None)
    after = interp.decide(workflow, event, STARTED, records)
    assert isinstance(after, Extend)
    assert after.steps[0].config["text"] == 7  # a lone ${…} keeps its type (AR-46)


def test_failed_or_unresolved_subflow_fails_the_step(interp: Interpreter) -> None:
    text = definition("- {id: sub, type: subflow@1, workflow: other, channel: stable}")
    unresolved = interp.decide(interp.load(text), {"id": "e"}, STARTED, {})
    assert isinstance(unresolved, Complete) and unresolved.outcome == "failed"
    assert unresolved.output["error"]["class"] == "subflow_unresolved"
    pinned = definition(f'- {{id: sub, type: subflow@1, digest: "{CHILD}"}}')
    workflow = interp.load(pinned)
    records = {
        "sub/start": Record("succeeded", {"run_id": 5}, None),
        "sub": Record("succeeded", {"outcome": "failed", "output": None}, None),
    }
    end = interp.decide(workflow, {"id": "e"}, STARTED, records)
    assert isinstance(end, Complete) and end.outcome == "failed"
    assert end.output["error"] == {
        "class": "subflow_failed",
        "detail": {"run_id": 5, "outcome": "failed"},
    }


def test_mcp_step_calls_the_server_under_its_provider_name(interp: Interpreter) -> None:
    """ADR 0075: provider and action of a tool of an MCP server; a dynamic
    target is resolved from the run data, ``allow`` stays in the config for
    the checks at the claim and in the worker (ADR 0072)."""
    r = Replay(
        interp,
        definition("""
        - {id: fixed, type: mcp@1, server: Tickets-Desk, tool: open.ticket,
           input: {need: x}}
        - id: lookup
          type: mcp@1
          server: "${trigger.data.server}"
          tool: "${trigger.data.tool}"
          allow: [Wiki/search_pages]
          input: {query: x}
        """),
        {"data": {"server": "Wiki", "tool": "delete_page"}},
    )
    fixed = r.done()
    assert (fixed.provider, fixed.capability) == ("tickets_desk", "open_ticket")
    assert fixed.limit_keys() == ("provider:tickets_desk",)
    lookup = r.step()
    assert (lookup.provider, lookup.capability) == ("wiki", "delete_page")
    assert lookup.config["allow"] == ["Wiki/search_pages"]


# -- batch (FA-33, ADR 0078) ------------------------------------------------------------

BATCH = f"""
- {{id: prep, type: set@1, values: {{tag: t1, big: "${{trigger.data.big}}"}}}}
- {{id: unused, type: set@1, values: {{x: "${{trigger.data.big}}"}}}}
- id: rows
  type: batch@1
  items: "${{trigger.data.rows}}"
  size: 2
  parallel: 3
  max_errors: 1
  steps:
    - id: check
      type: switch@1
      cases:
        - when: "${{item.n == 0}}"
          steps: [{{id: zero, type: set@1, values: {{v: "${{1 / item.n}}"}}}}]
    - id: put
      type: crm/upsert@1
      input: {{record: "${{item}}", tag: "${{steps.prep.output.tag}}"}}
    - {{id: note, {NOTIFY}, text: "${{steps.put.output.id}}", on_error: continue}}
- {{id: after, {NOTIFY}, text: "${{steps.rows.output.failed}}"}}
"""


def test_batch_starts_in_flow_control_and_waits_for_its_end(interp: Interpreter) -> None:
    workflow = interp.load(definition(BATCH))
    rows = [{"n": 1}, {"n": 2}, {"n": 3}]
    event = {"id": "e", "data": {"rows": rows, "big": "x" * 1000}}
    records: dict[str, Record] = {}
    start = interp.decide(workflow, event, STARTED, records)
    assert isinstance(start, Extend)
    (plan,) = start.steps
    assert (plan.id, plan.wait, plan.repeatability) == ("rows/start", None, "at_most_once")
    assert plan.provider == "batch"
    # Only what the body reads goes along: steps.prep, not steps.unused or
    # the trigger (the body reads neither).
    assert plan.config == {
        "pointer": "/spec/steps/2",
        "path": "rows",
        "items": rows,
        "size": 2,
        "parallel": 3,
        "max_errors": 1,
        "frame": {
            "steps": {"prep": {"output": {"tag": "t1", "big": "x" * 1000}}},
            "now": STARTED.isoformat(),
        },
    }
    records["rows/start"] = Record("succeeded", {"batch_id": 9}, None)
    wait = interp.decide(workflow, event, STARTED, records)
    assert isinstance(wait, Extend)
    (plan,) = wait.steps
    assert (plan.id, plan.wait) == ("rows", "signal")
    assert plan.config == {"signal": BATCH_SIGNAL, "correlation": "9"}
    summary = {"total": 3, "processed": 2, "failed": 1, "errors": [{"row": 0}]}
    records["rows"] = Record("succeeded", {"outcome": "succeeded", "output": summary}, None)
    after = interp.decide(workflow, event, STARTED, records)
    assert isinstance(after, Extend)
    assert after.steps[0].config["text"] == 1


def test_a_batch_over_its_error_limit_fails_the_step(interp: Interpreter) -> None:
    workflow = interp.load(definition(BATCH))
    records = {
        "rows/start": Record("succeeded", {"batch_id": 9}, None),
        "rows": Record(
            "succeeded", {"outcome": "failed", "output": {"failed": 2, "skipped": 4}}, None
        ),
    }
    end = interp.decide(workflow, {"id": "e", "data": {"rows": [], "big": ""}}, STARTED, records)
    assert isinstance(end, Complete) and end.outcome == "failed"
    assert end.output["error"] == {
        "class": "batch_failed",
        "detail": {"batch_id": 9, "failed": 2, "skipped": 4},
    }


def _chunk(
    rows: list[object], offset: int = 4, pointer: str = "/spec/steps/2"
) -> dict[str, object]:
    return {
        "id": "batch-9-2",
        "source": BATCH_SOURCE,
        "type": "batch",
        "data": {
            "pointer": pointer,
            "path": "rows",
            "offset": offset,
            "rows": rows,
            "frame": {
                "steps": {"prep": {"output": {"tag": "t1"}}},
                "now": STARTED.isoformat(),
            },
        },
        "parent": {"run_id": 3, "step": "rows", "batch_id": 9, "chunk": 2},
    }


def test_a_chunk_runs_the_body_per_row_and_lists_failed_rows(interp: Interpreter) -> None:
    r = Replay(interp, definition(BATCH), _chunk([{"n": 1}, {"n": 0}, {"n": 2}]))
    put = r.step()
    # Paths carry the row number within the whole batch (AR-13 key part).
    assert put.id == "rows[4]/put"
    assert put.config["input"] == {"record": {"n": 1}, "tag": "t1"}
    assert put.on_failure == "continue"  # a failed row never ends the chunk
    r.done({"id": "a"})
    assert r.done().id == "rows[4]/note"
    # Row 5 fails in an expression (1 / 0): listed, nothing planned for it.
    put = r.step()
    assert put.id == "rows[6]/put"
    r.fail("permanent")
    end = r.end()
    assert end.outcome == "succeeded"
    assert end.output["processed"] == 1
    errors = end.output["errors"]
    assert [(e["row"], e["step"]) for e in errors] == [
        (5, "rows[5]/check[0]/zero"),
        (6, "rows[6]/put"),
    ]
    assert errors[0]["error"]["class"] == "expression"
    assert errors[1]["error"] == {"class": "permanent", "detail": None}


def test_a_chunk_event_must_name_a_batch_of_the_workflow(interp: Interpreter) -> None:
    for pointer in ("/spec/steps/0", "/spec/steps/9"):
        end = Replay(interp, definition(BATCH), _chunk([{"n": 1}], pointer=pointer)).end()
        assert end.outcome == "failed"
        assert end.output["error"]["class"] == "batch_unknown"
    # Without the source of flow-control the event is an ordinary trigger.
    plain = {
        **_chunk([{"n": 1}]),
        "source": "urn:papaia:flow:probe:start",
        "data": {"rows": [], "big": "x"},
    }
    assert Replay(interp, definition(BATCH), plain).step().id == "rows/start"


def test_a_chunk_replay_from_the_checkpoint_matches_a_full_replay(interp: Interpreter) -> None:
    """ADR 0063: rows walked before are not walked again, with the same result."""
    workflow = interp.load(definition(BATCH))
    event = _chunk([{"n": 1}, {"n": 0}, {"n": 2}])
    records: dict[str, Record] = {}
    while True:
        kept = interp.decide(workflow, event, STARTED, records, run=("chunk", 1))
        full = interp.decide(workflow, event, STARTED, records)
        assert kept == full
        if isinstance(kept, Complete):
            break
        (step,) = kept.steps
        records[step.id] = Record("succeeded", {"id": step.id}, None)
    assert kept.output["processed"] == 2
    assert ("rows", "rows") in interp.checkpoints[("chunk", 1)]


def test_the_trigger_filter_admits_only_matching_events(interp: Interpreter) -> None:
    # X1: only a good alarm value starts a run; R1: no reply to an automatic mail.
    text = definition(
        "- {id: tell, type: notify@1, to: {roles: [ops]}, text: hi}",
        name="filtered",
    ).replace(
        "    - {id: start, type: manual@1}\n",
        "    - id: alarm\n"
        "      type: opcua/datachange@1\n"
        "      connection: plc\n"
        "      when: \"${trigger.data.value == true && trigger.data.status == 'Good'}\"\n"
        "    - {id: start, type: manual@1}\n",
    )
    workflow = interp.load(text)
    good = {"id": "e-1", "data": {"value": True, "status": "Good"}}
    assert interp.admits(workflow, "alarm", good, STARTED)
    assert not interp.admits(
        workflow, "alarm", {"data": {"value": False, "status": "Good"}}, STARTED
    )
    # A filter that cannot be evaluated admits nothing (fail closed).
    assert not interp.admits(workflow, "alarm", {"data": {}}, STARTED)
    # A trigger without a filter admits every event.
    assert interp.admits(workflow, "start", {"data": {}}, STARTED)


def test_a_signalling_trigger_computes_its_correlation(interp: Interpreter) -> None:
    # FA-35, ADR 0095 (A12): the reply mail names the question it answers.
    text = definition(
        """
        - {id: answer, type: wait_signal@1, signal: reply, correlation: "${trigger.data.key}"}
        """,
        name="ask",
    ).replace(
        "    - {id: start, type: manual@1}\n",
        "    - {id: start, type: manual@1}\n"
        "    - id: replies\n"
        "      type: mail/received@1\n"
        "      connection: inbox\n"
        '      signal: {name: reply, correlation: "${trigger.data.in_reply_to}"}\n',
    )
    workflow = interp.load(text)
    reply = {"id": "m-9", "data": {"in_reply_to": "<q-1@example.org>"}}
    assert interp.signal_of(workflow, "replies", reply, STARTED) == ("reply", "<q-1@example.org>")
    assert interp.signal_of(workflow, "replies", {"data": {}}, STARTED) == ("reply", None)
    assert interp.signal_of(workflow, "start", reply, STARTED) is None


def test_a_choice_of_signals_is_planned_as_one_wait(interp: Interpreter) -> None:
    # Deferred choice (ADR 0116): the output names the signal that won.
    replay = Replay(
        interp,
        definition(
            """
            - id: answer
              type: wait_signal@1
              signals: [paid, cancelled]
              correlation: "${trigger.data.key}"
              timeout: 2d
            - id: tell
              type: notify@1
              to: {roles: [ops]}
              text: "${steps.answer.output.signal} ${steps.answer.output.payload.n}"
            """,
            name="choice",
        ),
        {"id": "e-1", "data": {"key": "k-1"}},
    )
    wait = replay.step()
    assert (wait.wait, wait.wait_seconds) == ("signal", 2 * 86400.0)
    assert wait.config == {"signals": ["paid", "cancelled"], "correlation": "k-1"}
    replay.done({"signal": "cancelled", "payload": {"n": 7}})
    assert replay.step().config["text"] == "cancelled 7"


def test_a_trigger_can_signal_or_start(interp: Interpreter) -> None:
    # ADR 0116: without a waiting run the event starts one.
    text = definition(
        """
        - {id: answer, type: wait_signal@1, signal: reply, correlation: "${trigger.data.key}"}
        """,
        name="ask-or-start",
    ).replace(
        "    - {id: start, type: manual@1}\n",
        "    - {id: start, type: manual@1}\n"
        "    - id: replies\n"
        "      type: mail/received@1\n"
        "      connection: inbox\n"
        '      signal: {name: reply, correlation: "${trigger.data.key}", or_start: true}\n'
        "    - id: plain\n"
        "      type: mail/received@1\n"
        "      connection: inbox\n"
        '      signal: {name: reply, correlation: "${trigger.data.key}"}\n',
    )
    workflow = interp.load(text)
    assert interp.signal_or_start(workflow, "replies")
    assert not interp.signal_or_start(workflow, "plain")
    assert not interp.signal_or_start(workflow, "start")
    event = {"id": "m-9", "data": {"key": "k-1"}}
    assert interp.signal_of(workflow, "replies", event, STARTED) == ("reply", "k-1")


def test_validate_never_reads_what_its_schema_refers_to(
    interp: Interpreter, tmp_path: Path
) -> None:
    """The schema of ``validate@1`` is part of a definition, which can come
    from a bundle: a reference out of it is not followed."""
    outside = tmp_path / "outside.json"
    outside.write_text('{"enum": [5]}', encoding="utf-8")
    # No "//": the address rule of definitions does not see this one.
    text = definition(f"""
        - id: check
          type: validate@1
          input: {{a: "${{trigger.data.a}}"}}
          schema: {{type: object, properties: {{a: {{"$ref": "file:{outside}"}}}}}}
          on_reject: fail
        - id: send
          type: erp/put@1
          connection: erp-main
          input: {{total: 1}}
        """)
    # Read, the file would admit 5.
    end = Replay(interp, text, {"data": {"a": 5}}).end()
    assert (end.outcome, end.output["error"]["class"]) == ("failed", "invalid_input")


def test_an_end_that_fails_names_why_in_its_message(interp: Interpreter) -> None:
    """Stop with a message (#63): the text is rendered and kept in the output."""
    r = Replay(
        interp,
        definition("""
        - {id: check, type: set@1, values: {customer: K-7}}
        - id: stop
          type: end@1
          outcome: failed
          message: "Kunde ${steps.check.output.customer} ist gesperrt"
        """),
    )
    end = r.end()
    assert end.outcome == "failed"
    assert end.output == {"step": "stop", "outcome": "failed", "message": "Kunde K-7 ist gesperrt"}


def test_an_end_without_a_message_keeps_its_output(interp: Interpreter) -> None:
    r = Replay(interp, definition("- {id: stop, type: end@1, outcome: failed}"))
    assert r.end().output == {"step": "stop", "outcome": "failed"}


def test_data_works_on_a_list_and_keeps_the_loop_item(interp: Interpreter) -> None:
    text = definition("""
        - id: each
          type: for@1
          items: "${trigger.data.teams}"
          steps:
            - id: open
              type: data@1
              input: "${trigger.data.tasks}"
              ops:
                - filter: "${item.team == 'a' && item.open}"
                - sort: {by: "${item.due}", order: desc}
                - pick: [id]
            - id: send
              type: erp/put@1
              connection: erp-main
              input: {team: "${item}", ids: "${steps.open.output}"}
        """)
    tasks = [
        {"id": 1, "team": "a", "open": True, "due": 3},
        {"id": 2, "team": "b", "open": True, "due": 9},
        {"id": 3, "team": "a", "open": False, "due": 5},
        {"id": 4, "team": "a", "open": True, "due": 7},
    ]
    r = Replay(interp, text, {"data": {"teams": ["x"], "tasks": tasks}})
    assert r.step().config["input"] == {"team": "x", "ids": [{"id": 4}, {"id": 1}]}


def test_data_joins_and_compares(interp: Interpreter) -> None:
    text = definition("""
        - id: pairs
          type: data@1
          input: "${trigger.data.orders}"
          ops:
            - join:
                with: "${trigger.data.people}"
                left: "${item.who}"
                right: "${item.id}"
                mode: left
        - id: diff
          type: data@1
          input: "${trigger.data.orders}"
          ops:
            - compare: {with: "${trigger.data.now}", by: "${item.id}"}
        - id: send
          type: erp/put@1
          connection: erp-main
          input: {pairs: "${steps.pairs.output}", diff: "${steps.diff.output}"}
        """)
    orders = [{"id": 1, "who": "p1"}, {"id": 2, "who": "p9"}]
    people = [{"id": "p1", "name": "Ada"}]
    now = [{"id": 1, "who": "p2"}, {"id": 3, "who": "p1"}]
    data = {"orders": orders, "people": people, "now": now}
    sent = Replay(interp, text, {"data": data}).step().config["input"]
    assert sent["pairs"] == [
        {"left": orders[0], "right": people[0]},
        {"left": orders[1], "right": None},
    ]
    assert sent["diff"] == {
        "added": [now[1]],
        "removed": [orders[1]],
        "changed": [{"before": orders[0], "after": now[0]}],
        "same": [],
    }


def test_data_fails_on_input_that_is_no_list(interp: Interpreter) -> None:
    text = definition("""
        - id: shape
          type: data@1
          input: "${trigger.data}"
          ops: [{limit: 2}]
        - {id: send, type: erp/put@1, connection: erp-main}
        """)
    end = Replay(interp, text, {"data": {"a": 1}}).end()
    assert (end.outcome, end.output["error"]["class"]) == ("failed", "invalid_input")


NOTED = definition(
    """
    - {id: fetch, type: erp/get@1, connection: erp-main}
    - {id: book, type: erp/book@1, connection: erp-main}
    """,
    spec="""
    notes:
      order: "Bestellung ${trigger.data.order}"
      customer: "${steps.fetch.output.customer}"
      booked: "${steps.book.output.id}"
      long: "${trigger.data.long}"
    """,
)


def test_notes_are_rendered_when_the_run_ends(interp: Interpreter) -> None:
    """ADR 0187: over the steps that ran; a long note is cut."""
    r = Replay(interp, NOTED, {"data": {"order": 4711, "long": "x" * 300}})
    r.done({"customer": "Ada"})
    r.done({"id": "B-1"})
    end = r.end()
    assert end.outcome == "succeeded"
    assert end.notes == {
        "order": "Bestellung 4711",
        "customer": "Ada",
        "booked": "B-1",
        "long": "x" * 200,
    }


def test_a_failed_run_keeps_the_notes_of_the_steps_that_ran(interp: Interpreter) -> None:
    r = Replay(interp, NOTED, {"data": {"order": 7}})
    r.done({"customer": "Ada"})
    r.fail()
    end = r.end()
    assert end.outcome == "failed"
    assert end.notes == {"order": "Bestellung 7", "customer": "Ada"}


def test_a_run_without_notes_has_none(interp: Interpreter) -> None:
    r = Replay(interp, definition("- {id: a, type: set@1, values: {x: 1}}"))
    assert r.end().notes is None
