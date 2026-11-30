"""FLO-20-A3, FL-46: the check folder the library hides (ADR 0176).

The check folder holds the objects of the smoke. Only the check grant opens
it: a binding, a share, break-glass or an installation-wide rule reach
nothing inside, and the check grant reaches nothing outside. Sharing the
folder or a workflow in it is refused.
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import pytest

from papaia_flow_access.codes import code
from papaia_flow_access.matrix import MATRIX, Action, Reach, capable, decide
from papaia_flow_access.model import (
    CHECK_FOLDER,
    CHECK_FOLDER_NAME,
    CHECK_ROLES,
    Binding,
    BreakGlass,
    FolderRole,
    Principal,
    Share,
    ShareLevel,
    SubjectKind,
    Target,
    in_check_folder,
)
from papaia_flow_access.sharing import may_share

NOW = dt.datetime(2026, 11, 24, 12, tzinfo=dt.UTC)
CHECK = Target(folder=CHECK_FOLDER, environment="prod", workflow="smoke-example")
OUTSIDE = Target(folder="/sales", environment="prod", workflow="invoice")
CATALOGUE = (
    Path(__file__).parents[2] / "flow-services" / "src" / "papaia_flow_services" / "catalogue"
)
EVERY_ROLE = frozenset(
    {
        "flow-user",
        "flow-author",
        "flow-reviewer",
        "flow-operator",
        "flow-auditor",
        "flow-admin",
        "flow-breakglass",
    }
)


def root_owner(**kw: object) -> Principal:
    """Every realm role, owner and reviewer of the root, a share of the
    workflow and an active break-glass activation: the widest reach there is
    without the check grant."""
    return Principal(
        subject="adm",
        person_id="P-adm",
        roles=EVERY_ROLE,
        bindings=(
            Binding(SubjectKind.PERSON, "P-adm", "/", FolderRole.OWNER, "prod"),
            Binding(SubjectKind.PERSON, "P-adm", "/", FolderRole.REVIEWER, "prod"),
            Binding(SubjectKind.PERSON, "P-adm", "/", FolderRole.SUPPORT, "prod"),
        ),
        shares=(Share(SubjectKind.PERSON, "P-adm", ShareLevel.EDIT, "prod", folder=CHECK_FOLDER),),
        breakglass=BreakGlass(until=NOW + dt.timedelta(hours=1), payload_confirmed_by="P-x"),
        **kw,  # type: ignore[arg-type]
    )


def checker(pid: str = "P-check-a", **kw: object) -> Principal:
    kw.setdefault("roles", frozenset({"flow-user", "flow-author", "flow-reviewer"}))
    return Principal(
        subject=pid,
        person_id=pid,
        check=True,
        **kw,  # type: ignore[arg-type]
    )


def test_the_check_folder_is_one_fixed_folder_below_the_root() -> None:
    assert (CHECK_FOLDER, CHECK_FOLDER_NAME) == ("/pruefordner", "Prüfordner")
    for inside in ("/pruefordner", "pruefordner", "/pruefordner/x", "pruefordner/x"):
        assert in_check_folder(inside), inside
    for outside in ("/", "", "/pruefordner-alt", "/sales/pruefordner", "pruefordnerx", "/A"):
        assert not in_check_folder(outside), outside


@pytest.mark.parametrize("action", list(Action))
def test_nothing_but_the_check_grant_reaches_into_the_check_folder(action: Action) -> None:
    decision = decide(root_owner(), action, CHECK, NOW)
    assert (decision.allowed, decision.reason) == (False, "no_binding")
    # The same principal outside the folder is not hindered by the rule.
    if action in {Action.VIEW_WORKFLOW, Action.START_WORKFLOW, Action.EDIT_DRAFT}:
        assert decide(root_owner(), action, OUTSIDE, NOW).allowed


@pytest.mark.parametrize(
    "action",
    [Action.VIEW_WORKFLOW, Action.START_WORKFLOW, Action.EDIT_DRAFT, Action.VIEW_RUN_METADATA],
)
def test_the_check_grant_builds_and_runs_in_the_check_folder(action: Action) -> None:
    assert decide(checker(), action, CHECK, NOW).allowed
    assert decide(checker(), action, CHECK.with_folder(CHECK_FOLDER + "/sub"), NOW).allowed


def test_the_check_grant_approves_the_work_of_the_other_check_person_only() -> None:
    work = CHECK.replace(authors=frozenset({"P-check-a"}))
    assert decide(checker("P-check-b"), Action.APPROVE_RELEASE, work, NOW).allowed
    assert decide(checker("P-check-a"), Action.APPROVE_RELEASE, work, NOW).reason == "own_work"


@pytest.mark.parametrize("action", list(Action))
def test_the_check_grant_gives_no_right_outside_the_check_folder(action: Action) -> None:
    """Neither the grant nor the realm roles of a check identity act outside,
    not even with a binding of the root."""
    bound = checker(
        bindings=(Binding(SubjectKind.PERSON, "P-check-a", "/", FolderRole.OWNER, "prod"),)
    )
    for who in (checker(), bound):
        for target in (OUTSIDE, Target(folder="/", environment="prod")):
            assert not decide(who, action, target, NOW).allowed


@pytest.mark.parametrize("action", list(Action))
def test_a_check_identity_holds_no_installation_wide_capability(action: Action) -> None:
    """The route gate ``capable`` of a check identity counts only rules
    that ``decide`` confines to the check folder, never an installation-wide
    one, whatever realm roles it carries."""
    rules = MATRIX[action]
    folder_wide = any(
        r.reach is not Reach.INSTALLATION for role, r in rules.items() if role.value in CHECK_ROLES
    )
    plain = Principal(subject="adm", person_id="P-adm", roles=EVERY_ROLE)
    assert capable(plain, action, NOW)
    assert capable(checker(roles=EVERY_ROLE), action, NOW) is folder_wide


def test_the_check_grant_brings_its_own_roles_and_holds_for_persons_only() -> None:
    """A check person carries no realm role of its own (FLOW-087): the
    grant gives the roles user, author and reviewer in the check folder,
    no more and no less, whatever the token says."""
    assert frozenset({"flow-user", "flow-author", "flow-reviewer"}) == CHECK_ROLES
    work = CHECK.replace(authors=frozenset({"P-other"}))
    for roles in (frozenset(), frozenset({"flow-user"}), EVERY_ROLE):
        who = Principal(subject="u", person_id="P-u", roles=roles, check=True)
        for action in (Action.START_WORKFLOW, Action.EDIT_DRAFT, Action.VIEW_RUN_METADATA):
            assert decide(who, action, CHECK, NOW).allowed, (roles, action)
        assert decide(who, Action.APPROVE_RELEASE, work, NOW).allowed, roles
        for action in (Action.MANAGE_BINDINGS, Action.EXECUTE_PROMOTION, Action.RESOLVE_REVIEW):
            assert not decide(who, action, CHECK, NOW).allowed, (roles, action)
        assert capable(who, Action.EDIT_DRAFT, NOW), roles
        assert not capable(who, Action.AUDIT, NOW), roles
    service = Principal(
        subject="svc", person_id="", roles=frozenset({"flow-admin"}), service=True, check=True
    )
    assert not decide(service, Action.VIEW_WORKFLOW, CHECK, NOW).allowed


def test_a_deputy_never_acts_in_the_check_folder() -> None:
    deputy = checker(deputy_for="P-check-a", acting_person="P-check-b")
    assert decide(deputy, Action.VIEW_WORKFLOW, CHECK, NOW).reason == "delegation_scope"


@pytest.mark.parametrize("level", list(ShareLevel))
def test_the_check_folder_and_its_workflows_are_never_shared(level: ShareLevel) -> None:
    for who in (checker(), root_owner()):
        for target in (CHECK, CHECK.replace(workflow="")):
            decision = may_share(who, level, target, until=None, now=NOW)
            assert (decision.allowed, decision.reason) == (False, "check_folder")
    assert code("check_folder") == "FLOW-ACCESS-CHECK-FOLDER"


def test_the_refusal_has_a_text_in_german_and_english() -> None:
    for lang in ("de", "en"):
        entry = json.loads((CATALOGUE / f"{lang}.json").read_text(encoding="utf-8"))[
            "FLOW-ACCESS-CHECK-FOLDER"
        ]
        assert all(entry[field] for field in ("text", "cause", "next")), lang


def test_a_check_identity_activates_level_h_in_the_check_folder_only() -> None:
    """The example workflow of the smoke has a webhook trigger, level H: the
    check grant sets the trigger of an approved version of any level in the
    check folder (ADR 0176, addendum), and nowhere else; a regular author
    still activates level G only."""
    who = checker()
    for level in ("G", "T", "H"):
        assert decide(who, Action.SET_TRIGGER, CHECK.replace(risk_level=level), NOW).allowed
        outside = OUTSIDE.replace(risk_level=level)
        assert not decide(who, Action.SET_TRIGGER, outside, NOW).allowed
    author = Principal(
        subject="a",
        person_id="P-a",
        roles=frozenset({"flow-author"}),
        bindings=(Binding(SubjectKind.PERSON, "P-a", "/sales", FolderRole.EDITOR, "prod"),),
    )
    assert decide(author, Action.SET_TRIGGER, OUTSIDE.replace(risk_level="G"), NOW).allowed
    for level in ("T", "H"):
        refused = decide(author, Action.SET_TRIGGER, OUTSIDE.replace(risk_level=level), NOW)
        assert (refused.allowed, refused.reason) == (False, "stage_g")
