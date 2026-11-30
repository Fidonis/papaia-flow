"""The release shows the start from a conversation and its reply (FL-26, ADR 0150):
a second person approves both with the version."""

from __future__ import annotations

from papaia_flow_release.capabilities import derive
from release_cases import environment, registry

TEXT = """apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata: {name: t, folder: f}
spec:
  data_class: internal
  run_as: {mode: caller}
%s  triggers: [{id: go, type: manual@1}]
  steps:
    - {id: a, type: notify@1, to: {groups: [r]}, text: hi}
"""


def caps(block: str) -> list[str]:
    result = derive(TEXT % block, registry(), environment())
    assert result.issues == []
    return result.capabilities


def test_a_workflow_without_the_block_has_no_conversation_capability() -> None:
    assert caps("") == []


def test_start_and_reply_are_capabilities_of_the_release() -> None:
    assert caps("  conversation: {startable: true}\n") == ["conversation:start"]
    assert caps("  conversation: {startable: true, reply: {text: done}}\n") == [
        "conversation:reply",
        "conversation:start",
    ]
