"""Actions and triggers of an approved link in the release analysis
(ADR 0115): type names with ``_``, the identity of an action and the data
class it accepts."""

from __future__ import annotations

import dataclasses

from papaia_flow_definition.validator import validate_text
from papaia_flow_release.capabilities import derive
from papaia_flow_release.environment import Environment
from papaia_flow_release.registry import CapabilityDescriptor, Registry, capability_hash

NOTE = CapabilityDescriptor(
    provider="crm_standin",
    name="add_note",
    major=1,
    kind="action",
    effect="write",
    repeatability="at_most_once",
    input_schema={"type": "object"},
    output_schema={},
    config_schema={},
    egress=(),
    description="Add note",
    identity="service",
    data_class_max="personal",
)
ADDED = dataclasses.replace(
    NOTE,
    provider="archive_standin",
    name="document_added",
    kind="trigger",
    effect="read",
    repeatability="safe",
    identity="",
    data_class_max="",
)
REGISTRY = Registry.of(NOTE, ADDED)
STEP = "    - {id: note, type: crm_standin/add_note@1, input: {customer: c, text: t}}\n"
PERSONAL = (
    "{purpose: Test, legal_basis: contract, data_subjects: [customers],"
    " retention: {class: default}}"
)


def _doc(steps: str = STEP, run_as: str = "{mode: service, identity: svc-flow-demo}") -> str:
    # A run with a person's rights is started by the person, not by an event.
    trigger = "archive_standin/document_added@1" if "service" in run_as else "manual@1"
    return (
        "apiVersion: flow.papaia/v1beta1\nkind: Workflow\n"
        "metadata: {name: note-on-document, folder: demo}\n"
        "spec:\n  data_class: internal\n"
        f"  run_as: {run_as}\n"
        f"  triggers:\n    - {{id: added, type: {trigger}}}\n"
        f"  steps:\n{steps}"
    )


def _codes(text: str) -> list[tuple[str, str]]:
    return [(i.code, i.path) for i in derive(text, REGISTRY, Environment("dev")).issues]


def test_link_types_are_valid_type_names_and_carry_their_effect() -> None:
    assert validate_text(_doc()).ok
    result = derive(_doc(), REGISTRY, Environment("dev"))
    assert result.issues == []
    assert result.capabilities == [
        "tool:archive_standin/document_added:read",
        "tool:crm_standin/add_note:write",
    ]


def test_identity_and_data_class_are_not_part_of_the_capability_hash() -> None:
    assert capability_hash(NOTE) == capability_hash(
        dataclasses.replace(NOTE, identity="person", data_class_max="")
    )


def test_a_service_action_under_the_rights_of_a_person_is_refused() -> None:
    caller = "{mode: caller, identity: svc-flow-demo}"
    section = STEP.replace("{id: note,", "{id: note, timeout: 60s,")
    assert _codes(_doc(section, caller)) == [("FLOW-REL-LINK-IDENTITY", "/spec/steps/0/type")]
    block = (
        "    - id: later\n      type: block@1\n      as: service\n      steps:\n"
        "        - {id: note, type: crm_standin/add_note@1, input: {customer: c, text: t}}\n"
    )
    assert _codes(_doc(block, caller)) == []


def test_a_definition_above_the_data_class_of_the_action_is_refused() -> None:
    text = _doc().replace(
        "  data_class: internal\n", f"  data_class: special\n  compliance: {PERSONAL}\n"
    )
    assert ("FLOW-REL-LINK-DATA-CLASS", "/spec/steps/0/type") in _codes(text)
    personal = _doc().replace(
        "  data_class: internal\n", f"  data_class: personal\n  compliance: {PERSONAL}\n"
    )
    assert "FLOW-REL-LINK-DATA-CLASS" not in [c for c, _ in _codes(personal)]
