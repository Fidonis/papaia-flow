"""Decisions on the own version under the four-eyes setting (E-18, Ä-54,
FLO-07-A1/A3; ADR 0151, ADR 0205): the rules without a database.

The setting is the one switch: on (also always under ``kritis``) an author
decides no slot of the own version and a person fills one slot; off, an
author decides every slot the designation allows and one person may fill
several. Neither the data class nor the origin of the version keeps a second
person while the setting is off (ADR 0205)."""

from __future__ import annotations

import pytest

from papaia_flow_release.approval import (
    CONFIRM,
    FOUR_EYES,
    REVIEWER,
    Decision,
    refusal,
    second_person,
    self_review,
)

SLOTS = ("reviewer", "data_owner", "dpo")


def test_only_the_four_eyes_setting_needs_a_second_person() -> None:
    assert second_person(four_eyes=True) == [FOUR_EYES]
    assert second_person(four_eyes=False) == []


@pytest.mark.parametrize("slot", [REVIEWER, "data_owner", "dpo", "works_council", CONFIRM])
def test_four_eyes_off_lets_the_author_decide_every_slot(slot: str) -> None:
    assert self_review(slot=slot, deputy="", needs=second_person(four_eyes=False)) == ""
    # Also as the deputy of the holder of the slot.
    assert self_review(slot=slot, deputy="P-deputy", needs=[]) == ""


def test_four_eyes_on_refuses_the_author_in_every_slot() -> None:
    needs = second_person(four_eyes=True)
    # The reviewer slot in the author's own name: the self review (PK-REVIEW-SELF).
    assert self_review(slot=REVIEWER, deputy="", needs=needs) == "review_self"
    # The designated slots and a deputy stay the own work (SE-12).
    for slot in ("data_owner", "dpo", "works_council", CONFIRM):
        assert self_review(slot=slot, deputy="", needs=needs) == "own_work"
    assert self_review(slot=REVIEWER, deputy="P-deputy", needs=needs) == "own_work"


def _refusal(person: str, slot: str, *, four_eyes: bool, taken: list[Decision]) -> str:
    return refusal(
        slots=SLOTS,
        authors=["P-author"],
        decisions=taken,
        person=person,
        slot=slot,
        designated=True,
        four_eyes=four_eyes,
    )


def test_one_person_fills_several_slots_only_with_four_eyes_off() -> None:
    first = [Decision(REVIEWER, "P-rita", "approve")]
    assert _refusal("P-rita", "data_owner", four_eyes=True, taken=first) == "same_person"
    assert _refusal("P-rita", "data_owner", four_eyes=False, taken=first) == ""


def test_the_author_is_the_own_work_only_with_four_eyes_on() -> None:
    assert _refusal("P-author", REVIEWER, four_eyes=True, taken=[]) == "own_work"
    assert _refusal("P-author", REVIEWER, four_eyes=False, taken=[]) == ""


def test_the_rules_of_the_slot_hold_whatever_the_setting() -> None:
    taken = [Decision(REVIEWER, "P-rita", "approve")]
    for four_eyes in (True, False):
        assert _refusal("P-ben", REVIEWER, four_eyes=four_eyes, taken=taken) == "slot_taken"
        assert _refusal("", REVIEWER, four_eyes=four_eyes, taken=[]) == "person_required"
        assert _refusal("P-ben", "self", four_eyes=four_eyes, taken=[]) == "slot_unknown"
        # A designated slot needs the designation, also for the author.
        assert (
            refusal(
                slots=SLOTS,
                authors=[],
                decisions=[],
                person="P-ben",
                slot="data_owner",
                designated=False,
                four_eyes=four_eyes,
            )
            == "not_designated"
        )
