"""Who may choose a service account and who approves its use (FL-14;
FLO-27-A4, FLO-27-A5; ADR 0152). No database; the store and the release
path are in ``test_service_accounts_db.py``."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from papaia_flow_definition.strict_yaml import load
from papaia_flow_release.approval import Decision, outcome, refusal
from papaia_flow_services import platform_audit, service_accounts
from papaia_flow_services.api import OPERATIONS
from papaia_flow_services.problems import STATUS
from papaia_flow_services.service_accounts import (
    NOT_ALLOWED,
    SLOT,
    ServiceAccountError,
    check_right,
    declared_account,
    release_slots,
    selectable,
)
from papaia_flow_services.worker import TARGET_FORBIDDEN, StepResult, answer_result

CATALOGUE = Path(service_accounts.__file__).parent / "catalogue"

SERVICE = """\
apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata: {name: file-it, folder: demo}
spec:
  data_class: internal
  run_as: {mode: service, identity: svc-flow-d1}
  triggers: [{id: start, type: manual@1}]
  steps: [{id: done, type: end@1, outcome: succeeded}]
"""
CALLER = SERVICE.replace("{mode: service, identity: svc-flow-d1}", "{mode: caller}")
SECTION = SERVICE.replace("mode: service", "mode: caller")


def test_the_declared_account_is_the_identity_of_run_as() -> None:
    assert declared_account(load(SERVICE).data) == "svc-flow-d1"
    # A caller workflow with a service section acts as that account there.
    assert declared_account(load(SECTION).data) == "svc-flow-d1"
    assert declared_account(load(CALLER).data) is None
    assert declared_account({}) is None
    assert declared_account({"spec": {"run_as": {"identity": "system"}}}) is None


def test_only_accounts_with_a_right_of_use_are_selectable() -> None:
    """FLO-27-A5: Anna without a right of use for D1 cannot choose it."""
    selectable("svc-flow-d1", frozenset({"svc-flow-d1"}))
    selectable(None, frozenset())
    with pytest.raises(ServiceAccountError) as refused:
        selectable("svc-flow-d1", frozenset({"svc-flow-other"}))
    assert refused.value.code == NOT_ALLOWED == "FLOW-SERVICE-ACCOUNT-NOT-ALLOWED"
    assert STATUS[NOT_ALLOWED] == 403  # noqa: PLR2004


def test_a_release_with_a_service_account_needs_the_slot_and_no_self_approval() -> None:
    """FLO-27-A4: a second person who may assign the account approves."""
    assert release_slots(["self"], "svc-flow-d1") == [SLOT]
    assert release_slots(["reviewer", "data_owner"], "svc-flow-d1") == [
        "reviewer",
        "data_owner",
        SLOT,
    ]
    assert release_slots(["self"], None) == ["self"]
    slots = release_slots(["self"], "svc-flow-d1")

    def why(person: str, designated: bool) -> str:
        return refusal(
            slots=slots,
            authors=["P-anna"],
            decisions=[],
            person=person,
            slot=SLOT,
            designated=designated,
        )

    # The author does not approve her own use of the account.
    assert why("P-anna", True) == "own_work"
    # A second person without the right to assign the account does not either.
    assert why("P-ben", False) == "not_designated"
    assert why("P-dora", True) == ""
    assert outcome(slots, [Decision(SLOT, "P-dora", "approve")]) == "approved"
    assert outcome(slots, []) == "submitted"


def test_the_express_path_never_skips_the_assigner_of_the_account() -> None:
    """FLO-27-A4 with SE-56 d: the reviewer alone does not approve a release
    that names an account, not even on the express path."""
    slots = release_slots(["reviewer", "data_owner"], "svc-flow-k1")
    reviewer = Decision("reviewer", "P-x", "approve")
    assert outcome(slots, [reviewer], express=True) == "submitted"
    assigner = Decision(SLOT, "P-dora", "approve")
    assert outcome(slots, [reviewer, assigner], express=True) == "approved"
    # Without an account the express path stays as it was.
    assert outcome(["reviewer", "data_owner"], [reviewer], express=True) == "approved"


def test_rights_are_use_or_assign_and_assign_goes_to_a_person() -> None:
    check_right("svc-flow-d1", "use", "group", "/flow/team", "dev")
    check_right("svc-flow-d1", "use", "service", "svc-flow-ci", "prod")
    check_right("svc-flow-d1", "assign", "person", "P-dora", "prod")
    for args in (
        ("svc-flow-d1", "assign", "group", "/flow/team", "dev"),  # a named person assigns
        ("flow-engine", "use", "person", "P-anna", "dev"),  # not a service account
        ("svc-flow-d1", "own", "person", "P-anna", "dev"),
        ("svc-flow-d1", "use", "robot", "P-anna", "dev"),
        ("svc-flow-d1", "use", "person", "", "dev"),
        ("svc-flow-d1", "use", "person", "x" * 256, "dev"),
        ("svc-flow-d1", "use", "person", "P-anna", "staging"),
    ):
        with pytest.raises(ServiceAccountError) as refused:
            check_right(*args)
        assert refused.value.code == "FLOW-API-INVALID-REQUEST"


def test_the_api_lists_choosable_accounts_and_manages_their_rights() -> None:
    ops = {op.name: op for op in OPERATIONS}
    assert (ops["list_service_accounts"].method, ops["list_service_accounts"].path) == (
        "GET",
        "/service-accounts",
    )
    grant = ops["grant_service_account_right"]
    assert (grant.method, grant.path, grant.writes) == (
        "POST",
        "/service-accounts/{account}/rights",
        True,
    )
    assert grant.body is not None and grant.body.get("additionalProperties") is False
    revoke = ops["revoke_service_account_right"]
    assert (revoke.method, revoke.writes) == ("POST", True)


def test_granting_and_revoking_a_right_is_a_role_change_in_the_platform_audit() -> None:
    for action in ("service_account_right.granted", "service_account_right.revoked"):
        assert platform_audit.EVENTS[action] == "role_changed"


def test_a_refusal_by_the_target_is_target_forbidden_in_plain_words() -> None:
    """FLO-27-A3: the run ends with "keine Berechtigung im Zielsystem"."""
    failed = answer_result({"status": "failed", "error": {"class": "forbidden"}})
    assert isinstance(failed, StepResult)
    assert failed.output["code"] == TARGET_FORBIDDEN
    other = answer_result({"status": "failed", "error": {"class": "not_found"}})
    assert "code" not in other.output
    de = json.loads((CATALOGUE / "de.json").read_text("utf-8"))[TARGET_FORBIDDEN]
    en = json.loads((CATALOGUE / "en.json").read_text("utf-8"))[TARGET_FORBIDDEN]
    assert de["text"] == "Keine Berechtigung im Zielsystem."
    assert en["text"] == "No permission in the target system."
    de_na = json.loads((CATALOGUE / "de.json").read_text("utf-8"))[NOT_ALLOWED]
    assert "Dienstkonto" in de_na["text"]
