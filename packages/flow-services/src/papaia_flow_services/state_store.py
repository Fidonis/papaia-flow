"""State between runs and lookup tables (FA-34, GW-08, ADR 0076).

``state.get`` and ``state.set`` run in flow-control at the claim, like the
start of a subflow: workers have no database (B-04).

* ``scope: workflow``: one value per workflow and key. ``state.set`` with
  ``expected`` writes only while the stored value equals it
  (compare-and-set); otherwise the step fails with ``conflict`` and the
  current value. Without ``expected`` it writes. A repeated attempt with the
  idempotency key of the last write is answered with that write, without a
  second effect. GW-08: at most 1,000 keys, 64 KiB per value and 16 MiB per
  workflow.
* ``scope: folder``: lookup tables, read only for runs. ``state.get`` reads
  the approved version of the table named by ``key`` in the run's folder or
  the nearest folder above it. A new version takes effect only after a
  second person approved it, because a table can steer a workflow (for
  example, who approves a cost centre) without a release.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

import asyncpg

from papaia_flow_engine.retry import Outcome
from papaia_flow_interpreter.executors import Call, Result
from papaia_flow_interpreter.planner import Workflow, base_type
from papaia_flow_services.four_eyes import person_rule

KEYS_MAX = 1000
VALUE_MAX = 64 * 1024
TOTAL_MAX = 16 * 1024 * 1024
STATE_TYPES = frozenset({"state.get", "state.set"})


def is_state(call_type: str) -> bool:
    return base_type(call_type) in STATE_TYPES


def size_of(value: Any) -> int:
    return len(json.dumps(value, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))


def _same(a: Any, b: Any) -> bool:
    """Equality as jsonb compares (numbers by value, keys unordered)."""
    return json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


def folder_chain(folder: str) -> list[str]:
    """``a/b/c`` -> ``a/b/c``, ``a/b``, ``a``: nearest first."""
    parts = [p for p in folder.split("/") if p]
    return ["/".join(parts[:i]) for i in range(len(parts), 0, -1)]


def _refuse(kind: str, detail: str) -> Result:
    return Result(Outcome.PERMANENT, {"class": kind, "detail": detail})


class LookupError_(Exception):  # noqa: N801, N818 - not the builtin
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(detail or code)
        self.code = code
        self.detail = detail


@dataclass
class StateStore:
    pool: asyncpg.Pool

    async def execute(self, call: Call, workflow: Workflow) -> Result:
        config = call.config if isinstance(call.config, dict) else {}
        scope, key = str(config.get("scope")), str(config.get("key", ""))
        if not key or len(key.encode("utf-8")) > 200:  # noqa: PLR2004
            return Result(Outcome.INVALID_INPUT, {"class": "invalid_input", "detail": "key"})
        if scope == "folder":
            if base_type(call.type) == "state.set":
                return _refuse("read_only", "lookup tables change only by approval")
            return await self._lookup(workflow.folder, key)
        if scope != "workflow":
            return Result(Outcome.INVALID_INPUT, {"class": "invalid_input", "detail": "scope"})
        if base_type(call.type) == "state.get":
            value = await self.pool.fetchval(
                "SELECT value FROM flow_api.state_entries WHERE workflow = $1 AND key = $2",
                workflow.name,
                key,
            )
            return Result(Outcome.OK, {"value": value})
        return await self._set(call, workflow.name, key, config)

    async def _lookup(self, folder: str, name: str) -> Result:
        rows = await self.pool.fetch(
            "SELECT folder, version, value FROM flow_api.lookup_tables"
            " WHERE name = $1 AND state = 'approved' AND folder = ANY($2::text[])",
            name,
            folder_chain(folder),
        )
        if not rows:
            return Result(Outcome.NOT_FOUND, {"class": "not_found", "detail": name})
        by_folder = {r["folder"]: r for r in rows}
        nearest = next(by_folder[f] for f in folder_chain(folder) if f in by_folder)
        return Result(
            Outcome.OK,
            {"value": nearest["value"], "folder": nearest["folder"], "version": nearest["version"]},
        )

    async def _set(self, call: Call, workflow: str, key: str, config: dict[str, Any]) -> Result:
        value = config.get("value")
        size = size_of(value)
        if size > VALUE_MAX:
            return _refuse("state_limit", f"value larger than {VALUE_MAX} bytes (GW-08)")
        async with self.pool.acquire() as con, con.transaction():
            # One writer per workflow at a time: limits and compare-and-set
            # see a consistent state.
            await con.execute(
                "SELECT pg_advisory_xact_lock(hashtext('flow-state:' || $1))", workflow
            )
            row = await con.fetchrow(
                "SELECT value, last_key FROM flow_api.state_entries"
                " WHERE workflow = $1 AND key = $2",
                workflow,
                key,
            )
            if row is not None and row["last_key"] == call.idempotency_key:
                return Result(Outcome.OK, {"value": row["value"]})
            current = row["value"] if row is not None else None
            if "expected" in config and not _same(current, config["expected"]):
                return Result(Outcome.CONFLICT, {"class": "conflict", "value": current})
            totals = await con.fetchrow(
                "SELECT count(*) AS keys, coalesce(sum(size), 0) AS bytes"
                " FROM flow_api.state_entries WHERE workflow = $1 AND key <> $2",
                workflow,
                key,
            )
            if totals["keys"] + 1 > KEYS_MAX:
                return _refuse("state_limit", f"more than {KEYS_MAX} keys (GW-08)")
            if totals["bytes"] + size > TOTAL_MAX:
                return _refuse("state_limit", f"more than {TOTAL_MAX} bytes (GW-08)")
            await con.execute(
                "INSERT INTO flow_api.state_entries"
                " (workflow, key, value, size, last_key, last_run)"
                " VALUES ($1, $2, $3, $4, $5, $6)"
                " ON CONFLICT (workflow, key) DO UPDATE SET value = $3, size = $4,"
                " version = flow_api.state_entries.version + 1, last_key = $5, last_run = $6,"
                " updated_at = clock_timestamp()",
                workflow,
                key,
                value,
                size,
                call.idempotency_key,
                call.run_id,
            )
        return Result(Outcome.OK, {"value": value})

    # -- lookup tables -------------------------------------------------------------

    async def propose(self, folder: str, name: str, value: Any, actor: str) -> dict[str, Any]:
        size = size_of(value)
        if size > VALUE_MAX:
            raise LookupError_("FLOW-API-INVALID-REQUEST", f"table larger than {VALUE_MAX} bytes")
        async with self.pool.acquire() as con, con.transaction():
            await con.execute(
                "SELECT pg_advisory_xact_lock(hashtext('flow-lookup:' || $1 || '/' || $2))",
                folder,
                name,
            )
            if await con.fetchval(
                "SELECT 1 FROM flow_api.lookup_tables"
                " WHERE folder = $1 AND name = $2 AND state = 'proposed'",
                folder,
                name,
            ):
                raise LookupError_("FLOW-LOOKUP-PENDING", f"{folder}/{name}")
            version = await con.fetchval(
                "INSERT INTO flow_api.lookup_tables"
                " (folder, name, version, value, size, proposed_by)"
                " SELECT $1, $2, coalesce(max(version), 0) + 1, $3, $4, $5"
                " FROM flow_api.lookup_tables WHERE folder = $1 AND name = $2"
                " RETURNING version",
                folder,
                name,
                value,
                size,
                actor,
            )
        return {"folder": folder, "name": name, "version": version, "state": "proposed"}

    async def decide(  # noqa: PLR0913 - the facts of one decision
        self,
        folder: str,
        name: str,
        version: int,
        *,
        approve: bool,
        person: str,
        reason: str,
        four_eyes: bool = True,
    ) -> dict[str, Any]:
        """Decide a proposed version. The proposer decides it only while
        ``four_eyes`` is off, flagged ``selbstfreigabe`` (ADR 0205)."""
        async with self.pool.acquire() as con, con.transaction():
            row = await con.fetchrow(
                "SELECT state, proposed_by FROM flow_api.lookup_tables"
                " WHERE folder = $1 AND name = $2 AND version = $3 FOR UPDATE",
                folder,
                name,
                version,
            )
            if row is None:
                raise LookupError_("FLOW-API-NOT-FOUND", f"{folder}/{name}@{version}")
            if row["state"] != "proposed":
                raise LookupError_("FLOW-LOOKUP-NOT-PROPOSED", f"version is {row['state']}")
            rule = person_rule(four_eyes, earlier=[row["proposed_by"]], approver=person)
            if not rule.allowed:
                # Four eyes on: the proposer never decides (ADR 0205).
                raise LookupError_("FLOW-LOOKUP-SAME-PERSON", "the proposer cannot decide")
            if approve:
                await con.execute(
                    "UPDATE flow_api.lookup_tables SET state = 'superseded'"
                    " WHERE folder = $1 AND name = $2 AND state = 'approved'",
                    folder,
                    name,
                )
            state = "approved" if approve else "rejected"
            await con.execute(
                "UPDATE flow_api.lookup_tables SET state = $4, decided_by = $5,"
                " decided_at = clock_timestamp(), reason = $6"
                " WHERE folder = $1 AND name = $2 AND version = $3",
                folder,
                name,
                version,
                state,
                person,
                reason,
            )
        return {
            "folder": folder,
            "name": name,
            "version": version,
            "state": state,
            **rule.detail(),
        }


async def lookups(pool: asyncpg.Pool, folder: str) -> list[dict[str, Any]]:
    """Versions of the lookup tables of one folder, newest first."""
    rows = await pool.fetch(
        "SELECT name, version, state, size, proposed_by, proposed_at, decided_by, decided_at,"
        " reason, value FROM flow_api.lookup_tables WHERE folder = $1"
        " ORDER BY name, version DESC",
        folder,
    )
    return [
        {
            **{k: r[k] for k in ("name", "version", "state", "size", "proposed_by", "decided_by")},
            "proposed_at": r["proposed_at"].isoformat(),
            "decided_at": r["decided_at"].isoformat() if r["decided_at"] else None,
            "reason": r["reason"],
            "value": r["value"],
        }
        for r in rows
    ]
