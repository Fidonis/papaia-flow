"""Operating calendar: working time per folder (FA-37, ADR 0077).

A calendar names a time zone, the working intervals of each weekday and the
holidays. ``due(start, duration)`` adds a duration:

* ``bh`` (working hours) counts only time inside the working intervals.
* ``bd`` (working days) first moves a start outside working time to the next
  working start, then goes the given number of working days forward and keeps
  the local time of day. A target day with shorter hours clamps the time to
  its end; a time in a break moves to the next working start.
* every other unit is plain elapsed time.

The arithmetic is in local time of the calendar, so a change of daylight
saving time moves nothing that counts working time.
"""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_INTERVAL = re.compile(r"^([01][0-9]|2[0-3]):([0-5][0-9])-([01][0-9]|2[0-4]):([0-5][0-9])$")
_DURATION = re.compile(r"^([1-9][0-9]*)(ms|s|m|h|d|bh|bd)$")
_PLAIN = {"ms": 0.001, "s": 1, "m": 60, "h": 3600, "d": 86400}
# A calendar with working time has some within any year; this bounds a walk.
_HORIZON_DAYS = 3 * 366
_HOLIDAYS_MAX = 1000


class CalendarError(ValueError):
    """The calendar is not valid."""


def is_business(duration: str) -> bool:
    match = _DURATION.match(duration)
    return match is not None and match.group(2) in ("bh", "bd")


def _minutes(hh: str, mm: str) -> int:
    return int(hh) * 60 + int(mm)


@dataclass(frozen=True)
class Calendar:
    zone: str
    # Working intervals per weekday (0 = Monday) in minutes after midnight.
    week: tuple[tuple[tuple[int, int], ...], ...]
    holidays: frozenset[dt.date] = frozenset()
    tz: ZoneInfo = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        try:
            object.__setattr__(self, "tz", ZoneInfo(self.zone))
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise CalendarError(f"unknown timezone {self.zone!r}") from exc

    # -- building ----------------------------------------------------------------

    @classmethod
    def parse(cls, spec: Mapping[str, Any]) -> Calendar:
        if not isinstance(spec, Mapping):
            raise CalendarError("a calendar is an object")
        unknown = set(spec) - {"timezone", "week", "holidays"}
        if unknown:
            raise CalendarError(f"unknown fields {sorted(unknown)}")
        week_spec = spec.get("week")
        if not isinstance(week_spec, Mapping):
            raise CalendarError("week is an object of weekdays")
        week: list[tuple[tuple[int, int], ...]] = []
        for name in week_spec:
            if name not in DAYS:
                raise CalendarError(f"unknown day {name!r}; use {', '.join(DAYS)}")
        for name in DAYS:
            week.append(cls._intervals(name, week_spec.get(name, [])))
        if not any(week):
            raise CalendarError("the calendar has no working time")
        return cls(str(spec.get("timezone", "")), tuple(week), cls._holidays(spec))

    @staticmethod
    def _intervals(name: str, items: Any) -> tuple[tuple[int, int], ...]:
        if not isinstance(items, list):
            raise CalendarError(f"{name}: a list of intervals HH:MM-HH:MM")
        out = []
        for item in items:
            match = _INTERVAL.match(str(item))
            if match is None:
                raise CalendarError(f"{name}: invalid interval {item!r}")
            start, end = _minutes(*match.group(1, 2)), _minutes(*match.group(3, 4))
            if end > 24 * 60 or start >= end:
                raise CalendarError(f"{name}: invalid interval {item!r}")
            out.append((start, end))
        out.sort()
        for (_, end), (start, _) in zip(out, out[1:], strict=False):
            if start < end:
                raise CalendarError(f"{name}: intervals overlap")
        return tuple(out)

    @staticmethod
    def _holidays(spec: Mapping[str, Any]) -> frozenset[dt.date]:
        items = spec.get("holidays", [])
        if not isinstance(items, list) or len(items) > _HOLIDAYS_MAX:
            raise CalendarError(f"holidays: a list of at most {_HOLIDAYS_MAX} dates")
        out = set()
        for item in items:
            text = str(item)
            try:
                if len(text) != 10:  # noqa: PLR2004 - YYYY-MM-DD
                    raise ValueError(text)
                out.add(dt.date.fromisoformat(text))
            except ValueError as exc:
                raise CalendarError(f"holiday not an ISO date (YYYY-MM-DD): {text!r}") from exc
        return frozenset(out)

    @classmethod
    def default(cls, zone: str, holidays: Iterable[dt.date] = ()) -> Calendar:
        """Monday to Friday 08:00 to 17:00 with the installation's holidays."""
        day = ((8 * 60, 17 * 60),)
        return cls(zone, (day,) * 5 + ((),) * 2, frozenset(holidays))

    def plain(self) -> dict[str, Any]:
        def hhmm(m: int) -> str:
            return f"{m // 60:02d}:{m % 60:02d}"

        return {
            "timezone": self.zone,
            "week": {
                DAYS[i]: [f"{hhmm(a)}-{hhmm(b)}" for a, b in self.week[i]]
                for i in range(7)
                if self.week[i]
            },
            "holidays": sorted(d.isoformat() for d in self.holidays),
        }

    # -- arithmetic --------------------------------------------------------------

    def _spans(self, day: dt.date) -> list[tuple[dt.datetime, dt.datetime]]:
        if day in self.holidays:
            return []
        out = []
        for start, end in self.week[day.weekday()]:
            a = dt.datetime.combine(day, dt.time(start // 60, start % 60), self.tz)
            b = (
                dt.datetime.combine(day + dt.timedelta(days=1), dt.time(0), self.tz)
                if end == 24 * 60
                else dt.datetime.combine(day, dt.time(end // 60, end % 60), self.tz)
            )
            out.append((a, b))
        return out

    def _working_days(self, first: dt.date) -> Iterable[dt.date]:
        for n in range(_HORIZON_DAYS):
            day = first + dt.timedelta(days=n)
            if self._spans(day):
                yield day

    def next_working(self, start: dt.datetime) -> dt.datetime:
        """``start`` if it is working time, else the next working start."""
        local = start.astimezone(self.tz)
        for day in self._working_days(local.date()):
            for a, b in self._spans(day):
                if local < b:
                    return max(local, a)
        raise CalendarError("no working time within three years")

    def _add_hours(self, start: dt.datetime, seconds: float) -> dt.datetime:
        local = start.astimezone(self.tz)
        left = dt.timedelta(seconds=seconds)
        for day in self._working_days(local.date()):
            for a, b in self._spans(day):
                if local >= b:
                    continue
                # Elapsed time in UTC: Python subtracts datetimes of one zone
                # by wall clock, which is wrong across a change of offset.
                begin, end = max(local, a).astimezone(dt.UTC), b.astimezone(dt.UTC)
                if begin + left <= end:
                    return (begin + left).astimezone(self.tz)
                left -= end - begin
        raise CalendarError("no working time within three years")

    def _add_days(self, start: dt.datetime, days: int) -> dt.datetime:
        begin = self.next_working(start)
        clock = begin.time().replace(tzinfo=None)
        walk = iter(self._working_days(begin.date() + dt.timedelta(days=1)))
        target = begin.date()
        for _ in range(days):
            found = next(walk, None)
            if found is None:
                raise CalendarError("no working time within three years")
            target = found
        spans = self._spans(target)
        wanted = dt.datetime.combine(target, clock, self.tz)
        if wanted >= spans[-1][1]:
            return spans[-1][1]
        return self.next_working(wanted)

    def due(self, start: dt.datetime, duration: str) -> dt.datetime:
        match = _DURATION.match(duration)
        if match is None:
            raise CalendarError(f"invalid duration {duration!r}")
        amount, unit = int(match.group(1)), match.group(2)
        if unit == "bh":
            return self._add_hours(start, amount * 3600)
        if unit == "bd":
            return self._add_days(start, amount)
        return start + dt.timedelta(seconds=amount * _PLAIN[unit])


@dataclass(frozen=True)
class Calendars:
    """The calendars of an installation: one per folder, the nearest folder
    above wins, the default covers the rest."""

    default: Calendar
    by_folder: Mapping[str, Calendar] = field(default_factory=dict)

    def for_folder(self, folder: str) -> Calendar:
        parts = [p for p in folder.split("/") if p]
        for i in range(len(parts), 0, -1):
            found = self.by_folder.get("/".join(parts[:i]))
            if found is not None:
                return found
        return self.default
