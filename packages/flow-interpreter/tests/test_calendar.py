"""Operating calendar: working time per folder (FA-37, ADR 0077)."""

from __future__ import annotations

import datetime as dt
from zoneinfo import ZoneInfo

import pytest

from papaia_flow_interpreter.calendar import Calendar, CalendarError, Calendars, is_business

BERLIN = ZoneInfo("Europe/Berlin")
# Friday 2026-12-18, the Monday after is set as a holiday below.
SPEC = {
    "timezone": "Europe/Berlin",
    "week": {d: ["08:00-12:00", "13:00-17:00"] for d in ("mon", "tue", "wed", "thu", "fri")},
    "holidays": ["2026-12-21"],
}


def at(day: int, hour: int, minute: int = 0) -> dt.datetime:
    return dt.datetime(2026, 12, day, hour, minute, tzinfo=BERLIN)


@pytest.fixture
def cal() -> Calendar:
    return Calendar.parse(SPEC)


def test_working_hours_skip_breaks_weekends_and_holidays(cal: Calendar) -> None:
    # Friday 16:00 + 2 working hours: one hour on Friday, Monday is a holiday,
    # so the second hour ends Tuesday 09:00.
    assert cal.due(at(18, 16), "2bh") == at(22, 9)
    # The lunch break does not count.
    assert cal.due(at(17, 11), "2bh") == at(17, 14)
    # A start outside working time counts from the next working start.
    assert cal.due(at(19, 10), "1bh") == at(22, 9)
    assert cal.due(at(17, 6), "1bh") == at(17, 9)


def test_working_days_keep_the_time_of_day(cal: Calendar) -> None:
    # Friday 15:00 + 1 working day: Monday is a holiday, so Tuesday 15:00.
    assert cal.due(at(18, 15), "1bd") == at(22, 15)
    assert cal.due(at(17, 10), "1bd") == at(18, 10)
    # Saturday counts from Tuesday 08:00 (Monday is a holiday).
    assert cal.due(at(19, 10), "1bd") == at(23, 8)
    # After working time it counts from the next working start: one full
    # working day (Friday), Monday is a holiday.
    assert cal.due(at(17, 18), "1bd") == at(22, 8)


def test_a_shorter_target_day_is_clamped_to_its_end() -> None:
    cal = Calendar.parse(
        {
            "timezone": "Europe/Berlin",
            "week": {"thu": ["08:00-17:00"], "fri": ["08:00-12:00"]},
        }
    )
    assert cal.due(at(17, 15), "1bd") == at(18, 12)


def test_plain_durations_ignore_the_calendar(cal: Calendar) -> None:
    assert cal.due(at(18, 16), "3h") == at(18, 19)
    assert cal.due(at(18, 16), "2d") == at(20, 16)
    assert not is_business("2d")
    assert is_business("2bd")
    assert is_business("3bh")


def test_daylight_saving_change_is_working_time_not_wall_time() -> None:
    cal = Calendar.parse({**SPEC, "holidays": []})
    # Sunday 2027-03-28 the clocks move forward; Friday 16:00 + 2bh ends
    # Monday 09:00 local time, whatever the offset.
    friday = dt.datetime(2027, 3, 26, 16, tzinfo=BERLIN)
    assert cal.due(friday, "2bh") == dt.datetime(2027, 3, 29, 9, tzinfo=BERLIN)


def test_an_interval_across_the_change_counts_elapsed_hours() -> None:
    # Night shift over the change to summer time: 00:00-06:00 local are five
    # elapsed hours on 2027-03-28.
    cal = Calendar.parse({"timezone": "Europe/Berlin", "week": {"sun": ["00:00-06:00"]}})
    start = dt.datetime(2027, 3, 28, 0, tzinfo=BERLIN)
    assert cal.due(start, "5bh") == dt.datetime(2027, 3, 28, 6, tzinfo=BERLIN)


@pytest.mark.parametrize(
    ("spec", "match"),
    [
        ({**SPEC, "timezone": "Mars/Base"}, "timezone"),
        ({**SPEC, "week": {}}, "working time"),
        ({**SPEC, "week": {"mon": ["17:00-08:00"]}}, "interval"),
        ({**SPEC, "week": {"mon": ["08:00-12:00", "11:00-13:00"]}}, "overlap"),
        ({**SPEC, "week": {"sun2": ["08:00-12:00"]}}, "day"),
        ({**SPEC, "holidays": ["21.12.2026"]}, "holiday"),
        ({**SPEC, "extra": 1}, "unknown"),
    ],
)
def test_invalid_calendars_are_refused(spec: dict[str, object], match: str) -> None:
    with pytest.raises(CalendarError, match=match):
        Calendar.parse(spec)


def test_nearest_folder_wins_and_the_default_covers_the_rest(cal: Calendar) -> None:
    eu = Calendar.parse({**SPEC, "holidays": []})
    book = Calendars(default=cal, by_folder={"ops/eu": eu})
    assert book.for_folder("ops/eu/de") is eu
    assert book.for_folder("ops/us") is cal
    assert book.for_folder("") is cal


def test_default_calendar_is_monday_to_friday() -> None:
    cal = Calendar.default("Europe/Berlin", frozenset({dt.date(2026, 12, 21)}))
    assert cal.due(at(18, 15), "1bd") == at(22, 15)
    assert cal.plain()["week"]["mon"] == ["08:00-17:00"]
    assert "sat" not in cal.plain()["week"]
