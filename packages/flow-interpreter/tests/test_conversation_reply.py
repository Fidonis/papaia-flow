"""The reply of a run started from a conversation (FL-26, FLO-39-A6, ADR 0150).

Pure tests without a database: the planner adds one ``notify`` step after the
last step of a successful run started from the assistant, when the workflow
declares a reply. Nothing else changes the walk.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from interpreter_support import Replay, definition

from papaia_flow_definition import conversation
from papaia_flow_interpreter.evaluator import Evaluator
from papaia_flow_interpreter.planner import Interpreter


@pytest.fixture(scope="module")
def interp() -> Iterator[Interpreter]:
    evaluator = Evaluator()
    try:
        yield Interpreter(evaluator)
    finally:
        evaluator.close()


STEPS = """
- {id: file, type: notify@1, to: {roles: [ops]}, text: filed}
"""
REPLY = """
conversation:
  startable: true
  reply:
    subject: Bestellung angelegt
    text: "Bestellung ${steps.file.output.number} ist angelegt."
"""
FROM_CHAT = {
    "id": "e-1",
    "source": conversation.SOURCE,
    "type": conversation.CHANNEL,
    "data": {},
    "started_by": "P-anna",
}


def test_a_run_from_the_conversation_ends_with_the_reply_to_its_starter(
    interp: Interpreter,
) -> None:
    r = Replay(interp, definition(STEPS, REPLY), FROM_CHAT)
    assert r.done({"number": "B-17"}).id == "file"
    reply = r.done({"notification": 1})
    assert reply.id == conversation.REPLY_STEP
    assert reply.type == "notify@1"
    assert reply.config == {
        "to": {"persons": ["P-anna"]},
        "text": "Bestellung B-17 ist angelegt.",
        "subject": "Bestellung angelegt",
        "channel": conversation.REPLY_CHANNEL,
        "urgency": "info",
    }
    # A reply that cannot be sent never fails the run.
    assert reply.on_failure == "continue"
    assert r.end().outcome == "succeeded"


def test_a_run_started_in_flow_gets_no_reply(interp: Interpreter) -> None:
    r = Replay(interp, definition(STEPS, REPLY), {**FROM_CHAT, "source": "urn:papaia:flow:api"})
    r.done({"number": "B-17"})
    assert r.end().outcome == "succeeded"


def test_without_a_declared_reply_there_is_none(interp: Interpreter) -> None:
    r = Replay(interp, definition(STEPS, "conversation: {startable: true}"), FROM_CHAT)
    r.done({"number": "B-17"})
    assert r.end().outcome == "succeeded"


def test_a_failed_run_gets_no_reply(interp: Interpreter) -> None:
    r = Replay(interp, definition(STEPS, REPLY), FROM_CHAT)
    r.fail()
    assert r.end().outcome == "failed"


def test_a_reply_that_cannot_be_rendered_leaves_the_outcome(interp: Interpreter) -> None:
    r = Replay(interp, definition(STEPS, REPLY), FROM_CHAT)
    # The step gave no number: the template has nothing to show.
    r.done(None)
    assert r.end().outcome == "succeeded"


def test_a_failed_reply_does_not_change_the_outcome(interp: Interpreter) -> None:
    r = Replay(interp, definition(STEPS, REPLY), FROM_CHAT)
    r.done({"number": "B-17"})
    assert r.fail().id == conversation.REPLY_STEP
    assert r.end().outcome == "succeeded"


def test_a_conversation_in_papaia_work_gets_its_reply_there(interp: Interpreter) -> None:
    """ADR 0193: the reply goes back to where the conversation took place."""
    event = {**FROM_CHAT, "conversation_origin": "work"}
    r = Replay(interp, definition(STEPS, REPLY), event)
    r.done({"number": "B-18"})
    assert r.done({"notification": 2}).config["channel"] == conversation.WORK_REPLY_CHANNEL
