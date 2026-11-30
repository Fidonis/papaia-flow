"""The block ``spec.conversation`` (FL-26, ADR 0150): start from a
conversation with the assistant and the reply into it."""

from __future__ import annotations

from papaia_flow_definition import conversation
from papaia_flow_definition.strict_yaml import load
from papaia_flow_definition.validator import validate_text

HEAD = """\
apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata: {name: order, folder: sales}
spec:
  data_class: internal
  run_as: {mode: caller}
%s  triggers:
    - id: start
      type: manual@1
  steps:
    - {id: file, type: notify@1, to: {groups: [ops]}, text: filed}
"""


def codes(block: str) -> list[str]:
    return [i.code for i in validate_text(HEAD % block).issues]


def test_without_the_block_a_workflow_is_not_startable_from_a_conversation() -> None:
    data = load(HEAD % "").data
    assert codes("") == []
    assert conversation.startable(data) is False
    assert conversation.reply(data) is None


def test_a_startable_workflow_with_a_reply_over_step_outputs_is_valid() -> None:
    block = (
        "  conversation:\n"
        "    startable: true\n"
        '    reply: {text: "Nummer ${steps.file.output.number} von ${trigger.started_by}"}\n'
    )
    assert codes(block) == []
    data = load(HEAD % block).data
    assert conversation.startable(data) is True
    assert conversation.reply(data) == {
        "text": "Nummer ${steps.file.output.number} von ${trigger.started_by}"
    }


def test_a_reply_needs_the_start_from_a_conversation() -> None:
    block = "  conversation:\n    startable: false\n    reply: {text: done}\n"
    assert codes(block) == ["FLOW-CONVERSATION-REPLY-NOT-STARTABLE"]


def test_startable_is_required_and_unknown_fields_are_refused() -> None:
    assert codes("  conversation: {reply: {text: done}}\n")
    assert codes("  conversation: {startable: true, approve: true}\n")
    assert codes("  conversation: {startable: true, reply: {text: ''}}\n")


def test_the_reply_reads_step_outputs_and_the_trigger_only() -> None:
    def reply(text: str) -> list[str]:
        return codes(f'  conversation:\n    startable: true\n    reply: {{text: "{text}"}}\n')

    assert reply("${settings.region}") == ["FLOW-CONVERSATION-REPLY-SCOPE"]
    assert reply("${item}") == ["FLOW-CONVERSATION-REPLY-SCOPE"]
    assert reply("${steps.nothing.output}") == ["FLOW-EXPR-UNKNOWN-STEP"]


def test_the_reply_step_goes_to_the_person_who_started_the_run() -> None:
    block = "  conversation:\n    startable: true\n    reply: {text: done, subject: Fertig}\n"
    step = conversation.reply_step(load(HEAD % block).data, "P-anna")
    assert step == {
        "id": conversation.REPLY_STEP,
        "type": "notify@1",
        "to": {"persons": ["P-anna"]},
        "text": "done",
        "subject": "Fertig",
        "channel": conversation.REPLY_CHANNEL,
        "urgency": "info",
        "on_error": "continue",
    }
    # Nobody started it: nobody to answer.
    assert conversation.reply_step(load(HEAD % block).data, "") is None
