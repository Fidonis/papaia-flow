"""The approval rules of an installation (ADR 0218)."""

from __future__ import annotations

from typing import Any

import pytest

from papaia_flow_release.risk import LEVELS, SLOTS
from papaia_flow_release.rules import (
    BEFORE_USE,
    DEFAULT,
    NONE,
    Alternative,
    ApprovalRules,
    Entry,
    RulesError,
    entry_of,
    entry_slots,
    no_approval,
    parse,
    rows,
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


ANNA = {"kind": "person", "id": "P-anna"}
LEADS = {"kind": "group", "id": "/company/leads"}
OWNER = {"kind": "role", "id": "data_owner"}
NAMED = {
    "tiers": {
        "H": {"mode": "before_use", "entries": [{"alternatives": [ANNA, LEADS]}]},
        "T": {
            "mode": "before_use",
            "entries": [{"alternatives": [LEADS]}, {"alternatives": [OWNER]}],
        },
    }
}


def test_entries_are_kept_per_level_and_written_back_as_they_were_given() -> None:
    rules = parse(NAMED, version=4)
    assert rules.of("H") == (
        Entry((Alternative("person", "P-anna"), Alternative("group", "/company/leads"))),
    )
    assert len(rules.of("T")) == 2  # noqa: PLR2004
    assert rules.of("K") == () == rules.of("G")
    assert rules.document() == NAMED
    assert parse(rules.document(), version=4) == rules
    shown = {row["level"]: row for row in rows(rules)}
    assert shown["H"]["entries"] == [{"alternatives": [ANNA, LEADS]}]
    assert [shown[level]["entries_allowed"] for level in "GTHK"] == [False, True, True, False]
    assert shown["K"]["entries"] == []


def test_an_entry_names_a_person_a_group_by_its_path_and_a_role() -> None:
    entry = parse(NAMED).of("H")[0]
    assert entry.names(person="P-anna", groups=(), roles=())
    assert entry.names(person="P-ben", groups=("/company/leads",), roles=())
    assert not entry.names(person="P-ben", groups=("/other/leads", "leads"), roles=())
    assert not entry.names(person="", groups=(), roles=("reviewer", "data_owner"))
    by_role = parse(NAMED).of("T")[1]
    assert by_role.names(person="P-ben", groups=(), roles=("data_owner",))
    assert not by_role.names(person="P-ben", groups=(), roles=("reviewer",))


def test_the_entries_take_the_place_of_the_reviewer_slot_only() -> None:
    rules = parse(NAMED)
    assert entry_slots(("reviewer",), rules.of("T")) == ["entry:1", "entry:2"]
    assert entry_slots(("reviewer", "data_owner", "works_council"), rules.of("H")) == [
        "entry:1",
        "data_owner",
        "works_council",
    ]
    assert entry_slots(("reviewer", "data_owner"), ()) == ["reviewer", "data_owner"]
    assert entry_slots(("self",), rules.of("T")) == ["self"]
    assert entry_slots(("confirm",), rules.of("T")) == ["confirm"]


def test_a_slot_finds_its_entry_in_what_was_frozen_with_the_version() -> None:
    frozen = NAMED["tiers"]["T"]["entries"]
    first, second = entry_of("entry:1", frozen), entry_of("entry:2", frozen)
    assert first is not None and second is not None
    assert first.alternatives == (Alternative("group", "/company/leads"),)
    assert second.alternatives == (Alternative("role", "data_owner"),)
    for slot in ("entry:0", "entry:3", "entry:-1", "entry:x", "entry:", "reviewer", "entry:1 "):
        assert entry_of(slot, frozen) is None, slot
    assert entry_of("entry:1", None) is None
    assert entry_of("entry:1", [{"alternatives": []}]) is None


@pytest.mark.parametrize(
    "tier",
    [
        {"mode": "none", "entries": [{"alternatives": [ANNA]}]},
        {"mode": "before_use", "entries": []},
        {"mode": "before_use", "entries": [{"alternatives": [ANNA]}] * 3},
        {"mode": "before_use", "entries": [{"alternatives": []}]},
        {"mode": "before_use", "entries": [{"alternatives": [ANNA, ANNA]}]},
        {"mode": "before_use", "entries": [{"alternatives": [ANNA], "label": "x"}]},
        {"mode": "before_use", "entries": [{"alternatives": [{"kind": "team", "id": "a"}]}]},
        {"mode": "before_use", "entries": [{"alternatives": [{"kind": "role", "id": "admin"}]}]},
        {"mode": "before_use", "entries": [{"alternatives": [{"kind": "group", "id": "leads"}]}]},
        {"mode": "before_use", "entries": [{"alternatives": [{"kind": "person", "id": " "}]}]},
        {"mode": "before_use", "entries": [{"alternatives": [{"kind": "person", "id": 7}]}]},
        {"mode": "before_use", "entries": [{"alternatives": [{"kind": "person"}]}]},
        {
            "mode": "before_use",
            "entries": [{"alternatives": [{"kind": "person", "id": "x" * 256}]}],
        },
        {"entries": [{"alternatives": [ANNA]}]},
    ],
)
def test_entries_no_installation_can_follow_are_refused(tier: Any) -> None:
    with pytest.raises(RulesError):
        parse({"tiers": {"T": tier}})


def test_fixed_levels_take_no_entries() -> None:
    for level in ("G", "K"):
        with pytest.raises(RulesError):
            parse({"tiers": {level: {"mode": "before_use", "entries": [{"alternatives": [ANNA]}]}}})
    with pytest.raises(RulesError):
        parse({"tiers": {"H": {"mode": "none"}}})


def test_no_approval_and_entries_of_another_level_do_not_meet() -> None:
    rules = parse(
        {
            "tiers": {
                "T": {"mode": "none"},
                "H": {"mode": "before_use", "entries": [{"alternatives": [ANNA]}]},
            }
        }
    )
    assert rules.team == NONE
    assert rules.of("T") == ()
    assert rules.document()["tiers"]["T"] == {"mode": "none"}
