"""Review of the own version under the four-eyes setting (E-18, Ä-54,
FLO-07-A1/A3, sicherheit §1.4; ADR 0151): the rules without a database."""

from __future__ import annotations

import pytest

from papaia_flow_release.approval import (
    CONFIDENTIAL_WRITE,
    FOUR_EYES,
    REVIEWER,
    UNTRUSTED_ORIGIN,
    second_person,
    self_review,
)

READ = ("tool:demo/find:read",)
WRITE = ("tool:demo/add:write",)


def _needs(
    *,
    four_eyes: bool = False,
    reasons: tuple[str, ...] = (),
    capabilities: tuple[str, ...] = READ,
    untrusted: bool = False,
) -> list[str]:
    return second_person(
        four_eyes=four_eyes, risk_reasons=reasons, capabilities=capabilities, untrusted=untrusted
    )


def test_four_eyes_on_needs_a_second_person() -> None:
    assert _needs(four_eyes=True) == [FOUR_EYES]
    assert _needs(four_eyes=False) == []


@pytest.mark.parametrize("four_eyes", [False, True])
@pytest.mark.parametrize(
    "data_class", ["confidential", "special", "professional_secret", "missing", "odd"]
)
def test_a_confidential_write_needs_a_second_person_whatever_the_setting(
    four_eyes: bool, data_class: str
) -> None:
    reasons = (f"data_class:{data_class}", "effect:write")
    base = [FOUR_EYES] if four_eyes else []
    for capabilities in (
        WRITE,
        ("tool:demo/mail:send",),
        ("connection:crm:write",),
        (*READ, *WRITE),
    ):
        got = _needs(four_eyes=four_eyes, reasons=reasons, capabilities=capabilities)
        assert got == [*base, CONFIDENTIAL_WRITE], capabilities


@pytest.mark.parametrize("data_class", ["employee", "personal", "partner_contact"])
def test_a_write_below_confidential_does_not(data_class: str) -> None:
    # The order of the data classes of SE-50, as for links (ADR 0141).
    assert _needs(reasons=(f"data_class:{data_class}",), capabilities=WRITE) == []
    # public and internal raise no reason of their own (level G of SE-13).
    assert _needs(reasons=("run_as:service",), capabilities=WRITE) == []


def test_reading_confidential_data_alone_does_not() -> None:
    reasons = ("data_class:confidential",)
    assert _needs(reasons=reasons, capabilities=READ) == []
    assert _needs(reasons=reasons, capabilities=("llm:summary:data", "state:counter")) == []


def test_a_draft_of_an_untrusted_bundle_always_needs_a_second_person() -> None:
    # ADR 0114: never activated by one person alone.
    assert _needs(untrusted=True) == [UNTRUSTED_ORIGIN]
    assert _needs(four_eyes=True, untrusted=True) == [FOUR_EYES, UNTRUSTED_ORIGIN]


def test_the_author_reviews_the_own_version_only_in_the_reviewer_slot() -> None:
    assert self_review(slot=REVIEWER, deputy="", needs=[]) == ""
    # While four eyes are on the refusal is the self review (PK-REVIEW-SELF);
    # the kit never uses it while the setting is off.
    for needs in ([FOUR_EYES], [FOUR_EYES, CONFIDENTIAL_WRITE], [FOUR_EYES, UNTRUSTED_ORIGIN]):
        assert self_review(slot=REVIEWER, deputy="", needs=needs) == "review_self"
    # Off, a version that still needs a second person is the own work (SE-12).
    for needs in ([CONFIDENTIAL_WRITE], [UNTRUSTED_ORIGIN]):
        assert self_review(slot=REVIEWER, deputy="", needs=needs) == "own_work"
    # The designated slots are never filled by an author (SE-12), whatever the setting.
    for slot in ("data_owner", "dpo", "works_council", "confirm"):
        assert self_review(slot=slot, deputy="", needs=[]) == "own_work"
    # Nobody reviews an author's own version in their name.
    assert self_review(slot=REVIEWER, deputy="P-deputy", needs=[]) == "own_work"
