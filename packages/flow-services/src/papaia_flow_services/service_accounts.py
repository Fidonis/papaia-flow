"""Service accounts of workflows: who may choose one and who approves its use
(FL-14; FLO-27-A4, FLO-27-A5; ADR 0152).

A workflow acts as a person or as a declared service account
``svc-flow-<purpose>`` (``run_as.identity``). An account is a lever on the
rights of its client at the IdP, so naming it is a right of its own:

* ``use``: a person, an IdP group or a service identity may name the account
  in a draft or a release. Everyone else gets 403
  ``FLOW-SERVICE-ACCOUNT-NOT-ALLOWED``; the editor offers only the accounts
  of ``GET /service-accounts``.
* ``assign``: a named person approves a release that names the account, in
  the slot ``service_account``. While ``approvals.four_eyes`` is on the
  submitter and the authors never fill it (SE-12); while it is off an author
  may fill it for the own version (ADR 0205), flagged ``selbstfreigabe``.
  Such a release has no self approval of its level, whatever its level.

Rights are written by ``flow-admin`` like the rights of use of connections;
each grant and revocation is an entry of the governance chain and so one
``papaia.audit/1`` row (``role_changed``).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

import asyncpg

from papaia_flow_access.model import ENVIRONMENTS
from papaia_flow_engine.run_identity import is_service_account
from papaia_flow_release.approval import SERVICE_ACCOUNT
from papaia_flow_services import governance

SLOT = SERVICE_ACCOUNT
RIGHTS = ("use", "assign")
KINDS = ("group", "person", "service")
SUBJECT_MAX = 255
NOT_ALLOWED = "FLOW-SERVICE-ACCOUNT-NOT-ALLOWED"
INVALID = "FLOW-API-INVALID-REQUEST"


class ServiceAccountError(Exception):
    """A refused choice or change; ``code`` names no object."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


def declared_account(data: Mapping[str, Any]) -> str | None:
    """The service account a definition acts as: ``run_as.identity`` of a
    ``service`` workflow or of the service section of a ``caller`` one."""
    spec = data.get("spec")
    run_as = spec.get("run_as") if isinstance(spec, Mapping) else None
    identity = run_as.get("identity") if isinstance(run_as, Mapping) else None
    return str(identity) if is_service_account(identity) else None


def selectable(account: str | None, usable: Iterable[str]) -> None:
    """FLO-27-A5: only an account with a right of use of the caller."""
    if account is not None and account not in set(usable):
        raise ServiceAccountError(NOT_ALLOWED)


def release_slots(slots: Iterable[str], account: str | None) -> list[str]:
    """FLO-27-A4: a release naming an account needs the slot of a person who
    may assign it, and nobody approves it alone."""
    out = list(slots)
    if account is None:
        return out
    out = [s for s in out if s != "self"]
    if SLOT not in out:
        out.append(SLOT)
    return out


def check_right(account: str, right: str, kind: str, subject: str, environment: str) -> None:
    """Fields of one right, checked before the database sees them."""
    if not is_service_account(account):
        raise ServiceAccountError(INVALID, "account is svc-flow-<purpose>")
    if right not in RIGHTS:
        raise ServiceAccountError(INVALID, "right is use or assign")
    if kind not in KINDS:
        raise ServiceAccountError(INVALID, "kind is group, person or service")
    if right == "assign" and kind != "person":
        raise ServiceAccountError(INVALID, "a named person assigns an account")
    if not subject or len(subject) > SUBJECT_MAX or not subject.isprintable():
        raise ServiceAccountError(INVALID, f"subject is text of 1 to {SUBJECT_MAX} characters")
    if environment not in ENVIRONMENTS:
        raise ServiceAccountError(INVALID, "unknown environment")


_COLUMNS = 'id, account, "right", kind, subject, environment, created_by, created_at'


@dataclass
class ServiceAccountRights:
    pool: asyncpg.Pool

    async def grant(  # noqa: PLR0913 - the columns of one right
        self,
        account: str,
        right: str,
        kind: str,
        subject: str,
        environment: str,
        *,
        actor: str,
    ) -> int:
        check_right(account, right, kind, subject, environment)
        async with self.pool.acquire() as con, con.transaction():
            right_id: int | None = await con.fetchval(
                "INSERT INTO flow_access.service_account_rights"
                ' (account, "right", kind, subject, environment, created_by)'
                " VALUES ($1, $2, $3, $4, $5, $6) ON CONFLICT DO NOTHING RETURNING id",
                account,
                right,
                kind,
                subject,
                environment,
                actor,
            )
            if right_id is None:
                raise ServiceAccountError("FLOW-API-CONFLICT", "the right exists")
            await governance.append(
                con,
                "service_account_right.granted",
                object_kind="service_account",
                object_id=account,
                actor=actor,
                detail={
                    "right": right,
                    "kind": kind,
                    "subject": subject,
                    "environment": environment,
                },
            )
        return right_id

    async def revoke(self, right_id: int, *, actor: str) -> bool:
        async with self.pool.acquire() as con, con.transaction():
            row = await con.fetchrow(
                "UPDATE flow_access.service_account_rights SET revoked_at = clock_timestamp(),"
                " revoked_by = $2 WHERE id = $1 AND revoked_at IS NULL"
                ' RETURNING account, "right", kind, subject, environment',
                right_id,
                actor,
            )
            if row is None:
                return False
            await governance.append(
                con,
                "service_account_right.revoked",
                object_kind="service_account",
                object_id=row["account"],
                actor=actor,
                detail={
                    "right": row["right"],
                    "kind": row["kind"],
                    "subject": row["subject"],
                    "environment": row["environment"],
                },
            )
        return True

    async def of_account(self, account: str) -> list[dict[str, Any]]:
        rows = await self.pool.fetch(
            f"SELECT {_COLUMNS} FROM flow_access.service_account_rights"  # noqa: S608 - constant
            " WHERE account = $1 AND revoked_at IS NULL ORDER BY id",
            account,
        )
        return [dict(r) | {"created_at": r["created_at"].isoformat()} for r in rows]

    async def usable(  # noqa: PLR0913 - the facts of one principal
        self,
        *,
        service: bool,
        subject: str,
        person_id: str,
        groups: Iterable[str],
        environment: str | None,
    ) -> frozenset[str]:
        """The accounts the principal may name (``use``) in ``environment``
        (every environment when None)."""
        rows = await self.pool.fetch(
            "SELECT DISTINCT account FROM flow_access.service_account_rights"
            " WHERE revoked_at IS NULL AND \"right\" = 'use'"
            " AND ($5::text IS NULL OR environment = $5) AND ("
            " (kind = 'service' AND $1 AND subject = $2)"
            " OR (kind = 'person' AND NOT $1 AND $3 <> '' AND subject = $3)"
            " OR (kind = 'group' AND NOT $1 AND subject = ANY($4::text[])))",
            service,
            subject,
            person_id,
            sorted(groups),
            environment,
        )
        return frozenset(r["account"] for r in rows)

    @staticmethod
    async def may_assign(
        con: asyncpg.Connection, account: str, person: str, environment: str
    ) -> bool:
        """Whether ``person`` holds ``assign`` for ``account`` in ``environment``."""
        if not person:
            return False
        found = await con.fetchval(
            "SELECT 1 FROM flow_access.service_account_rights WHERE revoked_at IS NULL"
            " AND \"right\" = 'assign' AND kind = 'person' AND account = $1 AND subject = $2"
            " AND environment = $3",
            account,
            person,
            environment,
        )
        return found is not None
