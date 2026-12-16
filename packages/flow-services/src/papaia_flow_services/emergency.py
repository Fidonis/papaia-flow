"""Break-glass activations and support views (SE-27, SE-55; ADR 0060).

Break-glass: the realm role ``flow-breakglass`` grants nothing by itself. A
person with the role activates it in Flow with a reason for at most four
hours (P-12); payloads need a confirmation with a reason of its own. While
the four-eyes setting of the platform is on (E-18, always under ``kritis``)
a second person confirms, never the activating one; while it is off the
activating person may confirm, and the chain flags ``selbstfreigabe``
(ADR 0186). Each activation enters the governance chain with the
recipients of the out-of-band notice (ISB, DPO, works council); the chain is
exported to the SIEM outside the reach of the Flow administrators (OP-73).

Support view: the folder role ``support`` opens the payload of one service
or owner run of its folder with a reason for at most 60 minutes (P-13), up
to the data class the installation allows (default ``personal``). Each
opening is a row of the monthly report and an entry in the chain.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from typing import Any

import asyncpg

from papaia_flow_definition.schema import DATA_CLASSES
from papaia_flow_services import governance
from papaia_flow_services.four_eyes import person_rule

BREAKGLASS_MAX = dt.timedelta(hours=4)  # P-12
SUPPORT_MAX = dt.timedelta(minutes=60)  # P-13
SUPPORT_DEFAULT_CLASS = "personal"
# Recipients of the out-of-band notice of an activation (SE-27).
NOTICE_TO = ("isb", "dpo", "works_council")
REASON_MAX = 1000


class EmergencyError(Exception):
    """A refused activation or support view; ``code`` names no object."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


def support_max_class(text: str | None, decision: str | None) -> str:
    """``FLOW_SUPPORT_MAX_CLASS``: the highest data class a support view may
    open. Above ``personal`` only with ``FLOW_SUPPORT_DECISION`` naming the
    documented decision of DPO and works council (SE-55)."""
    value = (text or "").strip() or SUPPORT_DEFAULT_CLASS
    if value not in DATA_CLASSES:
        raise ValueError("FLOW_SUPPORT_MAX_CLASS must name a data class")
    above = DATA_CLASSES.index(value) > DATA_CLASSES.index(SUPPORT_DEFAULT_CLASS)
    if above and not (decision or "").strip():
        raise ValueError("FLOW_SUPPORT_MAX_CLASS above personal needs FLOW_SUPPORT_DECISION")
    return value


def class_allowed(data_class: str, maximum: str) -> bool:
    return data_class in DATA_CLASSES and DATA_CLASSES.index(data_class) <= DATA_CLASSES.index(
        maximum
    )


def _reason(reason: str) -> str:
    text = reason.strip()
    if not text or len(text) > REASON_MAX:
        raise EmergencyError("reason_required")
    return text


def _row(row: asyncpg.Record) -> dict[str, Any]:
    out = dict(row)
    for key, value in out.items():
        if isinstance(value, dt.datetime):
            out[key] = value.isoformat()
    return out


@dataclass
class Emergency:
    pool: asyncpg.Pool

    # -- break-glass ------------------------------------------------------------

    async def activate(
        self, person: str, *, reason: str, minutes: int, actor: str
    ) -> dict[str, Any]:
        text = _reason(reason)
        if not person:
            raise EmergencyError("person_required")
        if not 1 <= minutes <= BREAKGLASS_MAX.total_seconds() // 60:
            raise EmergencyError("too_long")
        async with self.pool.acquire() as con, con.transaction():
            # One activation per person: an earlier, expired one is closed.
            await con.execute(
                "UPDATE flow_access.breakglass SET ended_at = until, ended_by = 'expired'"
                " WHERE person = $1 AND ended_at IS NULL AND until <= clock_timestamp()",
                person,
            )
            if await con.fetchval(
                "SELECT 1 FROM flow_access.breakglass WHERE person = $1 AND ended_at IS NULL",
                person,
            ):
                raise EmergencyError("already_active")
            row = await con.fetchrow(
                # One instant for both times, so the four-hour check holds exactly.
                "INSERT INTO flow_access.breakglass (person, reason, created_at, until)"
                " SELECT $1, $2, t, t + make_interval(mins => $3)"
                " FROM (SELECT clock_timestamp() AS t) AS now"
                " RETURNING id, person, reason, created_at, until, payload_confirmed_by,"
                " payload_confirmed_at, ended_by, ended_at",
                person,
                text,
                minutes,
            )
            await governance.append(
                con,
                "breakglass.activated",
                object_kind="installation",
                object_id="breakglass",
                actor=actor,
                detail={
                    "activation": row["id"],
                    "person": person,
                    "until": row["until"].isoformat(),
                    "notify": list(NOTICE_TO),
                },
            )
        return _row(row)

    async def confirm_payload(  # noqa: PLR0913 - the facts of one confirmation
        self,
        activation: int,
        *,
        confirmer: str,
        reason: str,
        actor: str,
        four_eyes: bool = True,
    ) -> dict[str, Any]:
        """Confirm the access to payloads (SE-27): by a second person while
        ``four_eyes`` is on, else also by the activating person (ADR 0186)."""
        text = _reason(reason)
        if not confirmer:
            raise EmergencyError("person_required")
        async with self.pool.acquire() as con, con.transaction():
            row = await con.fetchrow(
                "SELECT person, payload_confirmed_by FROM flow_access.breakglass"
                " WHERE id = $1 AND ended_at IS NULL AND until > clock_timestamp() FOR UPDATE",
                activation,
            )
            if row is None:
                raise EmergencyError("not_active")
            rule = person_rule(four_eyes, earlier=[row["person"]], approver=confirmer)
            if not rule.allowed:
                raise EmergencyError("second_person")
            if row["payload_confirmed_by"] is not None:
                raise EmergencyError("already_confirmed")
            out = await con.fetchrow(
                "UPDATE flow_access.breakglass SET payload_confirmed_by = $2,"
                " payload_confirmed_at = clock_timestamp(), payload_confirm_reason = $3"
                " WHERE id = $1"
                " RETURNING id, person, reason, created_at, until, payload_confirmed_by,"
                " payload_confirmed_at, ended_by, ended_at",
                activation,
                confirmer,
                text,
            )
            await governance.append(
                con,
                "breakglass.payload_confirmed",
                object_kind="installation",
                object_id="breakglass",
                actor=actor,
                detail={
                    "activation": activation,
                    "person": row["person"],
                    "confirmed_by": confirmer,
                    "notify": list(NOTICE_TO),
                    **rule.detail(),
                },
            )
        return _row(out)

    async def end(self, activation: int, *, person: str, actor: str) -> None:
        async with self.pool.acquire() as con, con.transaction():
            owner = await con.fetchval(
                "UPDATE flow_access.breakglass SET ended_at = clock_timestamp(), ended_by = $2"
                " WHERE id = $1 AND ended_at IS NULL AND person = $2 RETURNING person",
                activation,
                person,
            )
            if owner is None:
                raise EmergencyError("not_active")
            await governance.append(
                con,
                "breakglass.ended",
                object_kind="installation",
                object_id="breakglass",
                actor=actor,
                detail={"activation": activation, "person": owner},
            )

    async def activations(self, person: str | None = None) -> list[dict[str, Any]]:
        rows = await self.pool.fetch(
            "SELECT id, person, reason, created_at, until, payload_confirmed_by,"
            " payload_confirmed_at, ended_by, ended_at FROM flow_access.breakglass"
            " WHERE $1::text IS NULL OR person = $1 ORDER BY id DESC LIMIT 200",
            person,
        )
        return [_row(r) for r in rows]

    async def viewed(self, kind: str, *, run_id: int, person: str, actor: str) -> None:
        """A payload was shown under break-glass or a support view."""
        async with self.pool.acquire() as con, con.transaction():
            await governance.append(
                con,
                f"{kind}.payload_viewed",
                object_kind="run",
                object_id=str(run_id),
                actor=actor,
                detail={"run": run_id, "person": person},
            )

    # -- support view ---------------------------------------------------------

    async def open_support_view(  # noqa: PLR0913 - the facts of one view
        self,
        *,
        person: str,
        run_id: int,
        folder: str,
        data_class: str,
        reason: str,
        actor: str,
    ) -> dict[str, Any]:
        text = _reason(reason)
        if not person:
            raise EmergencyError("person_required")
        async with self.pool.acquire() as con, con.transaction():
            row = await con.fetchrow(
                "INSERT INTO flow_access.support_views (person, run_id, folder, data_class,"
                " reason, created_at, until) SELECT $1, $2, $3, $4, $5, t,"
                " t + make_interval(mins => $6) FROM (SELECT clock_timestamp() AS t) AS now"
                " RETURNING id, person, run_id, folder, data_class, reason, created_at, until",
                person,
                run_id,
                folder,
                data_class,
                text,
                int(SUPPORT_MAX.total_seconds() // 60),
            )
            await governance.append(
                con,
                "support.view_opened",
                object_kind="run",
                object_id=str(run_id),
                actor=actor,
                detail={
                    "view": row["id"],
                    "run": run_id,
                    "person": person,
                    "data_class": data_class,
                    "until": row["until"].isoformat(),
                },
            )
        return _row(row)

    async def support_view_open(self, person: str, run_id: int) -> bool:
        if not person:
            return False
        return bool(
            await self.pool.fetchval(
                "SELECT 1 FROM flow_access.support_views WHERE person = $1 AND run_id = $2"
                " AND until > clock_timestamp() LIMIT 1",
                person,
                run_id,
            )
        )

    async def support_report(self, month: dt.date) -> dict[str, Any]:
        """The monthly report of support views (SE-55): every view of the
        month and the count per folder and data class."""
        start = dt.datetime(month.year, month.month, 1, tzinfo=dt.UTC)
        end = dt.datetime(month.year + month.month // 12, month.month % 12 + 1, 1, tzinfo=dt.UTC)
        rows = await self.pool.fetch(
            "SELECT id, person, run_id, folder, data_class, reason, created_at, until"
            " FROM flow_access.support_views WHERE created_at >= $1 AND created_at < $2"
            " ORDER BY id",
            start,
            end,
        )
        counts: dict[str, int] = {}
        for r in rows:
            key = f"{r['folder']} {r['data_class']}"
            counts[key] = counts.get(key, 0) + 1
        return {
            "month": f"{month.year:04d}-{month.month:02d}",
            "views": [_row(r) for r in rows],
            "counts": counts,
        }
