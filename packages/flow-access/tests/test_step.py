"""SE-16: effective rights per step, first denial wins."""

from __future__ import annotations

import dataclasses
import itertools
from typing import Any

import pytest

from papaia_flow_access.codes import STEP_CODES, code
from papaia_flow_access.step import REASONS, StepFacts, evaluate

ALLOW_ALL = StepFacts()

# Field of StepFacts that, when set to its failing value, triggers each reason.
TRIGGER: dict[str, dict[str, Any]] = {
    "killed": {"killed": True},
    "undeclared": {"declared": False},
    "unapproved": {"approved": False},
    "caller_forbidden": {"caller_permitted": False},
    "identity_forbidden": {"identity_permitted": False},
    "author_ceiling": {"within_author_ceiling": False},
    "connection": {"connection_permitted": False},
    "class": {"class_permitted": False},
    "taint": {"taint_permitted": False},
    "constraint": {"constraints_met": False},
    "change_window": {"in_change_window": False},
    "rate_limited": {"under_rate_limit": False},
}


def test_reason_order_is_the_order_of_se_16() -> None:
    assert REASONS == (
        "killed",
        "undeclared",
        "unapproved",
        "caller_forbidden",
        "identity_forbidden",
        "author_ceiling",
        "connection",
        "class",
        "taint",
        "constraint",
        "change_window",
        "rate_limited",
    )
    assert set(TRIGGER) == set(REASONS)


def test_everything_permitted_allows() -> None:
    decision = evaluate(ALLOW_ALL)
    assert decision.allowed
    assert decision.reason == "allowed"


@pytest.mark.parametrize("reason", REASONS)
def test_each_reason_alone(reason: str) -> None:
    decision = evaluate(dataclasses.replace(ALLOW_ALL, **TRIGGER[reason]))
    assert not decision.allowed
    assert decision.reason == reason


def test_first_denial_wins_for_every_combination() -> None:
    for size in range(2, len(REASONS) + 1):
        for combo in itertools.combinations(REASONS, size):
            changes: dict[str, Any] = {}
            for reason in combo:
                changes.update(TRIGGER[reason])
            decision = evaluate(dataclasses.replace(ALLOW_ALL, **changes))
            assert decision.reason == combo[0], combo


def test_obligations_pass_through_only_when_allowed() -> None:
    facts = dataclasses.replace(ALLOW_ALL, obligations=frozenset({"access_log"}))
    assert evaluate(facts).obligations == frozenset({"access_log"})
    denied = dataclasses.replace(facts, killed=True)
    assert evaluate(denied).obligations == frozenset()


def test_unchecked_connection_does_not_deny() -> None:
    assert evaluate(dataclasses.replace(ALLOW_ALL, connection_permitted=None)).allowed


def test_every_reason_has_an_error_code() -> None:
    assert set(STEP_CODES) == set(REASONS)
    assert {code(r) for r in REASONS} == set(STEP_CODES.values())
