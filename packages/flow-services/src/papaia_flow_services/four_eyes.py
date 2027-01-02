"""The four-eyes setting of the platform as Flow follows it (E-18; ADR 0151,
ADR 0205).

One installation setting ``approvals.four_eyes`` in the platform catalog
decides for every approval of Flow whether it needs a second person; it is
always on under the security profile ``kritis``. Flow keeps no setting of its
own (OPS-18-A3) and no approval that needs two persons whatever the setting
says (ADR 0205). Without a platform catalog (stand-alone) the default ``off``
of the setting holds.

:func:`person_rule` is the one decision about the person: while the setting
is on, a person who asked for or already decided the object is refused;
while it is off, that person decides and the decision is flagged
``selbstfreigabe`` (:data:`SELF_APPROVAL_FLAG`). Roles, designations, fresh
sign-ins, time limits and reasons are checked by each approval as before.

flow-control reads the catalog and decides with what it read
(:class:`Setting`). It records the value in force in ``flow_api.four_eyes``
(:func:`record`). flow-api reads the record (:func:`in_force`, on while
nothing is recorded) for its task lists and for the one approval it decides
itself, the confirmation of a break-glass activation (ADR 0205).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass

import asyncpg
from papaia_kit.catalog import SELF_APPROVAL_FLAG

from papaia_flow_services import governance

__all__ = [
    "OFF",
    "ON",
    "SELF_APPROVAL_FLAG",
    "PersonRule",
    "Setting",
    "in_force",
    "person_rule",
    "record",
    "shown",
]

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
    # Whether the platform catalog can be read right now. ``catalog`` goes on
    # with the last valid state when it cannot; None: nothing to read.
    readable: Callable[[], bool] | None = None
    # Has the platform catalog read anew if it changed. ``on`` goes by the last
    # round of flow-control, which is not enough for content that leaves now.
    look: Callable[[], object] | None = None

    def on(self) -> bool:
        return self.kritis or (self.catalog is not None and bool(self.catalog()))

    def against_one(self) -> str:
        """Why one person is not enough for a decision that lasts, such as a
        release of debug (ADR 0241): ``four_eyes``, or ``unreadable`` while nobody
        can say; empty when one person is."""
        if self.look is not None:
            self.look()
        if self.on():
            return "four_eyes"
        return "unreadable" if self.readable is not None and not self.readable() else ""


@dataclass(frozen=True)
class PersonRule:
    """Outcome of :func:`person_rule`: ``allowed`` is False only while four
    eyes are on; ``self_approval`` marks a decision of a person who asked
    for or already decided the object, made while four eyes are off."""

    allowed: bool
    self_approval: bool

    def detail(self) -> dict[str, bool]:
        """What the chain entry of the decision carries (E-18)."""
        return {SELF_APPROVAL_FLAG: self.self_approval}


def person_rule(on: bool, *, earlier: Iterable[str | None], approver: str) -> PersonRule:
    """Apply the four-eyes rule to ``approver``. ``earlier`` names the persons
    who asked for the object (proposer, submitter, registering, activating
    or suspending person) or already decided it; empty names and names that
    are no person (``catalog:``, ``file:``) never match. An empty
    ``approver`` is refused whatever the setting."""
    if not approver:
        return PersonRule(allowed=False, self_approval=False)
    if approver not in {p for p in earlier if p}:
        return PersonRule(allowed=True, self_approval=False)
    if on:
        return PersonRule(allowed=False, self_approval=False)
    return PersonRule(allowed=True, self_approval=True)


def _value(on: bool) -> str:
    return ON if on else OFF


async def record(
    pool: asyncpg.Pool,
    *,
    on: bool,
    release_at_install: bool = False,
    switched_on: Callable[[asyncpg.Connection], Awaitable[None]] | None = None,
) -> bool:
    """flow-control: record the values in force; True when one changed. Each
    change is a chain entry with both values: ``four_eyes.followed`` for the
    setting, ``release_at_install.followed`` for the release at install.
    ``switched_on`` runs in the same transaction when the setting became on."""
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
        if switched_on is not None and new == ON and old != ON:
            await switched_on(con)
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
