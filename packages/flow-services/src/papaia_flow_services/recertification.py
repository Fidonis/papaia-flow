"""Recertification as a campaign (SE-29, P-16, T-21; ADR 0062).

Items are the active bindings (also those of service identities), rights of
use of connections and delegations. Each item is due 12 months (folders whose
active releases are at most level T) or 6 months (a level H or K release in
the folder or below) after its creation or its last confirmation; after a
grace of 30 days it is overdue, and changes and activations in its folder
and below are locked (T-21) until a person confirms or revokes it.

* Nobody confirms an item that names themselves (no self-certification).
* A binding of a service identity is confirmed with a note that names the
  responsible person of its source (SE-29: "mit dem Quellen-Verantwortlichen").
* A campaign records the items due within the next 30 days or overdue, as an
  entry of the governance chain; the confirmation of each item is one as well.

Break-glass entitlements are realm roles of the IdP; Flow does not hold them
and their recertification is part of the IdP campaign of the installation.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import asyncpg

from papaia_flow_access.model import within
from papaia_flow_services import governance

KINDS = ("binding", "use_right", "delegation")
LONG = dt.timedelta(days=365)  # P-16: levels G and T
SHORT = dt.timedelta(days=182)  # P-16: levels H and K
GRACE = dt.timedelta(days=30)
NOTICE = dt.timedelta(days=30)  # a campaign lists what falls due within this period

# Active items with their folder, the person or subject they name and when
# they were created; the folder of a right of use is the root (installation).
_ITEMS = """
SELECT 'binding' AS kind, b.id AS ref, b.folder, b.kind AS subject_kind, b.subject,
       b.role AS detail, b.created_at
FROM flow_access.bindings b WHERE b.revoked_at IS NULL
UNION ALL
SELECT 'use_right', u.id, '/', u.kind, u.subject, u.connection, u.created_at
FROM flow_access.use_rights u WHERE u.revoked_at IS NULL
UNION ALL
SELECT 'delegation', d.id, d.folder, 'person', d.delegate, d.delegator, d.created_at
FROM flow_access.delegations d WHERE d.ended_at IS NULL AND d.until > clock_timestamp()
"""


class RecertError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Item:
    kind: str
    ref: int
    folder: str
    subject_kind: str
    subject: str
    detail: str
    base: dt.datetime
    due: dt.datetime
    state: str  # ok, due, grace, overdue

    def plain(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "ref": self.ref,
            "folder": self.folder,
            "subject_kind": self.subject_kind,
            "subject": self.subject,
            "detail": self.detail,
            "certified_or_created": self.base.isoformat(),
            "due": self.due.isoformat(),
            "state": self.state,
        }


def _path(folder: str) -> str:
    return folder if folder.startswith("/") else "/" + folder


def interval(levels: set[str]) -> dt.timedelta:
    return SHORT if levels & {"H", "K"} else LONG


@dataclass
class Recertification:
    pool: asyncpg.Pool
    clock: Callable[[], dt.datetime] = field(default=lambda: dt.datetime.now(dt.UTC))

    async def items(self, con: asyncpg.Connection | asyncpg.Pool | None = None) -> list[Item]:
        con = con or self.pool
        rows = await con.fetch(_ITEMS)
        certified = {
            (r["kind"], r["ref"]): r["certified_at"]
            for r in await con.fetch(
                "SELECT kind, ref, certified_at FROM flow_access.certifications"
            )
        }
        active = [
            (_path(r["folder"]), r["risk_level"])
            for r in await con.fetch(
                "SELECT folder, risk_level FROM flow_api.releases WHERE state = 'active'"
            )
        ]
        now = self.clock()
        out = []
        for r in rows:
            folder = r["folder"]
            levels = {level for path, level in active if within(path, folder)}
            base = max(r["created_at"], certified.get((r["kind"], r["ref"]), r["created_at"]))
            due = base + interval(levels)
            if now > due + GRACE:
                state = "overdue"
            elif now > due:
                state = "grace"
            elif now > due - NOTICE:
                state = "due"
            else:
                state = "ok"
            out.append(
                Item(
                    r["kind"],
                    r["ref"],
                    folder,
                    r["subject_kind"],
                    r["subject"],
                    r["detail"],
                    base,
                    due,
                    state,
                )
            )
        return sorted(out, key=lambda i: (i.due, i.kind, i.ref))

    async def blocked(
        self, folder: str, con: asyncpg.Connection | asyncpg.Pool | None = None
    ) -> bool:
        """True if an overdue item lies on ``folder`` or above (T-21)."""
        target = _path(folder)
        return any(i.state == "overdue" and within(target, i.folder) for i in await self.items(con))

    async def start(self, *, actor: str) -> dict[str, Any]:
        listed = [i for i in await self.items() if i.state != "ok"]
        async with self.pool.acquire() as con, con.transaction():
            campaign = await con.fetchval(
                "INSERT INTO flow_access.recert_campaigns (started_by, items) VALUES ($1, $2)"
                " RETURNING id",
                actor,
                len(listed),
            )
            await governance.append(
                con,
                "recertification.started",
                object_kind="installation",
                object_id="/",
                actor=actor,
                detail={
                    "campaign": campaign,
                    "items": len(listed),
                    "overdue": sum(i.state == "overdue" for i in listed),
                },
            )
        return {"campaign": campaign, "items": [i.plain() for i in listed]}

    async def confirm(self, kind: str, ref: int, *, actor: str, note: str) -> dict[str, Any]:
        if kind not in KINDS:
            raise RecertError("unknown_kind")
        found = next((i for i in await self.items() if (i.kind, i.ref) == (kind, ref)), None)
        if found is None:
            raise RecertError("not_found")
        if found.subject_kind == "person" and found.subject == actor:
            raise RecertError("self_certification")
        if kind == "delegation" and found.detail == actor:
            raise RecertError("self_certification")
        if found.subject_kind == "service" and not note.strip():
            # SE-29: a service identity is confirmed with its source owner.
            raise RecertError("source_owner_required")
        async with self.pool.acquire() as con, con.transaction():
            await con.execute(
                "INSERT INTO flow_access.certifications (kind, ref, certified_by, note)"
                " VALUES ($1, $2, $3, $4) ON CONFLICT (kind, ref) DO UPDATE"
                " SET certified_by = $3, certified_at = clock_timestamp(), note = $4",
                kind,
                ref,
                actor,
                note.strip() or None,
            )
            await governance.append(
                con,
                "recertification.confirmed",
                object_kind="folder",
                object_id=found.folder,
                actor=actor,
                detail={"kind": kind, "ref": ref, "was": found.state},
            )
        return {"kind": kind, "ref": ref, "certified_by": actor}
