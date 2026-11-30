"""The four-eyes setting of the platform as Flow follows it (E-18; ADR 0151).

One installation setting ``approvals.four_eyes`` in the platform catalog
decides whether the review of the own version needs a second person; it is
always on under the security profile ``kritis``. Flow keeps no setting of its
own (OPS-18-A3). Without a platform catalog (stand-alone) the default ``off``
of the setting holds.

flow-control alone reads the catalog and decides with what it read
(:class:`Setting`). It records the value in force in ``flow_api.four_eyes``
(:func:`record`), so that flow-api can leave the own version out of the
tasks of its author while the setting is on (:func:`in_force`). The record
never decides anything: flow-control checks every decision itself.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

import asyncpg

from papaia_flow_services import governance

ON = "on"
OFF = "off"
SETTING_ID = "approvals.four_eyes"
INSTALL_ID = "flow.link_release_at_install"


@dataclass(frozen=True)
class Setting:
    """The setting flow-control follows: always on under ``kritis``, else
    that of the platform catalog (``catalog``, True: on); off without one."""

    kritis: bool = False
    catalog: Callable[[], bool] | None = None
    # The release at install ("Freigabe bei Installation", FL-20) of this
    # installation; recorded beside the setting for the settings page only.
    release_at_install: bool = False

    def on(self) -> bool:
        return self.kritis or (self.catalog is not None and bool(self.catalog()))


def _value(on: bool) -> str:
    return ON if on else OFF


async def record(pool: asyncpg.Pool, *, on: bool, release_at_install: bool = False) -> bool:
    """flow-control: record the values in force; True when one changed. Each
    change is a chain entry with both values: ``four_eyes.followed`` for the
    setting, ``release_at_install.followed`` for the release at install."""
    new, install = _value(on), _value(release_at_install)
    async with pool.acquire() as con, con.transaction():
        row = await con.fetchrow(
            "SELECT setting, release_at_install FROM flow_api.four_eyes FOR UPDATE"
        )
        old = row["setting"] if row is not None else None
        before = row["release_at_install"] if row is not None else None
        if (old, before) == (new, install):
            return False
        await con.execute(
            "INSERT INTO flow_api.four_eyes (singleton, setting, release_at_install)"
            " VALUES (true, $1, $2) ON CONFLICT (singleton) DO UPDATE SET"
            " setting = EXCLUDED.setting, release_at_install = EXCLUDED.release_at_install,"
            " changed_at = clock_timestamp()",
            new,
            install,
        )
        for action, was, now in (
            ("four_eyes.followed", old, new),
            ("release_at_install.followed", before, install),
        ):
            if was != now:
                await governance.append(
                    con,
                    action,
                    object_kind="setting",
                    object_id=SETTING_ID if action == "four_eyes.followed" else INSTALL_ID,
                    actor="flow-control",
                    detail={"old": was or "none", "new": now},
                )
    return True


async def in_force(pool: asyncpg.Pool) -> bool:
    """flow-api: whether four eyes are on as flow-control recorded it; on
    while nothing is recorded (fail closed)."""
    value: str | None = await pool.fetchval("SELECT setting FROM flow_api.four_eyes")
    return value != OFF


async def shown(pool: asyncpg.Pool) -> dict[str, str]:
    """flow-api: the settings of a release as the settings page shows them
    (FLO-58-A2): four eyes on while nothing is recorded, the release at
    install off (its default) while nothing is recorded."""
    row = await pool.fetchrow("SELECT setting, release_at_install FROM flow_api.four_eyes")
    setting = row["setting"] if row is not None else None
    install = row["release_at_install"] if row is not None else None
    return {
        "four_eyes": OFF if setting == OFF else ON,
        "release_at_install": ON if install == ON else OFF,
    }
