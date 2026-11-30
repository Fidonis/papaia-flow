"""FL-03 library part: sharing a workflow or a folder (FLO-03-A2, A3, A4).

A share gives one person or one group the level "run", "edit" or "review"
on one workflow or on a folder and every folder below it, in one
environment, optionally until a point in time. It adds reach only; the
realm role still decides the capability. Nobody grants a level they do not
hold themselves (FLO-03-A3).
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

import pytest

from papaia_flow_access.codes import code
from papaia_flow_access.matrix import Action, decide
from papaia_flow_access.model import (
    Binding,
    FolderRole,
    Principal,
    Share,
    ShareLevel,
    SubjectKind,
    Target,
)
from papaia_flow_access.sharing import may_share

NOW = dt.datetime(2026, 11, 22, 12, tzinfo=dt.UTC)
X = Target(folder="/sales", environment="dev", workflow="x")
OTHER = Target(folder="/sales", environment="dev", workflow="y")
CATALOGUE = (
    Path(__file__).parents[2] / "flow-services" / "src" / "papaia_flow_services" / "catalogue"
)


def person(pid: str, *roles: str, groups: tuple[str, ...] = (), **kw: object) -> Principal:
    return Principal(
        subject=pid.lower(),
        person_id=pid,
        roles=frozenset(roles or ("flow-user",)),
        groups=frozenset(groups),
        **kw,  # type: ignore[arg-type]
    )


def anna(role: FolderRole = FolderRole.OWNER, folder: str = "/sales") -> Principal:
    binding = Binding(SubjectKind.PERSON, "P-anna", folder, role, "dev")
    return person("P-anna", "flow-author", bindings=(binding,))


def share(level: ShareLevel = ShareLevel.RUN, **kw: Any) -> Share:
    fields: dict[str, Any] = {
        "kind": SubjectKind.PERSON,
        "subject": "P-cem",
        "level": level,
        "environment": "dev",
        "workflow": "x",
    }
    return Share(**(fields | kw))


def allowed(principal: Principal, action: Action, target: Target = X) -> bool:
    return decide(principal, action, target, NOW).allowed


def test_shared_workflow_is_visible_to_a_member_of_the_group_only() -> None:
    group_share = share(kind=SubjectKind.GROUP, subject="/sales/team")
    member = person("P-cem", groups=("/sales/team",), shares=(group_share,))
    outsider = person("P-dora", groups=("/hr",), shares=(group_share,))
    assert allowed(member, Action.VIEW_WORKFLOW)
    assert not allowed(outsider, Action.VIEW_WORKFLOW)
    # Only the shared workflow, not its neighbour in the same folder.
    assert not allowed(member, Action.VIEW_WORKFLOW, OTHER)


def test_run_share_sees_and_starts_but_does_not_edit() -> None:
    cem = person("P-cem", "flow-user", "flow-author", shares=(share(),))
    assert allowed(cem, Action.VIEW_WORKFLOW)
    assert allowed(cem, Action.START_WORKFLOW)
    decision = decide(cem, Action.EDIT_DRAFT, X, NOW)
    assert (decision.allowed, code(decision.reason)) == (False, "FLOW-ACCESS-NO-BINDING")


def test_edit_share_lets_an_author_edit_and_review_share_lets_a_reviewer_review() -> None:
    editor = person("P-cem", "flow-author", shares=(share(ShareLevel.EDIT),))
    reviewer = person("P-cem", "flow-reviewer", shares=(share(ShareLevel.REVIEW),))
    assert allowed(editor, Action.EDIT_DRAFT)
    assert not allowed(editor, Action.APPROVE_RELEASE)
    assert allowed(reviewer, Action.APPROVE_RELEASE)
    assert not allowed(reviewer, Action.START_WORKFLOW)


def test_share_does_not_replace_the_realm_role() -> None:
    nobody = person("P-cem", "flow-auditor", shares=(share(ShareLevel.EDIT),))
    assert not allowed(nobody, Action.EDIT_DRAFT)


def test_folder_share_holds_below_the_folder_only() -> None:
    folder_share = share(workflow="", folder="/sales")
    cem = person("P-cem", shares=(folder_share,))
    assert allowed(cem, Action.START_WORKFLOW, Target(folder="/sales/eu", environment="dev"))
    assert not allowed(cem, Action.START_WORKFLOW, Target(folder="/hr", environment="dev"))
    assert not allowed(cem, Action.START_WORKFLOW, Target(folder="/sales", environment="prod"))


def test_expired_share_grants_nothing() -> None:
    past = share(until=NOW - dt.timedelta(seconds=1))
    future = share(until=NOW + dt.timedelta(days=1))
    assert not allowed(person("P-cem", shares=(past,)), Action.START_WORKFLOW)
    assert not allowed(person("P-cem", shares=(past,)), Action.VIEW_WORKFLOW)
    assert allowed(person("P-cem", shares=(future,)), Action.START_WORKFLOW)


def test_service_identity_never_matches_a_share() -> None:
    service = Principal(
        subject="P-cem",
        person_id="",
        roles=frozenset({"flow-user"}),
        service=True,
        shares=(share(subject="P-cem"),),
    )
    assert not allowed(service, Action.VIEW_WORKFLOW)


@pytest.mark.parametrize(
    "fields",
    [
        {"kind": SubjectKind.SERVICE},
        {"subject": ""},
        {"subject": "x" * 256},
        {"environment": "stage"},
        {"workflow": "", "folder": ""},
        {"workflow": "x", "folder": "/sales"},
        {"workflow": "X y"},
        {"workflow": "", "folder": "sales"},
        {"until": dt.datetime(2026, 12, 1)},  # noqa: DTZ001 - naive on purpose
    ],
)
def test_invalid_shares_are_refused(fields: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="share"):
        share(**fields)


def test_owner_may_share_run_and_edit() -> None:
    for level in (ShareLevel.RUN, ShareLevel.EDIT):
        assert may_share(anna(), level, X, until=None, now=NOW).allowed


def test_nobody_grants_a_level_they_do_not_hold() -> None:
    # FLO-03-A3: Anna has "edit" on the folder, not "review".
    decision = may_share(anna(FolderRole.EDITOR), ShareLevel.REVIEW, X, until=None, now=NOW)
    assert (decision.allowed, decision.reason) == (False, "share_beyond_own")
    assert code(decision.reason) == "FLOW-ACCESS-SHARE-BEYOND-OWN"
    texts = json.loads((CATALOGUE / "de.json").read_text(encoding="utf-8"))
    assert texts["FLOW-ACCESS-SHARE-BEYOND-OWN"]["text"] == (
        "Sie können kein Recht vergeben, das Sie selbst nicht haben."
    )
    english = json.loads((CATALOGUE / "en.json").read_text(encoding="utf-8"))
    assert english["FLOW-ACCESS-SHARE-BEYOND-OWN"]["text"]


def test_sharing_needs_the_right_to_edit() -> None:
    runner = anna(FolderRole.RUNNER)
    decision = may_share(runner, ShareLevel.RUN, X, until=None, now=NOW)
    assert (decision.allowed, decision.reason) == (False, "no_binding")
    outsider = anna(folder="/hr")
    assert not may_share(outsider, ShareLevel.RUN, X, until=None, now=NOW).allowed


def test_a_deputy_does_not_share() -> None:
    deputy = Principal(
        subject="d",
        person_id="P-anna",
        roles=frozenset({"flow-author"}),
        bindings=anna().bindings,
        deputy_for="P-anna",
        acting_person="P-dora",
    )
    decision = may_share(deputy, ShareLevel.RUN, X, until=None, now=NOW)
    assert (decision.allowed, decision.reason) == (False, "delegation_scope")


def test_a_right_held_until_a_date_is_passed_on_until_that_date_at_most() -> None:
    end = NOW + dt.timedelta(days=7)
    cem = person("P-cem", "flow-author", shares=(share(ShareLevel.EDIT, until=end),))
    assert may_share(cem, ShareLevel.RUN, X, until=end, now=NOW).allowed
    assert may_share(cem, ShareLevel.RUN, X, until=end - dt.timedelta(days=1), now=NOW).allowed
    for until in (None, end + dt.timedelta(seconds=1)):
        decision = may_share(cem, ShareLevel.RUN, X, until=until, now=NOW)
        assert (decision.allowed, decision.reason) == (False, "share_beyond_own")


def test_an_end_in_the_past_is_refused() -> None:
    decision = may_share(anna(), ShareLevel.RUN, X, until=NOW, now=NOW)
    assert (decision.allowed, decision.reason) == (False, "share_until_past")
    assert code(decision.reason) == "FLOW-ACCESS-SHARE-UNTIL-PAST"


# A share opens only the actions its level stands for, whatever the realm
# role of the holder could do with a binding (FLO-03-A3, least privilege).
FOLDER_X = Target(folder="/sales", environment="dev", workflow="x")
OWN_RUN = Target(folder="/sales", environment="dev", workflow="x", run_person="P-olaf")
FOREIGN_RUN = Target(folder="/sales", environment="dev", workflow="x", run_person="P-anna")
STAGE_B = Target(folder="/sales", environment="dev", workflow="x", risk_level="B")


@pytest.mark.parametrize("scope", [{}, {"workflow": "", "folder": "/sales"}])
def test_run_share_gives_an_operator_no_operator_duty(scope: dict[str, Any]) -> None:
    olaf = person("P-olaf", "flow-operator", shares=(share(subject="P-olaf", **scope),))
    assert allowed(olaf, Action.VIEW_WORKFLOW, FOLDER_X)
    assert allowed(olaf, Action.START_WORKFLOW, FOLDER_X)
    for action in (
        Action.EXECUTE_PROMOTION,
        Action.SET_TRIGGER,
        Action.KILL_SWITCH,
        Action.RESOLVE_REVIEW,
    ):
        assert not allowed(olaf, action, STAGE_B), action
    assert not allowed(olaf, Action.CANCEL_RUN, FOREIGN_RUN)
    assert not allowed(olaf, Action.RETRY_RUN, FOREIGN_RUN)
    assert not allowed(olaf, Action.VIEW_RUN_METADATA, FOREIGN_RUN)
    # The holder's own runs stay in reach.
    assert allowed(olaf, Action.CANCEL_RUN, OWN_RUN)
    assert allowed(olaf, Action.VIEW_RUN_METADATA, OWN_RUN)


def test_run_share_from_an_editor_passes_on_nothing_the_editor_lacks() -> None:
    # Anna (author, editor binding) may share "run"; Olaf gets no more than Anna.
    assert may_share(anna(FolderRole.EDITOR), ShareLevel.RUN, FOLDER_X, until=None, now=NOW).allowed
    olaf = person("P-olaf", "flow-operator", shares=(share(subject="P-olaf"),))
    for action in (Action.EXECUTE_PROMOTION, Action.SET_TRIGGER, Action.KILL_SWITCH):
        assert not allowed(anna(FolderRole.EDITOR), action, STAGE_B)
        assert not allowed(olaf, action, STAGE_B)


def test_review_share_gives_a_reviewer_the_review_only() -> None:
    rita = person("P-rita", "flow-reviewer", shares=(share(ShareLevel.REVIEW, subject="P-rita"),))
    assert allowed(rita, Action.VIEW_WORKFLOW)
    assert allowed(rita, Action.APPROVE_RELEASE)
    for action in (
        Action.CONFIRM_PROMOTION,
        Action.CONFIRM_CONNECTION_USE,
        Action.START_WORKFLOW,
        Action.VIEW_RUN_PAYLOAD,
    ):
        assert not allowed(rita, action, OWN_RUN), action


def test_edit_share_keeps_the_author_limits() -> None:
    cem = person("P-cem", "flow-author", "flow-operator", shares=(share(ShareLevel.EDIT),))
    assert allowed(cem, Action.EDIT_DRAFT)
    # Author reach: triggers only in stage G, kill switch only on own work.
    assert not allowed(cem, Action.SET_TRIGGER, STAGE_B)
    assert allowed(
        cem,
        Action.SET_TRIGGER,
        Target(folder="/sales", environment="dev", workflow="x", risk_level="G"),
    )
    assert not allowed(cem, Action.KILL_SWITCH, X)
    assert allowed(
        cem,
        Action.KILL_SWITCH,
        Target(folder="/sales", environment="dev", workflow="x", authors=frozenset({"P-cem"})),
    )
    assert not allowed(cem, Action.EXECUTE_PROMOTION, X)
    assert not allowed(cem, Action.CANCEL_RUN, FOREIGN_RUN)
