"""Joiner, mover and leaver (SE-26, P-11, P-08; ADR 0061).

The person directory of Flow is fed by exactly one source of groups per
installation (``FLOW_DIRECTORY_SOURCE``):

* ``scim``: the IdP or an identity management pushes users and groups to the
  internal SCIM 2.0 endpoint of ``flow-control`` (:func:`scim_app`), which
  accepts only a bearer key from a rotatable key file;
* ``idp``: ``flow-control`` reads users, their state, their groups and their
  realm roles from the IdP through a :class:`DirectorySource`
  (:class:`KeycloakDirectory` in the platform). The roles let an approval for
  a role reach the persons of the role (addendum to ADR 0077); SCIM pushes no
  roles, so a SCIM directory records none and the token names them.

In both modes ``flow-control`` reconciles with the IdP periodically, at most
every :data:`SYNC_MAX_S` seconds (P-11): a person who is disabled or gone in
the IdP is locked even if a SCIM call was lost. Only the source may activate
a person again and only the source writes groups.

A lock takes effect on the next request: :meth:`AccessStore.principal`
refuses a locked person. :meth:`Directory.apply_locks` then runs the
effects of SE-26 once per lock: subject tokens in custody are dropped (their
``caller`` runs go to ``needs_reauth``), delegations *to* the person and an
active break-glass activation end, ownership and designations get a hand-over
task, and every secret the person set gets a rotation task (P-08). With
delegations ``flow.run`` (ADR 0137) the person's delegation ends and every run
acting as them halts with ``identity_revoked``; a reactivation revives none. Every lock
and every reactivation is an entry of the governance chain.

Flow has no ``owner`` triggers (ADR 0011, fallback SE-39 d) and no task list
before M3; both effects of SE-26 are therefore empty in M2.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import json
import logging
import re
import uuid
from collections.abc import Awaitable, Callable, Collection, Iterable, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

import asyncpg
import httpx
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from papaia_flow_services import governance
from papaia_flow_services.check_identity import CHECK_GROUP
from papaia_flow_services.exchange import ExchangeError

log = logging.getLogger("papaia_flow_services.directory")

SOURCES = ("scim", "idp")
SYNC_DEFAULT_S = 300
SYNC_MAX_S = 900  # P-11: a lock in the IdP takes effect within 15 minutes
ACTOR = "service/flow-control"
SCIM_PREFIX = "/scim/v2"
SCIM_ERROR = "urn:ietf:params:scim:api:messages:2.0:Error"
SCIM_USER = "urn:ietf:params:scim:schemas:core:2.0:User"
SCIM_GROUP = "urn:ietf:params:scim:schemas:core:2.0:Group"
SCIM_LIST = "urn:ietf:params:scim:api:messages:2.0:ListResponse"
SCIM_PATCH = "urn:ietf:params:scim:api:messages:2.0:PatchOp"
SCIM_JSON = "application/scim+json"
BODY_MAX_BYTES = 256 * 1024
_FILTER = re.compile(r'^\s*(userName|externalId|displayName)\s+eq\s+"([^"]{1,255})"\s*$')
_MEMBER_PATH = re.compile(r'^members\[value eq "([^"]{1,255})"\]$')
_KID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_HEX = re.compile(r"^[0-9a-f]{64}$")


class NobodyListedError(Exception):
    """The identity provider answered with no person at all although the
    directory has active ones: a fault of its answer, never a fact."""


class DirectoryError(Exception):
    """A refused change; ``status`` and ``scim_type`` follow RFC 7644."""

    def __init__(self, status: int, detail: str, scim_type: str | None = None) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail
        self.scim_type = scim_type


def source_of(env: dict[str, str]) -> str | None:
    source = env.get("FLOW_DIRECTORY_SOURCE", "").strip()
    if not source:
        return None
    if source not in SOURCES:
        raise ValueError(f"FLOW_DIRECTORY_SOURCE must be one of {SOURCES}")
    return source


def sync_interval(text: str | None) -> float:
    """Reconciliation interval; above P-11 the start is refused."""
    seconds = int(text) if text else SYNC_DEFAULT_S
    if not 30 <= seconds <= SYNC_MAX_S:  # noqa: PLR2004
        raise ValueError(f"FLOW_DIRECTORY_SYNC_S must be between 30 and {SYNC_MAX_S}")
    return float(seconds)


@dataclass(frozen=True)
class Person:
    person_id: str
    external_id: str
    user_name: str
    active: bool
    groups: tuple[str, ...] = ()
    # Mail address as the source reports it (ADR 0113); None: not reported
    # with this change, the stored address stays.
    mail: str | None = field(default=None, compare=False)
    # Display name as the source reports it (ADR 0124); "" the source names
    # none, None: not reported with this change, the stored name stays.
    display: str | None = field(default=None, compare=False)
    # Realm roles as the source reports them (addendum to ADR 0077); None:
    # the source reports no roles, the stored ones stay.
    roles: tuple[str, ...] | None = None


@dataclass(frozen=True)
class Standing:
    """What the access check needs: active or not, groups of the directory,
    and the roles it records (None: this directory records no roles)."""

    active: bool
    groups: frozenset[str]
    roles: frozenset[str] | None = None


async def is_check_person(con: asyncpg.Connection | asyncpg.Pool, person_id: str) -> bool:
    """Whether the reconciliation lists ``person_id`` as a check person of the smoke test."""
    return bool(
        person_id
        and await con.fetchval(
            "SELECT 1 FROM flow_directory.check_persons WHERE person_id = $1", person_id
        )
    )


async def standing(con: asyncpg.Connection | asyncpg.Pool, person_id: str) -> Standing | None:
    """Directory entry of a person, or None if the directory does not know them."""
    if not person_id:
        return None
    row = await con.fetchrow(
        "SELECT p.active, p.roles,"
        " coalesce(array_agg(m.group_name) FILTER (WHERE m.group_name IS NOT NULL),"
        " '{}') AS groups FROM flow_directory.persons p"
        " LEFT JOIN flow_directory.memberships m USING (person_id)"
        " WHERE p.person_id = $1 GROUP BY p.active, p.roles",
        person_id,
    )
    if row is None:
        return None
    roles = None if row["roles"] is None else frozenset(row["roles"])
    return Standing(bool(row["active"]), frozenset(row["groups"]), roles)


async def forget(con: asyncpg.Connection, person_id: str) -> bool:
    """Take the names of a person out of the directory (Art. 17, ADR 0087).
    The row stays with the id alone: it is what keeps a token of the person
    refused. While the account is active the source names the person again with
    the next reconciliation; from its lock on it does not."""
    active = await con.fetchval(
        "UPDATE flow_directory.persons SET user_name = person_id, display_name = NULL,"
        " forgotten_at = coalesce(forgotten_at, clock_timestamp()),"
        " roles = CASE WHEN active OR roles IS NULL THEN roles ELSE '{}' END,"
        " updated_at = clock_timestamp() WHERE person_id = $1 RETURNING active",
        person_id,
    )
    if active is False:
        await con.execute("DELETE FROM flow_directory.memberships WHERE person_id = $1", person_id)
    return active is not None


async def unknown(con: asyncpg.Connection | asyncpg.Pool, person_id: str) -> bool:
    """Whether the directory has persons and none of them is ``person_id``.
    An empty directory says nothing about anyone. A locked person is known,
    and so is a check person of the smoke test."""
    return bool(
        await con.fetchval(
            "SELECT EXISTS (SELECT 1 FROM flow_directory.persons)"
            " AND NOT EXISTS (SELECT 1 FROM flow_directory.persons WHERE person_id = $1)"
            " AND NOT EXISTS (SELECT 1 FROM flow_directory.check_persons WHERE person_id = $1)",
            person_id,
        )
    )


async def nobody_in(con: asyncpg.Connection | asyncpg.Pool, group: str) -> bool:
    """Whether the directory knows persons, but no active member of
    ``group`` (by its path, or by its last part where it is a short name).
    A directory that was never filled says nothing here: the administration
    names that."""
    return bool(
        await con.fetchval(
            "SELECT NOT EXISTS (SELECT 1 FROM flow_directory.memberships m"
            "  JOIN flow_directory.persons p USING (person_id) WHERE p.active"
            "  AND (m.group_name = $1 OR (left($1, 1) <> '/'"
            "   AND regexp_replace(m.group_name, '^.*/', '') = $1)))"
            " AND EXISTS (SELECT 1 FROM flow_directory.persons WHERE active)",
            group,
        )
    )


def _display(value: str | None) -> str | None:
    """A display name as plain text of at most 255 bytes; "" none, None not reported."""
    if value is None:
        return None
    text = " ".join("".join(c for c in value if c.isprintable()).split())
    while len(text.encode()) > 255:  # noqa: PLR2004
        text = text[:-1]
    return text


def _name_of(given: object, family: object) -> str:
    return " ".join(str(v).strip() for v in (given, family) if v and str(v).strip())


def _clean(value: object, what: str) -> str:
    text = str(value or "").strip()
    if not 1 <= len(text.encode()) <= 255:  # noqa: PLR2004
        raise DirectoryError(400, f"{what} missing or too long", "invalidValue")
    return text


# How long names stay after more than half of the accounts went at once.
FORGET_HOLD = dt.timedelta(days=7)


@dataclass
class Directory:
    pool: asyncpg.Pool
    source: str
    clock: Callable[[], dt.datetime] = field(default=lambda: dt.datetime.now(dt.UTC))
    # Told about every person the source of the installation wrote; the
    # notification outbox keeps the address from it (ADR 0113).
    on_person: Callable[[Person], Awaitable[None]] | None = None
    # Told about every new lock before it is recorded: the delegations of
    # the person end and the runs acting as them halt with identity_revoked
    # (FL-17, ADR 0137). A failure leaves the lock pending for the next round.
    on_lock: Callable[[str], Awaitable[object]] | None = None
    # User names of the check accounts of an external issuer
    # (FLOW_CHECK_ACCOUNTS): they keep the check group as their only group.
    check_accounts: frozenset[str] = frozenset()

    # -- persons ---------------------------------------------------------------------

    async def person(self, external_id: str) -> Person | None:
        row = await self.pool.fetchrow(
            "SELECT person_id, external_id, user_name, active, roles FROM flow_directory.persons"
            " WHERE external_id = $1",
            external_id,
        )
        return None if row is None else await self._with_groups(row)

    async def find(self, attribute: str, value: str) -> list[Person]:
        if attribute not in {"userName", "externalId"}:
            raise DirectoryError(400, "unsupported filter", "invalidFilter")
        rows = await self.pool.fetch(
            "SELECT person_id, external_id, user_name, active, roles FROM flow_directory.persons"
            " WHERE CASE WHEN $1 THEN user_name ELSE person_id END = $2",
            attribute == "userName",
            value,
        )
        return [await self._with_groups(r) for r in rows]

    async def persons(self) -> list[Person]:
        rows = await self.pool.fetch(
            "SELECT person_id, external_id, user_name, active, roles FROM flow_directory.persons"
            " ORDER BY person_id"
        )
        return [await self._with_groups(r) for r in rows]

    async def _with_groups(self, row: asyncpg.Record) -> Person:
        groups = await self.pool.fetch(
            "SELECT group_name FROM flow_directory.memberships WHERE person_id = $1"
            " ORDER BY group_name",
            row["person_id"],
        )
        return Person(
            row["person_id"],
            row["external_id"],
            row["user_name"],
            bool(row["active"]),
            tuple(g["group_name"] for g in groups),
            roles=None if row["roles"] is None else tuple(sorted(row["roles"])),
        )

    async def put_person(
        self, person: Person, *, origin: str, actor: str, groups: bool = False
    ) -> Person:
        """Create or replace a person. ``origin`` is the writer (``scim`` or
        ``idp``); only the source of the installation activates a person and
        writes groups; the other side may only lock."""
        source_writes = origin == self.source
        async with self.pool.acquire() as con, con.transaction():
            current = await con.fetchrow(
                "SELECT person_id, external_id, active, roles, forgotten_at"
                " FROM flow_directory.persons"
                " WHERE person_id = $1 OR external_id = $2 FOR UPDATE",
                person.person_id,
                person.external_id,
            )
            if current is not None and (
                current["person_id"] != person.person_id
                or current["external_id"] != person.external_id
            ):
                raise DirectoryError(409, "person id or external id taken", "uniqueness")
            if current is None and not source_writes:
                # The reconciliation of a SCIM installation only locks known persons.
                return person
            active = person.active if source_writes else (person.active and current["active"])
            if current is not None and current["forgotten_at"] is not None and not active:
                # Erased on request: the id stays, for the lock; names, mail
                # address, groups and roles of the source are not taken again.
                person = replace(person, user_name=person.person_id, mail="", groups=(), display="")
                person = replace(person, roles=() if person.roles is not None else None)
            # Only the source names a person; the other side leaves the name as it is.
            display = _display(person.display) if source_writes else None
            await con.execute(
                "INSERT INTO flow_directory.persons (person_id, external_id, user_name, active,"
                " source, display_name) VALUES ($1, $2, $3, $4, $5, nullif($6, ''))"
                " ON CONFLICT (person_id) DO UPDATE SET user_name = $3, active = $4,"
                " display_name = CASE WHEN $6::text IS NULL THEN persons.display_name"
                " ELSE nullif($6, '') END, updated_at = clock_timestamp()",
                person.person_id,
                person.external_id,
                person.user_name,
                active,
                self.source,
                display,
            )
            if current is not None and bool(current["active"]) != active:
                await governance.append(
                    con,
                    "person.activated" if active else "person.deactivated",
                    object_kind="person",
                    object_id=person.person_id,
                    actor=actor,
                    detail={"origin": origin},
                )
            if groups and source_writes:
                await self._replace_groups(con, person.person_id, person.groups, actor)
            if source_writes and person.roles is not None:
                before = None if current is None else current["roles"]
                await self._replace_roles(con, person.person_id, before, person.roles, actor)
        if source_writes and self.on_person is not None:
            await self.on_person(person)
        found = await self.person(person.external_id)
        assert found is not None  # noqa: S101 - written above
        return found

    async def _replace_groups(
        self, con: asyncpg.Connection, person_id: str, groups: Iterable[str], actor: str
    ) -> None:
        want = set(groups)
        have = {
            r["group_name"]
            for r in await con.fetch(
                "SELECT group_name FROM flow_directory.memberships WHERE person_id = $1",
                person_id,
            )
        }
        if want == have:
            return
        await con.execute(
            "DELETE FROM flow_directory.memberships WHERE person_id = $1 AND NOT"
            " (group_name = ANY($2::text[]))",
            person_id,
            sorted(want),
        )
        await con.executemany(
            "INSERT INTO flow_directory.memberships (person_id, group_name) VALUES ($1, $2)"
            " ON CONFLICT DO NOTHING",
            [(person_id, g) for g in sorted(want - have)],
        )
        # Mover (SE-26): group changes act on the next request and are recorded.
        await governance.append(
            con,
            "person.groups_changed",
            object_kind="person",
            object_id=person_id,
            actor=actor,
            detail={"added": len(want - have), "removed": len(have - want)},
        )

    async def _replace_roles(
        self,
        con: asyncpg.Connection,
        person_id: str,
        before: Iterable[str] | None,
        roles: Iterable[str],
        actor: str,
    ) -> None:
        want, have = set(roles), set(before or ())
        if before is not None and want == have:
            return
        await con.execute(
            "UPDATE flow_directory.persons SET roles = $2 WHERE person_id = $1",
            person_id,
            sorted(want),
        )
        if before is None:
            return  # the first record of the roles of a person: nothing moved
        # Mover (SE-26): a role taken or given acts on the next request.
        await governance.append(
            con,
            "person.roles_changed",
            object_kind="person",
            object_id=person_id,
            actor=actor,
            detail={"added": len(want - have), "removed": len(have - want)},
        )

    async def set_active(
        self, external_id: str, active: bool, *, origin: str, actor: str
    ) -> Person:
        found = await self.person(external_id)
        if found is None:
            raise DirectoryError(404, "unknown user")
        return await self.put_person(
            Person(found.person_id, found.external_id, found.user_name, active),
            origin=origin,
            actor=actor,
        )

    # -- groups (SCIM source only) -----------------------------------------------------

    def _groups_writable(self) -> None:
        if self.source != "scim":
            raise DirectoryError(403, "groups come from the IdP in this installation")

    async def group(self, group_id: str) -> dict[str, Any] | None:
        row = await self.pool.fetchrow(
            "SELECT id, display_name FROM flow_directory.groups WHERE id = $1", group_id
        )
        if row is None:
            return None
        members = await self.pool.fetch(
            "SELECT p.external_id, p.user_name FROM flow_directory.memberships m"
            " JOIN flow_directory.persons p USING (person_id) WHERE m.group_name = $1"
            " ORDER BY p.external_id",
            row["display_name"],
        )
        return {
            "id": row["id"],
            "displayName": row["display_name"],
            "members": [{"value": m["external_id"], "display": m["user_name"]} for m in members],
        }

    async def find_group(self, display_name: str) -> list[dict[str, Any]]:
        gid = await self.pool.fetchval(
            "SELECT id FROM flow_directory.groups WHERE display_name = $1", display_name
        )
        found = None if gid is None else await self.group(gid)
        return [] if found is None else [found]

    async def put_group(
        self, group_id: str | None, display_name: str, members: Sequence[str], *, actor: str
    ) -> dict[str, Any]:
        """Create (``group_id`` None) or replace a group with its members by
        external id of the persons."""
        self._groups_writable()
        name = _clean(display_name, "displayName")
        async with self.pool.acquire() as con, con.transaction():
            if group_id is None:
                group_id = str(uuid.uuid4())
                done = await con.fetchval(
                    "INSERT INTO flow_directory.groups (id, display_name) VALUES ($1, $2)"
                    " ON CONFLICT DO NOTHING RETURNING 1",
                    group_id,
                    name,
                )
                if not done:
                    raise DirectoryError(409, "group exists", "uniqueness")
                old = name
            else:
                old = await con.fetchval(
                    "SELECT display_name FROM flow_directory.groups WHERE id = $1 FOR UPDATE",
                    group_id,
                )
                if old is None:
                    raise DirectoryError(404, "unknown group")
                if old != name:
                    await con.execute(
                        "UPDATE flow_directory.groups SET display_name = $2,"
                        " updated_at = clock_timestamp() WHERE id = $1",
                        group_id,
                        name,
                    )
                    await con.execute(
                        "UPDATE flow_directory.memberships SET group_name = $2"
                        " WHERE group_name = $1",
                        old,
                        name,
                    )
            await self._set_members(con, name, members, actor)
        found = await self.group(group_id)
        assert found is not None  # noqa: S101 - written above
        return found

    async def _set_members(
        self, con: asyncpg.Connection, name: str, members: Sequence[str], actor: str
    ) -> None:
        persons = await con.fetch(
            "SELECT person_id FROM flow_directory.persons WHERE external_id = ANY($1::text[])",
            list(members),
        )
        if len(persons) != len(set(members)):
            raise DirectoryError(400, "unknown member", "invalidValue")
        want = {r["person_id"] for r in persons}
        have = {
            r["person_id"]
            for r in await con.fetch(
                "SELECT person_id FROM flow_directory.memberships WHERE group_name = $1", name
            )
        }
        for person_id in sorted(have - want):
            await con.execute(
                "DELETE FROM flow_directory.memberships WHERE person_id = $1 AND group_name = $2",
                person_id,
                name,
            )
        for person_id in sorted(want - have):
            await con.execute(
                "INSERT INTO flow_directory.memberships (person_id, group_name) VALUES ($1, $2)",
                person_id,
                name,
            )
        for person_id in sorted(want ^ have):
            await governance.append(
                con,
                "person.groups_changed",
                object_kind="person",
                object_id=person_id,
                actor=actor,
                detail={"added": int(person_id in want), "removed": int(person_id in have)},
            )

    async def patch_members(
        self, group_id: str, add: Sequence[str], remove: Sequence[str], *, actor: str
    ) -> dict[str, Any]:
        self._groups_writable()
        current = await self.group(group_id)
        if current is None:
            raise DirectoryError(404, "unknown group")
        members = [m["value"] for m in current["members"] if m["value"] not in set(remove)]
        members += [m for m in add if m not in members]
        return await self.put_group(group_id, current["displayName"], members, actor=actor)

    async def delete_group(self, group_id: str, *, actor: str) -> None:
        self._groups_writable()
        async with self.pool.acquire() as con, con.transaction():
            name = await con.fetchval(
                "DELETE FROM flow_directory.groups WHERE id = $1 RETURNING display_name", group_id
            )
            if name is None:
                raise DirectoryError(404, "unknown group")
            await self._set_members(con, name, [], actor)

    # -- reconciliation with the IdP ------------------------------------------------------

    async def _refuse_nobody(self, listed: Sequence[Person]) -> None:
        """Check persons of the smoke test are no sign that the answer holds
        the persons of the installation, and need no protection themselves."""
        people = any(
            p.user_name not in self.check_accounts and CHECK_GROUP not in p.groups for p in listed
        )
        if not people and await self.pool.fetchval(
            "SELECT EXISTS (SELECT 1 FROM flow_directory.persons"
            " WHERE active AND NOT (user_name = ANY($1::text[])))",
            sorted(self.check_accounts),
        ):
            raise NobodyListedError("the identity provider lists no person")

    async def reconcile(self, listed: Sequence[Person], *, actor: str = ACTOR) -> dict[str, int]:
        """Apply a complete listing of the IdP. A person the IdP no longer knows
        is locked; in an ``idp`` installation the listing is the source of
        state and groups.

        Check persons of the smoke test (members of the check group who are
        no configured check account) never join the person list: they are
        kept in ``check_persons`` until the IdP no longer lists them. A
        configured check account keeps the check group as its only group.

        A listing of nobody is refused while the directory has active persons
        (:class:`NobodyListedError`): it would lock everyone."""
        await self._refuse_nobody(listed)
        seen = set()
        counts = {"persons": 0, "locked": 0, "check_persons": 0}
        check: list[Person] = []
        for person in listed:
            if person.user_name in self.check_accounts:
                person = replace(person, groups=(CHECK_GROUP,))  # noqa: PLW2901
            elif CHECK_GROUP in person.groups:
                check.append(person)
                continue
            seen.add(person.person_id)
            try:
                await self.put_person(person, origin="idp", actor=actor, groups=True)
            except DirectoryError as exc:
                log.warning("reconciliation skipped a person: %s", exc.detail)
                continue
            counts["persons"] += 1
        gone = await self.pool.fetch(
            "SELECT external_id FROM flow_directory.persons WHERE active"
            " AND NOT (person_id = ANY($1::text[]))",
            sorted(seen),
        )
        for row in gone:
            # Gone in the IdP: a leaver, also when the SCIM delete was lost.
            await self.set_active(row["external_id"], False, origin=self.source, actor=actor)
            counts["locked"] += 1
        await self._forget_gone(seen)
        counts["check_persons"] = await self._check_persons(check, actor)
        return counts

    async def _forget_gone(self, seen: Collection[str]) -> None:
        """Take the names of persons without an account out of the directory.

        Not in the round that finds them gone: only once their lock took
        effect (``locked_at``), so an account missing in one answer alone keeps
        its name. When more accounts went in the last :data:`FORGET_HOLD` than
        are active now, the answer may be short of some: their names stay that
        long, with a warning in every round, and go after it. A person the
        identity provider lists again is named again."""
        rows = await self.pool.fetch(
            "SELECT person_id, external_id, locked_at > $2 AS recent FROM flow_directory.persons"
            " WHERE NOT active AND locked_at IS NOT NULL AND NOT (person_id = ANY($1::text[]))"
            " AND (user_name <> person_id OR display_name IS NOT NULL)",
            sorted(seen),
            self.clock() - FORGET_HOLD,
        )
        recent = sum(1 for r in rows if r["recent"])
        active = await self.pool.fetchval(
            "SELECT count(*) FROM flow_directory.persons WHERE active"
        )
        if recent > active:
            log.warning(
                "%d accounts went at once and %d are left: their names stay for %d days."
                " Check whether the identity provider lists every person",
                recent,
                active,
                FORGET_HOLD.days,
            )
            rows = [r for r in rows if not r["recent"]]
        for row in rows:
            person, external = str(row["person_id"]), str(row["external_id"])
            await self.pool.execute(
                "UPDATE flow_directory.persons SET user_name = person_id, display_name = NULL,"
                " updated_at = clock_timestamp() WHERE person_id = $1 AND NOT active",
                person,
            )
            if self.on_person is not None:
                # No mail address either.
                await self.on_person(Person(person, external, person, False, mail=""))
        if rows:
            log.info("names of %d persons without an account removed", len(rows))

    async def _check_persons(self, listed: Sequence[Person], actor: str) -> int:
        """The check persons the IdP lists now; one chain entry per one
        that appears or goes."""
        want = {p.person_id: p.user_name for p in listed if p.active}
        async with self.pool.acquire() as con, con.transaction():
            gone = await con.fetch(
                "DELETE FROM flow_directory.check_persons"
                " WHERE NOT (person_id = ANY($1::text[])) RETURNING person_id",
                sorted(want),
            )
            for row in gone:
                await governance.append(
                    con,
                    "check_person.gone",
                    object_kind="person",
                    object_id=row["person_id"],
                    actor=actor,
                )
            for person_id, user_name in sorted(want.items()):
                new = await con.fetchval(
                    "INSERT INTO flow_directory.check_persons (person_id, user_name)"
                    " VALUES ($1, $2) ON CONFLICT (person_id) DO NOTHING RETURNING 1",
                    person_id,
                    user_name,
                )
                if new:
                    await governance.append(
                        con,
                        "check_person.seen",
                        object_kind="person",
                        object_id=person_id,
                        actor=actor,
                    )
        return len(want)

    async def filled(self) -> bool:
        """Whether a person was ever recorded: a person who is gone in the IdP
        stays recorded as locked."""
        return bool(
            await self.pool.fetchval("SELECT EXISTS (SELECT 1 FROM flow_directory.persons)")
        )

    # -- effects of a lock (SE-26, P-11) -----------------------------------------------

    async def apply_locks(self, *, actor: str = ACTOR) -> int:
        """Runs the effects of every new lock once; returns the persons handled."""
        handled = 0
        async with self.pool.acquire() as con:
            pending = await con.fetch(
                "SELECT person_id FROM flow_directory.persons"
                " WHERE NOT active AND locked_at IS NULL"
            )
            for row in pending:
                async with con.transaction():
                    person = row["person_id"]
                    if not await con.fetchval(
                        "SELECT 1 FROM flow_directory.persons WHERE person_id = $1"
                        " AND NOT active AND locked_at IS NULL FOR UPDATE SKIP LOCKED",
                        person,
                    ):
                        continue
                    detail = await _lock_effects(con, person, actor)
                    if self.on_lock is not None:
                        await self.on_lock(person)
                    await con.execute(
                        "UPDATE flow_directory.persons SET locked_at = clock_timestamp()"
                        " WHERE person_id = $1",
                        person,
                    )
                    await governance.append(
                        con,
                        "person.locked",
                        object_kind="person",
                        object_id=person,
                        actor=actor,
                        detail=detail,
                    )
                    handled += 1
            # Active again: the next lock runs its effects again.
            await con.execute(
                "UPDATE flow_directory.persons SET locked_at = NULL"
                " WHERE active AND locked_at IS NOT NULL"
            )
        return handled

    # -- follow-up tasks -----------------------------------------------------------------

    async def tasks(self, *, open_only: bool = True) -> list[dict[str, Any]]:
        rows = await self.pool.fetch(
            "SELECT id, kind, person_id, object_kind, object_id, created_at, done_by, done_at,"
            " note FROM flow_directory.tasks WHERE NOT $1 OR done_at IS NULL ORDER BY id",
            open_only,
        )
        return [dict(r) for r in rows]


async def _lock_effects(con: asyncpg.Connection, person: str, actor: str) -> dict[str, int]:
    tokens = 0
    if await con.fetchval("SELECT to_regclass('flow_broker.subject_tokens') IS NOT NULL"):
        # Custody ends: the 'caller' runs of the person go to needs_reauth (SE-08).
        tokens = len(
            await con.fetch(
                "DELETE FROM flow_broker.subject_tokens WHERE person_id = $1 RETURNING run_id",
                person,
            )
        )
    delegations = len(
        await con.fetch(
            "UPDATE flow_access.delegations SET ended_at = clock_timestamp(), ended_by = $2"
            " WHERE delegate = $1 AND ended_at IS NULL RETURNING id",
            person,
            actor,
        )
    )
    breakglass = len(
        await con.fetch(
            "UPDATE flow_access.breakglass SET ended_at = clock_timestamp(), ended_by = $2"
            " WHERE person = $1 AND ended_at IS NULL RETURNING id",
            person,
            actor,
        )
    )
    folders = await con.fetch(
        "SELECT folder FROM flow_access.bindings WHERE kind = 'person' AND subject = $1"
        " AND role = 'owner' AND revoked_at IS NULL"
        " UNION SELECT folder FROM flow_access.designations WHERE person = $1"
        " AND revoked_at IS NULL",
        person,
    )
    secrets: list[asyncpg.Record] = []
    if await con.fetchval("SELECT to_regclass('flow_secrets.secret_values') IS NOT NULL"):
        secrets = await con.fetch(
            "SELECT connection || '/' || name AS id FROM flow_secrets.secret_values"
            " WHERE set_by = $1",
            person,
        )
    tasks = [("hand_over_ownership", "folder", r["folder"]) for r in folders]
    tasks += [("rotate_secret", "secret", r["id"]) for r in secrets]
    for kind, object_kind, object_id in tasks:
        await con.execute(
            "INSERT INTO flow_directory.tasks (kind, person_id, object_kind, object_id)"
            " VALUES ($1, $2, $3, $4) ON CONFLICT DO NOTHING",
            kind,
            person,
            object_kind,
            object_id,
        )
    return {
        "subject_tokens": tokens,
        "delegations_ended": delegations,
        "breakglass_ended": breakglass,
        "hand_over_tasks": len(folders),
        "rotation_tasks": len(secrets),
    }


# -- IdP side ----------------------------------------------------------------------------


@runtime_checkable
class DirectorySource(Protocol):
    """Who exists in the IdP and whether they are enabled, for the periodic
    reconciliation (P-11; ADR 0109). :class:`KeycloakDirectory` is the
    adapter of the platform. ``listing`` raises on any error, so an
    incomplete listing never locks anyone."""

    async def listing(self) -> list[Person]: ...


@dataclass
class KeycloakDirectory:
    """Users, state, groups and realm roles from the Keycloak admin API, read
    with the token of the IdP client of the directory (role ``view-users``
    only: it reads the role mappings of a user, never the roles of the
    realm)."""

    http: httpx.AsyncClient
    admin_base: str  # e.g. http://keycloak:8080/admin/realms/flow-dev
    token: Callable[[], Awaitable[str]]
    page: int = 100

    async def _get(self, path: str, bearer: str, params: dict[str, Any] | None = None) -> Any:
        answer = await self.http.get(
            f"{self.admin_base}{path}",
            params=params,
            headers={"Authorization": f"Bearer {bearer}"},
        )
        answer.raise_for_status()
        return answer.json()

    async def listing(self) -> list[Person]:
        """All persons; ``person_id`` is the Keycloak user id (ADR 0069).
        Service accounts are no persons. Raises on any error, so an incomplete
        listing never locks anyone."""
        bearer = await self.token()
        out: list[Person] = []
        first = 0
        while True:
            users = await self._get(
                "/users",
                bearer,
                {"first": first, "max": self.page, "briefRepresentation": "false"},
            )
            if not isinstance(users, list):
                raise ValueError("unexpected answer of the IdP")
            for user in users:
                if user.get("serviceAccountClientId"):
                    continue
                person_id = str(user.get("id") or "")
                if not person_id:
                    continue
                groups = await self._get(f"/users/{user['id']}/groups", bearer)
                # Effective realm roles, also those a composite role gives:
                # what the token of the person carries.
                mapped = await self._get(
                    f"/users/{user['id']}/role-mappings/realm/composite", bearer
                )
                if not isinstance(mapped, list):
                    raise ValueError("unexpected answer of the IdP")
                out.append(
                    Person(
                        str(person_id),
                        str(user["id"]),
                        str(user.get("username") or person_id),
                        bool(user.get("enabled")),
                        tuple(sorted(str(g.get("path") or g.get("name")) for g in groups)),
                        str(user.get("email") or ""),
                        _name_of(user.get("firstName"), user.get("lastName")),
                        roles=tuple(sorted({str(r.get("name")) for r in mapped if r.get("name")})),
                    )
                )
            if len(users) < self.page:
                return out
            first += self.page


def listing_failure(exc: BaseException, reader: object) -> str:
    """Why a listing failed, for the log and the smoke test: the HTTP status
    and the address asked (the administration base of the reader, else the
    address without its query), the refusal of the token, or the class of the
    error. Never a token, never the text of an answer or of the error."""
    base = str(getattr(reader, "admin_base", "") or "")
    if isinstance(exc, NobodyListedError):
        return f"no person listed by {base}" if base else "no person listed"
    if isinstance(exc, httpx.HTTPStatusError):
        asked = str(exc.request.url.copy_with(query=None, fragment=None))
        where = base if base and asked.startswith(base) else asked
        return f"HTTP {exc.response.status_code} from {where}"
    if isinstance(exc, ExchangeError):
        detail = exc.detail if exc.detail.isdigit() else ""
        said = f"token of the directory client {exc.reason}" + (f" ({detail})" if detail else "")
        return f"{said} for {base}" if base else said
    return f"{type(exc).__name__} at {base}" if base else type(exc).__name__


# -- internal SCIM endpoint ---------------------------------------------------------------


@dataclass
class ScimKeys:
    """Bearer keys of SCIM clients: lines ``<kid> <sha256 hex of the key>``.
    Several lines allow a rotation without downtime; the file is read again
    when it changes."""

    path: Path
    _mtime: float = -1.0
    _keys: dict[str, bytes] = field(default_factory=dict)

    def _load(self) -> None:
        mtime = self.path.stat().st_mtime
        if mtime == self._mtime:
            return
        keys = {}
        for raw in self.path.read_text("utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            kid, _, digest = line.partition(" ")
            digest = digest.strip()
            if not _KID.match(kid) or not _HEX.match(digest):
                raise ValueError(f"{self.path}: invalid line")
            keys[kid] = bytes.fromhex(digest)
        self._keys, self._mtime = keys, mtime

    def match(self, presented: str) -> str | None:
        """The kid of the key, or None."""
        try:
            self._load()
        except (OSError, ValueError):
            log.warning("SCIM key file unreadable; every call is refused")
            return None
        digest = hashlib.sha256(presented.encode()).digest()
        found = None
        for kid, want in self._keys.items():
            if hmac.compare_digest(digest, want):
                found = kid
        return found


def _error(status: int, detail: str, scim_type: str | None = None) -> JSONResponse:
    body: dict[str, Any] = {"schemas": [SCIM_ERROR], "status": str(status), "detail": detail}
    if scim_type:
        body["scimType"] = scim_type
    return JSONResponse(body, status_code=status, media_type=SCIM_JSON)


def _user_rep(person: Person) -> dict[str, Any]:
    return {
        "schemas": [SCIM_USER],
        "id": person.external_id,
        "externalId": person.person_id,
        "userName": person.user_name,
        "active": person.active,
        "groups": [{"display": g} for g in person.groups],
        "meta": {"resourceType": "User"},
    }


def _display_of(body: dict[str, Any]) -> str | None:
    """displayName, else name.formatted, else given and family name of a SCIM
    user; None when the body names nobody (the stored name stays)."""
    shown = body.get("displayName")
    if isinstance(shown, str) and shown.strip():
        return shown
    name = body.get("name")
    if not isinstance(name, dict):
        return None
    formatted = name.get("formatted")
    if isinstance(formatted, str) and formatted.strip():
        return formatted
    return _name_of(name.get("givenName"), name.get("familyName")) or None


def _mail_of(body: dict[str, Any]) -> str:
    """The primary (else the first) work address of a SCIM user; empty: none."""
    entries = [e for e in body.get("emails") or [] if isinstance(e, dict)]
    entries.sort(key=lambda e: not e.get("primary"))
    return str(entries[0].get("value") or "") if entries else ""


def _group_rep(group: dict[str, Any]) -> dict[str, Any]:
    return {"schemas": [SCIM_GROUP], **group, "meta": {"resourceType": "Group"}}


def _list(resources: list[dict[str, Any]]) -> JSONResponse:
    return JSONResponse(
        {
            "schemas": [SCIM_LIST],
            "totalResults": len(resources),
            "startIndex": 1,
            "itemsPerPage": len(resources),
            "Resources": resources,
        },
        media_type=SCIM_JSON,
    )


def _active_of(value: object) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.lower() in {"true", "false"}:
        return value.lower() == "true"
    raise DirectoryError(400, "active must be a boolean", "invalidValue")


def _patch_active(body: dict[str, Any]) -> bool | None:
    active: bool | None = None
    for op in body.get("Operations") or []:
        kind = str(op.get("op", "")).lower()
        path = op.get("path")
        value = op.get("value")
        if kind not in {"replace", "add"}:
            raise DirectoryError(400, "unsupported patch operation", "invalidSyntax")
        if path == "active":
            active = _active_of(value)
        elif path is None and isinstance(value, dict) and set(value) <= {"active"}:
            active = _active_of(value.get("active"))
        else:
            raise DirectoryError(400, "only active can be patched", "mutability")
    return active


def _member_ops(body: dict[str, Any]) -> tuple[list[str], list[str]]:
    add: list[str] = []
    remove: list[str] = []
    for op in body.get("Operations") or []:
        kind = str(op.get("op", "")).lower()
        path = str(op.get("path") or "")
        values = [str(v.get("value")) for v in (op.get("value") or []) if isinstance(v, dict)]
        if kind == "add" and path == "members":
            add += values
        elif kind == "remove" and path == "members":
            remove += values
        elif kind == "remove" and (m := _MEMBER_PATH.match(path)):
            remove.append(m.group(1))
        else:
            raise DirectoryError(400, "only members can be patched", "invalidSyntax")
    return add, remove


def scim_app(directory: Directory, keys: ScimKeys) -> Starlette:  # noqa: C901, PLR0915 - one router
    """SCIM 2.0 (RFC 7643/7644) for Users and Groups; internal network only
    (T-63: without a key 401). The ``externalId`` of a user is the
    ``person_id`` of Flow and cannot change."""

    async def authed(request: Request) -> str | Response:
        auth = request.headers.get("authorization", "")
        kid = keys.match(auth[7:].strip()) if auth.lower().startswith("bearer ") else None
        if kid is None:
            return _error(401, "no valid key")
        return f"service/scim:{kid}"

    async def body_of(request: Request) -> dict[str, Any]:
        raw = await request.body()
        if len(raw) > BODY_MAX_BYTES:
            raise DirectoryError(413, "body too large")
        try:
            body = json.loads(raw or b"{}")
        except json.JSONDecodeError as exc:
            raise DirectoryError(400, "no JSON", "invalidSyntax") from exc
        if not isinstance(body, dict):
            raise DirectoryError(400, "no object", "invalidSyntax")
        return body

    def wrap(
        handler: Callable[[Request, str], Awaitable[Response]],
    ) -> Callable[[Request], Awaitable[Response]]:
        async def endpoint(request: Request) -> Response:
            actor = await authed(request)
            if isinstance(actor, Response):
                return actor
            try:
                return await handler(request, actor)
            except DirectoryError as exc:
                return _error(exc.status, exc.detail, exc.scim_type)

        return endpoint

    async def users(request: Request, actor: str) -> Response:
        if request.method == "GET":
            text = request.query_params.get("filter")
            if text is None:
                return _list([_user_rep(p) for p in await directory.persons()])
            m = _FILTER.match(text)
            if m is None:
                raise DirectoryError(400, "unsupported filter", "invalidFilter")
            return _list([_user_rep(p) for p in await directory.find(m.group(1), m.group(2))])
        body = await body_of(request)
        person = Person(
            _clean(body.get("externalId"), "externalId"),
            str(uuid.uuid4()),
            _clean(body.get("userName"), "userName"),
            _active_of(body.get("active", True)),
            mail=_mail_of(body),
            display=_display_of(body),
        )
        if await directory.find("externalId", person.person_id):
            raise DirectoryError(409, "user exists", "uniqueness")
        created = await directory.put_person(person, origin="scim", actor=actor)
        return JSONResponse(_user_rep(created), status_code=201, media_type=SCIM_JSON)

    async def user(request: Request, actor: str) -> Response:
        uid = request.path_params["uid"]
        found = await directory.person(uid)
        if found is None:
            raise DirectoryError(404, "unknown user")
        if request.method == "GET":
            return JSONResponse(_user_rep(found), media_type=SCIM_JSON)
        if request.method == "DELETE":
            # Deprovisioning is a lock; the entry stays for the lock effects.
            await directory.set_active(uid, False, origin="scim", actor=actor)
            return Response(status_code=204)
        body = await body_of(request)
        if request.method == "PATCH":
            active = _patch_active(body)
            if active is not None:
                found = await directory.set_active(uid, active, origin="scim", actor=actor)
            return JSONResponse(_user_rep(found), media_type=SCIM_JSON)
        if _clean(body.get("externalId", found.person_id), "externalId") != found.person_id:
            raise DirectoryError(400, "externalId is immutable", "mutability")
        replaced = Person(
            found.person_id,
            uid,
            _clean(body.get("userName"), "userName"),
            _active_of(body.get("active", True)),
            found.groups,
            _mail_of(body),
            _display_of(body),
        )
        return JSONResponse(
            _user_rep(await directory.put_person(replaced, origin="scim", actor=actor)),
            media_type=SCIM_JSON,
        )

    def members_of(body: dict[str, Any]) -> list[str]:
        return [str(m.get("value")) for m in body.get("members") or [] if isinstance(m, dict)]

    async def groups(request: Request, actor: str) -> Response:
        if request.method == "GET":
            text = request.query_params.get("filter")
            m = _FILTER.match(text or "")
            if m is None or m.group(1) != "displayName":
                raise DirectoryError(400, "unsupported filter", "invalidFilter")
            return _list([_group_rep(g) for g in await directory.find_group(m.group(2))])
        body = await body_of(request)
        created = await directory.put_group(
            None, str(body.get("displayName", "")), members_of(body), actor=actor
        )
        return JSONResponse(_group_rep(created), status_code=201, media_type=SCIM_JSON)

    async def group(request: Request, actor: str) -> Response:
        gid = request.path_params["gid"]
        if request.method == "GET":
            found = await directory.group(gid)
            if found is None:
                raise DirectoryError(404, "unknown group")
            return JSONResponse(_group_rep(found), media_type=SCIM_JSON)
        if request.method == "DELETE":
            await directory.delete_group(gid, actor=actor)
            return Response(status_code=204)
        body = await body_of(request)
        if request.method == "PATCH":
            add, remove = _member_ops(body)
            changed = await directory.patch_members(gid, add, remove, actor=actor)
        else:
            changed = await directory.put_group(
                gid, str(body.get("displayName", "")), members_of(body), actor=actor
            )
        return JSONResponse(_group_rep(changed), media_type=SCIM_JSON)

    return Starlette(
        routes=[
            Route(f"{SCIM_PREFIX}/Users", wrap(users), methods=["GET", "POST"]),
            Route(
                f"{SCIM_PREFIX}/Users/{{uid}}",
                wrap(user),
                methods=["GET", "PUT", "PATCH", "DELETE"],
            ),
            Route(f"{SCIM_PREFIX}/Groups", wrap(groups), methods=["GET", "POST"]),
            Route(
                f"{SCIM_PREFIX}/Groups/{{gid}}",
                wrap(group),
                methods=["GET", "PUT", "PATCH", "DELETE"],
            ),
        ]
    )
