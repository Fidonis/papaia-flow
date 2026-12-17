"""The one person rule of every approval (ADR 0186, Fidonis/papaia#808):
off lets the person who asked approve, flagged ``selbstfreigabe``; on, and
always under ``kritis``, needs a second person. No database."""

from __future__ import annotations

import pytest
from papaia_kit.catalog import SELF_APPROVAL_FLAG

from papaia_flow_services.four_eyes import PersonRule, Setting, person_rule


def _on(*, kritis: bool, catalog: bool) -> bool:
    return Setting(kritis=kritis, catalog=lambda: catalog).on()


@pytest.mark.parametrize(
    ("kritis", "catalog", "allowed"),
    [(False, False, True), (False, True, False), (True, False, False), (True, True, False)],
)
def test_the_person_who_asked_follows_the_setting(
    kritis: bool, catalog: bool, allowed: bool
) -> None:
    rule = person_rule(_on(kritis=kritis, catalog=catalog), earlier=["P-anna"], approver="P-anna")
    assert rule == PersonRule(allowed=allowed, self_approval=allowed)
    assert rule.detail() == {SELF_APPROVAL_FLAG: allowed}


@pytest.mark.parametrize("on", [False, True])
def test_another_person_is_no_self_approval(on: bool) -> None:
    rule = person_rule(on, earlier=["P-anna", None], approver="P-ben")
    assert rule == PersonRule(allowed=True, self_approval=False)
    assert rule.detail() == {SELF_APPROVAL_FLAG: False}


@pytest.mark.parametrize("on", [False, True])
def test_every_earlier_person_counts_and_no_person_is_refused(on: bool) -> None:
    # The person who suspended a link counts like the proposer.
    assert person_rule(on, earlier=["P-anna", "P-sus"], approver="P-sus").allowed is not on
    assert person_rule(on, earlier=["P-anna"], approver="").allowed is False


def test_the_flag_is_the_kit_flag() -> None:
    assert SELF_APPROVAL_FLAG == "selbstfreigabe"
