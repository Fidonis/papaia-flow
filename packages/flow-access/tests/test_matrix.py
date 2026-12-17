"""SE-10, library part: the rights matrix of part 3.3.

``EXPECTED`` is an independent transcription of the table in 3.3 (columns
user, author, reviewer, operator, auditor, admin). The test compares it with
``MATRIX`` and then generates, for every cell, one positive and one negative
decision, plus the additional roles ``flow-deployer``, ``flow-breakglass`` and
the folder role ``support``.

Notation of a cell: ``-`` no right; ``I`` installation wide; otherwise
``<reach>:<folder role>`` with reach ``F`` folder, ``O`` own run, ``W`` own
workflow, ``G`` only risk level G, ``U`` with right of use, ``S`` run of mode
``service`` or ``owner``; a trailing ``/r`` means a redacted view.

One cell follows a later decision: ``flow-admin`` approves releases as owner
of the folder (FL-06 after E-18, Ä-54), so that with the four-eyes setting
off an administrator may review the own version; never as an author while it
is on (checked in flow-control).
"""

from __future__ import annotations

import datetime as dt
import itertools

import pytest

from papaia_flow_access.codes import ACCESS_CODES, code
from papaia_flow_access.matrix import (
    BREAKGLASS_RULES,
    DEPLOYER_RULES,
    MATRIX,
    Action,
    Reach,
    Rule,
    capable,
    decide,
)
from papaia_flow_access.model import (
    Binding,
    BreakGlass,
    FolderRole,
    Principal,
    RealmRole,
    SubjectKind,
    Target,
)

COLUMNS = (
    RealmRole.USER,
    RealmRole.AUTHOR,
    RealmRole.REVIEWER,
    RealmRole.OPERATOR,
    RealmRole.AUDITOR,
    RealmRole.ADMIN,
)

EXPECTED = """
view_workflow           F:viewer  F:viewer    F:viewer    F:viewer  I  F:owner
start_workflow          F:runner  F:runner    F:runner    F:runner  -  F:owner
edit_draft              -         F:editor    -           -         -  F:owner
approve_release         -         -           F:reviewer  -         -  F:owner
confirm_promotion       -         -           F:reviewer  -         -  F:owner
execute_promotion       -         -           -           F:runner  -  F:owner
set_trigger             -         G:editor    -           F:runner  -  F:owner
cancel_run              O:viewer  O:viewer    -           F:runner  -  F:owner
retry_run               O:runner  O:runner    -           S:runner  -  -
view_run_metadata       O:viewer  F:viewer    F:viewer    F:viewer  I  I
view_run_payload        O:viewer  F:viewer/r  F:viewer/r  -         -  -
view_service_payload    S:support S:support   S:support   -         -  -
create_connection       -         -           -           -         -  I
register_provider       -         -           -           -         -  I
approve_provider        -         -           I           -         -  -
use_connection          -         U:editor    -           -         -  I
confirm_connection_use  -         -           F:reviewer  -         -  -
kill_switch             -         W:editor    -           F:runner  -  F:owner
audit                   -         -           -           -         I  I
manage_bindings         -         -           -           -         -  F:owner
resolve_review          -         -           -           F:runner  -  F:owner
view_approval_evidence  -         -           -           -         I  -
"""

REACH = {
    "F": Reach.FOLDER,
    "O": Reach.OWN_RUN,
    "W": Reach.OWN_WORKFLOW,
    "G": Reach.STAGE_G,
    "U": Reach.USE_RIGHT,
    "S": Reach.SERVICE_RUN,
}

NOW = dt.datetime(2026, 11, 16, 12, 0, tzinfo=dt.UTC)
FOLDER = "/sales/orders"
PERSON = "p-alice"
OTHER = "p-bob"


def parse(cell: str) -> Rule | None:
    if cell == "-":
        return None
    if cell == "I":
        return Rule(Reach.INSTALLATION)
    redacted = cell.endswith("/r")
    reach, role = cell.removesuffix("/r").split(":")
    return Rule(REACH[reach], FolderRole(role), redacted=redacted)


def expected() -> dict[Action, dict[RealmRole, Rule]]:
    table: dict[Action, dict[RealmRole, Rule]] = {}
    for line in EXPECTED.strip().splitlines():
        name, *cells = line.split()
        assert len(cells) == len(COLUMNS), line
        rules = {
            role: rule for role, cell in zip(COLUMNS, cells, strict=True) if (rule := parse(cell))
        }
        table[Action(name)] = rules
    return table


def test_matrix_is_the_table_of_part_3_3() -> None:
    assert expected() == {a: dict(MATRIX[a]) for a in MATRIX}
    assert set(MATRIX) == set(Action)


def binding(role: FolderRole, folder: str = FOLDER, env: str = "prod") -> Binding:
    return Binding(SubjectKind.PERSON, PERSON, folder, role, env)


def principal(
    role: RealmRole,
    folder_role: FolderRole | None,
    *,
    service: bool = False,
    use_rights: frozenset[str] = frozenset(),
    breakglass: BreakGlass | None = None,
    folder: str = "/sales",
) -> Principal:
    bindings: tuple[Binding, ...] = ()
    if folder_role and service:
        bindings = (Binding(SubjectKind.SERVICE, "sub-1", folder, folder_role, "prod"),)
    elif folder_role:
        bindings = (binding(folder_role, folder),)
    return Principal(
        subject="sub-1",
        person_id="" if service else PERSON,
        roles=frozenset({role.value}),
        service=service,
        bindings=bindings,
        use_rights=use_rights,
        breakglass=breakglass,
    )


def favourable(reach: Reach) -> Target:
    """A target inside ``reach`` for :data:`PERSON`."""
    return Target(
        folder=FOLDER,
        environment="prod",
        run_person=PERSON if reach is Reach.OWN_RUN else OTHER,
        run_mode="service" if reach is Reach.SERVICE_RUN else "caller",
        authors=frozenset({PERSON}) if reach is Reach.OWN_WORKFLOW else frozenset({OTHER}),
        risk_level="G" if reach is Reach.STAGE_G else "H",
        connection="crm-read",
    )


def outside(rule: Rule) -> list[tuple[str, Principal | None, Target]]:
    """Ways to leave the reach of ``rule``; ``None`` keeps the principal."""
    target = favourable(rule.reach)
    cases: list[tuple[str, Principal | None, Target]] = []
    if rule.reach is Reach.INSTALLATION:
        return cases
    cases.append(("other folder", None, target.with_folder("/hr")))
    cases.append(("other environment", None, target.with_environment("test")))
    reach_breaks = {
        Reach.OWN_RUN: target.replace(run_person=OTHER),
        Reach.OWN_WORKFLOW: target.replace(authors=frozenset({OTHER})),
        Reach.STAGE_G: target.replace(risk_level="T"),
        Reach.USE_RIGHT: target.replace(connection="crm-write"),
        Reach.SERVICE_RUN: target.replace(run_mode="caller"),
    }
    if rule.reach in reach_breaks:
        cases.append((rule.reach.value, None, reach_breaks[rule.reach]))
    return cases


CELLS = [(action, role) for action in Action for role in COLUMNS]


@pytest.mark.parametrize(("action", "role"), CELLS, ids=[f"{a.value}-{r.value}" for a, r in CELLS])
def test_every_cell_has_a_positive_and_a_negative_case(action: Action, role: RealmRole) -> None:
    rule = MATRIX[action].get(role)
    if rule is None:
        # Negative: even the strongest binding at the root gives no right.
        p = principal(role, FolderRole.OWNER, use_rights=frozenset({"crm-read"}), folder="/")
        for probe in (favourable(r) for r in Reach):
            assert not decide(p, action, probe, NOW).allowed
        # Positive: the column has no right, so the positive case is that no
        # role-less principal gets it either and the decision names the role.
        probe = favourable(Reach.FOLDER)
        assert decide(p, action, probe, NOW).reason == "no_role"
        return
    use = frozenset({"crm-read"}) if rule.reach is Reach.USE_RIGHT else frozenset()
    p = principal(role, rule.folder_role, use_rights=use)
    allowed = decide(p, action, favourable(rule.reach), NOW)
    assert allowed.allowed, allowed
    assert ("redact" in allowed.obligations) == rule.redacted
    for label, other, target in outside(rule):
        denied = decide(other or p, action, target, NOW)
        assert not denied.allowed, label
    if rule.folder_role is not None:
        weaker = [r for r in FolderRole if rule.folder_role not in r.implied()]
        for folder_role in weaker:
            denied = decide(
                principal(role, folder_role, use_rights=use), action, favourable(rule.reach), NOW
            )
            assert not denied.allowed, folder_role
        assert not decide(
            principal(role, None, use_rights=use), action, favourable(rule.reach), NOW
        ).allowed


def test_reviewer_never_approves_own_work() -> None:
    p = principal(RealmRole.REVIEWER, FolderRole.REVIEWER)
    own = favourable(Reach.FOLDER).replace(authors=frozenset({PERSON}))
    for action in (Action.APPROVE_RELEASE, Action.CONFIRM_PROMOTION, Action.CONFIRM_CONNECTION_USE):
        decision = decide(p, action, own, NOW)
        assert not decision.allowed
        assert decision.reason == "own_work"
    provider = decide(p, Action.APPROVE_PROVIDER, own, NOW)
    assert not provider.allowed


def test_admin_approves_releases_but_never_own_work() -> None:
    # FL-06 (E-18): flow-admin decides a release as owner of the folder; the
    # own work stays refused here and is decided by the four-eyes rule.
    p = principal(RealmRole.ADMIN, FolderRole.OWNER)
    assert decide(p, Action.APPROVE_RELEASE, favourable(Reach.FOLDER), NOW).allowed
    own = favourable(Reach.FOLDER).replace(authors=frozenset({PERSON}))
    assert decide(p, Action.APPROVE_RELEASE, own, NOW).reason == "own_work"
    weaker = principal(RealmRole.ADMIN, FolderRole.EDITOR)
    assert not decide(weaker, Action.APPROVE_RELEASE, favourable(Reach.FOLDER), NOW).allowed


def test_deployer_only_submits_and_only_as_a_service_account() -> None:
    assert dict(DEPLOYER_RULES) == {Action.EDIT_DRAFT: Rule(Reach.FOLDER, FolderRole.EDITOR)}
    target = favourable(Reach.FOLDER)
    service = principal(RealmRole.DEPLOYER, FolderRole.EDITOR, service=True)
    assert decide(service, Action.EDIT_DRAFT, target, NOW).allowed
    for action in set(Action) - {Action.EDIT_DRAFT}:
        assert not decide(service, action, target, NOW).allowed, action
    person = principal(RealmRole.DEPLOYER, FolderRole.EDITOR)
    assert not decide(person, Action.EDIT_DRAFT, target, NOW).allowed


def test_breakglass_needs_an_activation_and_a_second_person_for_payloads() -> None:
    target = favourable(Reach.SERVICE_RUN)
    idle = principal(RealmRole.BREAKGLASS, None)
    for action in Action:
        assert not decide(idle, action, target, NOW).allowed, action
    expired = BreakGlass(until=NOW - dt.timedelta(seconds=1))
    active = BreakGlass(until=NOW + dt.timedelta(hours=1))
    confirmed = BreakGlass(until=NOW + dt.timedelta(hours=1), payload_confirmed_by=OTHER)
    self_confirmed = BreakGlass(until=NOW + dt.timedelta(hours=1), payload_confirmed_by=PERSON)
    for action, rule in BREAKGLASS_RULES.items():
        assert not decide(
            principal(RealmRole.BREAKGLASS, None, breakglass=expired), action, target, NOW
        ).allowed
        payload = action in (Action.VIEW_RUN_PAYLOAD, Action.VIEW_SERVICE_PAYLOAD)
        with_activation = decide(
            principal(RealmRole.BREAKGLASS, None, breakglass=active), action, target, NOW
        )
        assert with_activation.allowed is (not payload), action
        if payload:
            assert with_activation.reason == "second_person"
            # Who may confirm follows the four-eyes setting and was decided
            # when the confirmation was given (ADR 0186): a confirmation by the
            # activating person, given while four eyes were off, opens payloads.
            assert decide(
                principal(RealmRole.BREAKGLASS, None, breakglass=self_confirmed),
                action,
                target,
                NOW,
            ).allowed
            granted = decide(
                principal(RealmRole.BREAKGLASS, None, breakglass=confirmed), action, target, NOW
            )
            assert granted.allowed
        assert rule.reach is Reach.INSTALLATION
        assert "breakglass" in with_activation.obligations or not with_activation.allowed
    never = set(Action) - set(BREAKGLASS_RULES)
    assert Action.APPROVE_RELEASE in never and Action.EDIT_DRAFT in never
    for action in never:
        assert not decide(
            principal(RealmRole.BREAKGLASS, None, breakglass=confirmed), action, target, NOW
        ).allowed


def test_support_role_sees_service_payloads_only_with_justification() -> None:
    target = favourable(Reach.SERVICE_RUN)
    for role in (RealmRole.OPERATOR, RealmRole.AUDITOR, RealmRole.ADMIN):
        p = principal(role, FolderRole.SUPPORT)
        assert not decide(p, Action.VIEW_SERVICE_PAYLOAD, target, NOW).allowed, role
    p = principal(RealmRole.USER, FolderRole.SUPPORT)
    decision = decide(p, Action.VIEW_SERVICE_PAYLOAD, target, NOW)
    assert decision.allowed
    assert {"justification", "time_limited"} <= decision.obligations
    assert not decide(
        p, Action.VIEW_SERVICE_PAYLOAD, target.replace(run_mode="caller"), NOW
    ).allowed
    owner_run = decide(p, Action.VIEW_SERVICE_PAYLOAD, target.replace(run_mode="owner"), NOW)
    assert owner_run.allowed


def test_several_roles_give_the_widest_view() -> None:
    p = Principal(
        subject="sub-1",
        person_id=PERSON,
        roles=frozenset({RealmRole.USER.value, RealmRole.AUTHOR.value}),
        bindings=(binding(FolderRole.EDITOR),),
    )
    own = favourable(Reach.OWN_RUN)
    assert decide(p, Action.VIEW_RUN_PAYLOAD, own, NOW).obligations == frozenset()
    foreign = own.replace(run_person=OTHER)
    assert decide(p, Action.VIEW_RUN_PAYLOAD, foreign, NOW).obligations == frozenset({"redact"})


def test_unknown_roles_and_a_missing_person_give_nothing() -> None:
    target = favourable(Reach.OWN_RUN)
    stranger = Principal(subject="s", person_id=PERSON, roles=frozenset({"offline_access"}))
    assert decide(stranger, Action.VIEW_WORKFLOW, target, NOW).reason == "no_role"
    nobody = principal(RealmRole.USER, FolderRole.VIEWER, service=True)
    assert not decide(nobody, Action.CANCEL_RUN, target.replace(run_person=""), NOW).allowed


def test_denials_carry_only_a_reason_code() -> None:
    p = principal(RealmRole.USER, FolderRole.VIEWER)
    decision = decide(p, Action.START_WORKFLOW, favourable(Reach.FOLDER), NOW)
    assert not decision.allowed
    assert decision.reason == "no_binding"
    assert FOLDER not in repr(decision)


@pytest.mark.parametrize(("role", "env"), list(itertools.product(COLUMNS, ("prod", "dev", "test"))))
def test_binding_holds_only_in_its_environment(role: RealmRole, env: str) -> None:
    rule = MATRIX[Action.VIEW_WORKFLOW][role]
    p = Principal(
        subject="s",
        person_id=PERSON,
        roles=frozenset({role.value}),
        bindings=(binding(FolderRole.OWNER, "/", env),),
    )
    for target_env in ("prod", "dev", "test"):
        decision = decide(
            p, Action.VIEW_WORKFLOW, favourable(rule.reach).with_environment(target_env), NOW
        )
        assert decision.allowed is (rule.reach is Reach.INSTALLATION or env == target_env)


def test_a_folder_rule_names_its_folder_role() -> None:
    with pytest.raises(ValueError, match="folder role"):
        Rule(Reach.FOLDER)


def test_every_denial_reason_has_an_error_code() -> None:
    reasons = {r.value for r in Reach} - {"folder", "installation"}
    reasons |= {"no_role", "no_binding", "own_work", "breakglass_inactive", "second_person"}
    reasons |= {"delegation_scope"}
    # Sharing (FL-03, ADR 0156).
    reasons |= {"share_beyond_own", "share_until_past", "share_expired"}
    # The check folder (FLO-20-A3, ADR 0176).
    reasons |= {"check_folder"}
    assert set(ACCESS_CODES) == reasons
    assert all(code(r).startswith("FLOW-ACCESS-") for r in reasons)


def test_capability_is_the_role_part_of_a_rule() -> None:
    for action in Action:
        for role in COLUMNS:
            p = principal(role, None)
            assert capable(p, action, NOW) is (role in MATRIX[action]), (action, role)
    robot = principal(RealmRole.DEPLOYER, None, service=True)
    assert capable(robot, Action.EDIT_DRAFT, NOW)
    assert not capable(principal(RealmRole.DEPLOYER, None), Action.EDIT_DRAFT, NOW)
    idle = principal(RealmRole.BREAKGLASS, None)
    assert not capable(idle, Action.CANCEL_RUN, NOW)
    active = BreakGlass(until=NOW + dt.timedelta(hours=1))
    assert capable(principal(RealmRole.BREAKGLASS, None, breakglass=active), Action.CANCEL_RUN, NOW)
