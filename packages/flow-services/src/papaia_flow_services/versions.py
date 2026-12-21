"""Human versions of workflows on PostgreSQL (ADR 0114).

flow-control assigns a version in the transaction that makes a deployment
active (:meth:`Versions.assign`, called by ``api_store.Deployments.add``):
the first definition digest of a workflow is ``1.0``; later ones move the
major or the minor part after :func:`papaia_flow_release.versioning.assess`
against the deployment that was active before. A digest keeps its version;
activating it again assigns nothing. flow-api only reads.

A restore (FLO-07-A3, ADR 0170) is the one exception to "a digest keeps its
version": :meth:`Versions.reserve` gives the content of an earlier version a
new number, bound to the same digest and to the release that brings it back,
and names the version it came from. An activation shows that number only
once its release is approved (``_IN_FORCE``). Every activated deployment
stores the number it was activated under; deployments, runs, the version
list, the inventory and a rollback read that number back
(:data:`NUMBER_OF_DEPLOYMENT`), so a restored number that waits for its
review, or was rejected, names no deployment and no run.
"""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

import asyncpg

from papaia_flow_definition.strict_yaml import load
from papaia_flow_release import versioning
from papaia_flow_release.lock import pinned_env
from papaia_flow_services.problems import ApiError

# The version row of a deployment ``d`` as ``v``: the number stored with the
# deployment at its activation; a deployment without one (a draft, or rows
# written before the number was stored) has the first number of its digest,
# never a restored one (ADR 0170).
NUMBER_OF_DEPLOYMENT = (
    " LEFT JOIN LATERAL (SELECT n.major, n.minor, n.restored_major, n.restored_minor"
    " FROM flow_api.workflow_versions n WHERE n.workflow = d.workflow"
    " AND n.definition_digest = d.definition_digest"
    " AND ((d.version_major IS NULL AND n.restored_major IS NULL)"
    " OR (n.major = d.version_major AND n.minor = d.version_minor))"
    " ORDER BY n.major, n.minor LIMIT 1) v ON true"
)

# Whether a deployment ``d`` carries the version row ``v`` (same rule).
_CARRIES = (
    "d.workflow = v.workflow AND d.definition_digest = v.definition_digest"
    " AND ((d.version_major IS NULL AND v.restored_major IS NULL)"
    " OR (d.version_major = v.major AND d.version_minor = v.minor))"
)

# The number of a digest an activation shows: its newest, a restored one only
# once the release that restores it is approved (ADR 0170).
_IN_FORCE = (
    "SELECT major, minor FROM flow_api.workflow_versions v"
    " WHERE workflow = $1 AND definition_digest = $2 AND (restored_major IS NULL"
    " OR EXISTS (SELECT 1 FROM flow_api.releases r WHERE r.id = v.release_id"
    " AND r.state IN ('approved', 'active', 'superseded')))"
    " ORDER BY major DESC, minor DESC LIMIT 1"
)


def _text(row: Any) -> str:
    return versioning.text_of((row["major"], row["minor"]))


def _origin(row: Any) -> str | None:
    if row["restored_major"] is None:
        return None
    return versioning.text_of((row["restored_major"], row["restored_minor"]))


_WAITING = frozenset({"submitted", "approved"})
_ENDED = frozenset({"rejected", "withdrawn"})


def _pending(row: Any) -> bool:
    """A restored number that no activation gave."""
    return row["restored_major"] is not None and not row["activated"]


def _list(value: Any) -> list[str]:
    if isinstance(value, str):
        value = json.loads(value)
    return [str(v) for v in value or []]


def note_and_label(body: dict[str, Any]) -> dict[str, str]:
    """``change_note`` and ``label`` of a request, checked."""
    try:
        return {
            "change_note": versioning.clean_note(body.get("change_note")),
            "label": versioning.clean_label(body.get("label")),
        }
    except versioning.VersionError as exc:
        raise ApiError("FLOW-API-INVALID-REQUEST", str(exc)) from exc


async def _base(con: asyncpg.Connection | asyncpg.Pool, workflow: str) -> asyncpg.Record | None:
    """The deployment a new version is compared with: the active one, else
    the one that was active last."""
    row: asyncpg.Record | None = await con.fetchrow(
        "SELECT definition, capabilities FROM flow_api.deployments WHERE workflow = $1"
        " AND state <> 'draft' ORDER BY (state = 'active') DESC, id DESC LIMIT 1",
        workflow,
    )
    return row


async def _highest(
    con: asyncpg.Connection | asyncpg.Pool, workflow: str
) -> versioning.Version | None:
    row = await con.fetchrow(
        "SELECT major, minor FROM flow_api.workflow_versions WHERE workflow = $1"
        " ORDER BY major DESC, minor DESC LIMIT 1",
        workflow,
    )
    return None if row is None else (row["major"], row["minor"])


async def _assessed(
    con: asyncpg.Connection | asyncpg.Pool,
    workflow: str,
    definition: str,
    capabilities: Iterable[str],
) -> tuple[versioning.Version, versioning.Assessment]:
    highest = await _highest(con, workflow)
    base = await _base(con, workflow)
    if highest is None or base is None:
        return (1, 0), versioning.Assessment("first", (), ())
    result = versioning.assess(
        load(base["definition"]).data, load(definition).data, base["capabilities"], capabilities
    )
    return versioning.following(highest, result.bump), result


@dataclass
class Versions:
    pool: asyncpg.Pool

    @staticmethod
    async def assign(  # noqa: PLR0913 - the facts of one version
        con: asyncpg.Connection,
        *,
        workflow: str,
        definition: str,
        definition_digest: str,
        capabilities: Iterable[str],
        change_note: str = "",
        label: str = "",
    ) -> str:
        """The version of ``definition_digest``, assigned now if it has none.
        Call before the deployment is stored as active, in its transaction."""
        await con.execute("SELECT pg_advisory_xact_lock(hashtext('flow-version:' || $1))", workflow)
        # A restored number of the digest wins over its first one once its
        # release is approved (ADR 0170); a rollback while the restore waits
        # for its review keeps the number the digest had.
        row = await con.fetchrow(
            _IN_FORCE,
            workflow,
            definition_digest,
        )
        if row is None:
            version, result = await _assessed(con, workflow, definition, capabilities)
            row = await con.fetchrow(
                "INSERT INTO flow_api.workflow_versions (workflow, major, minor,"
                " definition_digest, bump, reasons, change_note, changes)"
                " VALUES ($1, $2, $3, $4, $5, $6, $7, $8) RETURNING major, minor",
                workflow,
                version[0],
                version[1],
                definition_digest,
                result.bump,
                list(result.reasons),
                versioning.clean_note(change_note),
                list(result.changes),
            )
        if versioning.clean_label(label):
            await con.execute(
                "INSERT INTO flow_api.workflow_labels (workflow, label, major, minor)"
                " VALUES ($1, $2, $3, $4) ON CONFLICT (workflow, label) DO UPDATE"
                " SET major = EXCLUDED.major, minor = EXCLUDED.minor,"
                " moved_at = clock_timestamp()",
                workflow,
                label,
                row["major"],
                row["minor"],
            )
        return _text(row)

    @staticmethod
    async def reserve(  # noqa: PLR0913 - the facts of one restore
        con: asyncpg.Connection,
        *,
        workflow: str,
        definition: str,
        definition_digest: str,
        capabilities: Iterable[str],
        restored_from: str,
        release_id: int,
        change_note: str = "",
    ) -> str:
        """The new number of a restore (FLO-07-A3): bound to the digest of
        ``restored_from`` and to the release that brings it back. Call in
        the transaction that stores the release. The definition must be the
        one of that version; nothing is taken on trust."""
        try:
            origin = versioning.parse(restored_from)
        except versioning.VersionError as exc:
            raise ApiError("FLOW-API-INVALID-REQUEST", str(exc)) from exc
        await con.execute("SELECT pg_advisory_xact_lock(hashtext('flow-version:' || $1))", workflow)
        digest = await con.fetchval(
            "SELECT definition_digest FROM flow_api.workflow_versions"
            " WHERE workflow = $1 AND major = $2 AND minor = $3",
            workflow,
            origin[0],
            origin[1],
        )
        if digest is None or digest != definition_digest:
            raise ApiError("FLOW-API-INVALID-REQUEST", "not the content of that version")
        version, result = await _assessed(con, workflow, definition, capabilities)
        row = await con.fetchrow(
            "INSERT INTO flow_api.workflow_versions (workflow, major, minor, definition_digest,"
            " bump, reasons, change_note, changes, restored_major, restored_minor, release_id)"
            " VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11) RETURNING major, minor",
            workflow,
            version[0],
            version[1],
            definition_digest,
            result.bump,
            list(result.reasons),
            versioning.clean_note(change_note),
            list(result.changes),
            origin[0],
            origin[1],
            release_id,
        )
        return _text(row)

    async def restore_preview(
        self, workflow: str, definition: str, capabilities: Iterable[str]
    ) -> str:
        """The number a restore of ``definition`` now would get."""
        version, _ = await _assessed(self.pool, workflow, definition, capabilities)
        return versioning.text_of(version)

    async def known(self, workflow: str, definition_digest: str) -> str | None:
        """The number activating ``definition_digest`` now would show."""
        row = await self.pool.fetchrow(
            _IN_FORCE,
            workflow,
            definition_digest,
        )
        return None if row is None else _text(row)

    async def preview(
        self, workflow: str, definition: str, definition_digest: str, capabilities: Iterable[str]
    ) -> dict[str, Any]:
        """What activating ``definition`` now would be called, and why."""
        known = await self.known(workflow, definition_digest)
        if known is not None:
            return {"next": known, "bump": None, "reasons": [], "changes": []}
        version, result = await _assessed(self.pool, workflow, definition, capabilities)
        return {
            "next": versioning.text_of(version),
            "bump": result.bump,
            "reasons": list(result.reasons),
            "changes": list(result.changes),
        }

    async def annotate(self, deployments: Iterable[dict[str, Any] | None]) -> None:
        """Set ``version`` and ``restored_from`` on deployment views (None:
        never active): the number the deployment was activated under."""
        items = [d for d in deployments if d is not None]
        if not items:
            return
        rows = await self.pool.fetch(
            "SELECT d.id, v.major, v.minor, v.restored_major, v.restored_minor"  # noqa: S608 - constant
            f" FROM flow_api.deployments d{NUMBER_OF_DEPLOYMENT}"
            " WHERE d.id = ANY($1::bigint[])",
            sorted({int(d["id"]) for d in items}),
        )
        known = {r["id"]: r for r in rows if r["major"] is not None}
        for item in items:
            picked = known.get(int(item["id"]))
            item["version"] = None if picked is None else _text(picked)
            item["restored_from"] = None if picked is None else _origin(picked)

    async def of_runs(self, runs: Iterable[tuple[str, dt.datetime | None]]) -> dict[str, str]:
        """Version by the digest a run names (its deployment digest; the
        definition digest for runs started before deployments had one) and
        its start: the number of the deployment it started on, which a later
        restore of the same content does not change (FLO-07-A2)."""
        wanted = set(runs)
        if not wanted:
            return {}
        digests = sorted({d for d, _ in wanted})
        deployments = await self.pool.fetch(
            "SELECT d.definition_digest, d.deployment_digest, d.created_at, v.major, v.minor"  # noqa: S608 - constant
            f" FROM flow_api.deployments d{NUMBER_OF_DEPLOYMENT}"
            " WHERE d.state <> 'draft'"
            " AND (d.deployment_digest = ANY($1::text[]) OR d.definition_digest = ANY($1::text[]))",
            digests,
        )
        out: dict[str, str] = {}
        for digest, at in wanted:
            # The deployment digest names the run; the definition digest the
            # runs of before (as the lookup of the run's deployment does).
            matching = [d for d in deployments if d["deployment_digest"] == digest] or [
                d for d in deployments if d["definition_digest"] == digest
            ]
            started = [d for d in matching if at is None or d["created_at"] <= at]
            chosen = max(started or matching, key=lambda d: d["created_at"], default=None)
            if chosen is not None and chosen["major"] is not None:
                out[run_key(digest, at)] = _text(chosen)
        return out

    async def deployment_digest(self, workflow: str, version: str) -> str | None:
        """The deployment digest that was active last as ``version``; a
        number no activation gave (a restore not yet activated) names none."""
        major, minor = versioning.parse(version)
        digest: str | None = await self.pool.fetchval(
            "SELECT d.deployment_digest"  # noqa: S608 - constant
            f" FROM flow_api.deployments d{NUMBER_OF_DEPLOYMENT}"
            " WHERE d.workflow = $1 AND v.major = $2 AND v.minor = $3 AND d.state <> 'draft'"
            " ORDER BY d.id DESC LIMIT 1",
            workflow,
            major,
            minor,
        )
        return digest

    async def listing(self, workflow: str, upto: str | None = None) -> list[dict[str, Any]]:
        """Versions of ``workflow``, newest first, with labels and whether
        the version is the active one; ``upto`` keeps that version and the
        ones before it."""
        rows = await self.pool.fetch(
            "SELECT v.*, ARRAY(SELECT l.label FROM flow_api.workflow_labels l"  # noqa: S608 - constant
            " WHERE l.workflow = v.workflow AND l.major = v.major AND l.minor = v.minor"
            " ORDER BY l.label) AS labels,"
            f" EXISTS (SELECT 1 FROM flow_api.deployments d WHERE {_CARRIES}"
            " AND d.state = 'active') AS active,"
            f" EXISTS (SELECT 1 FROM flow_api.deployments d WHERE {_CARRIES}"
            " AND d.state <> 'draft') AS activated,"
            " r.state AS release_state"
            " FROM flow_api.workflow_versions v"
            " LEFT JOIN flow_api.releases r ON r.id = v.release_id WHERE v.workflow = $1"
            " ORDER BY v.major DESC, v.minor DESC",
            workflow,
        )
        limit = versioning.parse(upto) if upto else None
        return [
            {
                "version": _text(r),
                "bump": r["bump"],
                "reasons": r["reasons"],
                "change_note": r["change_note"],
                "changes": r["changes"],
                "definition_digest": r["definition_digest"],
                "labels": list(r["labels"]),
                "active": r["active"],
                # A restored number no activation gave yet (FLO-07-A3): a draft
                # while its release waits, rejected once the release ended so.
                "draft": _pending(r) and r["release_state"] in _WAITING,
                "rejected": _pending(r) and r["release_state"] in _ENDED,
                "restored_from": _origin(r),
                "created_at": r["created_at"].isoformat(),
            }
            for r in rows
            if limit is None or (r["major"], r["minor"]) <= limit
        ]

    async def definition(self, workflow: str, version: str) -> dict[str, Any] | None:
        """``version`` of ``workflow`` with the definition it was activated
        with (FL-06: compare and restore); versions have no time limit
        (FLO-07-A4)."""
        major, minor = versioning.parse(version)
        row = await self.pool.fetchrow(
            "SELECT v.major, v.minor, v.definition_digest, v.change_note, v.created_at,"
            " v.restored_major, v.restored_minor, d.definition, d.folder, d.capabilities"
            " FROM flow_api.workflow_versions v"
            " JOIN flow_api.deployments d ON d.workflow = v.workflow"
            " AND d.definition_digest = v.definition_digest"
            " WHERE v.workflow = $1 AND v.major = $2 AND v.minor = $3"
            " ORDER BY d.id DESC LIMIT 1",
            workflow,
            major,
            minor,
        )
        if row is None:
            return None
        return {
            "workflow": workflow,
            "version": _text(row),
            "definition_digest": row["definition_digest"],
            "change_note": row["change_note"],
            "created_at": row["created_at"].isoformat(),
            "restored_from": _origin(row),
            "folder": row["folder"],
            "definition": row["definition"],
            "capabilities": _list(row["capabilities"]),
        }


async def pinned_values(pool: Any, workflow: str, version: str) -> dict[str, Any]:
    """The ``env.*`` values pinned in the lock file of ``version``: what its
    runs read, for a replay that is to read the same (ADR 0191). Empty for
    a version without pinned values."""
    major, minor = versioning.parse(version)
    lock = await pool.fetchval(
        "SELECT d.lock FROM flow_api.workflow_versions v"
        " JOIN flow_api.deployments d ON d.workflow = v.workflow"
        " AND d.definition_digest = v.definition_digest"
        " WHERE v.workflow = $1 AND v.major = $2 AND v.minor = $3"
        " ORDER BY d.id DESC LIMIT 1",
        workflow,
        major,
        minor,
    )
    return pinned_env(lock if isinstance(lock, dict) else None) or {}


def run_key(digest: str, at: dt.datetime | None) -> str:
    """The key of :meth:`Versions.of_runs`: digest and start of a run."""
    return f"{digest}@{at.isoformat()}" if at is not None else digest
