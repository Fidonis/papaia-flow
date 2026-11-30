"""The notification preference of a person, read from the core (FL-25,
PLT-84, FLO-38; ADR 0153).

In the stack the core service ``prefs`` is the one source of the channel a
person prefers, the fallback channel, the time after which it is used, the
quiet hours and the time zone. Flow reads them with its own service account
``svc-flow-notify`` (role ``prefs-read``) over
``GET /api/v1/preferences/{sub}`` and keeps an answer at most 300 s; nothing
of it is stored in the database (PLT-84-A2). Flow has no channel choice of
its own there (FLO-38-A5).

* The answer is checked at the boundary: exactly the five fields, each in its
  closed set; anything else counts as no answer.
* Without an answer (``prefs`` down, refused, malformed) the defaults of a
  person who never saved apply: the assistant if the installation has it,
  else mail, the other one as fallback after 10 minutes, no quiet hours.
* Quiet hours hold back everything but ``urgent``; the delivery is due when
  they end. The fallback channel is due ``fallback_after`` later, again
  outside the quiet hours; it is sent only if the person did not react.
"""

from __future__ import annotations

import datetime as dt
import logging
import re
import time
import zoneinfo
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any

import httpx

log = logging.getLogger(__name__)

SERVICE_ACCOUNT = "svc-flow-notify"
AUDIENCE = "papaia-prefs"
FIELDS = frozenset(
    {"preferred_channel", "fallback_channel", "fallback_after", "quiet_hours", "time_zone"}
)
CHANNELS = ("chat_window", "mail")
NO_FALLBACK = "none"
FALLBACK_AFTER = (2, 5, 10, 30, 60)
DEFAULT_FALLBACK_AFTER = 10
# The weekdays of ``prefs`` in the order of ``datetime.weekday()``.
DAYS = ("mo", "di", "mi", "do", "fr", "sa", "so")
QUIET_KEYS = frozenset({"enabled", "start", "end", "days"})
CACHE_MAX_S = 300.0
CACHE_ENTRIES = 10_000
# After a failed read the service is not asked again for a while, so that a
# message to many persons does not wait for every one of them.
DOWN_S = 30.0
TIMEOUT_S = 2.0
_TIME = re.compile(r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")
_SUB = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._@:-]{0,254}$")
_MAX_AGE = re.compile(r"(?:^|,)\s*max-age=(\d{1,6})\s*(?:,|$)")
_ZONE_MAX = 64


class PrefsError(ValueError):
    """The answer of ``prefs`` breaks the contract; names no value."""


def _clock(value: str) -> dt.time:
    hours, minutes = value.split(":")
    return dt.time(int(hours), int(minutes))


@dataclass(frozen=True)
class QuietHours:
    start: dt.time
    end: dt.time
    # Weekdays on which a quiet period starts (0 = Monday).
    days: frozenset[int]

    def covers(self, local: dt.datetime) -> bool:
        """``local`` lies in a quiet period; a period over midnight belongs
        to the day it starts on."""
        now, day = local.time(), local.weekday()
        if self.start < self.end:
            return day in self.days and self.start <= now < self.end
        return (day in self.days and now >= self.start) or (
            (day - 1) % 7 in self.days and now < self.end
        )

    def end_after(self, moment: dt.datetime, zone: zoneinfo.ZoneInfo) -> dt.datetime:
        """``moment`` if it is outside the quiet hours, else when they end."""
        for _ in range(len(DAYS) + 1):
            local = moment.astimezone(zone)
            if not self.covers(local):
                return moment
            day = local.date()
            if self.start > self.end and local.time() >= self.start:
                day += dt.timedelta(days=1)
            moment = dt.datetime.combine(day, self.end, zone).astimezone(dt.UTC)
        return moment


@dataclass(frozen=True)
class Preference:
    preferred: str
    fallback: str | None
    fallback_after: dt.timedelta
    quiet: QuietHours | None
    zone: zoneinfo.ZoneInfo

    def due(self, moment: dt.datetime, urgency: str) -> dt.datetime:
        """When a delivery may leave: after the quiet hours, unless urgent."""
        if self.quiet is None or urgency == "urgent":
            return moment
        return self.quiet.end_after(moment, self.zone)


def default(*, assistant: bool, zone: zoneinfo.ZoneInfo) -> Preference:
    """The values of a person who never saved anything (modul-me MF-12)."""
    preferred = "chat_window" if assistant else "mail"
    other = next(c for c in CHANNELS if c != preferred)
    return Preference(preferred, other, dt.timedelta(minutes=DEFAULT_FALLBACK_AFTER), None, zone)


def _zone(value: object) -> zoneinfo.ZoneInfo:
    if not isinstance(value, str) or not 0 < len(value) <= _ZONE_MAX:
        raise PrefsError("time_zone")
    try:
        return zoneinfo.ZoneInfo(value)
    except (zoneinfo.ZoneInfoNotFoundError, ValueError) as exc:
        raise PrefsError("time_zone") from exc


def _quiet(value: object) -> QuietHours | None:
    if not isinstance(value, Mapping) or set(value) != QUIET_KEYS:
        raise PrefsError("quiet_hours")
    start, end, days, enabled = value["start"], value["end"], value["days"], value["enabled"]
    if (
        not isinstance(enabled, bool)
        or not all(isinstance(t, str) and _TIME.match(t) for t in (start, end))
        or start == end
        or not isinstance(days, list)
        or not all(isinstance(d, str) and d in DAYS for d in days)
        or len(set(days)) != len(days)
    ):
        raise PrefsError("quiet_hours")
    if not enabled or not days:
        return None
    return QuietHours(_clock(start), _clock(end), frozenset(DAYS.index(d) for d in days))


def parse(body: object) -> Preference:
    """The answer of ``prefs``: exactly the five fields, each valid."""
    if not isinstance(body, Mapping) or set(body) != FIELDS:
        raise PrefsError("fields")
    preferred, fallback, after = (
        body["preferred_channel"],
        body["fallback_channel"],
        body["fallback_after"],
    )
    if preferred not in CHANNELS:
        raise PrefsError("preferred_channel")
    if fallback not in (*CHANNELS, NO_FALLBACK) or fallback == preferred:
        raise PrefsError("fallback_channel")
    if isinstance(after, bool) or not isinstance(after, int) or after not in FALLBACK_AFTER:
        raise PrefsError("fallback_after")
    return Preference(
        preferred,
        None if fallback == NO_FALLBACK else fallback,
        dt.timedelta(minutes=after),
        _quiet(body["quiet_hours"]),
        _zone(body["time_zone"]),
    )


@dataclass(frozen=True)
class Route:
    """One outbound delivery a preference asks for."""

    channel: str
    due: dt.datetime


@dataclass(frozen=True)
class Routes:
    first: Route | None
    # Sent only when the person has not reacted by its due time.
    fallback: Route | None
    # Why the preferred channel is not the first one (it is turned off).
    reason: str | None = None


def routes(
    pref: Preference, available: Mapping[str, str], now: dt.datetime, urgency: str
) -> Routes:
    """The deliveries for one message: ``available`` maps a channel of
    ``prefs`` to the enabled channel of Flow that serves it. A preferred
    channel that is turned off hands over to the fallback at once."""
    due = pref.due(now, urgency)
    first = available.get(pref.preferred)
    second = available.get(pref.fallback) if pref.fallback else None
    if first is None:
        return Routes(None if second is None else Route(second, due), None, "preferred_unavailable")
    if second is None or second == first:
        return Routes(Route(first, due), None)
    later = pref.due(due + pref.fallback_after, urgency)
    return Routes(Route(first, due), Route(second, later))


TokenSource = Callable[[], Awaitable[str]]


class PrefsReader:
    """Reads the preference of a person from ``prefs`` and keeps it at most
    300 s (or less, as ``Cache-Control: max-age`` says). Returns None when
    there is no valid answer; the reason is logged, never a value."""

    def __init__(
        self,
        base_url: str,
        token: TokenSource,
        http: httpx.AsyncClient,
        *,
        ttl_s: float = CACHE_MAX_S,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._token = token
        self._http = http
        self._ttl = max(0.0, min(ttl_s, CACHE_MAX_S))
        self._clock = clock
        self._cache: OrderedDict[str, tuple[float, Preference]] = OrderedDict()
        self._down_until = 0.0

    async def _ask(self, sub: str, now: float) -> httpx.Response | None:
        """The answer 200 of ``prefs``, else None; a failure or a 5xx keeps
        the service from being asked again for :data:`DOWN_S`."""
        try:
            token = await self._token()
            answer = await self._http.get(
                f"{self.base_url}/api/v1/preferences/{sub}",
                headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
                timeout=TIMEOUT_S,
            )
        except Exception as exc:  # noqa: BLE001 - no answer is the same, whatever the cause
            self._down_until = now + DOWN_S
            log.warning("prefs unavailable: %s", type(exc).__name__)
            return None
        if answer.status_code != httpx.codes.OK:
            if answer.status_code >= httpx.codes.INTERNAL_SERVER_ERROR:
                self._down_until = now + DOWN_S
            log.warning("prefs answered %s", answer.status_code)
            return None
        return answer

    def forget(self) -> None:
        self._cache.clear()

    @property
    def closed(self) -> bool:
        return self._http.is_closed

    async def aclose(self) -> None:
        """Closes the client to ``prefs`` when flow-control stops."""
        self._cache.clear()
        await self._http.aclose()

    async def get(self, sub: str) -> Preference | None:
        if not _SUB.match(sub):
            return None
        now = self._clock()
        hit = self._cache.get(sub)
        if hit is not None and hit[0] > now:
            return hit[1]
        self._cache.pop(sub, None)
        answer = None if now < self._down_until else await self._ask(sub, now)
        if answer is None:
            return None
        try:
            pref = parse(answer.json())
        except (PrefsError, ValueError) as exc:
            log.warning("prefs answer is not valid: %s", exc)
            return None
        ttl = self._ttl
        if (age := _max_age(answer.headers.get("cache-control", ""))) is not None:
            ttl = min(ttl, age)
        if ttl > 0:
            self._cache[sub] = (now + ttl, pref)
            while len(self._cache) > CACHE_ENTRIES:
                self._cache.popitem(last=False)
        return pref


def _max_age(header: str) -> float | None:
    found = _MAX_AGE.search(header.lower())
    return None if found is None else float(found.group(1))


def service_token(source: Any, identity: str = SERVICE_ACCOUNT) -> TokenSource:
    """A token of the service account for ``prefs``, reused until shortly
    before it ends. ``source`` is the IdP adapter (``StepTokenSource``)."""
    held: dict[str, Any] = {}

    async def token() -> str:
        if held and held["expires"] - 30 > time.time():
            return str(held["token"])
        got = await source.for_service(identity, AUDIENCE)
        held.update(token=got.token, expires=got.expires)
        return str(got.token)

    return token
