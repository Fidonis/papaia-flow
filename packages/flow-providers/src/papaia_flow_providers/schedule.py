"""Shipped trigger provider ``schedule`` (AR-19, delivery mode ``stream``).

The provider computes the due times itself and delivers at the due time, not
in a poll interval. The event ``id`` is ``<subscription>/<due time in UTC>``;
the position marker is the last due time handled, so a restart catches up
from there.

Semantics (ADR 0032):

* Cron with five fields (minute, hour, day of month, month, day of week) in
  the time zone of the subscription. If day of month and day of week are both
  restricted, a day matches when either matches.
* Wall-clock time: a local time that does not exist (spring forward) fires
  once, at the first instant after the gap; a local time that occurs twice
  (fall back) fires once, on its first occurrence.
* Catch-up after an outage: a due time later than ``grace_s`` is missed.
  ``skip`` fires none of the missed, ``latest`` the last one, ``all`` all of
  them up to ``catch_up_limit`` (the latest ones). A due time on time always
  fires. The marker moves past skipped due times as well.
* ``business_days_only``: only on the work days of the operating calendar and
  not on its holidays (local date). The calendar is part of the subscription
  configuration; Flow fills it from the operating calendar.
* Day of month ``L``: the last day of the month; ``LW``: the last work day
  of the month by the operating calendar (its work days, not a holiday),
  Monday to Friday without a calendar (ADR 0208). Either stands alone in
  the field.
* ``every_min``: an interval (ADR 0206). The cron then gives the window: on
  each matching day the schedule starts at the first matching hour, at the
  one minute of the minute field, and repeats every ``every_min`` minutes
  while the hour still matches. Each day starts afresh.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
import re
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from papaia_flow_providers.form_texts import with_texts
from papaia_flow_sdk import StaleLeaseError

log = logging.getLogger(__name__)

UTC = dt.UTC
CATCH_UP_RULES = ("skip", "latest", "all")
DEFAULT_GRACE_S = 60.0
DEFAULT_CATCH_UP_LIMIT = 100
# Longest gap between two due times of a valid expression: 29 February of a
# leap year can be eight years apart (2096 -> 2104).
HORIZON_DAYS = 8 * 366 + 1
EVERY_MIN_MAX = 24 * 60
EVENT_TYPE = "papaia.flow.schedule.due.v1"

_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
_DAYS = ("sun", "mon", "tue", "wed", "thu", "fri", "sat")
_NAMES = {
    "month": {m: i + 1 for i, m in enumerate(_MONTHS)},
    "dow": {d: i for i, d in enumerate(_DAYS)},
}
_FIELD = re.compile(r"^(\*|[0-9a-z]+(?:-[0-9a-z]+)?)(?:/([0-9]+))?$")


class CronError(ValueError):
    """Invalid schedule configuration."""


def _value(text: str, names: dict[str, int] | None) -> int:
    if text.isdigit():
        return int(text)
    if names and text in names:
        return names[text]
    raise CronError(f"invalid value {text!r}")


def _field(text: str, lo: int, hi: int, names: dict[str, int] | None = None) -> frozenset[int]:
    out: set[int] = set()
    for part in text.lower().split(","):
        m = _FIELD.match(part)
        if not m:
            raise CronError(f"invalid field {text!r}")
        base, step_text = m.group(1), m.group(2)
        step = int(step_text) if step_text else 1
        if step < 1:
            raise CronError(f"invalid step in {text!r}")
        if base == "*":
            start, end = lo, hi
        elif "-" in base:
            a, b = base.split("-", 1)
            start, end = _value(a, names), _value(b, names)
        else:
            start = _value(base, names)
            end = hi if step_text else start
        if not (lo <= start <= hi and lo <= end <= hi) or start > end:
            raise CronError(f"value out of range in {text!r}")
        out.update(range(start, end + 1, step))
    return frozenset(out)


@dataclass(frozen=True)
class Cron:
    minutes: frozenset[int]
    hours: frozenset[int]
    days: frozenset[int]
    months: frozenset[int]
    weekdays: frozenset[int]  # 0 = Sunday
    days_restricted: bool
    weekdays_restricted: bool
    last: str | None = None  # "L" or "LW" in the day field (ADR 0208)

    @classmethod
    def parse(cls, expr: str) -> Cron:
        parts = expr.split()
        if len(parts) != 5:  # noqa: PLR2004 - five cron fields
            raise CronError("cron needs five fields: minute hour day month weekday")
        weekdays = _field(parts[4], 0, 7, _NAMES["dow"])
        last = parts[2].upper() if parts[2].upper() in ("L", "LW") else None
        return cls(
            minutes=_field(parts[0], 0, 59),
            hours=_field(parts[1], 0, 23),
            days=frozenset() if last else _field(parts[2], 1, 31),
            months=_field(parts[3], 1, 12, _NAMES["month"]),
            weekdays=frozenset(d % 7 for d in weekdays),
            days_restricted=parts[2] != "*",
            weekdays_restricted=parts[4] != "*",
            last=last,
        )

    def matches_day(self, day: dt.date, last_day: dt.date | None = None) -> bool:
        """``last_day``: the day ``L`` or ``LW`` stands for in this month."""
        if day.month not in self.months:
            return False
        dom = day == last_day if self.last else day.day in self.days
        dow = (day.isoweekday() % 7) in self.weekdays
        if self.days_restricted and self.weekdays_restricted:
            return dom or dow
        return dom and dow


@dataclass(frozen=True)
class Plan:
    """What to do now: due times to fire, the new marker, the next wake-up."""

    fire: tuple[dt.datetime, ...]
    position: str
    next_due: dt.datetime | None


def _every(config: dict[str, Any]) -> int | None:
    value = config.get("every_min")
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or not 0 < value <= EVERY_MIN_MAX:
        raise CronError(f"every_min is a whole number of minutes from 1 to {EVERY_MIN_MAX}")
    return value


def iso(t: dt.datetime) -> str:
    return t.astimezone(UTC).isoformat()


def parse_position(text: str) -> dt.datetime:
    try:
        t = dt.datetime.fromisoformat(text)
    except ValueError as exc:
        raise CronError(f"invalid position {text!r}") from exc
    if t.tzinfo is None:
        raise CronError("position needs a UTC offset")
    return t.astimezone(UTC)


@dataclass(frozen=True)
class Schedule:
    cron: Cron
    tz: ZoneInfo
    catch_up: str = "skip"
    catch_up_limit: int = DEFAULT_CATCH_UP_LIMIT
    grace_s: float = DEFAULT_GRACE_S
    business_days_only: bool = False
    workdays: frozenset[int] = frozenset({1, 2, 3, 4, 5})  # ISO weekday
    holidays: frozenset[dt.date] = frozenset()
    every_min: int | None = None  # ADR 0206

    @classmethod
    def from_config(cls, config: dict[str, Any]) -> Schedule:
        if not isinstance(config.get("cron"), str):
            raise CronError("cron is required")
        try:
            tz = ZoneInfo(str(config.get("timezone", "UTC")))
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise CronError(f"unknown time zone {config.get('timezone')!r}") from exc
        catch_up = str(config.get("catch_up", "skip"))
        if catch_up not in CATCH_UP_RULES:
            raise CronError(f"catch_up must be one of {CATCH_UP_RULES}")
        limit = int(config.get("catch_up_limit", DEFAULT_CATCH_UP_LIMIT))
        if limit < 1:
            raise CronError("catch_up_limit must be at least 1")
        business = bool(config.get("business_days_only", False))
        workdays: frozenset[int] = frozenset({1, 2, 3, 4, 5})
        holidays: frozenset[dt.date] = frozenset()
        calendar = config.get("calendar")
        if business and not isinstance(calendar, dict):
            raise CronError("business_days_only needs the operating calendar")
        if calendar is not None:
            if not isinstance(calendar, dict):
                raise CronError("calendar is an object of workdays and holidays")
            workdays = frozenset(int(d) for d in calendar.get("workdays", [1, 2, 3, 4, 5]))
            if not workdays <= set(range(1, 8)):
                raise CronError("calendar workdays are ISO weekdays 1-7")
            try:
                holidays = frozenset(dt.date.fromisoformat(d) for d in calendar.get("holidays", []))
            except (TypeError, ValueError) as exc:
                raise CronError("calendar holidays are ISO dates") from exc
        every = _every(config)
        cron = Cron.parse(config["cron"])
        if every is not None and len(cron.minutes) != 1:
            raise CronError("with every_min the minute field is one start minute")
        return cls(
            cron=cron,
            tz=tz,
            catch_up=catch_up,
            catch_up_limit=limit,
            grace_s=float(config.get("grace_s", DEFAULT_GRACE_S)),
            business_days_only=business,
            workdays=workdays,
            holidays=holidays,
            every_min=every,
        )

    # -- due times --------------------------------------------------------------

    def _workday(self, day: dt.date) -> bool:
        return day.isoweekday() in self.workdays and day not in self.holidays

    def _last_day(self, day: dt.date) -> dt.date | None:
        """The day ``L`` or ``LW`` stands for in the month of ``day``."""
        if self.cron.last is None:
            return None
        nxt = (day.replace(day=1) + dt.timedelta(days=32)).replace(day=1)
        last = nxt - dt.timedelta(days=1)
        if self.cron.last == "LW":
            while last.month == day.month and not self._workday(last):
                last -= dt.timedelta(days=1)
            if last.month != day.month:
                return None  # a month without a work day
        return last

    def _day_ok(self, day: dt.date) -> bool:
        if not self.cron.matches_day(day, self._last_day(day)):
            return False
        if self.business_days_only:
            return self._workday(day)
        return True

    def _resolve(self, naive: dt.datetime) -> dt.datetime:
        """Wall-clock time to an instant: first occurrence, or the end of a gap."""
        first = naive.replace(tzinfo=self.tz, fold=0)
        instant = first.astimezone(UTC)
        if instant.astimezone(self.tz).replace(tzinfo=None) == naive:
            return instant
        # Nonexistent: the transition lies between the two readings.
        lo = naive.replace(tzinfo=self.tz, fold=1).astimezone(UTC)
        hi = instant
        after = hi.astimezone(self.tz).utcoffset()
        while (hi - lo) > dt.timedelta(seconds=1):
            mid = lo + (hi - lo) / 2
            if mid.astimezone(self.tz).utcoffset() == after:
                hi = mid
            else:
                lo = mid
        return hi.replace(microsecond=0)

    def _times(self, day: dt.date) -> list[dt.datetime]:
        """Local wall-clock times of ``day``: the cron's hours and minutes, or
        with ``every_min`` the steps from the first hour while the hour
        matches (ADR 0206)."""
        if self.every_min is None:
            return [
                dt.datetime.combine(day, dt.time(h, m))
                for h in self.cron.hours
                for m in self.cron.minutes
            ]
        if not self.cron.hours:
            return []
        out: list[dt.datetime] = []
        t = dt.datetime.combine(day, dt.time(min(self.cron.hours), min(self.cron.minutes)))
        step = dt.timedelta(minutes=self.every_min)
        while t.date() == day:
            if t.hour in self.cron.hours:
                out.append(t)
            t += step
        return out

    def _days(self, start: dt.date) -> Iterator[list[dt.datetime]]:
        for n in range(HORIZON_DAYS):
            day = start + dt.timedelta(days=n)
            if not self._day_ok(day):
                yield []
                continue
            yield sorted({self._resolve(t) for t in self._times(day)})

    def _after(self, after: dt.datetime) -> Iterator[dt.datetime]:
        """Due times strictly after ``after``, in order."""
        start = after.astimezone(self.tz).date() - dt.timedelta(days=1)
        last = after
        for instants in self._days(start):
            for t in instants:
                if t > last:
                    last = t
                    yield t

    def between(self, after: dt.datetime, until: dt.datetime) -> list[dt.datetime]:
        """Due times ``t`` with ``after < t <= until``."""
        out: list[dt.datetime] = []
        for t in self._after(after):
            if t > until:
                break
            out.append(t)
        return out

    def next_due(self, after: dt.datetime) -> dt.datetime | None:
        return next(self._after(after), None)

    def plan(self, position: dt.datetime | None, now: dt.datetime) -> Plan:
        if position is None:
            return Plan((), iso(now), self.next_due(now))
        due = self.between(position, now)
        grace = dt.timedelta(seconds=self.grace_s)
        on_time = [t for t in due if now - t <= grace]
        missed = [t for t in due if now - t > grace]
        if self.catch_up == "all":
            chosen = missed[-self.catch_up_limit :]
        elif self.catch_up == "latest":
            chosen = missed[-1:]
        else:
            chosen = []
        marker = iso(due[-1]) if due else iso(position)
        return Plan(tuple(chosen + on_time), marker, self.next_due(max(now, position)))

    def event(self, subscription: str, source: str, due: dt.datetime) -> dict[str, Any]:
        at = due.astimezone(UTC)
        stamp = at.strftime("%Y-%m-%dT%H:%M:%SZ")
        return {
            "specversion": "1.0",
            "id": f"{subscription}/{stamp}",
            "source": source,
            "type": EVENT_TYPE,
            "time": stamp,
            "data": {"scheduled": stamp, "local": at.astimezone(self.tz).isoformat()},
        }


# -- provider ------------------------------------------------------------------

MANIFEST: dict[str, Any] = {
    "apiVersion": "provider.flow.papaia/v1alpha",
    "kind": "Provider",
    "metadata": {
        "name": "schedule",
        "vendor": "fidonis",
        "version": "0.1.0",
        "license": "MIT",
        "contract": "v1alpha",
    },
    "spec": {
        "endpoint": {"base_path": "/v1", "auth": ["mtls"]},
        "triggers": [
            {
                "name": "cron",
                "version": 1,
                "title": {"en": "Schedule", "de": "Zeitplan"},
                "delivery": "stream",
                "guarantee": "at_least_once",
                "replay": "source",
                "ordering": "none",
                "instances": "single",
                "config_schema": {
                    "type": "object",
                    "required": ["cron"],
                    "properties": {
                        "cron": {"type": "string"},
                        "timezone": {"type": "string"},
                        "catch_up": {"enum": list(CATCH_UP_RULES)},
                        "catch_up_limit": {"type": "integer", "minimum": 1},
                        "every_min": {"type": "integer", "minimum": 1, "maximum": EVERY_MIN_MAX},
                        "grace_s": {"type": "number", "minimum": 0},
                        "business_days_only": {"type": "boolean"},
                        "calendar": {
                            "type": "object",
                            "properties": {
                                "workdays": {"type": "array", "items": {"type": "integer"}},
                                "holidays": {"type": "array", "items": {"type": "string"}},
                            },
                        },
                    },
                },
                "events": [
                    {
                        "type": EVENT_TYPE,
                        "envelope": ["time"],
                        "data_schema": {
                            "type": "object",
                            "required": ["scheduled", "local"],
                            "properties": {
                                "scheduled": {"type": "string"},
                                "local": {"type": "string"},
                            },
                        },
                    }
                ],
                "trust": "untrusted",
                "data_class_hint": "public",
            }
        ],
    },
}
MANIFEST = with_texts(MANIFEST)


class ScheduleRunner:
    """Stream bridge of the schedule provider: one instance, all its leases.

    ``tick`` delivers what is due for every leased subscription and returns
    the seconds until the next due time; ``run`` repeats it with the heartbeat
    long poll in between (ADR 0008).
    """

    def __init__(
        self,
        client: Any,
        clock: Any = None,
        max_wait_s: float = 12.0,
    ) -> None:
        self.client = client
        self.clock = clock or (lambda: dt.datetime.now(UTC))
        self.max_wait_s = max_wait_s
        self.revision: str | None = None
        self.subscriptions: list[dict[str, Any]] = []
        self.errors: dict[str, str] = {}

    async def heartbeat(self, wait_s: float = 0.0) -> None:
        listing = await self.client.subscriptions(wait_s=wait_s, revision=self.revision)
        self.revision = listing["revision"]
        self.subscriptions = listing["subscriptions"]

    async def tick(self) -> float:
        now = self.clock()
        waits = [self.max_wait_s]
        for sub in self.subscriptions:
            try:
                schedule = Schedule.from_config(sub["config"])
                position = parse_position(sub["position"]) if sub.get("position") else None
            except CronError as exc:
                if self.errors.get(sub["id"]) != str(exc):
                    log.warning("schedule %s is not served: %s", sub["id"], exc)
                self.errors[sub["id"]] = str(exc)
                continue
            plan = schedule.plan(position, now)
            if plan.fire or plan.position != sub.get("position"):
                events = [schedule.event(sub["id"], sub["source"], t) for t in plan.fire]
                try:
                    await self.client.deliver_all(sub["id"], sub["epoch"], events, plan.position)
                except StaleLeaseError:
                    continue
                sub["position"] = plan.position
            if plan.next_due is not None:
                waits.append(max(0.0, (plan.next_due - now).total_seconds()))
        return min(waits)

    async def run(self, stop: asyncio.Event) -> None:  # pragma: no cover - process loop
        await self.client.open()
        wait = 0.0
        while not stop.is_set():
            await self.heartbeat(wait_s=min(wait, self.max_wait_s))
            wait = await self.tick()
            if wait <= 0:
                await asyncio.sleep(0)
