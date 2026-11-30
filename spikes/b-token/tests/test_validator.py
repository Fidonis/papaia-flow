"""T-74 (validator part): a too long caller section gets a hint at submission."""

from __future__ import annotations

from spike_b.validator import Step, caller_section_hints


def test_short_caller_section_then_service_has_no_hint() -> None:
    steps = [Step("read", "caller", 60), Step("write", "service", 600), Step("mail", "service", 60)]
    assert caller_section_hints(steps) == []


def test_three_caller_steps_beyond_usual_lifetime_get_a_hint() -> None:
    steps = [Step("a", "caller", 120), Step("b", "caller", 120), Step("c", "caller", 120)]
    hints = caller_section_hints(steps)
    assert len(hints) == 1
    assert hints[0].startswith("hint:")


def test_section_beyond_p05_is_an_error() -> None:
    steps = [Step("a", "caller", 400), Step("b", "caller", 400)]
    assert caller_section_hints(steps)[0].startswith("error:")


def test_waiting_caller_step_is_an_error() -> None:
    hints = caller_section_hints([Step("wait", "caller", 10, waits=True)])
    assert any("waits" in h for h in hints)


def test_two_sections_are_checked_separately() -> None:
    steps = [
        Step("a", "caller", 200),
        Step("s", "service", 10),
        Step("b", "caller", 200),
    ]
    assert caller_section_hints(steps) == []
