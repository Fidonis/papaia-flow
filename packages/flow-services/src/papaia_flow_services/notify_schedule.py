"""When a notification leaves: quiet hours and the daily digest (FA-39; ADR 0119).

Pure decisions for :mod:`papaia_flow_services.notifications`, plus the two
statements that read a calendar and gather a digest.

* ``quiet_hours`` of a person: outside the working time of the workflow's
  folder (the operating calendar of ADR 0077) a delivery of urgency ``info``
  or ``action`` is due at the next working start. ``urgent`` passes; a
  workflow that sends it carries the capability ``notify:urgent``.
* ``digest: daily`` of a person: deliveries of urgency ``info`` are kept per
  channel until the next working start and leave as ONE message that lists
  titles and links. A title is what the single message would have had as its
  subject, so a delivery in pointer mode shows the name of the workflow only.

The task list is never held back: it is read in Flow after sign-in.
"""

from __future__ import annotations

import datetime as dt
import logging
from collections.abc import Mapping, Sequence
from typing import Any

import asyncpg

from papaia_flow_interpreter.calendar import Calendar, CalendarError, Calendars

log = logging.getLogger(__name__)

DIGESTS = ("off", "daily")
# Deliveries one digest message carries; the rest follows in the next one.
DIGEST_MAX = 50
DIGEST_TEXTS = {
    "de": "{n} Nachrichten aus Abläufen",
    "en": "{n} messages from workflows",
}


async def calendar_of(con: asyncpg.Connection, folder: str, default: Calendar) -> Calendar:
    """The operating calendar of ``folder``: the nearest folder above wins."""
    by_folder: dict[str, Calendar] = {}
    for row in await con.fetch("SELECT folder, spec FROM flow_api.calendars"):
        try:
            by_folder[row["folder"]] = Calendar.parse(row["spec"])
        except CalendarError:
            log.warning("calendar of folder %s is not valid", row["folder"])
    return Calendars(default, by_folder).for_folder(folder)


def digest_time(calendar: Calendar, now: dt.datetime) -> dt.datetime:
    """The next working start after ``now``; inside working time the first
    one of a later day, so a digest leaves at most once a day."""
    start = calendar.next_working(now)
    if start <= now:
        local = now.astimezone(calendar.tz)
        midnight = dt.datetime.combine(local.date() + dt.timedelta(days=1), dt.time(0), calendar.tz)
        start = calendar.next_working(midnight)
    return start.astimezone(dt.UTC)


def due(
    calendar: Calendar, now: dt.datetime, *, urgency: str, quiet: bool, digest: str
) -> tuple[dt.datetime, bool]:
    """When an outbound delivery is due, and whether it joins the digest."""
    try:
        if urgency == "info" and digest == "daily":
            return digest_time(calendar, now), True
        if quiet and urgency != "urgent":
            return max(now, calendar.next_working(now).astimezone(dt.UTC)), False
    except CalendarError:
        # A calendar without working time ahead holds nothing back.
        log.warning("no working time ahead; the delivery is due now")
    return now, False


def digest_message(items: Sequence[tuple[str, str]], locale: str) -> tuple[str, str]:
    """Subject and text of a digest from ``(title, link)`` of its deliveries."""
    subject = DIGEST_TEXTS.get(locale, DIGEST_TEXTS["en"]).format(n=len(items))
    return subject, "\n\n".join(f"- {title}\n  {href}" for title, href in items)


async def join(  # noqa: PLR0913 - the lease of the lead, handed on
    con: asyncpg.Connection,
    lead: Mapping[str, Any],
    *,
    now: dt.datetime,
    until: dt.datetime,
    lease_hash: bytes,
    worker: str,
) -> list[asyncpg.Record]:
    """The other due digest deliveries of the lead's person and channel,
    leased with the lead: one report settles all of them."""
    rows: list[asyncpg.Record] = await con.fetch(
        "SELECT d.id AS delivery, d.mode, n.id, n.kind, n.run_id, n.workflow, n.subject, n.body,"
        " n.approval_task FROM flow_api.notification_deliveries d"
        " JOIN flow_api.notifications n ON n.id = d.notification_id"
        " WHERE d.state = 'pending' AND d.digest AND d.person_id = $1 AND d.channel = $2"
        " AND d.id <> $3 AND d.not_before <= $4 AND d.lease_until IS NULL"
        " ORDER BY d.id LIMIT $5 FOR UPDATE OF d SKIP LOCKED",
        lead["person_id"],
        lead["channel"],
        lead["delivery"],
        now,
        DIGEST_MAX - 1,
    )
    await con.execute(
        "UPDATE flow_api.notification_deliveries SET attempts = attempts + 1, lease_until = $2,"
        " lease_hash = $3, worker = $4, digest_lead = $5, updated_at = $6"
        " WHERE id = ANY($1::bigint[])",
        [r["delivery"] for r in rows],
        until,
        lease_hash,
        worker[:255],
        lead["delivery"],
        now,
    )
    return rows
