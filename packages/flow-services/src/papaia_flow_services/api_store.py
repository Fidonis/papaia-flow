"""Storage of the API: deployments and idempotency keys (schema ``flow_api``).

:func:`api_grants` are the database privileges of the separate ``flow-api``
process (ADR 0044, SE-39 e): its own tables, the access model, reading runs,
subscriptions and events; no state transition, no token, secret or provider
key material (``providers.signing_keys`` is not readable).
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import asyncpg

from papaia_flow_contract.roles import ROLE_NAME
from papaia_flow_engine import switches
from papaia_flow_engine.grants import run_read_grants
from papaia_flow_engine.migrate import migrate
from papaia_flow_interpreter.planner import Interpreter, Workflow
from papaia_flow_release import versioning
from papaia_flow_release.lock import pinned_capabilities, pinned_env
from papaia_flow_services import trace_debug
from papaia_flow_services.console_state import state_grants
from papaia_flow_services.governance import append, decision_read_grants, governance_grants
from papaia_flow_services.versions import Versions

PACKAGE = "papaia_flow_services.migrations"
TABLE = "flow_api_migrations"
IDEMPOTENCY_KEEP_S = 24 * 3600


async def migrate_api(con: asyncpg.Connection) -> list[int]:
    return await migrate(con, package=PACKAGE, table=TABLE)


def api_grants(role: str) -> list[str]:
    if not ROLE_NAME.match(role):
        raise ValueError(f"invalid role name {role!r}")
    return [
        f"GRANT USAGE ON SCHEMA flow_api, flow_access, flow_providers TO {role}",
        f"GRANT SELECT, INSERT, UPDATE, DELETE ON flow_api.idempotency TO {role}",
        # Drafts only; the row policy of migration 0002 refuses any other state.
        f"GRANT SELECT, INSERT ON flow_api.deployments TO {role}",
        # The edit lock of a draft is flow-api's own (ADR 0166).
        f"GRANT SELECT, INSERT, UPDATE, DELETE ON flow_api.edit_locks TO {role}",
        f"GRANT SELECT, INSERT, UPDATE, DELETE ON flow_api.draft_scratch TO {role}",
        # Sessions of the console, shared by every replica (ADR 0178).
        *state_grants(role),
        # Releases, decisions and evidence are written by flow-control only.
        f"GRANT SELECT ON flow_api.releases, flow_api.release_decisions,"
        f" flow_api.release_escalations TO {role}",
        f"GRANT SELECT ON flow_api.installation TO {role}",
        # The four-eyes setting is recorded by flow-control (ADR 0151).
        f"GRANT SELECT ON flow_api.four_eyes TO {role}",
        # The approval rules of the installation are written by flow-control
        # (ADR 0218).
        f"GRANT SELECT ON flow_api.approval_rules TO {role}",
        # What runs may leave at the collector of traces is written by
        # flow-control (ADR 0240).
        f"GRANT SELECT ON flow_api.trace_modes TO {role}",
        # So are requests and releases of debug (ADR 0241).
        f"GRANT SELECT ON flow_api.trace_debug TO {role}",
        # Versions, publisher keys and the installation's own public keys are
        # written by flow-control; imports and the origin of a draft are
        # written with the draft and never changed (ADR 0114).
        f"GRANT SELECT ON flow_api.workflow_versions, flow_api.workflow_labels,"
        f" flow_api.bundle_publishers, flow_api.export_keys TO {role}",
        f"GRANT SELECT, INSERT ON flow_api.imports, flow_api.deployment_origins TO {role}",
        # Connections and their decisions are written by flow-control (ADR 0052).
        f"GRANT SELECT ON flow_api.connections, flow_api.connection_decisions TO {role}",
        # Lookup tables are written by flow-control (ADR 0076); state between
        # runs is never read through the API.
        f"GRANT SELECT ON flow_api.lookup_tables TO {role}",
        # Token buckets of the rate limit are charged per call; quotas are
        # written by flow-control (ADR 0117).
        f"GRANT SELECT, INSERT, UPDATE ON flow_api.rate_buckets TO {role}",
        f"GRANT SELECT ON flow_api.run_quotas TO {role}",
        # Settings of workflows and the pins of runs are written by flow-control (ADR 0117).
        f"GRANT SELECT ON flow_api.workflow_settings, flow_api.run_settings TO {role}",
        # The deputy of a workflow is written by flow-control (ADR 0167).
        f"GRANT SELECT ON flow_api.workflow_deputies TO {role}",
        # The group "Abläufe" of a person, written for the person of the token
        # only (ADR 0175); never deleted through the API.
        f"GRANT SELECT, INSERT, UPDATE ON flow_api.person_settings TO {role}",
        # Approval tasks, their votes and calendars are written by flow-control
        # (ADR 0077); the task list leaves out what the person already voted
        # on, so the votes are read too (FLO-36-A4); the fired stages name the
        # escalation persons of a task (FLO-09-A4).
        f"GRANT SELECT ON flow_api.approval_tasks, flow_api.approval_votes,"
        f" flow_api.approval_stages, flow_api.calendars TO {role}",
        # Data-subject requests are written by flow-control (ADR 0087).
        f"GRANT SELECT ON flow_api.subject_requests TO {role}",
        # Notifications are written by flow-control (ADR 0113); the addresses
        # of persons are never read through the API.
        f"GRANT SELECT ON flow_api.notifications, flow_api.notification_deliveries,"
        f" flow_api.notification_channels, flow_api.notification_preferences,"
        f" flow_api.notification_channel_proposals TO {role}",
        # Test-set runs are written by flow-control and the worker protocol
        # (ADR 0083); they hold no answer of a model.
        f"GRANT SELECT ON flow_api.llm_evaluations TO {role}",
        # Tokens and cost per run for the figures of a workflow; the calls
        # are recorded by flow-control and the worker protocol.
        f"GRANT SELECT ON flow_api.llm_usage TO {role}",
        # The error list of a batch step (SE-55 shapes the detail); batches
        # are written by flow-control, and their frame stays unread.
        f"GRANT SELECT (id, run_id, step) ON flow_api.batches TO {role}",
        f"GRANT SELECT ON flow_api.batch_errors TO {role}",
        # Own templates are saved, listed and deleted by flow-api alone
        # (ADR 0189); a template is never changed.
        f"GRANT SELECT, INSERT, DELETE ON flow_api.templates TO {role}",
        # Links of add-ons and their quarantine are written by flow-control
        # and the receiver (ADR 0115).
        f"GRANT SELECT ON flow_api.links, flow_api.link_events TO {role}",
        # Requests for workflows are written by flow-control (ADR 0235).
        f"GRANT SELECT ON flow_api.workflow_requests TO {role}",
        f"GRANT SELECT ON flow_gov.approval_evidence TO {role}",
        f"GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA flow_access TO {role}",
        f"GRANT USAGE ON ALL SEQUENCES IN SCHEMA flow_api, flow_access TO {role}",
        # Person directory (SE-26, ADR 0061): read on every request, written
        # by flow-control only; flow-api only closes follow-up tasks.
        f"GRANT USAGE ON SCHEMA flow_directory TO {role}",
        f"GRANT SELECT ON flow_directory.persons, flow_directory.memberships,"
        f" flow_directory.tasks, flow_directory.check_persons TO {role}",
        f"GRANT UPDATE (done_by, done_at, note) ON flow_directory.tasks TO {role}",
        # Host locks of an IdP outage (SE-27, ADR 0065): read on every
        # request; flow-api only lifts them.
        f"GRANT SELECT ON flow_directory.host_actions TO {role}",
        f"GRANT UPDATE (lifted_by, lifted_at) ON flow_directory.host_actions TO {role}",
        *run_read_grants(role),
        # The stop of the installation for the notice of every interface
        # (FL-40, ADR 0134): the scopes that are on, nothing else.
        *switches.read_grants(role),
        f"GRANT SELECT (name, state, manifest_digest, endpoint, trust, reach, registered_at,"
        f" manifest, registered_by, decided_by, decided_at, decision_reason,"
        # Declared image and approved publisher: public keys only (ADR 0100).
        f" image_digest, approved_image_digest, approved_publisher)"
        f" ON flow_providers.providers TO {role}",
        f"GRANT SELECT ON flow_providers.subscriptions, flow_providers.events TO {role}",
        *governance_grants(role),
        # The one read access to the chain: the outcomes of approval
        # decisions for the own audit view (FL-37, ADR 0046); no privilege
        # on the chain tables.
        *decision_read_grants(role),
    ]


class InstallationError(RuntimeError):
    """The database belongs to another environment, or to none yet (AR-36)."""


async def claim_installation(con: asyncpg.Connection, environment: str) -> None:
    """flow-control at start: record the environment of this installation on
    the first start; refuse every later start with another environment."""
    await con.execute(
        "INSERT INTO flow_api.installation (environment) VALUES ($1) ON CONFLICT DO NOTHING",
        environment,
    )
    await check_installation(con, environment)


async def check_installation(con: asyncpg.Connection | asyncpg.Pool, environment: str) -> None:
    """flow-api at start (and flow-control after its claim): the database must
    belong to ``environment``."""
    recorded = await con.fetchval("SELECT environment FROM flow_api.installation")
    if recorded is None:
        raise InstallationError("the installation has no environment yet; start flow-control")
    if recorded != environment:
        raise InstallationError(
            f"this database belongs to environment {recorded!r}, not {environment!r} (AR-36)"
        )


def _json(value: Any) -> Any:
    """A jsonb document as decoded by the pool codec (never a JSON string)."""
    if isinstance(value, str):
        raise TypeError("jsonb document stored as a JSON string")
    return value


def _deployment(row: asyncpg.Record, with_definition: bool = False) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": row["id"],
        "workflow": row["workflow"],
        "folder": row["folder"],
        "state": row["state"],
        "definition_digest": row["definition_digest"],
        "deployment_digest": row["deployment_digest"],
        "capabilities": _json(row["capabilities"]),
        "created_by": row["created_by"],
        "created_at": row["created_at"].isoformat(),
        # The person a workflow in mode 'owner' runs as (ADR 0214).
        "run_owner": row["run_owner"],
    }
    if with_definition:
        out["definition"] = row["definition"]
        out["lock"] = _json(row["lock"])
    return out


@dataclass
class Deployments:
    pool: asyncpg.Pool

    async def add(  # noqa: PLR0913 - one column each
        self,
        *,
        workflow: str,
        folder: str,
        state: str,
        definition: str,
        definition_digest: str,
        deployment_digest: str | None,
        lock: dict[str, Any] | None,
        capabilities: list[str],
        actor: str,
        also: Callable[[asyncpg.Connection], Awaitable[Any]] | None = None,
        change_note: str = "",
        label: str = "",
        run_owner: str = "",
    ) -> dict[str, Any]:
        """Store a deployment; an active one supersedes the previous active one
        and gets its version (ADR 0114; ``change_note`` and ``label`` belong
        to a version assigned now). ``also`` runs in the same transaction
        (the release moves with it)."""
        async with self.pool.acquire() as con, con.transaction():
            return await self.add_on(
                con,
                workflow=workflow,
                folder=folder,
                state=state,
                definition=definition,
                definition_digest=definition_digest,
                deployment_digest=deployment_digest,
                lock=lock,
                capabilities=capabilities,
                actor=actor,
                also=also,
                change_note=change_note,
                label=label,
                run_owner=run_owner,
            )

    @staticmethod
    async def add_on(  # noqa: PLR0913 - one column each
        con: asyncpg.Connection,
        *,
        workflow: str,
        folder: str,
        state: str,
        definition: str,
        definition_digest: str,
        deployment_digest: str | None,
        lock: dict[str, Any] | None,
        capabilities: list[str],
        actor: str,
        also: Callable[[asyncpg.Connection], Awaitable[Any]] | None = None,
        change_note: str = "",
        label: str = "",
        run_owner: str = "",
    ) -> dict[str, Any]:
        """:meth:`add` in the caller's transaction, so several deployments
        and what belongs to them are stored together or not at all."""
        version = None
        if state == "active":
            version = await Versions.assign(
                con,
                workflow=workflow,
                definition=definition,
                definition_digest=definition_digest,
                capabilities=capabilities,
                change_note=change_note,
                label=label,
            )
            await con.execute(
                "UPDATE flow_api.deployments SET state = 'superseded'"
                " WHERE workflow = $1 AND state = 'active'",
                workflow,
            )
        row = await con.fetchrow(
            "INSERT INTO flow_api.deployments (workflow, folder, state, definition,"
            " definition_digest, deployment_digest, lock, capabilities, created_by,"
            " version_major, version_minor, run_owner)"
            " VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12) RETURNING *",
            workflow,
            folder,
            state,
            definition,
            definition_digest,
            deployment_digest,
            lock,
            capabilities,
            actor,
            # The number shown at activation stays with the deployment (ADR 0170).
            *(versioning.parse(version) if version else (None, None)),
            run_owner,
        )
        # SE-60: every change of a definition, in the same transaction.
        await append(
            con,
            "workflow.activated" if state == "active" else f"workflow.{state}_saved",
            object_kind="workflow",
            object_id=workflow,
            actor=actor,
            detail={
                "folder": folder,
                "deployment": int(row["id"]),
                "definition_digest": definition_digest,
                "deployment_digest": deployment_digest,
                **({"version": version} if version else {}),
            },
        )
        if version is not None:
            await trace_debug.goes_on(con, workflow, version, actor)
        if also is not None:
            await also(con)
        return _deployment(row, with_definition=True) | {"version": version}

    async def retire(self, workflow: str, *, reason: str, actor: str) -> dict[str, Any] | None:
        """Retire the active deployment of ``workflow`` and its active release,
        chained in the same transaction (SE-60). None when nothing is active."""
        async with self.pool.acquire() as con, con.transaction():
            row = await con.fetchrow(
                "UPDATE flow_api.deployments SET state = 'retired'"
                " WHERE workflow = $1 AND state = 'active' RETURNING *",
                workflow,
            )
            if row is None:
                return None
            await con.execute(
                "UPDATE flow_api.releases SET state = 'superseded'"
                " WHERE workflow = $1 AND state = 'active'",
                workflow,
            )
            await append(
                con,
                "workflow.retired",
                object_kind="workflow",
                object_id=workflow,
                actor=actor,
                detail={
                    "folder": row["folder"],
                    "deployment": int(row["id"]),
                    "deployment_digest": row["deployment_digest"],
                    "reason": reason,
                },
            )
        return _deployment(row)

    async def draft_authors(self, workflow: str) -> list[str]:
        """Who saved a draft of ``workflow`` since its last activation: the
        authors in the diff of the next release (SE-12 a)."""
        rows = await self.pool.fetch(
            "SELECT DISTINCT created_by FROM flow_api.deployments WHERE workflow = $1"
            " AND state = 'draft' AND id > coalesce((SELECT max(id) FROM flow_api.deployments"
            " WHERE workflow = $1 AND state <> 'draft'), 0) ORDER BY 1",
            workflow,
        )
        return [r["created_by"] for r in rows]

    async def draft_untrusted(self, workflow: str) -> bool:
        """Whether a draft of ``workflow`` since its last activation came from
        a bundle without a trusted signature (ADR 0114): the next release
        says so, also when someone changed the draft in between."""
        found: bool = await self.pool.fetchval(
            "SELECT EXISTS (SELECT 1 FROM flow_api.deployment_origins o"
            " JOIN flow_api.deployments d ON d.id = o.deployment_id"
            " WHERE d.workflow = $1 AND o.untrusted AND d.state = 'draft'"
            " AND d.id > coalesce((SELECT max(id) FROM flow_api.deployments"
            " WHERE workflow = $1 AND state <> 'draft'), 0))",
            workflow,
        )
        return found

    async def workflows(self) -> list[dict[str, Any]]:
        """The newest deployment of every workflow."""
        rows = await self.pool.fetch(
            "SELECT DISTINCT ON (workflow) * FROM flow_api.deployments"
            " ORDER BY workflow, (state = 'active') DESC, id DESC"
        )
        return [_deployment(r) for r in rows]

    async def library(self) -> list[dict[str, Any]]:
        """The newest deployment of every workflow with its definition, its
        owner (who saved its first deployment) and the state of its newest
        release with its id (FL-03; the way to the activation, round 2, no. 10)."""
        rows = await self.pool.fetch(
            "SELECT DISTINCT ON (d.workflow) d.*,"
            " (SELECT o.created_by FROM flow_api.deployments o WHERE o.workflow = d.workflow"
            "  ORDER BY o.id LIMIT 1) AS owner,"
            " n.state AS release_state, n.id AS release_id"
            " FROM flow_api.deployments d"
            " LEFT JOIN LATERAL (SELECT r.state, r.id FROM flow_api.releases r"
            "  WHERE r.workflow = d.workflow ORDER BY r.id DESC LIMIT 1) n ON true"
            " ORDER BY d.workflow, (d.state = 'active') DESC, d.id DESC"
        )
        return [
            _deployment(r, with_definition=True)
            | {
                "owner": r["owner"],
                "release_state": r["release_state"],
                "release_id": r["release_id"],
            }
            for r in rows
        ]

    async def inventory(self) -> list[dict[str, Any]]:
        """The rows of :meth:`library` with what the inventory adds (FL-36,
        ADR 0164): the day of the first deployment, the version of the newest
        one, the newest approving decision of a release that was approved,
        whether the directory has the owner as active (null: not known) and
        the deputy with the same fact (ADR 0167)."""
        rows = await self.pool.fetch(
            "SELECT DISTINCT ON (d.workflow) d.*, f.created_by AS owner,"
            " f.created_at AS first_created,"
            " (SELECT r.state FROM flow_api.releases r WHERE r.workflow = d.workflow"
            "  ORDER BY r.id DESC LIMIT 1) AS release_state,"
            " COALESCE(d.version_major, v.major) AS major,"
            " COALESCE(d.version_minor, v.minor) AS minor,"
            " a.person AS approver, a.decided_at AS approved_at,"
            " p.active AS owner_active, w.deputy, q.active AS deputy_active"
            " FROM flow_api.deployments d"
            " CROSS JOIN LATERAL (SELECT o.created_by, o.created_at FROM flow_api.deployments o"
            "  WHERE o.workflow = d.workflow ORDER BY o.id LIMIT 1) f"
            # The number stored with the deployment at its activation, else
            # the first of its digest, never a restored one (ADR 0170).
            " LEFT JOIN flow_api.workflow_versions v ON v.workflow = d.workflow"
            "  AND v.definition_digest = d.definition_digest AND v.restored_major IS NULL"
            " LEFT JOIN LATERAL (SELECT x.person, x.decided_at FROM flow_api.release_decisions x"
            "  JOIN flow_api.releases r ON r.id = x.release_id WHERE r.workflow = d.workflow"
            "  AND r.state IN ('approved', 'active', 'superseded') AND x.decision = 'approve'"
            "  ORDER BY x.decided_at DESC LIMIT 1) a ON true"
            " LEFT JOIN flow_directory.persons p ON p.person_id = f.created_by"
            " LEFT JOIN flow_api.workflow_deputies w ON w.workflow = d.workflow"
            " LEFT JOIN flow_directory.persons q ON q.person_id = w.deputy"
            " ORDER BY d.workflow, (d.state = 'active') DESC, d.id DESC"
        )
        return [
            _deployment(r, with_definition=True)
            | {
                "owner": r["owner"],
                "first_created": r["first_created"],
                "release_state": r["release_state"],
                "version": "" if r["major"] is None else f"{r['major']}.{r['minor']}",
                "approver": r["approver"] or "",
                "approved_at": r["approved_at"],
                "owner_active": r["owner_active"],
                "deputy": r["deputy"] or "",
                "deputy_active": r["deputy_active"],
            }
            for r in rows
        ]

    async def history(self, workflow: str) -> list[dict[str, Any]]:
        rows = await self.pool.fetch(
            "SELECT * FROM flow_api.deployments WHERE workflow = $1 ORDER BY id DESC", workflow
        )
        return [_deployment(r) for r in rows]

    async def active(self, workflow: str) -> dict[str, Any] | None:
        row = await self.pool.fetchrow(
            "SELECT * FROM flow_api.deployments WHERE workflow = $1 AND state = 'active'",
            workflow,
        )
        return _deployment(row, with_definition=True) if row else None

    async def all_active(self) -> list[dict[str, Any]]:
        rows = await self.pool.fetch(
            "SELECT * FROM flow_api.deployments WHERE state = 'active' ORDER BY id"
        )
        return [_deployment(r, with_definition=True) for r in rows]

    async def by_digest(self, digest: str, *, active: bool = False) -> dict[str, Any] | None:
        """The deployment a run names (AR-05): by its deployment digest. A run
        started before spec change 32 names the definition digest; such a
        deployment comes back with ``legacy`` set and reads the values of the
        process. ``active`` limits the search to active deployments."""
        state = " AND state = 'active'" if active else ""
        for column, legacy in (("deployment_digest", False), ("definition_digest", True)):
            row = await self.pool.fetchrow(
                f"SELECT * FROM flow_api.deployments WHERE {column} = $1{state}"  # noqa: S608 - fixed names
                " ORDER BY id DESC LIMIT 1",
                digest,
            )
            if row is not None:
                return _deployment(row, with_definition=True) | {"legacy": legacy}
        return None

    async def get(self, deployment_id: int) -> dict[str, Any] | None:
        row = await self.pool.fetchrow(
            "SELECT * FROM flow_api.deployments WHERE id = $1", deployment_id
        )
        return _deployment(row, with_definition=True) if row else None


def load_deployment(interpreter: Interpreter, dep: dict[str, Any], digest: str) -> Workflow:
    """Load a deployment under ``digest`` with the values pinned in its lock
    file (spec change 32); a legacy run reads the values of the process."""
    env = None if dep.get("legacy") else pinned_env(dep.get("lock"))
    subflows = (dep.get("lock") or {}).get("subflows") or {}
    return interpreter.load(
        dep["definition"],
        digest=digest,
        env=env,
        subflows=subflows,
        capabilities=pinned_capabilities(dep.get("lock")),
        owner=str(dep.get("run_owner") or ""),
    )


def deployment_loader(
    deployments: Deployments, interpreter: Interpreter
) -> Callable[[str], Awaitable[None]]:
    """Loader of the interpreter: the deployment a run names, also a
    superseded one, so its runs continue after a restart."""

    async def load(digest: str) -> None:
        dep = await deployments.by_digest(digest)
        if dep is not None:
            load_deployment(interpreter, dep, digest)

    return load


@dataclass(frozen=True)
class Stored:
    status: int
    body: Any


@dataclass
class Idempotency:
    """One effect per (principal, key); see migration 0001."""

    pool: asyncpg.Pool

    async def begin(self, principal: str, key: str, fingerprint: str) -> str | Stored:
        """``"new"``, ``"pending"``, ``"mismatch"`` or the stored answer."""
        async with self.pool.acquire() as con, con.transaction():
            inserted = await con.fetchval(
                "INSERT INTO flow_api.idempotency (principal, key, fingerprint)"
                " VALUES ($1, $2, $3) ON CONFLICT DO NOTHING RETURNING true",
                principal,
                key,
                fingerprint,
            )
            if inserted:
                return "new"
            row = await con.fetchrow(
                "SELECT fingerprint, status, body FROM flow_api.idempotency"
                " WHERE principal = $1 AND key = $2",
                principal,
                key,
            )
        if row is None:  # pragma: no cover - purged in between
            return "pending"
        if row["fingerprint"] != fingerprint:
            return "mismatch"
        if row["status"] is None:
            return "pending"
        return Stored(row["status"], _json(row["body"]))

    async def finish(self, principal: str, key: str, status: int, body: Any) -> None:
        await self.pool.execute(
            "UPDATE flow_api.idempotency SET status = $3, body = $4"
            " WHERE principal = $1 AND key = $2",
            principal,
            key,
            status,
            body,
        )

    async def abandon(self, principal: str, key: str) -> None:
        """The request failed before any effect: the key may be used again."""
        await self.pool.execute(
            "DELETE FROM flow_api.idempotency WHERE principal = $1 AND key = $2 AND status IS NULL",
            principal,
            key,
        )

    async def purge(self, keep_s: float = IDEMPOTENCY_KEEP_S) -> int:
        result: str = await self.pool.execute(
            "DELETE FROM flow_api.idempotency WHERE created_at < clock_timestamp() - $1::interval",
            dt.timedelta(seconds=keep_s),
        )
        return int(result.rsplit(maxsplit=1)[-1])
