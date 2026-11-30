"""Answer of a webhook trigger in the definition (ADR 0121): the trigger
field ``answer`` and the step ``answer@1``."""

from __future__ import annotations

import pytest

from papaia_flow_definition.schema import ANSWER_CLASSES, ANSWER_STATUSES, BUILTIN_STEP_TYPES
from papaia_flow_definition.validator import validate_text

HEAD = """\
apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata: {name: intake, folder: forms}
spec:
  data_class: %s
  run_as: {mode: service, identity: svc-flow-forms}
  triggers:
    - id: form
      type: %s
      config: {path: contact-form-0001}
%s  steps:
"""
STEP = "    - {id: reply, type: answer@1, status: 201, body: {ticket: T-1}}\n"


def text(
    answer: str = "      answer: {mode: step}\n",
    steps: str = STEP,
    data_class: str = "public",
    trigger: str = "webhook/receive@1",
) -> str:
    return HEAD % (data_class, trigger, answer) + steps


def codes(definition: str) -> list[str]:
    return [i.code for i in validate_text(definition).issues]


def test_answer_is_a_builtin_step() -> None:
    assert "answer" in BUILTIN_STEP_TYPES
    assert ANSWER_CLASSES == ("public", "internal")
    assert 200 in ANSWER_STATUSES
    assert 500 not in ANSWER_STATUSES


def test_a_webhook_trigger_declares_its_answer_and_a_step_gives_it() -> None:
    assert codes(text()) == []
    full = (
        "      answer:\n"
        "        mode: step\n"
        "        timeout_s: 8\n"
        "        data_class: internal\n"
        "        fallback: {status: 202, body: {status: received}}\n"
    )
    step = (
        "    - id: reply\n"
        "      type: answer@1\n"
        "      status: 201\n"
        "      media_type: application/json\n"
        "      headers: {content-language: de}\n"
        '      body: {ticket: "${trigger.id}"}\n'
    )
    assert codes(text(full, step, data_class="internal")) == []
    # A fixed confirmation without a step (SE-40).
    ack = "      answer: {mode: ack, fallback: {status: 200, body: ok, media_type: text/plain}}\n"
    assert codes(text(ack, "    - {id: hold, type: wait@1, duration: 1h}\n")) == []


@pytest.mark.parametrize(
    "answer",
    [
        "      answer: {mode: later}\n",
        "      answer: {mode: step, timeout_s: 31}\n",
        "      answer: {mode: step, timeout_s: 0}\n",
        "      answer: {mode: step, data_class: personal}\n",
        "      answer: {mode: step, fallback: {status: 500}}\n",
        "      answer: {mode: step, fallback: {status: 302}}\n",
        "      answer: {mode: step, fallback: {media_type: text/html}}\n",
        "      answer: {mode: step, unknown: 1}\n",
        "      answer: {timeout_s: 5}\n",
    ],
)
def test_the_declaration_is_bounded(answer: str) -> None:
    assert codes(text(answer)) != []


@pytest.mark.parametrize(
    "step",
    [
        "    - {id: reply, type: answer@1, status: 500, body: {}}\n",
        "    - {id: reply, type: answer@1, status: 302, body: {}}\n",
        "    - {id: reply, type: answer@1, media_type: text/html, body: x}\n",
        "    - {id: reply, type: answer@1, headers: {set-cookie: a=b}, body: {}}\n",
        "    - {id: reply, type: answer@1, headers: {location: /x}, body: {}}\n",
        "    - {id: reply, type: answer@1, body: {}, url: x}\n",
    ],
)
def test_the_step_takes_only_allowed_statuses_media_types_and_headers(step: str) -> None:
    assert codes(text(steps=step)) != []


def test_only_a_webhook_trigger_answers() -> None:
    found = codes(text(trigger="mqtt/message@1"))
    assert "FLOW-ANSWER-TRIGGER-TYPE" in found


def test_a_step_needs_a_trigger_that_waits_for_it() -> None:
    assert "FLOW-ANSWER-NO-WAITING-TRIGGER" in codes(text(answer=""))
    ack = "      answer: {mode: ack}\n"
    assert "FLOW-ANSWER-NO-WAITING-TRIGGER" in codes(text(answer=ack))


def test_the_class_of_the_workflow_must_fit_the_audience_of_the_answer() -> None:
    # Default audience: public. An internal workflow must say so explicitly.
    assert "FLOW-ANSWER-CLASS-TOO-HIGH" in codes(text(data_class="internal"))
    internal = "      answer: {mode: step, data_class: internal}\n"
    assert codes(text(internal, data_class="internal")) == []
    # Personal data never goes back to the caller of a webhook.
    assert "FLOW-ANSWER-CLASS-TOO-HIGH" in codes(text(internal, data_class="personal"))
    # Without an answer step nothing of the run goes back: any class.
    ack = "      answer: {mode: ack}\n"
    assert codes(text(ack, "    - {id: hold, type: wait@1, duration: 1h}\n", "personal")) == []


def test_a_large_fixed_answer_is_refused() -> None:
    big = "x" * (17 * 1024)
    answer = f"      answer: {{mode: ack, fallback: {{body: {big}}}}}\n"
    assert "FLOW-ANSWER-TOO-LARGE" in codes(
        text(answer, "    - {id: hold, type: wait@1, duration: 1h}\n")
    )
