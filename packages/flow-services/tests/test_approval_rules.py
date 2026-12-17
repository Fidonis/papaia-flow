"""Who may decide an approval task of a run (FLO-30, FL-16, E-18, RE-58;
ADR 0186).

Pure rules without a database: the persons who caused a run, and the check
of one decider while four eyes are on (the default) and off. The database path is covered in
``test_approvals.py`` (``make test-db``).
"""

from __future__ import annotations

from typing import Any

import pytest

from papaia_flow_services import api, approvals, problems
from papaia_flow_services.approvals import ApprovalError, check_decider, excluded, judge_decider
from papaia_flow_services.four_eyes import PersonRule

GROUP = "/sales/clerk"


def _task(persons: tuple[str, ...] = (), groups: tuple[str, ...] = ("clerk",)) -> dict[str, Any]:
    return {"id": 7, "persons": list(persons), "groups": list(groups)}


def _identity(kind: str, subject: str, sub: str = "", azp: str = "") -> dict[str, Any]:
    trigger = "module" if azp else "manual"
    return {
        "trigger": trigger,
        "identity_kind": kind,
        "subject": subject,
        "initiator": {"module_azp": azp, "sub": sub},
    }


def _code(**kw: Any) -> str | None:
    try:
        check_decider(_task(**kw.pop("task", {})), **kw)
    except ApprovalError as exc:
        return exc.code
    return None


# -- who caused the run ------------------------------------------------------------


def test_a_service_run_excludes_the_person_who_started_it() -> None:
    who = excluded("P-anna", _identity("service", "svc-flow-sales", sub="P-anna"))
    assert who == frozenset({"P-anna"})


def test_a_person_run_excludes_its_subject_and_its_initiator() -> None:
    # Started for Anna by the studio gateway: subject and initiator are Anna.
    identity = _identity("person", "P-anna", sub="P-anna", azp="papaia-studio-gateway")
    assert excluded("P-anna", identity) == frozenset({"P-anna"})
    # The subject counts even where started_by names nobody (old rows).
    assert excluded("", _identity("person", "P-anna")) == frozenset({"P-anna"})


def test_a_service_account_is_never_a_decider_to_exclude() -> None:
    # An event run names nobody; the service account is no person.
    assert excluded("", _identity("service", "svc-flow-events")) == frozenset()


def test_a_run_without_identity_still_excludes_its_starter() -> None:
    assert excluded("P-anna", None) == frozenset({"P-anna"})
    assert excluded("", None) == frozenset()


def test_an_initiator_of_another_person_run_is_excluded_too() -> None:
    identity = _identity("person", "P-anna", sub="P-ben")
    assert excluded("P-anna", identity) == frozenset({"P-anna", "P-ben"})


# -- FLO-30-A1 / A2 ----------------------------------------------------------------


def test_a1_the_initiator_in_the_group_is_refused() -> None:
    code = _code(person="P-anna", deputy="", groups=[GROUP], excluded=frozenset({"P-anna"}))
    assert code == "FLOW-APPROVAL-SELF"


def test_a1_the_initiator_named_as_person_is_refused() -> None:
    code = _code(
        task={"persons": ("P-anna",), "groups": ()},
        person="P-anna",
        deputy="",
        groups=[],
        excluded=frozenset({"P-anna"}),
    )
    assert code == "FLOW-APPROVAL-SELF"


def test_a2a_the_deputy_inherits_the_exclusion() -> None:
    # Xaver decides for Anna: the slot is Anna's, so it stays closed.
    code = _code(person="P-anna", deputy="P-xaver", groups=[GROUP], excluded=frozenset({"P-anna"}))
    assert code == "FLOW-APPROVAL-SELF"


def test_a2a_the_initiator_never_decides_as_somebody_s_deputy() -> None:
    code = _code(person="P-ben", deputy="P-anna", groups=[GROUP], excluded=frozenset({"P-anna"}))
    assert code == "FLOW-APPROVAL-SELF"


def test_a2b_another_person_of_the_group_decides() -> None:
    assert _code(person="P-ben", deputy="", groups=[GROUP], excluded=frozenset({"P-anna"})) is None


def test_somebody_outside_the_assignees_is_refused() -> None:
    code = _code(person="P-zoe", deputy="", groups=["/other"], excluded=frozenset({"P-anna"}))
    assert code == "FLOW-APPROVAL-NOT-ASSIGNED"


@pytest.mark.parametrize("roles", [("flow-admin",), ("flow-admin", "flow-reviewer"), ()])
def test_no_role_lifts_the_exclusion(roles: tuple[str, ...]) -> None:
    """While four eyes are on no role opens the own run's approval, also not
    that of an administrator (E-18, ADR 0186)."""
    groups = [GROUP, *roles]
    code = _code(person="P-anna", deputy="", groups=groups, excluded=frozenset({"P-anna"}))
    assert code == "FLOW-APPROVAL-SELF"


# -- four eyes off (ADR 0186) ------------------------------------------------------

ANNA = frozenset({"P-anna"})


@pytest.mark.parametrize(
    ("person", "deputy"),
    [
        ("P-anna", ""),  # the initiator in the group
        ("P-anna", "P-xaver"),  # a deputy fills the initiator's slot
        ("P-ben", "P-anna"),  # the initiator as somebody's deputy
    ],
)
def test_off_the_person_who_caused_the_run_decides_flagged(person: str, deputy: str) -> None:
    kind, rule = judge_decider(
        _task(), person=person, deputy=deputy, groups=[GROUP], excluded=ANNA, four_eyes=False
    )
    assert (kind, rule) == ("group", PersonRule(allowed=True, self_approval=True))
    assert rule.detail() == {"selbstfreigabe": True}


def test_off_another_person_is_no_self_approval() -> None:
    kind, rule = judge_decider(
        _task(), person="P-ben", deputy="", groups=[GROUP], excluded=ANNA, four_eyes=False
    )
    assert (kind, rule.self_approval) == ("group", False)


def test_off_still_needs_the_assignment() -> None:
    with pytest.raises(ApprovalError) as refused:
        judge_decider(
            _task(), person="P-anna", deputy="", groups=["/other"], excluded=ANNA, four_eyes=False
        )
    assert refused.value.code == "FLOW-APPROVAL-NOT-ASSIGNED"


@pytest.mark.parametrize("four_eyes", [None, True])
def test_on_is_the_default_and_refuses(four_eyes: bool | None) -> None:
    with pytest.raises(ApprovalError) as refused:
        if four_eyes is None:
            judge_decider(_task(), person="P-anna", deputy="", groups=[GROUP], excluded=ANNA)
        else:
            judge_decider(
                _task(),
                person="P-anna",
                deputy="",
                groups=[GROUP],
                excluded=ANNA,
                four_eyes=four_eyes,
            )
    assert refused.value.code == "FLOW-APPROVAL-SELF"


# -- texts -------------------------------------------------------------------------


def test_the_refusal_has_a_plain_text_and_403() -> None:
    assert approvals.SELF == "FLOW-APPROVAL-SELF"
    assert problems.STATUS["FLOW-APPROVAL-SELF"] == 403  # noqa: PLR2004
    assert "FLOW-APPROVAL-SAME-PERSON" not in problems.STATUS
    for lang in problems.LANGUAGES:
        entry = problems.describe("FLOW-APPROVAL-SELF", lang)
        assert entry["title"] != "FLOW-APPROVAL-SELF"
        assert entry["cause"] and entry["next"]
    assert "own run" in problems.describe("FLOW-APPROVAL-SELF", "en")["title"]


# -- the comment of a decision (FLO-09-A1) and the escalation person (FLO-09-A4) --


def test_a_comment_is_trimmed_and_optional() -> None:
    assert approvals.comment_of("  Passt so.\n") == "Passt so."
    assert approvals.comment_of(None) is None
    assert approvals.comment_of("   ") is None


def test_a_rejection_without_a_comment_is_accepted() -> None:
    """FLO-09-A1 asks for a comment field, not for a reason on every
    rejection: Studio apps decide through ``/tasks/{task}/decision`` with
    outcome and parameter hash only and must still be able to reject. The
    console asks for a reason in the browser (``Tasks.tsx``)."""
    for missing in (None, "", "  \n "):
        assert approvals.comment_of(missing) is None
    assert approvals.comment_of("Kostenstelle falsch") == "Kostenstelle falsch"
    assert "FLOW-APPROVAL-COMMENT-REQUIRED" not in problems.STATUS


BAD_COMMENTS = [5, ["x"], {"x": 1}, "x" * (approvals.COMMENT_MAX + 1), "a\x00b", "a\x1bb"]


@pytest.mark.parametrize("value", BAD_COMMENTS)
def test_a_comment_that_is_no_bounded_text_is_refused(value: Any) -> None:
    with pytest.raises(ApprovalError) as refused:
        approvals.comment_of(value)
    assert refused.value.code == "FLOW-API-INVALID-REQUEST"


@pytest.mark.parametrize("value", BAD_COMMENTS)
def test_the_api_refuses_the_same_comments_before_flow_control(value: Any) -> None:
    with pytest.raises(problems.ApiError) as refused:
        api._comment({"comment": value})
    assert refused.value.code == "FLOW-API-INVALID-REQUEST"
    assert api._comment({"comment": " eins\nzwei "}) == "eins\nzwei"
    assert api._comment({}) is None


def test_a_comment_keeps_its_line_breaks() -> None:
    assert approvals.comment_of("eins\nzwei\ttab") == "eins\nzwei\ttab"


ADDED = [{"persons": ["P-lead"], "groups": []}, {"persons": [], "groups": ["finance-director"]}]


def test_a_person_added_by_a_fired_stage_is_an_escalation_person() -> None:
    assert approvals.escalated_for("P-lead", [], ADDED)
    assert approvals.escalated_for("P-fd", ["/org/finance-director"], ADDED)


def test_an_original_assignee_is_no_escalation_person() -> None:
    assert not approvals.escalated_for("P-anna", ["/sales/clerk"], ADDED)
    assert not approvals.escalated_for("P-lead", [], [])
