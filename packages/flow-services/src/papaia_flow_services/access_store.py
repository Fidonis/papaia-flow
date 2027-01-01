"""Access store on PostgreSQL (M2 WP2, ADR 0042): folders and bindings.

The store keeps the folder tree and the bindings of part 3.3 and loads the
bindings of a caller on every request, so a revocation takes effect on the
next request. Every change of a binding runs in one transaction that locks
the folder row first and then checks the owner rules of
:func:`papaia_flow_access.model.binding_problems` for that folder and
environment; two concurrent changes on one folder are serialised.

The store does not decide who may change bindings; the API checks
``manage_bindings`` before it calls the store.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from typing import Any

import asyncpg

from papaia_flow_access.delegation import (
    DEFAULT_MAX_DAYS,
    DELEGABLE_ROLES,
    Delegation,
    DelegationError,
    acting_principal,
    check_new,
    check_renewal,
)
from papaia_flow_access.model import (
    CHECK_FOLDER,
    ENVIRONMENTS,
    Binding,
    BreakGlass,
    FolderError,
    FolderRole,
    Principal,
    RealmRole,
    Share,
    ShareLevel,
    SubjectKind,
    binding_problems,
    folder_path,
    in_check_folder,
    within,
)
from papaia_flow_engine.migrate import migrate
from papaia_flow_services import governance
from papaia_flow_services.check_identity import BUNDLED_OWNER, CHECK_GROUP
from papaia_flow_services.directory import is_check_person, standing
from papaia_flow_services.oidc import Principal as TokenPrincipal
from papaia_flow_services.outage import host_locked
from papaia_flow_services.service_accounts import ServiceAccountRights

PACKAGE = "papaia_flow_services.access_migrations"
TABLE = "flow_access_migrations"
DESIGNATIONS = ("data_owner", "dpo", "works_council")


class AccessStoreError(Exception):
    """A rejected change; ``code`` is a reason without object names."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


async def migrate_access(con: asyncpg.Connection) -> list[int]:
    return await migrate(con, package=PACKAGE, table=TABLE)


def _binding(row: asyncpg.Record) -> Binding:
    return Binding(
        SubjectKind(row["kind"]),
        row["subject"],
        row["folder"],
        FolderRole(row["role"]),
        row["environment"],
    )


_ACTIVE = "SELECT id, kind, subject, folder, role, environment FROM flow_access.bindings"
_SHARES = (
    "SELECT id, folder, workflow, kind, subject, level, environment, until, created_by,"
    " created_at FROM flow_access.shares"
)


def _share(row: asyncpg.Record) -> Share:
    return Share(
        SubjectKind(row["kind"]),
        row["subject"],
        ShareLevel(row["level"]),
        row["environment"],
        folder=row["folder"] or "",
        workflow=row["workflow"] or "",
        until=row["until"],
    )


def share_row(row: asyncpg.Record) -> dict[str, object]:
    """A share as the API names it."""
    until = row["until"]
    return {
        "id": int(row["id"]),
        "folder": row["folder"],
        "workflow": row["workflow"],
        "kind": row["kind"],
        "subject": row["subject"],
        "level": row["level"],
        "environment": row["environment"],
        "until": until.isoformat() if until else None,
        "created_by": row["created_by"],
        "created_at": row["created_at"].isoformat(),
    }


@dataclass
class AccessStore:
    pool: asyncpg.Pool
    # Longest deputy period of the installation (PAPAIA_DEPUTY_MAX_DAYS,
    # ADR 0126); checked when a delegation is made or renewed.
    deputy_max_days: int = DEFAULT_MAX_DAYS
    # User names of the check accounts of an external issuer
    # (FLOW_CHECK_ACCOUNTS): they get the check grant only.
    check_accounts: frozenset[str] = frozenset()
    # User name of check identity C (check_identity.owner_of): the data owner
    # of the check folder, the one designation the check folder knows.
    check_owner: str = BUNDLED_OWNER

    def refusal(self, code: str) -> dict[str, Any]:
        """Facts a refusal names besides its code: the configured deputy
        period for a period that is too long (ADR 0126)."""
        return {"max_days": self.deputy_max_days} if code == "delegation_too_long" else {}

    async def folders(self) -> list[str]:
        rows = await self.pool.fetch("SELECT path FROM flow_access.folders ORDER BY path")
        return [r["path"] for r in rows]

    async def folder_rows(self) -> list[dict[str, Any]]:
        """Every regular folder below the root with its parent and display
        name (ADR 0210); the root and the check folder are left out."""
        rows = await self.pool.fetch(
            "SELECT path, parent, title FROM flow_access.folders"
            " WHERE path <> '/' AND kind = 'regular' ORDER BY path"
        )
        return [dict(r) for r in rows]

    async def exists(self, path: str) -> bool:
        return bool(
            await self.pool.fetchval("SELECT 1 FROM flow_access.folders WHERE path = $1", path)
        )

    async def set_title(self, path: str, title: str | None, *, actor: str) -> str | None:
        """Change the display name of a folder, never its path (ADR 0210);
        ``None`` goes back to the last segment. Returns the name before."""
        if path == "/" or in_check_folder(path):
            raise AccessStoreError("check_folder" if path != "/" else "folder_root")
        async with self.pool.acquire() as con, con.transaction():
            row = await con.fetchrow(
                "SELECT title FROM flow_access.folders WHERE path = $1 FOR UPDATE", path
            )
            if row is None:
                raise AccessStoreError("folder_unknown")
            before: str | None = row["title"]
            if before == title:
                return before
            await con.execute(
                "UPDATE flow_access.folders SET title = $2 WHERE path = $1", path, title
            )
            await governance.append(
                con,
                "folder.titled",
                object_kind="folder",
                object_id=path,
                actor=actor,
                detail={"before": before, "after": title},
            )
        return before

    async def private_folders(self, folders: list[str], environment: str) -> set[str]:
        """Of ``folders``, those :meth:`private` calls private, with one read."""
        return set(await self.private_holders(folders, environment))

    async def private_holders(self, folders: list[str], environment: str) -> dict[str, str]:
        """Of ``folders``, the private ones with the one person who reaches
        each (bindings at the root left out), with one read."""
        rows = await self.pool.fetch(
            "SELECT kind, subject, folder FROM flow_access.bindings"
            " WHERE environment = $1 AND revoked_at IS NULL AND folder <> '/'",
            environment,
        )
        out: dict[str, str] = {}
        for folder in folders:
            reaching = {(r["kind"], r["subject"]) for r in rows if within(folder, r["folder"])}
            if len(reaching) == 1 and next(iter(reaching))[0] == "person":
                out[folder] = str(next(iter(reaching))[1])
        return out

    async def create_folder(self, path: str, *, actor: str) -> None:
        try:
            parts = folder_path(path)
        except FolderError as exc:
            raise AccessStoreError("folder_invalid") from exc
        if not parts:
            raise AccessStoreError("folder_exists")
        if in_check_folder(path):
            # Neither a second check folder nor a folder below it (ADR 0176).
            raise AccessStoreError("check_folder")
        parent = "/" + "/".join(parts[:-1])
        async with self.pool.acquire() as con, con.transaction():
            if not await con.fetchval(
                "SELECT 1 FROM flow_access.folders WHERE path = $1 FOR SHARE", parent
            ):
                raise AccessStoreError("parent_missing")
            done = await con.fetchval(
                "INSERT INTO flow_access.folders (path, parent, created_by) VALUES ($1, $2, $3)"
                " ON CONFLICT (path) DO NOTHING RETURNING 1",
                path,
                parent,
                actor,
            )
            if not done:
                raise AccessStoreError("folder_exists")
            await governance.append(
                con, "folder.created", object_kind="folder", object_id=path, actor=actor
            )

    async def bindings(self, folder: str, environment: str | None = None) -> list[Binding]:
        rows = await self.pool.fetch(
            _ACTIVE + " WHERE folder = $1 AND revoked_at IS NULL"
            " AND ($2::text IS NULL OR environment = $2) ORDER BY id",
            folder,
            environment,
        )
        return [_binding(r) for r in rows]

    async def listing(self, folder: str, environment: str | None = None) -> list[dict[str, object]]:
        """Active bindings of a folder with their ids (for the API)."""
        rows = await self.pool.fetch(
            _ACTIVE + " WHERE folder = $1 AND revoked_at IS NULL"
            " AND ($2::text IS NULL OR environment = $2) ORDER BY id",
            folder,
            environment,
        )
        return [dict(r) for r in rows]

    async def binding(self, binding_id: int) -> Binding | None:
        """An active binding by id."""
        row = await self.pool.fetchrow(
            _ACTIVE + " WHERE id = $1 AND revoked_at IS NULL", binding_id
        )
        return None if row is None else _binding(row)

    async def _check(self, con: asyncpg.Connection, folder: str, environment: str) -> None:
        rows = await con.fetch(
            _ACTIVE + " WHERE folder = $1 AND environment = $2 AND revoked_at IS NULL",
            folder,
            environment,
        )
        problems = binding_problems(_binding(r) for r in rows)
        if problems:
            raise AccessStoreError(problems[0][2])

    async def _lock(self, con: asyncpg.Connection, folder: str) -> None:
        """Lock the row of ``folder`` before a right on it changes. Rights in
        the check folder come from the check grant only (ADR 0176): no
        binding, share, designation or delegation names it."""
        if in_check_folder(folder):
            raise AccessStoreError("check_folder")
        if not await con.fetchval(
            "SELECT 1 FROM flow_access.folders WHERE path = $1 FOR UPDATE", folder
        ):
            raise AccessStoreError("folder_unknown")

    async def bind(  # noqa: PLR0917 - the columns of one binding
        self,
        kind: SubjectKind,
        subject: str,
        folder: str,
        role: FolderRole,
        environment: str,
        actor: str,
    ) -> int:
        try:
            Binding(kind, subject, folder, role, environment)
        except ValueError as exc:
            raise AccessStoreError("binding_invalid") from exc
        async with self.pool.acquire() as con, con.transaction():
            await self._lock(con, folder)
            binding_id = await con.fetchval(
                "INSERT INTO flow_access.bindings"
                " (kind, subject, folder, role, environment, created_by)"
                " VALUES ($1, $2, $3, $4, $5, $6)"
                " ON CONFLICT (kind, subject, folder, role, environment)"
                " WHERE revoked_at IS NULL DO NOTHING RETURNING id",
                kind.value,
                subject,
                folder,
                role.value,
                environment,
                actor,
            )
            if binding_id is None:
                raise AccessStoreError("binding_exists")
            await self._check(con, folder, environment)
            await governance.append(
                con,
                "binding.created",
                object_kind="folder",
                object_id=folder,
                actor=actor,
                detail={
                    "binding": int(binding_id),
                    "subject_kind": kind.value,
                    "subject": subject,
                    "role": role.value,
                    "environment": environment,
                },
            )
            return int(binding_id)

    async def revoke(self, binding_id: int, *, actor: str) -> None:
        async with self.pool.acquire() as con, con.transaction():
            row = await con.fetchrow(
                "SELECT folder, environment FROM flow_access.bindings"
                " WHERE id = $1 AND revoked_at IS NULL",
                binding_id,
            )
            if row is None:
                raise AccessStoreError("binding_unknown")
            await self._lock(con, row["folder"])
            done = await con.fetchval(
                "UPDATE flow_access.bindings SET revoked_at = clock_timestamp(), revoked_by = $2"
                " WHERE id = $1 AND revoked_at IS NULL RETURNING 1",
                binding_id,
                actor,
            )
            if not done:
                raise AccessStoreError("binding_unknown")
            await self._check(con, row["folder"], row["environment"])
            await governance.append(
                con,
                "binding.revoked",
                object_kind="folder",
                object_id=row["folder"],
                actor=actor,
                detail={"binding": binding_id, "environment": row["environment"]},
            )

    # -- shares of the library (FL-03, ADR 0156) ---------------------------------------

    async def share(self, share: Share, *, actor: str) -> int:
        """Store ``share``; the API decided before that ``actor`` may give it.
        The same share of the same subject is not stored twice."""
        async with self.pool.acquire() as con, con.transaction():
            if share.folder:
                await self._lock(con, share.folder)
            share_id = await con.fetchval(
                "INSERT INTO flow_access.shares (folder, workflow, kind, subject, level,"
                " environment, until, created_by)"
                " SELECT $1, $2, $3, $4, $5, $6, $7, $8 WHERE NOT EXISTS ("
                " SELECT 1 FROM flow_access.shares WHERE revoked_at IS NULL"
                " AND folder IS NOT DISTINCT FROM $1 AND workflow IS NOT DISTINCT FROM $2"
                " AND kind = $3 AND subject = $4 AND level = $5 AND environment = $6"
                " AND until IS NOT DISTINCT FROM $7) RETURNING id",
                share.folder or None,
                share.workflow or None,
                share.kind.value,
                share.subject,
                share.level.value,
                share.environment,
                share.until,
                actor,
            )
            if share_id is None:
                raise AccessStoreError("share_exists")
            # The stored deployment the share was made on: the version of
            # the object in the row of the action (FLO-52-A1).
            deployment = (
                await con.fetchval(
                    "SELECT max(id) FROM flow_api.deployments WHERE workflow = $1",
                    share.workflow,
                )
                if share.workflow
                else None
            )
            await governance.append(
                con,
                "share.created",
                object_kind="workflow" if share.workflow else "folder",
                object_id=share.workflow or share.folder,
                actor=actor,
                detail={
                    "share": int(share_id),
                    "subject_kind": share.kind.value,
                    "subject": share.subject,
                    "level": share.level.value,
                    "environment": share.environment,
                    "until": share.until.isoformat() if share.until else None,
                    **({"deployment": int(deployment)} if deployment is not None else {}),
                },
            )
            return int(share_id)

    async def shares_of(
        self, *, folder: str = "", workflow: str = "", environment: str
    ) -> list[dict[str, object]]:
        """Shares of a folder or of a workflow that are not revoked, ended
        ones included (they show until someone revokes them)."""
        rows = await self.pool.fetch(
            _SHARES + " WHERE revoked_at IS NULL AND environment = $3"
            " AND (($1 <> '' AND folder = $1) OR ($2 <> '' AND workflow = $2)) ORDER BY id",
            folder,
            workflow,
            environment,
        )
        return [share_row(r) for r in rows]

    async def shares_in(self, environment: str) -> list[Share]:
        """Every share of ``environment`` that is not revoked, ended ones
        included; the caller decides which still hold."""
        rows = await self.pool.fetch(
            _SHARES + " WHERE revoked_at IS NULL AND environment = $1 ORDER BY id", environment
        )
        return [_share(r) for r in rows]

    async def share_by_id(self, share_id: int) -> Share | None:
        row = await self.pool.fetchrow(_SHARES + " WHERE id = $1 AND revoked_at IS NULL", share_id)
        return None if row is None else _share(row)

    async def revoke_share(self, share_id: int, *, actor: str) -> None:
        async with self.pool.acquire() as con, con.transaction():
            row = await con.fetchrow(
                "UPDATE flow_access.shares SET revoked_at = clock_timestamp(), revoked_by = $2"
                " WHERE id = $1 AND revoked_at IS NULL RETURNING folder, workflow, environment",
                share_id,
                actor,
            )
            if row is None:
                raise AccessStoreError("share_unknown")
            await governance.append(
                con,
                "share.revoked",
                object_kind="workflow" if row["workflow"] else "folder",
                object_id=row["workflow"] or row["folder"],
                actor=actor,
                detail={"share": share_id, "environment": row["environment"]},
            )

    # -- designations for approval slots (WP5, ADR 0048) ---------------------------

    async def designate(self, kind: str, person: str, folder: str, *, actor: str) -> int:
        if kind not in DESIGNATIONS or not person or len(person) > 255:  # noqa: PLR2004
            raise AccessStoreError("designation_invalid")
        if kind == "dpo" and folder != "/":
            raise AccessStoreError("designation_invalid")
        async with self.pool.acquire() as con, con.transaction():
            await self._lock(con, folder)
            designation_id = await con.fetchval(
                "INSERT INTO flow_access.designations (kind, person, folder, created_by)"
                " VALUES ($1, $2, $3, $4) ON CONFLICT (kind, person, folder)"
                " WHERE revoked_at IS NULL DO NOTHING RETURNING id",
                kind,
                person,
                folder,
                actor,
            )
            if designation_id is None:
                raise AccessStoreError("designation_exists")
            await governance.append(
                con,
                "designation.created",
                object_kind="folder",
                object_id=folder,
                actor=actor,
                detail={"designation": int(designation_id), "kind": kind, "subject": person},
            )
            return int(designation_id)

    async def revoke_designation(self, designation_id: int, *, actor: str) -> None:
        async with self.pool.acquire() as con, con.transaction():
            folder = await con.fetchval(
                "UPDATE flow_access.designations SET revoked_at = clock_timestamp(),"
                " revoked_by = $2 WHERE id = $1 AND revoked_at IS NULL RETURNING folder",
                designation_id,
                actor,
            )
            if folder is None:
                raise AccessStoreError("designation_unknown")
            await governance.append(
                con,
                "designation.revoked",
                object_kind="folder",
                object_id=folder,
                actor=actor,
                detail={"designation": designation_id},
            )

    async def designations(self, folder: str) -> list[dict[str, object]]:
        rows = await self.pool.fetch(
            "SELECT id, kind, person, folder, created_by, created_at"
            " FROM flow_access.designations WHERE revoked_at IS NULL ORDER BY id"
        )
        return [
            {**dict(r), "created_at": r["created_at"].isoformat()}
            for r in rows
            if within(folder, r["folder"]) or within(r["folder"], folder)
        ]

    async def designation_folder(self, designation_id: int) -> str | None:
        folder: str | None = await self.pool.fetchval(
            "SELECT folder FROM flow_access.designations WHERE id = $1 AND revoked_at IS NULL",
            designation_id,
        )
        return folder

    async def designated(
        self, kind: str, person: str, folder: str, con: asyncpg.Connection | None = None
    ) -> bool:
        """Whether ``person`` holds the designation ``kind`` for ``folder``
        (on the folder or a folder above it)."""
        if not person:
            return False
        rows = await (con or self.pool).fetch(
            "SELECT folder FROM flow_access.designations"
            " WHERE kind = $1 AND person = $2 AND revoked_at IS NULL",
            kind,
            person,
        )
        return any(within(folder, r["folder"]) for r in rows)

    async def data_owner_anywhere(self, person: str) -> bool:
        if not person:
            return False
        return bool(
            await self.pool.fetchval(
                "SELECT 1 FROM flow_access.designations WHERE kind = 'data_owner'"
                " AND person = $1 AND revoked_at IS NULL LIMIT 1",
                person,
            )
        )

    async def private(self, folder: str, environment: str) -> bool:
        """A folder is private when the bindings that reach it, apart from
        those on ``/`` (installation administration), name exactly one person
        (SE-13 level G; ADR 0048)."""
        rows = await self.pool.fetch(
            "SELECT kind, subject, folder FROM flow_access.bindings"
            " WHERE environment = $1 AND revoked_at IS NULL AND folder <> '/'",
            environment,
        )
        reaching = {(r["kind"], r["subject"]) for r in rows if within(folder, r["folder"])}
        return len(reaching) == 1 and next(iter(reaching))[0] == "person"

    async def unshared(self, folder: str, environment: str) -> bool:
        """At most one person and no group reaches ``folder``, apart from the
        bindings on ``/``. Unlike :meth:`private` this also holds for a folder
        nobody is bound to (any more): its names were not approved by a
        second person either (ADR 0237)."""
        rows = await self.pool.fetch(
            "SELECT kind, subject, folder FROM flow_access.bindings"
            " WHERE environment = $1 AND revoked_at IS NULL AND folder <> '/'",
            environment,
        )
        reaching = {(r["kind"], r["subject"]) for r in rows if within(folder, r["folder"])}
        # A service account reads the names but approves none.
        people = [kind for kind, _ in reaching if kind != "service"]
        return people in ([], ["person"])

    async def bootstrap(self, person_id: str, *, actor: str) -> None:
        """Bind the first administrator as ``owner`` of ``/`` in every
        environment; only while no binding exists at all."""
        async with self.pool.acquire() as con, con.transaction():
            await self._lock(con, "/")
            if await con.fetchval("SELECT 1 FROM flow_access.bindings LIMIT 1"):
                raise AccessStoreError("bootstrap_done")
            for env in ENVIRONMENTS:
                await con.execute(
                    "INSERT INTO flow_access.bindings"
                    " (kind, subject, folder, role, environment, created_by)"
                    " VALUES ('person', $1, '/', 'owner', $2, $3)",
                    person_id,
                    env,
                    actor,
                )
            await governance.append(
                con,
                "binding.bootstrapped",
                object_kind="folder",
                object_id="/",
                actor=actor,
                detail={"subject": person_id, "role": "owner"},
            )

    async def principal(self, token: TokenPrincipal, environment: str | None = None) -> Principal:
        """The access principal of a verified token with its active bindings
        and its rights of use of connections in ``environment`` (ADR 0052).

        A person the directory knows is checked against it on every request
        (SE-26, ADR 0061): locked is refused with ``person_locked``, and the
        groups come from the directory, the one source of groups, so a mover
        acts on the next request and not when the token expires.

        A check person of the smoke test or a check account gets the check
        grant only: the check group, no realm role, no binding of their own,
        no share, no right of use, no service account. Nobody else carries
        the check group, whatever the token says (FLO-20, BE-33)."""
        check = False
        if not token.service and token.person_id:
            if await host_locked(self.pool, token.person_id):  # SE-27, ADR 0065
                raise AccessStoreError("person_locked")
            check = await self.is_check_identity(token)
            known = None if check else await standing(self.pool, token.person_id)
            if known is not None:
                if not known.active:
                    raise AccessStoreError("person_locked")
                token = replace(token, groups=known.groups)
        if check:
            return await self._check_principal(token, environment)
        token = replace(token, groups=token.groups - {CHECK_GROUP})
        rows = await self.pool.fetch(
            _ACTIVE + " WHERE revoked_at IS NULL AND ("
            " (kind = 'service' AND $1 AND subject = $2)"
            " OR (kind = 'person' AND NOT $1 AND $3 <> '' AND subject = $3)"
            " OR (kind = 'group' AND NOT $1 AND subject = ANY($4::text[])))"
            " ORDER BY id",
            token.service,
            token.subject,
            token.person_id,
            sorted(token.groups),
        )
        principal = Principal(
            subject=token.subject,
            person_id=token.person_id,
            roles=token.roles,
            groups=token.groups,
            service=token.service,
        )
        bindings = tuple(b for b in map(_binding, rows) if principal.matches(b))
        shares = await self.pool.fetch(
            _SHARES + " WHERE revoked_at IS NULL AND NOT $1 AND ("
            " (kind = 'person' AND $2 <> '' AND subject = $2)"
            " OR (kind = 'group' AND subject = ANY($3::text[])))"
            " AND ($4::text IS NULL OR environment = $4) ORDER BY id",
            token.service,
            token.person_id,
            sorted(token.groups),
            environment,
        )
        rights = await self.pool.fetch(
            "SELECT connection FROM flow_access.use_rights WHERE revoked_at IS NULL"
            " AND ($5::text IS NULL OR environment = $5) AND ("
            " (kind = 'service' AND $1 AND subject = $2)"
            " OR (kind = 'person' AND NOT $1 AND $3 <> '' AND subject = $3)"
            " OR (kind = 'group' AND NOT $1 AND subject = ANY($4::text[])))",
            token.service,
            token.subject,
            token.person_id,
            sorted(token.groups),
            environment,
        )
        return Principal(
            subject=token.subject,
            person_id=token.person_id,
            roles=token.roles,
            groups=token.groups,
            service=token.service,
            check=await self._checks(token, environment),
            bindings=bindings,
            use_rights=frozenset(r["connection"] for r in rights),
            service_accounts=await ServiceAccountRights(self.pool).usable(
                service=token.service,
                subject=token.subject,
                person_id=token.person_id,
                groups=token.groups,
                environment=environment,
            ),
            breakglass=await self._breakglass(token),
            shares=tuple(map(_share, shares)),
        )

    async def _checks(self, token: TokenPrincipal, environment: str | None) -> bool:
        """Whether an active check grant names the person or one of its
        groups (ADR 0176); never a service identity."""
        if token.service or not token.person_id:
            return False
        found: bool = await self.pool.fetchval(
            "SELECT EXISTS (SELECT 1 FROM flow_access.check_grants WHERE revoked_at IS NULL"
            " AND ($3::text IS NULL OR environment = $3) AND ((kind = 'person' AND subject = $1)"
            " OR (kind = 'group' AND subject = ANY($2::text[]))))",
            token.person_id,
            sorted(token.groups),
            environment,
        )
        return found

    async def grant_check(
        self, kind: SubjectKind, subject: str, environment: str, *, actor: str
    ) -> int:
        """Give a person or an IdP group the check grant in ``environment``
        (ADR 0176); the same grant is not stored twice. One governance entry
        and one ``role_changed`` row."""
        if (
            kind is SubjectKind.SERVICE
            or not subject
            or len(subject) > 255  # noqa: PLR2004 - column limit
            or environment not in ENVIRONMENTS
        ):
            raise AccessStoreError("check_grant_invalid")
        async with self.pool.acquire() as con, con.transaction():
            grant_id = await con.fetchval(
                "INSERT INTO flow_access.check_grants (kind, subject, environment, created_by)"
                " VALUES ($1, $2, $3, $4) ON CONFLICT (kind, subject, environment)"
                " WHERE revoked_at IS NULL DO NOTHING RETURNING id",
                kind.value,
                subject,
                environment,
                actor,
            )
            if grant_id is None:
                existing: int = await con.fetchval(
                    "SELECT id FROM flow_access.check_grants WHERE kind = $1 AND subject = $2"
                    " AND environment = $3 AND revoked_at IS NULL",
                    kind.value,
                    subject,
                    environment,
                )
                return existing
            await governance.append(
                con,
                "check_grant.granted",
                object_kind="folder",
                object_id=CHECK_FOLDER,
                actor=actor,
                detail={
                    "kind": kind.value,
                    "subject": subject,
                    "environment": environment,
                    "folder_kind": "check",
                },
            )
            return int(grant_id)

    async def revoke_check(
        self, kind: SubjectKind, subject: str, environment: str, *, actor: str
    ) -> bool:
        """End the check grant; effective with the next request. False when
        there was none (idempotent)."""
        async with self.pool.acquire() as con, con.transaction():
            revoked = await con.fetchval(
                "UPDATE flow_access.check_grants SET revoked_at = clock_timestamp(),"
                " revoked_by = $4 WHERE kind = $1 AND subject = $2 AND environment = $3"
                " AND revoked_at IS NULL RETURNING id",
                kind.value,
                subject,
                environment,
                actor,
            )
            if revoked is None:
                return False
            await governance.append(
                con,
                "check_grant.revoked",
                object_kind="folder",
                object_id=CHECK_FOLDER,
                actor=actor,
                detail={
                    "kind": kind.value,
                    "subject": subject,
                    "environment": environment,
                    "folder_kind": "check",
                },
            )
            return True

    async def is_check_identity(self, token: TokenPrincipal) -> bool:
        """Whether ``token`` is a check person of the smoke or a check
        account (FLO-20, BE-33). It carries no realm role; the check grant
        of its group gives it the roles it acts with (ADR 0176)."""
        if token.service or not token.person_id:
            return False
        if self.check_accounts and await self.user_name(token) in self.check_accounts:
            return True
        return await is_check_person(self.pool, token.person_id)

    async def user_name(self, token: TokenPrincipal) -> str:
        """The user name of the person of ``token``: that of the token, or
        the one the directory lists for the person where the token carries
        none, as with the person claims of the platform. Empty when neither
        knows it."""
        if token.name:
            return token.name
        name = await self.pool.fetchval(
            "SELECT user_name FROM flow_directory.persons WHERE person_id = $1",
            token.person_id,
        )
        return str(name or "")

    async def is_check_owner(self, token: TokenPrincipal) -> bool:
        """Whether ``token`` is check identity C of the smoke, who holds the
        designation ``data_owner`` of the check folder and of nothing else
        (FLO-20-A1; ADR 0176, addendum of 2026-11-24): with an external
        issuer the configured third check account, else the bundled check
        person ``flow-check-3`` the reconciliation lists under that name.
        No row of ``flow_access.designations`` names the check folder."""
        if token.service or not token.person_id:
            return False
        if self.check_accounts:
            return (
                self.check_owner in self.check_accounts
                and await self.user_name(token) == self.check_owner
            )
        if token.name not in ("", self.check_owner):
            return False
        return bool(
            await self.pool.fetchval(
                "SELECT 1 FROM flow_directory.check_persons WHERE person_id = $1"
                " AND user_name = $2",
                token.person_id,
                self.check_owner,
            )
        )

    async def _check_principal(self, token: TokenPrincipal, environment: str | None) -> Principal:
        """A check person or check account of the smoke: the check group and
        nothing else, no realm role, binding, share, right of use or service
        account of its own. It acts by the check grant of that group only,
        which the access migration gives in every environment (ADR 0176):
        in the check folder and nowhere else."""
        token = replace(token, roles=frozenset(), groups=frozenset({CHECK_GROUP}))
        return Principal(
            subject=token.subject,
            person_id=token.person_id,
            roles=token.roles,
            groups=token.groups,
            check=await self._checks(token, environment),
        )

    async def _breakglass(self, token: TokenPrincipal) -> BreakGlass | None:
        """The active break-glass activation of a person with the realm role
        (SE-27, ADR 0060); the role alone grants nothing."""
        if token.service or not token.person_id or RealmRole.BREAKGLASS.value not in token.roles:
            return None
        row = await self.pool.fetchrow(
            "SELECT until, payload_confirmed_by FROM flow_access.breakglass"
            " WHERE person = $1 AND ended_at IS NULL AND until > clock_timestamp()"
            " ORDER BY id DESC LIMIT 1",
            token.person_id,
        )
        if row is None:
            return None
        return BreakGlass(until=row["until"], payload_confirmed_by=row["payload_confirmed_by"])

    # -- delegation (SE-28, ADR 0058) ------------------------------------------------

    async def person_bindings(self, person: str, environment: str) -> tuple[Binding, ...]:
        """The person bindings of ``person`` (never their group bindings)."""
        rows = await self.pool.fetch(
            _ACTIVE + " WHERE revoked_at IS NULL AND kind = 'person' AND subject = $1"
            " AND environment = $2 ORDER BY id",
            person,
            environment,
        )
        return tuple(map(_binding, rows))

    async def designated_any(self, person: str, folder: str) -> bool:
        return await self.designated("data_owner", person, folder) or await self.designated(
            "dpo", person, folder
        )

    async def create_delegation(  # noqa: PLR0913 - the facts of one delegation
        self,
        *,
        actor: Principal,
        delegator: str,
        delegate: str,
        folder: str,
        environment: str,
        until: dt.datetime,
        reason: str,
        valid_from: dt.datetime | None = None,
    ) -> int:
        """Check the rules of :func:`check_new` and store the delegation; one
        active delegation per delegator and environment. ``valid_from`` is the
        start of the period (ADR 0175); without it the deputy is in force now."""
        if not reason or len(reason) > 1000:  # noqa: PLR2004
            raise AccessStoreError("delegation_invalid")
        if valid_from is not None and valid_from >= until:
            raise AccessStoreError("delegation_invalid")
        try:
            folder_path(folder)
        except FolderError as exc:
            raise AccessStoreError("delegation_invalid") from exc
        bindings = await self.person_bindings(delegator, environment)
        try:
            check_new(
                actor=actor,
                delegator=delegator,
                delegate=delegate,
                folder=folder,
                until=until,
                now=dt.datetime.now(dt.UTC),
                delegator_bindings=bindings,
                delegator_designated=await self.designated_any(delegator, folder),
                max_days=self.deputy_max_days,
            )
        except DelegationError as exc:
            raise AccessStoreError(exc.code) from exc
        by_admin = actor.person_id != delegator
        roles = None if by_admin else sorted(set(actor.roles) & DELEGABLE_ROLES)
        async with self.pool.acquire() as con, con.transaction():
            await self._lock(con, folder)
            try:
                delegation_id = await con.fetchval(
                    "INSERT INTO flow_access.delegations (delegator, delegate, folder,"
                    " environment, roles, reason, created_by, until, valid_from)"
                    " VALUES ($1, $2, $3, $4, $5, $6, $7, $8,"
                    " coalesce($9, clock_timestamp())) RETURNING id",
                    delegator,
                    delegate,
                    folder,
                    environment,
                    roles,
                    reason,
                    actor.person_id or actor.subject,
                    until,
                    valid_from,
                )
            except asyncpg.UniqueViolationError as exc:
                raise AccessStoreError("delegation_exists") from exc
            except asyncpg.ForeignKeyViolationError as exc:
                raise AccessStoreError("folder_unknown") from exc
            await governance.append(
                con,
                "delegation.created",
                object_kind="folder",
                object_id=folder,
                actor=actor.person_id or actor.subject,
                detail={
                    "delegation": int(delegation_id),
                    "delegator": delegator,
                    "subject": delegate,
                    # The facts of the suite deputy record (ADR 0086).
                    "environment": environment,
                    "until": until.isoformat(),
                    "by_admin": by_admin,
                },
            )
            return int(delegation_id)

    async def renew_delegation(
        self,
        delegation_id: int,
        *,
        actor: Principal,
        until: dt.datetime,
        check: Callable[[Mapping[str, Any]], bool] | None = None,
    ) -> int:
        """End the active delegation and name the same deputy for the same
        folder until ``until`` (at most :attr:`deputy_max_days` from now,
        ADR 0086, ADR 0126), checked against the delegator's rights of today;
        returns the new id.
        ``check`` sees the locked row (with ``id``); False refuses it as
        ``stale`` (the entity tag of the caller, ADR 0124)."""
        async with self.pool.acquire() as con, con.transaction():
            row = await con.fetchrow(
                "SELECT id, delegator, delegate, folder, environment, roles, reason, until,"
                " valid_from, ended_at FROM flow_access.delegations WHERE id = $1 FOR UPDATE",
                delegation_id,
            )
            if row is None:
                raise AccessStoreError("delegation_unknown")
            if check is not None and not check(dict(row)):
                raise AccessStoreError("stale")
            await self._lock(con, row["folder"])
            delegator, environment = row["delegator"], row["environment"]
            current = Delegation(delegator, row["delegate"], row["folder"], row["until"], None)
            try:
                check_renewal(
                    actor=actor,
                    current=current,
                    ended=row["ended_at"] is not None,
                    until=until,
                    now=dt.datetime.now(dt.UTC),
                    delegator_bindings=await self.person_bindings(delegator, environment),
                    delegator_designated=await self.designated_any(delegator, row["folder"]),
                    max_days=self.deputy_max_days,
                )
            except DelegationError as exc:
                raise AccessStoreError(exc.code) from exc
            if row["valid_from"] >= until:
                # A renewal keeps a start that lies ahead (ADR 0175).
                raise AccessStoreError("delegation_invalid")
            by_admin = actor.person_id != delegator
            roles = None if by_admin else sorted(set(actor.roles) & DELEGABLE_ROLES)
            who = actor.person_id or actor.subject
            await con.execute(
                "UPDATE flow_access.delegations SET ended_at = clock_timestamp(), ended_by = $2"
                " WHERE id = $1",
                delegation_id,
                who,
            )
            new_id = await con.fetchval(
                "INSERT INTO flow_access.delegations (delegator, delegate, folder,"
                " environment, roles, reason, created_by, until, renews, valid_from)"
                " VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9,"
                " greatest($10::timestamptz, clock_timestamp())) RETURNING id",
                delegator,
                row["delegate"],
                row["folder"],
                environment,
                roles,
                row["reason"],
                who,
                until,
                delegation_id,
                row["valid_from"],
            )
            await governance.append(
                con,
                "delegation.renewed",
                object_kind="folder",
                object_id=row["folder"],
                actor=who,
                detail={
                    "delegation": int(new_id),
                    "renews": delegation_id,
                    "delegator": delegator,
                    "subject": row["delegate"],
                    "environment": environment,
                    "until": until.isoformat(),
                    "by_admin": by_admin,
                },
            )
            return int(new_id)

    async def delegation(self, delegation_id: int) -> dict[str, object] | None:
        row = await self.pool.fetchrow(
            "SELECT id, delegator, delegate, folder, environment, roles, reason, created_by,"
            " created_at, valid_from, until, ended_by, ended_at, renews"
            " FROM flow_access.delegations WHERE id = $1",
            delegation_id,
        )
        return dict(row) if row else None

    async def delegations_of(self, person: str) -> list[dict[str, object]]:
        """Active delegations in which ``person`` is delegator or delegate,
        also those whose period has not started yet (``valid_from``)."""
        rows = await self.pool.fetch(
            "SELECT id, delegator, delegate, folder, environment, roles, reason, created_by,"
            " created_at, valid_from, until FROM flow_access.delegations WHERE ended_at IS NULL"
            " AND until > clock_timestamp() AND (delegator = $1 OR delegate = $1) ORDER BY id",
            person,
        )
        return [dict(r) for r in rows]

    async def in_force_for_deputy(self, delegate: str, environment: str) -> list[dict[str, Any]]:
        """Delegations in force now in which ``delegate`` stands in (N-08,
        ADR 0175): started, not ended, not expired."""
        rows = await self.pool.fetch(
            "SELECT id, delegator, delegate, folder, valid_from, until"
            " FROM flow_access.delegations WHERE delegate = $1 AND environment = $2"
            " AND ended_at IS NULL AND valid_from <= clock_timestamp()"
            " AND until > clock_timestamp() ORDER BY id",
            delegate,
            environment,
        )
        return [dict(r) for r in rows]

    async def deputy_record(self, delegator: str, environment: str) -> dict[str, Any] | None:
        """The one deputy of ``delegator`` in force now (N-08, ADR 0175)."""
        row = await self.pool.fetchrow(
            "SELECT delegate, valid_from, until FROM flow_access.delegations"
            " WHERE delegator = $1 AND environment = $2 AND ended_at IS NULL"
            " AND valid_from <= clock_timestamp() AND until > clock_timestamp()",
            delegator,
            environment,
        )
        return dict(row) if row else None

    async def end_delegation(
        self,
        delegation_id: int,
        *,
        actor: str,
        check: Callable[[Mapping[str, Any]], bool] | None = None,
    ) -> None:
        """End an active delegation; ``check`` as in :meth:`renew_delegation`."""
        async with self.pool.acquire() as con, con.transaction():
            if check is not None:
                locked = await con.fetchrow(
                    "SELECT id, until, ended_at FROM flow_access.delegations WHERE id = $1"
                    " FOR UPDATE",
                    delegation_id,
                )
                if locked is not None and not check(dict(locked)):
                    raise AccessStoreError("stale")
            row = await con.fetchrow(
                "UPDATE flow_access.delegations SET ended_at = clock_timestamp(), ended_by = $2"
                " WHERE id = $1 AND ended_at IS NULL"
                " RETURNING folder, delegator, delegate, environment, until",
                delegation_id,
                actor,
            )
            if row is None:
                raise AccessStoreError("delegation_unknown")
            await governance.append(
                con,
                "delegation.ended",
                object_kind="folder",
                object_id=row["folder"],
                actor=actor,
                detail={
                    "delegation": delegation_id,
                    # The facts of the suite deputy record (ADR 0086).
                    "delegator": row["delegator"],
                    "subject": row["delegate"],
                    "environment": row["environment"],
                    "until": row["until"].isoformat(),
                },
            )

    async def active_delegation(
        self, delegator: str, delegate: str, environment: str
    ) -> Delegation | None:
        row = await self.pool.fetchrow(
            "SELECT delegator, delegate, folder, until, roles FROM flow_access.delegations"
            " WHERE ended_at IS NULL AND until > clock_timestamp()"
            " AND valid_from <= clock_timestamp() AND delegator = $1"
            " AND delegate = $2 AND environment = $3",
            delegator,
            delegate,
            environment,
        )
        if row is None:
            return None
        roles = None if row["roles"] is None else frozenset(row["roles"])
        return Delegation(row["delegator"], row["delegate"], row["folder"], row["until"], roles)

    async def acting_for(self, principal: Principal, delegator: str, environment: str) -> Principal:
        """The principal with which ``principal`` acts for ``delegator``;
        :class:`AccessStoreError` ``no_delegation`` without a valid one."""
        found = await self.active_delegation(delegator, principal.person_id, environment)
        if found is None or principal.service:
            raise AccessStoreError("no_delegation")
        bindings = await self.person_bindings(delegator, environment)
        try:
            return acting_principal(principal, found, bindings, dt.datetime.now(dt.UTC))
        except DelegationError as exc:
            raise AccessStoreError("no_delegation") from exc

    # -- hand-over of caller runs (SE-08, G4-14) -------------------------------------

    async def run_holder(self, run_id: int, started_by: str) -> str:
        """The person who may continue a ``caller`` run: the last receiver of
        a hand-over, else the person who started it."""
        latest = await self.pool.fetchval(
            "SELECT to_person FROM flow_access.run_handovers WHERE run_id = $1"
            " ORDER BY id DESC LIMIT 1",
            run_id,
        )
        return str(latest) if latest else started_by

    async def hand_over(  # noqa: PLR0913 - the facts of one hand-over
        self,
        run_id: int,
        *,
        from_person: str,
        to_person: str,
        reason: str,
        handed_by: str,
        deputy_for: str = "",
        folder: str = "/",
    ) -> int:
        if not to_person or to_person == from_person or not reason or len(reason) > 1000:  # noqa: PLR2004
            raise AccessStoreError("handover_invalid")
        async with self.pool.acquire() as con, con.transaction():
            # One hand-over at a time per run.
            await con.execute("SELECT pg_advisory_xact_lock(hashtext('handover'), $1::int)", run_id)
            current = await con.fetchval(
                "SELECT to_person FROM flow_access.run_handovers WHERE run_id = $1"
                " ORDER BY id DESC LIMIT 1",
                run_id,
            )
            if current is not None and current != from_person:
                raise AccessStoreError("handover_stale")
            handover_id = await con.fetchval(
                "INSERT INTO flow_access.run_handovers (run_id, from_person, to_person, reason,"
                " handed_by, deputy_for) VALUES ($1, $2, $3, $4, $5, $6) RETURNING id",
                run_id,
                from_person,
                to_person,
                reason,
                handed_by,
                deputy_for or None,
            )
            await governance.append(
                con,
                "run.handed_over",
                object_kind="folder",
                object_id=folder,
                actor=handed_by,
                detail={
                    "run": run_id,
                    "from": from_person,
                    "subject": to_person,
                    **({"deputy_for": deputy_for} if deputy_for else {}),
                },
            )
            return int(handover_id)
