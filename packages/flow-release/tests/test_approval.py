"""Change classes (SE-56, T-36, T-65) and decisions (SE-12, T-09)."""

from __future__ import annotations

import datetime as dt

import pytest

from papaia_flow_release.approval import (
    BEHAVIOUR,
    CONFIRM,
    COSMETIC,
    EXPRESS_LEVELS,
    NEW,
    Decision,
    Version,
    change_class,
    outcome,
    parameter_hash,
    parse_holidays,
    promotion_slots,
    refusal,
    review_due,
)

BASE: dict[str, object] = {"capabilities": {"a": 1}}
V = Version("sha256:b", BASE, ("tool:x/y:read",))


def test_new_without_active() -> None:
    assert change_class(None, V) == NEW


def test_cosmetic_only_when_behaviour_lock_and_capabilities_equal() -> None:
    assert change_class(V, Version("sha256:b", {"capabilities": {"a": 1}}, V.capabilities)) == (
        COSMETIC
    )


def test_expression_change_with_empty_capability_diff_is_behaviour() -> None:
    # T-65: same capabilities, other behaviour digest.
    assert change_class(V, Version("sha256:c", V.lock, V.capabilities)) == BEHAVIOUR


def test_lock_or_capability_change_is_behaviour() -> None:
    assert change_class(V, Version("sha256:b", {"capabilities": {"a": 2}}, V.capabilities)) == (
        BEHAVIOUR
    )
    assert change_class(V, Version("sha256:b", V.lock, ("tool:x/y:write",))) == BEHAVIOUR


def _refusal(
    person: str, slot: str, *, designated: bool = False, taken: tuple[Decision, ...] = ()
) -> str:
    return refusal(
        slots=("reviewer", "data_owner"),
        authors=("P-author", "P-coauthor"),
        decisions=taken,
        person=person,
        slot=slot,
        designated=designated,
    )


def test_separation_of_duties() -> None:
    # T-09: the author, a co-author in the diff, a service identity without a
    # person and a second account of the same person (same person_id) fail.
    assert _refusal("P-author", "reviewer") == "own_work"
    assert _refusal("P-coauthor", "reviewer") == "own_work"
    assert _refusal("", "reviewer") == "person_required"
    assert _refusal("P-rita", "reviewer") == ""


def test_slots_need_distinct_persons_and_a_designation() -> None:
    first = (Decision("reviewer", "P-rita", "approve"),)
    assert _refusal("P-rita", "data_owner", designated=True, taken=first) == "same_person"
    assert _refusal("P-dora", "reviewer", taken=first) == "slot_taken"
    assert _refusal("P-dora", "data_owner", taken=first) == "not_designated"
    assert _refusal("P-dora", "data_owner", designated=True, taken=first) == ""
    assert _refusal("P-dora", "dpo", designated=True) == "slot_unknown"
    assert _refusal("P-dora", "self") == "slot_unknown"


def test_outcome() -> None:
    slots = ("reviewer", "data_owner")
    one = [Decision("reviewer", "P-rita", "approve")]
    assert outcome(slots, one) == "submitted"
    assert outcome(slots, [*one, Decision("data_owner", "P-dora", "approve")]) == "approved"
    assert outcome(slots, [Decision("reviewer", "P-rita", "reject")]) == "rejected"


def test_parameter_hash_changes_with_the_slots() -> None:
    base = {"deployment_digest": "d", "risk_level": "T", "slots": ["reviewer"]}
    assert parameter_hash(base) != parameter_hash({**base, "slots": ["reviewer", "dpo"]})
    assert parameter_hash(base).startswith("sha256:")


def test_express_path_needs_the_reviewer_only() -> None:
    slots = ("reviewer", "data_owner")
    one = [Decision("reviewer", "P-rita", "approve")]
    assert outcome(slots, one, express=True) == "approved"
    assert outcome(slots, [], express=True) == "submitted"
    late = [*one, Decision("data_owner", "P-dora", "reject")]
    assert outcome(slots, late, express=True) == "rejected"


def test_review_due_counts_working_days() -> None:
    friday = dt.datetime(2026, 11, 20, 10, 0, tzinfo=dt.UTC)
    assert review_due(friday) == dt.datetime(2026, 11, 27, 10, 0, tzinfo=dt.UTC)
    monday = dt.datetime(2026, 11, 16, 9, 30, tzinfo=dt.UTC)
    assert review_due(monday) == dt.datetime(2026, 11, 23, 9, 30, tzinfo=dt.UTC)
    assert "K" not in EXPRESS_LEVELS


def test_review_due_skips_holidays_of_the_installation() -> None:
    # Christmas 2026: Friday 25 and Saturday 26 December (weekend counts out anyway).
    wednesday = dt.datetime(2026, 12, 23, 8, 0, tzinfo=dt.UTC)
    holidays = frozenset({dt.date(2026, 12, 25), dt.date(2026, 12, 26), dt.date(2027, 1, 1)})
    # Without holidays: Thu 24, Fri 25, Mon 28, Tue 29, Wed 30.
    assert review_due(wednesday) == dt.datetime(2026, 12, 30, 8, 0, tzinfo=dt.UTC)
    # With holidays: Thu 24, Mon 28, Tue 29, Wed 30, Thu 31.
    assert review_due(wednesday, holidays=holidays) == dt.datetime(
        2026, 12, 31, 8, 0, tzinfo=dt.UTC
    )


def test_parse_holidays() -> None:
    assert parse_holidays("") == frozenset()
    assert parse_holidays(" 2026-12-25, 2027-01-01 ,") == frozenset(
        {dt.date(2026, 12, 25), dt.date(2027, 1, 1)}
    )
    for bad in ("25.12.2026", "2026-13-01", "christmas"):
        with pytest.raises(ValueError, match="ISO date"):
            parse_holidays(bad)


def test_promotion_slots() -> None:
    # AR-37: a promotion is always a submission; without release slots it is confirmed.
    assert promotion_slots((), "G", "new") == (CONFIRM,)
    assert promotion_slots(("reviewer", "data_owner"), "H", "cosmetic") == (CONFIRM,)
    # ADR 0218: a team workflow without an approval is confirmed like level G.
    assert promotion_slots(("self",), "T", "new") == (CONFIRM,)
    assert promotion_slots(("reviewer",), "T", "new") == ("reviewer",)
    assert promotion_slots(("reviewer", "data_owner"), "H", "behaviour") == (
        "reviewer",
        "data_owner",
    )
    # The confirmation needs no designation, but never by an author.
    common = {"slots": [CONFIRM], "decisions": [], "slot": CONFIRM, "designated": False}
    assert refusal(authors=["P-a"], person="P-b", **common) == ""  # type: ignore[arg-type]
    assert refusal(authors=["P-a"], person="P-a", **common) == "own_work"  # type: ignore[arg-type]


def test_pinned_value_change_is_cosmetic_governed_change_is_behaviour() -> None:
    # Spec change 32: a value that is not governed is adopted, a governed one released.
    pinned = Version("sha256:b", {**BASE, "values": {"r": {"value": "eu"}}}, V.capabilities)
    other = Version("sha256:b", {**BASE, "values": {"r": {"value": "us"}}}, V.capabilities)
    assert change_class(pinned, other) == COSMETIC
    assert change_class(V, other) == COSMETIC  # a lock from before the change
    governed = Version("sha256:b", {**BASE, "governed": {"r": {"value": "us"}}}, V.capabilities)
    assert change_class(pinned, governed) == BEHAVIOUR
