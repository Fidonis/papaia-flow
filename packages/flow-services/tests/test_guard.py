"""Enforcement helpers of the API (SE-10, SE-17): targets, hiding, redaction."""

from __future__ import annotations

import datetime as dt

import pytest

from papaia_flow_access.matrix import Action
from papaia_flow_access.model import Binding, FolderRole, Principal, SubjectKind
from papaia_flow_services.guard import Guard, payload_view, redact, run_target, workflow_target
from papaia_flow_services.problems import ApiError

NOW = dt.datetime(2026, 11, 16, tzinfo=dt.UTC)


def guard(*roles: str, folder_role: FolderRole | None = None, person: str = "P-1") -> Guard:
    bindings = (
        (Binding(SubjectKind.PERSON, person, "/fin", folder_role, "dev"),) if folder_role else ()
    )
    principal = Principal(subject="u", person_id=person, roles=frozenset(roles), bindings=bindings)
    return Guard(principal, "dev", NOW)


def test_targets_map_definition_folders() -> None:
    assert workflow_target("fin/inv", "dev").folder == "/fin/inv"
    target = run_target("fin", "P-2", "caller", "dev")
    assert (target.folder, target.run_person, target.run_mode) == ("/fin", "P-2", "caller")
    # A folder outside the format of 3.3 (stored before M2) is reachable only from the root.
    assert workflow_target("Legacy_Folder", "dev").folder == "/"


def test_hidden_objects_answer_not_found_and_name_nothing() -> None:
    g = guard("flow-user")
    with pytest.raises(ApiError) as hidden:
        g.visible(Action.VIEW_WORKFLOW, workflow_target("fin", "dev"))
    assert (hidden.value.code, hidden.value.detail) == ("FLOW-API-NOT-FOUND", "")


def test_visible_but_forbidden_answers_with_the_reason_code() -> None:
    g = guard("flow-user", folder_role=FolderRole.VIEWER)
    target = workflow_target("fin", "dev")
    g.visible(Action.VIEW_WORKFLOW, target)
    with pytest.raises(ApiError) as denied:
        g.require(Action.START_WORKFLOW, target)
    assert (denied.value.code, denied.value.status) == ("FLOW-ACCESS-NO-BINDING", 403)
    assert denied.value.detail == ""


def test_capability_check() -> None:
    with pytest.raises(ApiError) as denied:
        guard("flow-auditor").capable(Action.START_WORKFLOW)
    assert denied.value.code == "FLOW-ACCESS-NO-ROLE"
    guard("flow-user").capable(Action.START_WORKFLOW)


def test_redaction_keeps_structure_types_and_sizes() -> None:
    value = {"name": "Erika Mustermann", "items": [1, True, None], "long": "x" * 40}
    out = redact(value)
    assert set(out) == {"name", "items", "long"}
    assert out["name"] == {"type": "string", "size": 16}
    assert out["items"] == [
        {"type": "number", "size": 1},
        {"type": "boolean", "size": 4},
        {"type": "null", "size": 4},
    ]
    assert out["long"]["type"] == "string" and len(out["long"]["sha256"]) == 64
    assert "Erika" not in repr(out)


def test_payload_view_by_role() -> None:
    target = run_target("fin", "P-1", "caller", "dev")
    own = guard("flow-user", folder_role=FolderRole.VIEWER)
    assert payload_view(own, target) == "full"
    author = guard("flow-author", folder_role=FolderRole.VIEWER, person="P-9")
    assert payload_view(author, target) == "redacted"
    operator = guard("flow-operator", folder_role=FolderRole.RUNNER, person="P-9")
    assert payload_view(operator, target) == "withheld"
    # Support needs a justification and a time limit (SE-55), recorded from
    # WP10 on; until then the payload stays withheld.
    support = guard("flow-user", folder_role=FolderRole.SUPPORT, person="P-9")
    assert payload_view(support, run_target("fin", "", "service", "dev")) == "withheld"
