"""What a bundle says about settings, failure handlers and links (ADR 0118)."""

from __future__ import annotations

import copy
from typing import Any

import pytest
from test_bundle import R3, content

from papaia_flow_definition.strict_yaml import load
from papaia_flow_release import bundle

NOTE = """\
apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata: {name: note-on-document, folder: demo}
spec:
  data_class: internal
  run_as: {mode: service, identity: svc-flow-demo}
  on_failure: {workflow: tell-the-owner}
  settings:
    owner_role: {type: role, default: archive-owners}
    threshold: {type: number, default: 0.5}
  triggers:
    - {id: added, type: archive_standin/document_added@1}
  steps:
    - id: note
      type: crm_standin/add_note@1
      input: {customer: c-1, text: "${settings.owner_role}"}
    - {id: mail, type: mail/send@1, connection: office-mail, input: {to: [a@b.example]}}
"""
LINKS = {"archive_standin": "archive-standin", "crm_standin": "crm-standin"}


def test_requirements_name_settings_handlers_and_links() -> None:
    needs = bundle.requirements([load(NOTE).data], {}, LINKS)
    # Names and types only: the default travels in the signed definition, a
    # value of the installation is nowhere.
    assert needs["settings"] == [
        {"workflow": "note-on-document", "name": "owner_role", "type": "role"},
        {"workflow": "note-on-document", "name": "threshold", "type": "number"},
    ]
    assert needs["workflows"] == ["tell-the-owner"]
    assert needs["links"] == [
        {"addon": "archive-standin", "types": ["archive_standin/document_added@1"]},
        {"addon": "crm-standin", "types": ["crm_standin/add_note@1"]},
    ]
    # Link types are still listed where an older reader looks for them.
    assert needs["actions"] == ["crm_standin/add_note@1", "mail/send@1"]
    assert needs["triggers"] == ["archive_standin/document_added@1"]


def test_a_definition_without_the_new_parts_keeps_the_members_of_format_two() -> None:
    # A definition that names a role and no group, handler or setting.
    plain = content(R3.replace("groups: [operations-lead]", "roles: [flow-operator]"))
    assert set(plain["requires"]) == {"actions", "triggers", "connections", "roles"}
    assert plain["requires"]["roles"] == ["flow-operator"]
    bundle.build(plain)


def test_the_closed_schema_takes_the_new_members_and_nothing_else() -> None:
    document = content()
    document["requires"] = bundle.requirements([load(NOTE).data], {}, LINKS)
    built = bundle.build(document)
    assert bundle.parse(bundle.text_of(built)) == built
    for member, wrong in (
        ("settings", [{"workflow": "w", "name": "n", "type": "role", "value": "x"}]),
        ("workflows", ["Not A Name"]),
        ("links", [{"addon": "crm-standin", "types": ["x/y@1"], "secret": "s"}]),
    ):
        broken: dict[str, Any] = copy.deepcopy(document)
        broken["requires"][member] = wrong
        with pytest.raises(bundle.BundleError) as refused:
            bundle.build(broken)
        assert refused.value.reason == "shape", member
