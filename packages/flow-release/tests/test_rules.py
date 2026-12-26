"""The approval rules of an installation (ADR 0218)."""

from __future__ import annotations

from typing import Any

import pytest

from papaia_flow_release.risk import LEVELS, SLOTS
from papaia_flow_release.rules import (
    BEFORE_USE,
    DEFAULT,
    NONE,
    ApprovalRules,
    RulesError,
    no_approval,
    parse,
)

TEAM_FREE = ApprovalRules(version=3, team=NONE)


def test_without_a_document_every_level_is_as_before() -> None:
    assert parse({}) == DEFAULT
    assert DEFAULT.team == BEFORE_USE
    for level in LEVELS:
        assert not no_approval(
            DEFAULT, level=level, slots=SLOTS[level], untrusted_origin=False, service_account=False
        )


def test_a_team_workflow_goes_live_without_an_approval_when_the_rules_say_so() -> None:
    rules = parse({"tiers": {"T": {"mode": "none"}}}, version=3)
    assert rules == TEAM_FREE
    assert no_approval(
        rules, level="T", slots=("reviewer",), untrusted_origin=False, service_account=False
    )
    assert rules.document() == {"tiers": {"T": {"mode": "none"}}}
    assert parse({"tiers": {"T": {"mode": "before_use"}}}).document() == {}


@pytest.mark.parametrize("level", ["G", "H", "K"])
def test_the_choice_reaches_no_other_level(level: str) -> None:
    assert not no_approval(
        TEAM_FREE, level=level, slots=SLOTS[level], untrusted_origin=False, service_account=False
    )


@pytest.mark.parametrize(
    "facts",
    [
        {"untrusted_origin": True},
        {"service_account": True},
        {"slots": ("reviewer", "works_council")},
        {"slots": ("reviewer", "service_account")},
    ],
)
def test_an_import_a_service_account_and_a_further_slot_keep_the_approval(
    facts: dict[str, Any],
) -> None:
    given = {
        "slots": ("reviewer",),
        "untrusted_origin": False,
        "service_account": False,
        **facts,
    }
    assert not no_approval(TEAM_FREE, level="T", **given)


@pytest.mark.parametrize(
    "document",
    [
        [],
        {"additional": []},
        {"tiers": []},
        {"tiers": {"G": {"mode": "none"}}},
        {"tiers": {"H": {"mode": "none"}}},
        {"tiers": {"H": {"mode": "before_use"}}},
        {"tiers": {"K": {"mode": "none"}}},
        {"tiers": {"T": {"mode": "live_first"}}},
        {"tiers": {"T": {"mode": "none", "days": 5}}},
        {"tiers": {"T": "none"}},
        {"tiers": {"T": {}}},
    ],
)
def test_a_document_that_says_what_flow_cannot_do_is_refused(document: Any) -> None:
    with pytest.raises(RulesError):
        parse(document)
