"""The operating calendar in the subscriptions of the provider ``schedule``
(FA-37, ADR 0077).

A schedule with ``business_days_only`` fires only on the work days of the
operating calendar and not on its holidays. The provider has no database; it
reads the calendar from the subscription configuration. Flow writes it there:
at every activation for the folder of the workflow, and again for every
active schedule when an operating calendar changes. A configuration the
provider would refuse is refused at activation, so a schedule never stays
silently without runs.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

import asyncpg

from papaia_flow_interpreter.calendar import Calendar, Calendars
from papaia_flow_providers.schedule import CronError, Schedule

log = logging.getLogger(__name__)

PROVIDER = "schedule"


def subscription_calendar(calendar: Calendar) -> dict[str, Any]:
    """The part of ``calendar`` a schedule reads: ISO weekdays with working
    time and the holidays as ISO dates."""
    return {
        "workdays": [day + 1 for day, hours in enumerate(calendar.week) if hours],
        "holidays": sorted(d.isoformat() for d in calendar.holidays),
    }


def with_calendar(provider: str, config: Mapping[str, Any], calendar: Calendar) -> dict[str, Any]:
    """``config`` of a subscription with the operating calendar filled in for
    the provider ``schedule``; Flow's calendar replaces one written in the
    workflow. Other providers keep their configuration."""
    if provider != PROVIDER:
        return dict(config)
    return {**config, "calendar": subscription_calendar(calendar)}


def refusal(provider: str, config: Mapping[str, Any]) -> str | None:
    """Why the provider ``schedule`` would not serve ``config``; None if it would."""
    if provider != PROVIDER:
        return None
    try:
        Schedule.from_config(dict(config))
    except (CronError, ValueError, TypeError) as exc:
        return str(exc)
    return None


async def refresh(pool: asyncpg.Pool, calendars: Calendars) -> list[str]:
    """Write the current operating calendar into every active schedule
    subscription whose calendar differs; the ids that changed. The provider
    sees the change with its next listing (the revision covers the
    configuration)."""
    changed: list[str] = []
    async with pool.acquire() as con, con.transaction():
        rows = await con.fetch(
            "SELECT id, folder, config FROM flow_providers.subscriptions"
            " WHERE provider = $1 AND active FOR UPDATE",
            PROVIDER,
        )
        for row in rows:
            config = dict(row["config"])
            wanted = subscription_calendar(calendars.for_folder(str(row["folder"])))
            if config.get("calendar") == wanted:
                continue
            await con.execute(
                "UPDATE flow_providers.subscriptions SET config = $2 WHERE id = $1",
                row["id"],
                {**config, "calendar": wanted},
            )
            changed.append(str(row["id"]))
    if changed:
        log.info("operating calendar written into %d schedule(s)", len(changed))
    return changed
