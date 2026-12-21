"""Connections as approved objects and rights of use (SE-23, SE-24, SE-58; ADR 0052).

A connection names one provider, one effect class, its target hosts, its
scope (tables or paths), a data class and the folder whose data owner
approves it. Every change is a new version. A version is in force when an
administrator who did not create it approved it and, from data class
``personal`` on, the data owner of the folder of the connection. Workflows
keep their release across versions: the lock file names a connection by name,
contract and effect class only, so a host change needs one approval of the
connection, not of every workflow; the approver sees the workflows concerned.

Rights of use decide the author ceiling (SE-14): a release that declares a
connection without a right of use of its author is raised to level H.

flow-control writes connections and decisions; flow-api reads them and
manages rights of use like bindings.

Binding (addendum to ADR 0052): flow-api and flow-control build the
environment of every request and every command with
:meth:`ConnectionStore.environment`, the one merge of both. Bound is the
version in state ``approved`` (at most one per name); a proposal, a
rejected and a superseded version bind nothing, and a proposal of a new
version leaves the version in force bound until it is approved. An
approved connection replaces the entry of the same name in the
installation file; the other entries of the file stay. Nothing is cached:
a version that leaves force is unbound from the next request on.

Protected hosts of the platform win over every connection (FLO-56-A2,
OPS-23-A4; ADR 0131): a version that names one, by name or by an address the
name resolves to, is refused when it is saved, with a row in the audit, and
an approved connection whose host is listed later is no longer published for
flow-egress.
"""

from __future__ import annotations

import asyncio
import dataclasses
import ipaddress
import json
import os
import re
import socket
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import asyncpg

from papaia_flow_access.model import ENVIRONMENTS, SubjectKind, folder_path
from papaia_flow_definition.schema import DATA_CLASSES
from papaia_flow_release.environment import SERVES, ConnectionBinding, Environment
from papaia_flow_services import governance, protected_hosts
from papaia_flow_services.directory import standing
from papaia_flow_services.four_eyes import person_rule
from papaia_flow_services.protected_hosts import ProtectedHosts
from papaia_flow_services.secret_store import RegistryLink, SecretError, registry_link_of

NAME = re.compile(r"^[a-z][a-z0-9-]{0,62}$")
CONTRACT = re.compile(r"^[a-z][a-z0-9_]{0,63}@[1-9][0-9]*$")
PROVIDER = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
# host or host:port; no scheme, no path, no wildcard (T-06: the egress pins it).
HOST = re.compile(r"^[a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?(:[1-9][0-9]{0,4})?$")
SCOPE = re.compile(r"^[A-Za-z0-9_./*-]{1,200}$")
CONFIG_MAX_BYTES = 8 * 1024
SUBJECT_MAX = 255
DEFAULT_PORT = 443
# Providers whose connection verifies calls that come in (ADR 0201): it needs
# no target host. A host it names is only the key set of an oidc hook, the
# one way out of the receiver (ADR 0090).
RECEIVING_ONLY = frozenset({"webhook"})
# From this data class on the data owner approves too (SE-23).
DATA_OWNER_FROM = DATA_CLASSES.index("personal")


class ConnectionChangeError(Exception):
    """A refused change; ``code`` is the catalogue code."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail


def _fail(code: str, detail: str = "") -> ConnectionChangeError:
    return ConnectionChangeError(code, detail)


@dataclass(frozen=True)
class ConnectionSpec:
    name: str
    contract: str
    provider: str
    effect: str
    hosts: tuple[str, ...]
    data_class: str
    folder: str = "/"
    scope: tuple[str, ...] = ()
    config: dict[str, Any] = dataclasses.field(default_factory=dict)

    @classmethod
    def parse(cls, body: dict[str, Any]) -> ConnectionSpec:
        def text(key: str, pattern: re.Pattern[str]) -> str:
            value = body.get(key)
            if not isinstance(value, str) or not pattern.fullmatch(value):
                raise _fail("FLOW-API-INVALID-REQUEST", f"{key} is missing or invalid")
            return value

        def texts(key: str, pattern: re.Pattern[str]) -> tuple[str, ...]:
            value = body.get(key, [])
            if not isinstance(value, list) or not all(
                isinstance(v, str) and pattern.fullmatch(v) for v in value
            ):
                raise _fail("FLOW-API-INVALID-REQUEST", f"{key} must be a list of valid entries")
            return tuple(sorted(set(value)))

        effect = body.get("effect")
        if effect not in SERVES:
            raise _fail("FLOW-API-INVALID-REQUEST", "effect must be read, write or send")
        data_class = body.get("data_class")
        if data_class not in DATA_CLASSES:
            raise _fail("FLOW-API-INVALID-REQUEST", "unknown data class")
        hosts = texts("hosts", HOST)
        if not hosts and body.get("provider") not in RECEIVING_ONLY:
            raise _fail("FLOW-API-INVALID-REQUEST", "a connection names its target hosts")
        folder = body.get("folder", "/")
        if not isinstance(folder, str):
            raise _fail("FLOW-API-INVALID-REQUEST", "folder must be a path")
        folder_path(folder)
        config = body.get("config", {})
        if not isinstance(config, dict) or len(json.dumps(config)) > CONFIG_MAX_BYTES:
            raise _fail("FLOW-API-INVALID-REQUEST", "config must be a small object")
        try:
            registry_link_of(config)  # ADR 0108
        except SecretError as exc:
            raise _fail("FLOW-API-INVALID-REQUEST", str(exc)) from None
        return cls(
            name=text("name", NAME),
            contract=text("contract", CONTRACT),
            provider=text("provider", PROVIDER),
            effect=str(effect),
            hosts=hosts,
            data_class=str(data_class),
            folder=folder,
            scope=texts("scope", SCOPE),
            config=config,
        )

    def slots(self) -> list[str]:
        if DATA_CLASSES.index(self.data_class) >= DATA_OWNER_FROM:
            return ["admin", "data_owner"]
        return ["admin"]


def _row(row: asyncpg.Record) -> dict[str, Any]:
    return {
        "name": row["name"],
        "version": row["version"],
        "contract": row["contract"],
        "provider": row["provider"],
        "effect": row["effect"],
        "hosts": list(row["hosts"]),
        "scope": list(row["scope"]),
        "data_class": row["data_class"],
        "folder": row["folder"],
        "config": row["config"],
        "state": row["state"],
        "created_by": row["created_by"],
        "created_at": row["created_at"].isoformat(),
        "approved_at": row["approved_at"].isoformat() if row["approved_at"] else None,
    }


_SELECT = (
    "SELECT name, version, contract, provider, effect, hosts, scope, data_class, folder,"
    " config, state, created_by, created_at, approved_at FROM flow_api.connections"
)


LOOKUP_TIMEOUT_S = 2.0


async def resolve(host: str) -> list[str]:
    """Addresses of ``host`` as flow-control sees them; none when the name
    does not resolve here (flow-egress and the exit of the platform judge
    the addresses again before every connection)."""
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        return []  # a literal is compared as it is
    loop = asyncio.get_running_loop()
    try:
        infos = await asyncio.wait_for(
            loop.getaddrinfo(host, None, type=socket.SOCK_STREAM), LOOKUP_TIMEOUT_S
        )
    except (OSError, TimeoutError):
        return []
    return sorted({str(info[4][0]) for info in infos})


@dataclass
class ConnectionStore:
    pool: asyncpg.Pool
    # The protected hosts of the platform (ADR 0131); None: nothing is listed.
    protected: Callable[[], ProtectedHosts] | None = None
    lookup: Callable[[str], Awaitable[list[str]]] = resolve

    async def _refuse_protected(self, spec: ConnectionSpec, actor: str) -> None:
        """Refuse a version that names a protected host, with its audit row."""
        if self.protected is None:
            return
        listed = self.protected()
        for target in spec.hosts:
            host = target.partition(":")[0]
            entry = listed.match(host) or listed.match(host, await self.lookup(host))
            if entry is None:
                continue
            await governance.append(
                self.pool,
                "connection.protected_host_denied",
                object_kind="connection",
                object_id=spec.name,
                actor=actor,
                detail={"host": host, "entry": entry, "error_class": protected_hosts.ERROR_CLASS},
            )
            raise _fail("FLOW-PROTECTED-HOST", f"{host} is a protected source system ({entry})")

    # -- reading ----------------------------------------------------------------------

    async def in_force(self) -> dict[str, ConnectionBinding]:
        """The approved version of every connection, as environment bindings."""
        rows = await self.pool.fetch(_SELECT + " WHERE state = 'approved'")
        return {
            r["name"]: ConnectionBinding(
                r["name"],
                r["contract"],
                endpoint=",".join(r["hosts"]),
                provider=r["provider"],
                effect=r["effect"],
                data_class=r["data_class"],
            )
            for r in rows
        }

    async def config_of(self, name: str) -> dict[str, Any]:
        """Settings of the approved version of a connection, for the provider
        it is bound to (ADR 0089); empty when none is in force."""
        config = await self.pool.fetchval(
            "SELECT config FROM flow_api.connections WHERE name = $1 AND state = 'approved'"
            " ORDER BY version DESC LIMIT 1",
            name,
        )
        if not isinstance(config, dict):
            return {}
        # The registry link is for flow-control only; the provider gets the values.
        return {k: v for k, v in config.items() if k != "registry"}

    async def registry_link(self, name: str) -> RegistryLink | None:
        """The registry link of the version in force (ADR 0108) with its creator
        and the person who approved it as data owner; None without a link."""
        row = await self.pool.fetchrow(
            "SELECT c.version, c.config, c.hosts, c.created_by, d.person AS data_owner"
            " FROM flow_api.connections c LEFT JOIN flow_api.connection_decisions d"
            " ON d.name = c.name AND d.version = c.version AND d.slot = 'data_owner'"
            " AND d.decision = 'approve'"
            " WHERE c.name = $1 AND c.state = 'approved'",
            name,
        )
        if row is None or not isinstance(row["config"], dict):
            return None
        link = registry_link_of(row["config"])
        if link is None:
            return None
        return RegistryLink(
            account=link[0],
            person=link[1],
            created_by=row["created_by"],
            data_owner=row["data_owner"],
            version=row["version"],
            hosts=tuple(row["hosts"]),
        )

    async def linked(self, name: str) -> bool:
        """Whether a proposed or approved version of the connection takes its
        values from the connection registry (ADR 0158): then Flow keeps no
        second copy of them (FLO-33-A3)."""
        found: bool = await self.pool.fetchval(
            "SELECT EXISTS (SELECT 1 FROM flow_api.connections WHERE name = $1"
            " AND state IN ('proposed', 'approved') AND config ? 'registry')",
            name,
        )
        return found

    async def egress_targets(self) -> dict[str, list[str]]:
        """``host:port`` of the approved connections per provider, for
        flow-egress (T-06, SE-23, ADR 0053); a host without port is 443."""
        rows = await self.pool.fetch(
            "SELECT provider, hosts FROM flow_api.connections WHERE state = 'approved'"
        )
        targets: dict[str, set[str]] = {}
        for r in rows:
            for host in r["hosts"]:
                targets.setdefault(r["provider"], set()).add(
                    host if ":" in host else f"{host}:{DEFAULT_PORT}"
                )
        return {p: sorted(hosts) for p, hosts in sorted(targets.items())}

    async def environment(self, base: Environment) -> Environment:
        """``base`` with the approved connections; an approved connection
        replaces a connection of the same name from the installation file.
        The only merge of flow-api and flow-control (see the module); read
        per request and command, never cached."""
        approved = await self.in_force()
        if not approved:
            return base
        return dataclasses.replace(base, connections={**base.connections, **approved})

    async def overview(self) -> list[dict[str, Any]]:
        rows = await self.pool.fetch(_SELECT + " ORDER BY name, version")
        latest: dict[str, dict[str, Any]] = {}
        for row in rows:
            item = _row(row)
            current = latest.setdefault(row["name"], {"name": row["name"], "in_force": None})
            if row["state"] == "approved":
                current["in_force"] = item["version"]
            current["latest"] = item["version"]
            current["latest_state"] = item["state"]
        return list(latest.values())

    async def all_versions(self) -> list[dict[str, Any]]:
        """Every version of every connection, by name and version."""
        return [_row(r) for r in await self.pool.fetch(_SELECT + " ORDER BY name, version")]

    async def get(self, name: str) -> dict[str, Any]:
        rows = await self.pool.fetch(_SELECT + " WHERE name = $1 ORDER BY version", name)
        if not rows:
            raise LookupError(name)
        decisions = await self.pool.fetch(
            "SELECT version, slot, person, decision, reason, decided_at"
            " FROM flow_api.connection_decisions WHERE name = $1 ORDER BY version, slot",
            name,
        )
        versions = []
        for row in rows:
            item = _row(row)
            item["slots"] = ConnectionSpec(
                name, row["contract"], row["provider"], row["effect"], (), row["data_class"]
            ).slots()
            item["decisions"] = [
                {
                    "slot": d["slot"],
                    "person": d["person"],
                    "decision": d["decision"],
                    "reason": d["reason"],
                    "decided_at": d["decided_at"].isoformat(),
                }
                for d in decisions
                if d["version"] == row["version"]
            ]
            versions.append(item)
        return {"name": name, "versions": versions}

    async def folder_of(self, name: str) -> str | None:
        folder: str | None = await self.pool.fetchval(
            "SELECT folder FROM flow_api.connections WHERE name = $1 ORDER BY version DESC LIMIT 1",
            name,
        )
        return folder

    async def provider_of(self, name: str) -> str | None:
        """The provider of the newest version of ``name`` (its contract's
        declaration decides which secrets it may hold, FLOW-112)."""
        provider: str | None = await self.pool.fetchval(
            "SELECT provider FROM flow_api.connections WHERE name = $1"
            " ORDER BY version DESC LIMIT 1",
            name,
        )
        return provider

    async def affected(self, name: str) -> list[str]:
        """Active workflows whose lock file names the connection (SE-23)."""
        rows = await self.pool.fetch(
            "SELECT DISTINCT workflow FROM flow_api.deployments"
            " WHERE state = 'active' AND lock -> 'connections' ? $1 ORDER BY workflow",
            name,
        )
        return [r["workflow"] for r in rows]

    # -- writing (flow-control) -------------------------------------------------------

    async def create(self, spec: ConnectionSpec, *, actor: str) -> dict[str, Any]:
        """A new connection or a new version of it (state ``proposed``)."""
        await self._refuse_protected(spec, actor)
        async with self.pool.acquire() as con, con.transaction():
            await con.execute(
                "SELECT pg_advisory_xact_lock(hashtext('connection:' || $1))", spec.name
            )
            last = await con.fetchrow(
                "SELECT version, provider, effect FROM flow_api.connections"
                " WHERE name = $1 ORDER BY version DESC LIMIT 1",
                spec.name,
            )
            if last is not None and (last["provider"], last["effect"]) != (
                spec.provider,
                spec.effect,
            ):
                # Provider and effect class are the identity of a connection
                # (SE-58: one account per class); a change is a new connection.
                raise _fail("FLOW-CONNECTION-IDENTITY-CHANGED", spec.name)
            await con.execute(
                "UPDATE flow_api.connections SET state = 'rejected'"
                " WHERE name = $1 AND state = 'proposed'",
                spec.name,
            )
            version = 1 if last is None else last["version"] + 1
            row = await con.fetchrow(
                "INSERT INTO flow_api.connections (name, version, contract, provider, effect,"
                " hosts, scope, data_class, folder, config, created_by)"
                " VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11) RETURNING *",
                spec.name,
                version,
                spec.contract,
                spec.provider,
                spec.effect,
                list(spec.hosts),
                list(spec.scope),
                spec.data_class,
                spec.folder,
                spec.config,
                actor,
            )
            await governance.append(
                con,
                "connection.proposed",
                object_kind="connection",
                object_id=f"{spec.name}@{version}",
                actor=actor,
                detail={"hosts": list(spec.hosts), "effect": spec.effect},
            )
        out = _row(row)
        out["slots"] = spec.slots()
        out["affected_workflows"] = await self.affected(spec.name)
        return out

    async def decide(  # noqa: PLR0913 - the facts of one decision
        self,
        name: str,
        version: int,
        *,
        slot: str,
        person: str,
        approve: bool,
        reason: str,
        may_decide: bool,
        four_eyes: bool = True,
    ) -> dict[str, Any]:
        """One slot of a version. ``may_decide`` is the role or designation
        check of the caller for ``slot``, made by the caller of this method.
        While ``four_eyes`` is off the creator and a person who decided
        another slot decide too, flagged ``selbstfreigabe`` (ADR 0205)."""
        async with self.pool.acquire() as con, con.transaction():
            row = await con.fetchrow(
                _SELECT + " WHERE name = $1 AND version = $2 FOR UPDATE", name, version
            )
            if row is None:
                raise LookupError(f"{name}@{version}")
            spec = ConnectionSpec(
                name, row["contract"], row["provider"], row["effect"], (), row["data_class"]
            )
            slots = spec.slots()
            if slot not in slots:
                raise _fail("FLOW-CONNECTION-SLOT-UNKNOWN", slot)
            if row["state"] != "proposed":
                raise _fail("FLOW-CONNECTION-NOT-PROPOSED", f"{name}@{version}")
            if not person:
                raise _fail("FLOW-RELEASE-PERSON-REQUIRED")
            if not may_decide:
                raise _fail("FLOW-CONNECTION-NOT-ENTITLED", slot)
            others = await con.fetch(
                "SELECT slot, person FROM flow_api.connection_decisions"
                " WHERE name = $1 AND version = $2",
                name,
                version,
            )
            earlier = [row["created_by"], *(o["person"] for o in others)]
            rule = person_rule(four_eyes, earlier=earlier, approver=person)
            if not rule.allowed:
                # Four eyes on: never the creator, one person per version.
                raise _fail("FLOW-CONNECTION-SAME-PERSON", f"{name}@{version}")
            if any(o["slot"] == slot for o in others):
                raise _fail("FLOW-RELEASE-SLOT-TAKEN", slot)
            await con.execute(
                "INSERT INTO flow_api.connection_decisions"
                " (name, version, slot, person, decision, reason) VALUES ($1, $2, $3, $4, $5, $6)",
                name,
                version,
                slot,
                person,
                "approve" if approve else "reject",
                reason,
            )
            state = "proposed"
            if not approve:
                state = "rejected"
            elif {o["slot"] for o in others} | {slot} >= set(slots):
                state = "approved"
                await con.execute(
                    "UPDATE flow_api.connections SET state = 'superseded'"
                    " WHERE name = $1 AND state = 'approved'",
                    name,
                )
            if state != "proposed":
                await con.execute(
                    "UPDATE flow_api.connections SET state = $3,"
                    " approved_at = CASE WHEN $3 = 'approved' THEN clock_timestamp() END"
                    " WHERE name = $1 AND version = $2",
                    name,
                    version,
                    state,
                )
            await governance.append(
                con,
                f"connection.{'approved' if state == 'approved' else 'decided'}",
                object_kind="connection",
                object_id=f"{name}@{version}",
                actor=person,
                detail={
                    "slot": slot,
                    "decision": "approve" if approve else "reject",
                    **rule.detail(),
                },
            )
        return {
            "name": name,
            "version": version,
            "state": state,
            "affected_workflows": await self.affected(name),
        }


# -- rights of use (flow-api writes them like bindings) ---------------------------------


@dataclass
class UseRights:
    pool: asyncpg.Pool

    async def grant(
        self, connection: str, kind: str, subject: str, environment: str, *, actor: str
    ) -> int:
        if not NAME.fullmatch(connection):
            raise _fail("FLOW-API-INVALID-REQUEST", "invalid connection name")
        SubjectKind(kind)
        if environment not in ENVIRONMENTS or not subject:
            raise _fail("FLOW-API-INVALID-REQUEST", "subject and environment are required")
        async with self.pool.acquire() as con, con.transaction():
            right_id: int | None = await con.fetchval(
                "INSERT INTO flow_access.use_rights"
                " (connection, kind, subject, environment, created_by)"
                " VALUES ($1, $2, $3, $4, $5) ON CONFLICT DO NOTHING RETURNING id",
                connection,
                kind,
                subject,
                environment,
                actor,
            )
            if right_id is None:
                raise _fail("FLOW-API-CONFLICT", "the right of use exists")
            await governance.append(
                con,
                "use_right.granted",
                object_kind="connection",
                object_id=connection,
                actor=actor,
                detail={"kind": kind, "subject": subject, "environment": environment},
            )
        return right_id

    async def revoke(self, right_id: int, *, actor: str) -> bool:
        async with self.pool.acquire() as con, con.transaction():
            row = await con.fetchrow(
                "UPDATE flow_access.use_rights SET revoked_at = clock_timestamp(),"
                " revoked_by = $2 WHERE id = $1 AND revoked_at IS NULL"
                " RETURNING connection, kind, subject, environment",
                right_id,
                actor,
            )
            if row is None:
                return False
            await governance.append(
                con,
                "use_right.revoked",
                object_kind="connection",
                object_id=row["connection"],
                actor=actor,
                detail={"kind": row["kind"], "subject": row["subject"]},
            )
        return True

    async def of_connection(self, connection: str) -> list[dict[str, Any]]:
        rows = await self.pool.fetch(
            "SELECT id, kind, subject, environment, created_by, created_at"
            " FROM flow_access.use_rights WHERE connection = $1 AND revoked_at IS NULL"
            " ORDER BY id",
            connection,
        )
        return [
            {
                "id": r["id"],
                "kind": r["kind"],
                "subject": r["subject"],
                "environment": r["environment"],
                "created_by": r["created_by"],
                "created_at": r["created_at"].isoformat(),
            }
            for r in rows
        ]

    async def shared(self, connection: str, kind: str, subject: str, environment: str) -> bool:
        """Whether a right of use of ``connection`` in ``environment`` names the
        identity of a run (FLO-33-A2, ADR 0158): a person directly or through
        a group of the directory, a service identity directly. A person the
        directory marks inactive holds no right, direct or through a group,
        as at the access check (SE-26, ADR 0061)."""
        if kind not in {"person", "service"} or not 0 < len(subject) <= SUBJECT_MAX:
            return False
        groups: list[str] = []
        if kind == "person":
            known = await standing(self.pool, subject)
            if known is not None and not known.active:
                return False
            groups = sorted(known.groups) if known is not None else []
        held: bool = await self.pool.fetchval(
            "SELECT EXISTS (SELECT 1 FROM flow_access.use_rights WHERE revoked_at IS NULL"
            " AND connection = $1 AND environment = $4 AND ((kind = $2 AND subject = $3)"
            " OR (kind = 'group' AND $2 = 'person' AND subject = ANY($5::text[]))))",
            connection,
            kind,
            subject,
            environment,
            groups,
        )
        return held

    async def connection_of(self, right_id: int) -> str | None:
        name: str | None = await self.pool.fetchval(
            "SELECT connection FROM flow_access.use_rights WHERE id = $1", right_id
        )
        return name


async def publish_egress_targets(store: ConnectionStore, path: Path) -> bool:
    """Write the egress targets when they changed (atomic replace); True if written.

    Targets on a protected host are left out, so a connection approved before
    its host was listed is closed with the next round (ADR 0131)."""
    targets = await store.egress_targets()
    if store.protected is not None:
        listed = store.protected()
        targets = {
            provider: [t for t in hosts if listed.match(t.rpartition(":")[0]) is None]
            for provider, hosts in targets.items()
        }
    text = json.dumps(targets, sort_keys=True)
    try:
        if path.read_text("utf-8") == text:  # noqa: ASYNC240 - a small file every few s
            return False
    except OSError:
        pass
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, "utf-8")  # noqa: ASYNC240 - see above
    tmp.chmod(0o644)
    os.replace(tmp, path)
    return True
