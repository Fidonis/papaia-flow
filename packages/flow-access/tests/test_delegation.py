"""Delegation (SE-28, P-14; T-20; ADR 0058), library part."""

from __future__ import annotations

import datetime as dt

import pytest

from papaia_flow_access.delegation import (
    DEFAULT_MAX_DAYS,
    MAX_DAYS_ENV,
    Delegation,
    DelegationError,
    acting_principal,
    check_new,
    check_renewal,
    max_days_from,
)
from papaia_flow_access.matrix import Action, decide
from papaia_flow_access.model import Binding, FolderRole, Principal, SubjectKind, Target

NOW = dt.datetime(2026, 11, 16, 12, tzinfo=dt.UTC)
SOON = NOW + dt.timedelta(days=14)


def _b(
    subject: str, folder: str, role: FolderRole, kind: SubjectKind = SubjectKind.PERSON
) -> Binding:
    return Binding(kind, subject, folder, role, "prod")


YVONNE = Principal(
    "sub-y",
    "p-yvonne",
    frozenset({"flow-reviewer", "flow-user", "flow-admin"}),
    bindings=(_b("p-yvonne", "/finance", FolderRole.REVIEWER),),
)
XAVER = Principal("sub-x", "p-xaver", frozenset({"flow-reviewer", "flow-user"}))
ADMIN = Principal("sub-a", "p-admin", frozenset({"flow-admin"}))
Y_BINDINGS = (
    _b("p-yvonne", "/finance", FolderRole.REVIEWER),
    _b("p-yvonne", "/hr", FolderRole.OWNER),
    _b("finance-team", "/finance", FolderRole.OWNER, SubjectKind.GROUP),
)


def _check(**changes: object) -> None:
    args: dict[str, object] = {
        "actor": YVONNE,
        "delegator": "p-yvonne",
        "delegate": "p-xaver",
        "folder": "/finance",
        "until": SOON,
        "now": NOW,
        "delegator_bindings": Y_BINDINGS,
        "delegator_designated": False,
    }
    args.update(changes)
    check_new(**args)  # type: ignore[arg-type]


def test_own_delegation_within_own_binding_is_allowed() -> None:
    _check()
    _check(folder="/finance/invoices")  # below the own binding
    _check(folder="/")  # wider: the reach is narrowed to own bindings in use


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"delegate": "p-yvonne"}, "delegation_self"),
        ({"delegate": ""}, "delegation_invalid"),
        ({"until": NOW}, "delegation_invalid"),
        ({"until": NOW + dt.timedelta(days=DEFAULT_MAX_DAYS, seconds=1)}, "delegation_too_long"),
        # T-20: beyond own rights.
        ({"folder": "/sales"}, "delegation_beyond_own_rights"),
        # T-20: chain, a deputy cannot pass on what was delegated to them.
        (
            {
                "actor": Principal(
                    "sub-x", "p-yvonne", frozenset(), deputy_for="p-yvonne", acting_person="p-x"
                )
            },
            "delegation_chain",
        ),
    ],
)
def test_refused_delegations(changes: dict[str, object], code: str) -> None:
    with pytest.raises(DelegationError) as info:
        _check(**changes)
    assert info.value.code == code


def test_admin_names_a_deputy_for_a_designation_but_never_itself() -> None:
    _check(actor=ADMIN, delegator_bindings=(), delegator_designated=True)
    with pytest.raises(DelegationError) as info:
        _check(actor=ADMIN, delegate="p-admin", delegator_bindings=(), delegator_designated=True)
    assert info.value.code == "delegation_admin_self"
    with pytest.raises(DelegationError) as info:
        _check(actor=ADMIN, delegator_bindings=Y_BINDINGS, delegator_designated=False)
    assert info.value.code == "delegation_beyond_own_rights"


def _own(roles: frozenset[str] | None = frozenset({"flow-reviewer", "flow-admin"})) -> Delegation:
    return Delegation("p-yvonne", "p-xaver", "/finance", SOON, roles)


def test_deputy_acts_with_narrowed_reach_and_intersected_roles() -> None:
    acting = acting_principal(XAVER, _own(), Y_BINDINGS, NOW)
    assert acting.person_id == "p-yvonne"
    assert acting.deputy_for == "p-yvonne" and acting.acting_person == "p-xaver"
    # flow-admin is never delegated; flow-user is not in the snapshot.
    assert acting.roles == frozenset({"flow-reviewer"})
    # Only the person binding inside the folder; groups and /hr are not delegated.
    assert acting.bindings == (_b("p-yvonne", "/finance", FolderRole.REVIEWER),)
    target = Target(folder="/finance/invoices", environment="prod", authors=frozenset({"p-z"}))
    assert decide(acting, Action.APPROVE_RELEASE, target, NOW).allowed
    assert not decide(acting, Action.APPROVE_RELEASE, target.with_folder("/hr"), NOW).allowed


def test_deputy_never_has_more_than_own_capability() -> None:
    plain = Principal("sub-x", "p-xaver", frozenset({"flow-user"}))
    acting = acting_principal(plain, _own(), Y_BINDINGS, NOW)
    assert acting.roles == frozenset()  # Y's reviewer role does not pass to X


def test_separation_of_duties_counts_delegate_and_delegator() -> None:
    acting = acting_principal(XAVER, _own(), Y_BINDINGS, NOW)
    for author in ("p-xaver", "p-yvonne"):
        target = Target(folder="/finance", environment="prod", authors=frozenset({author}))
        decision = decide(acting, Action.APPROVE_RELEASE, target, NOW)
        assert (decision.allowed, decision.reason) == (False, "own_work")


def test_payload_and_administration_are_not_delegated() -> None:
    bindings = (*Y_BINDINGS, _b("p-yvonne", "/finance", FolderRole.OWNER))
    acting = acting_principal(XAVER, _own(frozenset({"flow-user", "flow-reviewer"})), bindings, NOW)
    run = Target(folder="/finance", environment="prod", run_person="p-yvonne", run_mode="caller")
    assert decide(acting, Action.VIEW_RUN_PAYLOAD, run, NOW).reason == "delegation_scope"
    assert decide(acting, Action.MANAGE_BINDINGS, run, NOW).reason == "delegation_scope"
    assert decide(acting, Action.VIEW_RUN_METADATA, run, NOW).allowed


def test_admin_made_delegation_carries_only_the_reviewer_capability() -> None:
    acting = acting_principal(XAVER, _own(None), Y_BINDINGS, NOW)
    assert acting.roles == frozenset({"flow-reviewer"})


@pytest.mark.parametrize(
    "delegate",
    [
        Principal("sub-z", "p-zoe", frozenset({"flow-reviewer"})),  # not the named delegate
        Principal("svc", "", frozenset({"flow-reviewer"}), service=True),
        Principal("sub-x", "p-yvonne", frozenset(), deputy_for="p-w", acting_person="p-xaver"),
    ],
)
def test_only_the_named_person_acts(delegate: Principal) -> None:
    with pytest.raises(DelegationError):
        acting_principal(delegate, _own(), Y_BINDINGS, NOW)


def test_expired_delegation_grants_nothing() -> None:
    with pytest.raises(DelegationError):
        acting_principal(XAVER, _own(), Y_BINDINGS, SOON)


# -- renewal: one deputy record for the suite, 90 days, renewable (ADR 0086) ----------


def _renew(**changes: object) -> None:
    args: dict[str, object] = {
        "actor": YVONNE,
        "current": _own(),
        "ended": False,
        "until": NOW + dt.timedelta(days=DEFAULT_MAX_DAYS),
        "now": NOW,
        "delegator_bindings": Y_BINDINGS,
        "delegator_designated": False,
    }
    args.update(changes)
    check_renewal(**args)  # type: ignore[arg-type]


def test_delegator_renews_for_at_most_90_days_from_now() -> None:
    _renew()
    with pytest.raises(DelegationError) as info:
        _renew(until=NOW + dt.timedelta(days=DEFAULT_MAX_DAYS, seconds=1))
    assert info.value.code == "delegation_too_long"


def test_admin_renews_the_deputy_of_a_designation() -> None:
    _renew(actor=ADMIN, current=_own(None), delegator_bindings=(), delegator_designated=True)


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"ended": True}, "delegation_not_active"),
        ({"now": SOON}, "delegation_not_active"),  # expired: name a new one
        ({"actor": XAVER}, "delegation_renewal_by_deputy"),
        ({"delegator_bindings": ()}, "delegation_beyond_own_rights"),  # rights gone
        (
            {
                "actor": Principal(
                    "sub-z", "p-yvonne", frozenset(), deputy_for="p-yvonne", acting_person="p-z"
                )
            },
            "delegation_chain",
        ),
    ],
)
def test_refused_renewals(changes: dict[str, object], code: str) -> None:
    with pytest.raises(DelegationError) as info:
        _renew(**changes)
    assert info.value.code == code


# -- the deputy period is a customer setting (ADR 0126) -------------------------------


def test_without_the_setting_the_period_is_90_days() -> None:
    assert max_days_from({}) == 90  # noqa: PLR2004
    assert max_days_from({MAX_DAYS_ENV: " "}) == 90  # noqa: PLR2004


def test_three_years_are_accepted_one_day_more_refused() -> None:
    days = max_days_from({MAX_DAYS_ENV: "1095"})
    _check(until=NOW + dt.timedelta(days=1095), max_days=days)
    with pytest.raises(DelegationError) as info:
        _check(until=NOW + dt.timedelta(days=1096), max_days=days)
    assert info.value.code == "delegation_too_long"
    _renew(until=NOW + dt.timedelta(days=1095), max_days=days)


def test_a_shorter_setting_narrows_new_periods() -> None:
    with pytest.raises(DelegationError):
        _check(until=NOW + dt.timedelta(days=31), max_days=30)


@pytest.mark.parametrize("value", ["0", "1096", "abc", "-5", "1.5", "90 days"])
def test_a_value_out_of_bounds_stops_the_start(value: str) -> None:
    with pytest.raises(ValueError, match=MAX_DAYS_ENV):
        max_days_from({MAX_DAYS_ENV: value})


@pytest.mark.parametrize("value", ["1", "30", "1095"])
def test_bounds_are_inclusive(value: str) -> None:
    assert max_days_from({MAX_DAYS_ENV: value}) == int(value)
