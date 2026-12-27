"""Schedule provider: cron with time zone, catch-up, business days (AR-19)."""

from __future__ import annotations

import datetime as dt
from zoneinfo import ZoneInfo

import pytest

from papaia_flow_providers.schedule import Cron, CronError, Schedule, parse_position

UTC = dt.UTC
BERLIN = ZoneInfo("Europe/Berlin")


def utc(  # noqa: PLR0917 - mirrors datetime
    year: int, month: int, day: int, hour: int = 0, minute: int = 0, second: int = 0
) -> dt.datetime:
    return dt.datetime(year, month, day, hour, minute, second, tzinfo=UTC)


def local(s: Schedule, t: dt.datetime) -> str:
    return t.astimezone(s.tz).strftime("%Y-%m-%d %H:%M %Z")


@pytest.mark.parametrize(
    "expr",
    [
        "",
        "* * * *",
        "60 * * * *",
        "* 24 * * *",
        "* * 0 * *",
        "* * * 13 *",
        "* * * * 8",
        "*/0 * * * *",
        "5-1 * * * *",
        "a * * * *",
        "1,,2 * * * *",
        "0 9 L,15 * *",
        "0 9 LW/2 * *",
        "0 9 1-L * *",
    ],
)
def test_invalid_cron_is_rejected(expr: str) -> None:
    with pytest.raises(CronError):
        Cron.parse(expr)


def test_cron_fields() -> None:
    c = Cron.parse("*/15 8-10 * * 1-5")
    assert c.minutes == frozenset({0, 15, 30, 45})
    assert c.hours == frozenset({8, 9, 10})
    assert Cron.parse("0 0 * * 7").weekdays == frozenset({0})  # 7 is Sunday
    assert Cron.parse("0 0 * * sun,MON").weekdays == frozenset({0, 1})
    assert Cron.parse("0 0 1 jan *").months == frozenset({1})
    assert Cron.parse("0 12 1-31/10 * *").days == frozenset({1, 11, 21, 31})


def test_day_of_month_or_day_of_week() -> None:
    # Both restricted: either matches (classic cron rule).
    s = Schedule.from_config({"cron": "0 9 1 * mon", "timezone": "UTC"})
    got = s.between(utc(2026, 6, 1), utc(2026, 6, 16))
    assert [t.day for t in got] == [1, 8, 15]


def test_time_zone_and_spring_forward() -> None:
    # 2026-03-29 02:00 Europe/Berlin does not exist; 02:30 fires once at 03:00.
    s = Schedule.from_config({"cron": "30 2 * * *", "timezone": "Europe/Berlin"})
    got = s.between(utc(2026, 3, 27), utc(2026, 3, 31))
    assert [local(s, t) for t in got] == [
        "2026-03-27 02:30 CET",
        "2026-03-28 02:30 CET",
        "2026-03-29 03:00 CEST",
        "2026-03-30 02:30 CEST",
    ]
    # Several times inside the gap still fire only once.
    many = Schedule.from_config({"cron": "*/20 2 * * *", "timezone": "Europe/Berlin"})
    gap = many.between(utc(2026, 3, 28, 23), utc(2026, 3, 29, 3))
    assert [local(many, t) for t in gap] == ["2026-03-29 03:00 CEST"]


def test_fall_back_fires_on_first_occurrence_only() -> None:
    # 2026-10-25 02:30 Europe/Berlin occurs twice; it fires once, at CEST.
    s = Schedule.from_config({"cron": "30 2 * * *", "timezone": "Europe/Berlin"})
    got = s.between(utc(2026, 10, 24), utc(2026, 10, 26, 12))
    assert [local(s, t) for t in got] == [
        "2026-10-24 02:30 CEST",
        "2026-10-25 02:30 CEST",
        "2026-10-26 02:30 CET",
    ]
    hourly = Schedule.from_config({"cron": "0 * * * *", "timezone": "Europe/Berlin"})
    night = hourly.between(utc(2026, 10, 24, 22, 30), utc(2026, 10, 25, 2, 30))
    # Local 01:00, 02:00 CEST, 02:00 CET would repeat 02:00: only the first fires,
    # 03:00 CET follows (wall-clock semantics).
    assert [local(hourly, t) for t in night] == [
        "2026-10-25 01:00 CEST",
        "2026-10-25 02:00 CEST",
        "2026-10-25 03:00 CET",
    ]


def test_business_days_and_holidays() -> None:
    s = Schedule.from_config(
        {
            "cron": "0 8 * * *",
            "timezone": "Europe/Berlin",
            "business_days_only": True,
            "calendar": {"workdays": [1, 2, 3, 4, 5], "holidays": ["2026-12-24", "2026-12-25"]},
        }
    )
    got = s.between(utc(2026, 12, 21), utc(2026, 12, 29))
    assert [t.astimezone(BERLIN).day for t in got] == [21, 22, 23, 28]
    with pytest.raises(CronError, match="calendar"):
        Schedule.from_config({"cron": "0 8 * * *", "business_days_only": True})


def test_a_calendar_is_read_without_business_days_only_and_fires_every_day() -> None:
    """Flow writes the calendar into every schedule (ADR 0077); without
    business_days_only it is read and checked but changes no due time."""
    s = Schedule.from_config(
        {"cron": "0 8 * * *", "timezone": "Europe/Berlin", "calendar": {"workdays": [1]}}
    )
    assert s.workdays == frozenset({1})
    got = s.between(utc(2026, 12, 21), utc(2026, 12, 24))
    assert [t.astimezone(BERLIN).day for t in got] == [21, 22, 23]
    with pytest.raises(CronError, match="calendar"):
        Schedule.from_config({"cron": "0 8 * * *", "calendar": "every day"})


def _outage(rule: str, **extra: object) -> tuple[list[str], str]:
    s = Schedule.from_config({"cron": "0 * * * *", "timezone": "UTC", "catch_up": rule, **extra})
    # Last handled 06:00; the provider was down until 10:20.
    plan = s.plan(parse_position("2026-06-01T06:00:00+00:00"), utc(2026, 6, 1, 10, 20))
    return [t.strftime("%H:%M") for t in plan.fire], plan.position


@pytest.mark.parametrize(
    ("rule", "fired"),
    [("skip", []), ("latest", ["10:00"]), ("all", ["07:00", "08:00", "09:00", "10:00"])],
)
def test_outage_over_several_due_times(rule: str, fired: list[str]) -> None:
    got, position = _outage(rule)
    assert got == fired
    # The marker is the last due time handled, fired or skipped.
    assert position == "2026-06-01T10:00:00+00:00"


def test_catch_up_all_is_capped() -> None:
    got, position = _outage("all", catch_up_limit=2)
    assert got == ["09:00", "10:00"]
    assert position == "2026-06-01T10:00:00+00:00"


def test_on_time_due_is_fired_under_every_rule() -> None:
    for rule in ("skip", "latest", "all"):
        s = Schedule.from_config({"cron": "0 * * * *", "timezone": "UTC", "catch_up": rule})
        plan = s.plan(parse_position("2026-06-01T09:00:00+00:00"), utc(2026, 6, 1, 10, 0, 30))
        assert [t.hour for t in plan.fire] == [10]
        assert plan.next_due == utc(2026, 6, 1, 11)


def test_first_start_without_marker_fires_nothing_past() -> None:
    s = Schedule.from_config({"cron": "0 * * * *", "timezone": "UTC"})
    plan = s.plan(None, utc(2026, 6, 1, 10, 20))
    assert plan.fire == ()
    assert plan.position == "2026-06-01T10:20:00+00:00"
    assert plan.next_due == utc(2026, 6, 1, 11)


def test_event_ids_are_stable() -> None:
    s = Schedule.from_config({"cron": "0 * * * *", "timezone": "Europe/Berlin"})
    t = utc(2026, 6, 1, 8)
    e1 = s.event("sub-1", "urn:x", t)
    e2 = s.event("sub-1", "urn:x", t.astimezone(BERLIN))
    assert e1 == e2
    assert e1["id"] == "sub-1/2026-06-01T08:00:00Z"
    assert e1["data"] == {"scheduled": "2026-06-01T08:00:00Z", "local": "2026-06-01T10:00:00+02:00"}


def test_config_errors() -> None:
    for bad in (
        {},
        {"cron": "* * * * *", "timezone": "Mars/Base"},
        {"cron": "* * * * *", "catch_up": "maybe"},
        {"cron": "* * * * *", "catch_up_limit": 0},
        {"cron": "* * * * *", "calendar": {"workdays": [9]}, "business_days_only": True},
        {"cron": "* * * * *", "calendar": {"holidays": ["x"]}, "business_days_only": True},
    ):
        with pytest.raises(CronError):
            Schedule.from_config(bad)
    with pytest.raises(CronError):
        parse_position("yesterday")
    with pytest.raises(CronError):
        parse_position("2026-06-01T10:00:00")  # no offset


def test_impossible_schedule_has_no_next_due() -> None:
    s = Schedule.from_config({"cron": "0 0 31 2 *", "timezone": "UTC"})
    assert s.plan(None, utc(2026, 1, 1)).next_due is None


def test_last_day_of_the_month() -> None:
    s = Schedule.from_config({"cron": "0 18 L * *", "timezone": "Europe/Berlin"})
    got = s.between(utc(2027, 1, 1), utc(2028, 3, 1))
    assert [t.astimezone(BERLIN).strftime("%m-%d") for t in got][:3] == ["01-31", "02-28", "03-31"]
    assert local(s, got[-1]) == "2028-02-29 18:00 CET"  # leap year


def test_last_work_day_of_the_month_reads_the_calendar() -> None:
    plain = Schedule.from_config({"cron": "0 9 lw * *", "timezone": "Europe/Berlin"})
    # Without a calendar: Monday to Friday. 31 Jan 2027 is a Sunday.
    assert [local(plain, t) for t in plain.between(utc(2027, 1, 1), utc(2027, 3, 1))] == [
        "2027-01-29 09:00 CET",
        "2027-02-26 09:00 CET",
    ]
    with_holidays = Schedule.from_config(
        {
            "cron": "0 9 LW * *",
            "timezone": "Europe/Berlin",
            "business_days_only": True,
            "calendar": {"workdays": [1, 2, 3, 4, 5], "holidays": ["2026-12-31"]},
        }
    )
    got = with_holidays.between(utc(2026, 12, 1), utc(2027, 1, 1))
    assert [local(with_holidays, t) for t in got] == ["2026-12-30 09:00 CET"]
    # Flow writes the calendar for every schedule: LW reads it also without
    # business_days_only.
    flow_calendar = Schedule.from_config(
        {
            "cron": "0 9 LW * *",
            "timezone": "Europe/Berlin",
            "calendar": {"workdays": [1, 2, 3, 4, 5], "holidays": ["2026-12-31"]},
        }
    )
    got = flow_calendar.between(utc(2026, 12, 1), utc(2027, 1, 1))
    assert [local(flow_calendar, t) for t in got] == ["2026-12-30 09:00 CET"]


def test_last_work_day_and_weekday_either_matches() -> None:
    # As with numbers: a restricted day field and weekday field match either.
    s = Schedule.from_config({"cron": "0 9 LW * mon", "timezone": "UTC"})
    got = s.between(utc(2027, 1, 1), utc(2027, 2, 1))
    assert [t.day for t in got] == [4, 11, 18, 25, 29]


def test_a_month_without_a_work_day_has_no_last_work_day() -> None:
    s = Schedule(
        cron=Cron.parse("0 9 LW * *"),
        tz=ZoneInfo("UTC"),
        workdays=frozenset({1, 2, 3, 4, 5}),
        holidays=frozenset(dt.date(2027, 2, d) for d in range(1, 29)),
    )
    got = s.between(utc(2027, 1, 15), utc(2027, 4, 1))
    assert [t.strftime("%m-%d") for t in got] == ["01-29", "03-31"]


def _hhmm(s: Schedule, got: list[dt.datetime]) -> list[str]:
    return [t.astimezone(s.tz).strftime("%a %H:%M") for t in got]


def test_every_90_minutes_within_working_hours() -> None:
    s = Schedule.from_config(
        {"cron": "0 7-17 * * mon-fri", "timezone": "Europe/Berlin", "every_min": 90}
    )
    # Friday 1 January 2027 and the weekend after it.
    got = s.between(utc(2026, 12, 31, 23), utc(2027, 1, 4, 0))
    assert _hhmm(s, got) == [
        "Fri 07:00",
        "Fri 08:30",
        "Fri 10:00",
        "Fri 11:30",
        "Fri 13:00",
        "Fri 14:30",
        "Fri 16:00",
        "Fri 17:30",
    ]


def test_every_day_starts_afresh_at_the_start_minute() -> None:
    s = Schedule.from_config({"cron": "15 * * * *", "timezone": "UTC", "every_min": 600})
    got = s.between(utc(2027, 1, 1), utc(2027, 1, 3))
    assert [t.strftime("%d %H:%M") for t in got] == [
        "01 00:15",
        "01 10:15",
        "01 20:15",
        "02 00:15",
        "02 10:15",
        "02 20:15",
    ]


def test_every_keeps_wall_clock_time_across_the_clock_change() -> None:
    s = Schedule.from_config({"cron": "0 0-5 * * *", "timezone": "Europe/Berlin", "every_min": 60})
    got = s.between(utc(2027, 3, 27, 22), utc(2027, 3, 28, 12))
    # 02:00 does not exist on 28 March 2027 and fires at the end of the gap.
    assert [local(s, t) for t in got] == [
        "2027-03-28 00:00 CET",
        "2027-03-28 01:00 CET",
        "2027-03-28 03:00 CEST",
        "2027-03-28 04:00 CEST",
        "2027-03-28 05:00 CEST",
    ]


def test_every_honours_business_days_and_last_work_day() -> None:
    s = Schedule.from_config(
        {
            "cron": "0 15-16 LW * *",
            "timezone": "UTC",
            "every_min": 30,
            "calendar": {"workdays": [1, 2, 3, 4, 5], "holidays": []},
        }
    )
    got = s.between(utc(2027, 1, 1), utc(2027, 2, 1))
    assert [t.strftime("%d %H:%M") for t in got] == ["29 15:00", "29 15:30", "29 16:00", "29 16:30"]


@pytest.mark.parametrize(
    ("cron", "every"),
    [
        ("0,30 * * * *", 90),
        ("*/5 * * * *", 90),
        ("0 * * * *", 0),
        ("0 * * * *", 1441),
        ("0 * * * *", "90"),
        ("0 * * * *", True),
    ],
)
def test_wrong_intervals_are_refused(cron: str, every: object) -> None:
    with pytest.raises(CronError):
        Schedule.from_config({"cron": cron, "every_min": every})
