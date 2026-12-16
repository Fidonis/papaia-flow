"""Settings of a workflow per installation (ADR 0117).

A definition declares settings (``spec.settings``); the values of this
installation are kept beside the definition, by workflow and version, so the
definition and its digests stay as released.

* A new version is proposed (``PUT /workflows/{name}/settings``) and takes
  effect only after a second person approved it, like a lookup table
  (ADR 0076): a value can steer a workflow, for example who approves,
  without a release. Proposal and decision are commands to flow-control and
  entries of the governance chain.
* Values are checked against the declaration of the active deployment (the
  newest one when none is active): only declared names, of the declared type
  and enum; a ``connection`` names a connection in force.
* A run is pinned to the values in force at its first plan decision
  (:meth:`SettingsStore.pinned`, the hook of the planner). Later versions do
  not reach it.

The operations and commands are registered in :mod:`papaia_flow_services.api`
and :mod:`papaia_flow_services.commands`.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import asyncpg

from papaia_flow_access.matrix import Action
from papaia_flow_definition import settings as setting_rules
from papaia_flow_definition.strict_yaml import load
from papaia_flow_interpreter.planner import Interpreter, Workflow
from papaia_flow_services.api_store import Deployments
from papaia_flow_services.four_eyes import person_rule
from papaia_flow_services.problems import ApiError

if TYPE_CHECKING:
    from papaia_flow_services.api import Call, FlowApi

# Bytes of the values of one version as JSON.
VALUES_MAX = 16 * 1024


class SettingsError(Exception):
    def __init__(self, code: str, detail: str = "", **extra: Any) -> None:
        super().__init__(f"{code}: {detail}")
        self.code, self.detail, self.extra = code, detail, extra


def _version(row: asyncpg.Record) -> dict[str, Any]:
    return {
        "version": row["version"],
        "state": row["state"],
        "values": row["settings"],
        "proposed_by": row["proposed_by"],
        "proposed_at": row["proposed_at"].isoformat(),
        "decided_by": row["decided_by"],
        "decided_at": row["decided_at"].isoformat() if row["decided_at"] else None,
        "reason": row["reason"],
    }


@dataclass
class SettingsStore:
    pool: asyncpg.Pool

    async def _one(self, workflow: str, state: str) -> dict[str, Any] | None:
        row = await self.pool.fetchrow(
            "SELECT * FROM flow_api.workflow_settings WHERE workflow = $1 AND state = $2",
            workflow,
            state,
        )
        return None if row is None else _version(row)

    async def in_force(self, workflow: str) -> dict[str, Any] | None:
        """The approved version of the values of ``workflow``."""
        return await self._one(workflow, "approved")

    async def proposed(self, workflow: str) -> dict[str, Any] | None:
        return await self._one(workflow, "proposed")

    async def propose(self, workflow: str, values: Mapping[str, Any], actor: str) -> dict[str, Any]:
        async with self.pool.acquire() as con, con.transaction():
            await con.execute(
                "SELECT pg_advisory_xact_lock(hashtext('flow-settings:' || $1))", workflow
            )
            if await con.fetchval(
                "SELECT 1 FROM flow_api.workflow_settings"
                " WHERE workflow = $1 AND state = 'proposed'",
                workflow,
            ):
                raise SettingsError("FLOW-SETTINGS-PENDING", workflow)
            version = await con.fetchval(
                "INSERT INTO flow_api.workflow_settings (workflow, version, settings, proposed_by)"
                " SELECT $1, coalesce(max(version), 0) + 1, $2, $3"
                " FROM flow_api.workflow_settings WHERE workflow = $1 RETURNING version",
                workflow,
                dict(values),
                actor,
            )
        return {"workflow": workflow, "version": version, "state": "proposed"}

    async def decide(  # noqa: PLR0913 - the facts of one decision
        self,
        workflow: str,
        version: int,
        *,
        approve: bool,
        person: str,
        reason: str,
        four_eyes: bool = True,
    ) -> dict[str, Any]:
        """Decide a proposed version. The proposer decides it only while
        ``four_eyes`` is off, flagged ``selbstfreigabe`` (ADR 0186)."""
        async with self.pool.acquire() as con, con.transaction():
            row = await con.fetchrow(
                "SELECT state, proposed_by FROM flow_api.workflow_settings"
                " WHERE workflow = $1 AND version = $2 FOR UPDATE",
                workflow,
                version,
            )
            if row is None:
                raise SettingsError("FLOW-API-NOT-FOUND", f"{workflow}@{version}")
            if row["state"] != "proposed":
                raise SettingsError("FLOW-SETTINGS-NOT-PROPOSED", f"version is {row['state']}")
            rule = person_rule(four_eyes, earlier=[row["proposed_by"]], approver=person)
            if not rule.allowed:
                # Four eyes on: the proposer never decides.
                raise SettingsError("FLOW-SETTINGS-SAME-PERSON", "the proposer cannot decide")
            if approve:
                await con.execute(
                    "UPDATE flow_api.workflow_settings SET state = 'superseded'"
                    " WHERE workflow = $1 AND state = 'approved'",
                    workflow,
                )
            state = "approved" if approve else "rejected"
            await con.execute(
                "UPDATE flow_api.workflow_settings SET state = $3, decided_by = $4,"
                " decided_at = clock_timestamp(), reason = $5"
                " WHERE workflow = $1 AND version = $2",
                workflow,
                version,
                state,
                person,
                reason,
            )
        return {"workflow": workflow, "version": version, "state": state, **rule.detail()}

    async def pinned(
        self, run_id: int, workflow: Workflow, origin_run: int | None = None
    ) -> Mapping[str, Any]:
        """The values the run ``run_id`` is pinned to; the first call pins the
        values in force (the hook of the planner). The pin is its own row and
        no part of the run, so every later decision reads the same values,
        also after a restart. A run continued at its failed step
        (``origin_run``, ADR 0116) takes the pin of its first attempt: its
        kept steps were computed with those values and the step that failed
        runs again under the idempotency key of that attempt."""
        query = "SELECT settings FROM flow_api.run_settings WHERE run_id = $1"
        found = await self.pool.fetchval(query, run_id)
        if found is None and origin_run is not None and origin_run != run_id:
            await self.pool.execute(
                "INSERT INTO flow_api.run_settings (run_id, workflow, version, settings)"
                " SELECT $1, workflow, version, settings FROM flow_api.run_settings"
                " WHERE run_id = $2 ON CONFLICT (run_id) DO NOTHING",
                run_id,
                origin_run,
            )
            # No row: the first attempt has no pin (its row was dropped with
            # the run); the values in force are pinned as for a new run.
            found = await self.pool.fetchval(query, run_id)
        if found is None:
            stored = await self.in_force(workflow.name)
            values = setting_rules.effective(
                setting_rules.declared(workflow.data), stored["values"] if stored else None
            )
            await self.pool.execute(
                "INSERT INTO flow_api.run_settings (run_id, workflow, version, settings)"
                " VALUES ($1, $2, $3, $4) ON CONFLICT (run_id) DO NOTHING",
                run_id,
                workflow.name,
                stored["version"] if stored else 0,
                values,
            )
            found = await self.pool.fetchval(query, run_id)
        pinned: Mapping[str, Any] = found
        return pinned

    async def unpin(self, run_id: int) -> None:
        """Drop the pin of a run that was planned and then rolled back: the
        pin is written outside the transaction of the engine and would stay
        behind for a run that does not exist."""
        await self.pool.execute("DELETE FROM flow_api.run_settings WHERE run_id = $1", run_id)


def pin_runs(interpreter: Interpreter, pool: asyncpg.Pool) -> None:
    """Runs planned by ``interpreter`` are pinned to the settings in force."""
    store = SettingsStore(pool)
    interpreter.settings = store.pinned
    interpreter.settings_forget = store.unpin


async def drop_pins(con: asyncpg.Connection | asyncpg.Pool, run_ids: list[int]) -> None:
    """Drop the pins of runs whose payload or metadata is gone (ADR 0118):
    a pin can name a person or a role and is read only while a run plans."""
    if run_ids:
        await con.execute(
            "DELETE FROM flow_api.run_settings WHERE run_id = ANY($1::bigint[])", run_ids
        )


async def declaration(deployments: Deployments, workflow: str) -> dict[str, Any] | None:
    """Folder and declared settings of ``workflow``: of its active deployment,
    else of its newest one; None for an unknown workflow."""
    found = await deployments.active(workflow)
    if found is None:
        history = await deployments.history(workflow)
        found = await deployments.get(history[0]["id"]) if history else None
    if found is None:
        return None
    return {
        "folder": found["folder"],
        "declared": setting_rules.declared(load(found["definition"]).data),
    }


# -- commands of flow-control -----------------------------------------------------------

# Entries of the governance chain (action, object kind, object).
GOVERNED: dict[str, tuple[str, str, Callable[[dict[str, Any]], object]]] = {
    "propose_settings": ("settings.proposed", "workflow", lambda a: a["workflow"]),
    "decide_settings": (
        "settings.decided",
        "workflow",
        lambda a: f"{a['workflow']}@{a['version']}={a['decision']}",
    ),
}


def commands(
    pool: asyncpg.Pool,
    deployments: Deployments,
    connections: Callable[[], Mapping[str, Any]],
    four_eyes: Callable[[], bool] = lambda: True,
) -> dict[str, Callable[[dict[str, Any]], Awaitable[Any]]]:
    """The command handlers; ``connections`` gives the connections in force,
    ``four_eyes`` the four-eyes setting flow-control follows (ADR 0186)."""
    store = SettingsStore(pool)

    async def propose(args: dict[str, Any]) -> dict[str, Any]:
        workflow, values = str(args["workflow"]), args["values"]
        found = await declaration(deployments, workflow)
        if found is None:
            raise ApiError("FLOW-API-NOT-FOUND", workflow)
        if not isinstance(values, dict):
            raise ApiError("FLOW-API-INVALID-REQUEST", "values must be an object")
        declared = found["declared"]
        problems = setting_rules.problems(declared, values)
        known = connections()
        problems += [
            f"{name}: no connection {value!r} is in force"
            for name, value in sorted(values.items())
            if declared.get(name, {}).get("type") == "connection"
            and isinstance(value, str)
            and value not in known
        ]
        if problems:
            raise ApiError("FLOW-SETTINGS-REFUSED", "; ".join(problems), problems=problems)
        try:
            return await store.propose(workflow, values, actor=str(args["actor"]))
        except SettingsError as exc:
            raise ApiError(exc.code, exc.detail) from exc

    async def decide(args: dict[str, Any]) -> dict[str, Any]:
        person = str(args.get("person") or "")
        if not person:
            raise ApiError("FLOW-RELEASE-PERSON-REQUIRED", "a decision needs a person")
        try:
            return await store.decide(
                str(args["workflow"]),
                int(args["version"]),
                approve=args["decision"] == "approve",
                person=person,
                reason=str(args["reason"]),
                four_eyes=four_eyes(),
            )
        except SettingsError as exc:
            raise ApiError(exc.code, exc.detail) from exc

    return {"propose_settings": propose, "decide_settings": decide}


# -- operations of the API ----------------------------------------------------------------

_TEXT = {"type": "string"}

# Keyword arguments of the operations (``papaia_flow_services.api.Op``).
OPERATIONS: tuple[dict[str, Any], ...] = (
    {
        "method": "GET",
        "path": "/workflows/{name}/settings",
        "name": "get_settings",
        "resource": "workflows",
        "summary": "Declared settings of a workflow, the values in force and an open proposal",
        "action": Action.VIEW_WORKFLOW,
    },
    {
        "method": "PUT",
        "path": "/workflows/{name}/settings",
        "name": "propose_settings",
        "resource": "workflows",
        "summary": "Propose the values of this installation; in force after a second person"
        " approves, without a change of the definition",
        "action": Action.EDIT_DRAFT,
        "writes": True,
        "body": {
            "type": "object",
            "required": ["values"],
            "properties": {"values": {"type": "object", "description": "value by setting name"}},
        },
        "status": 201,
    },
    {
        "method": "POST",
        "path": "/workflows/{name}/settings/versions/{version}/decision",
        "name": "decide_settings",
        "resource": "workflows",
        "summary": "Approve or reject proposed values of a workflow (never the proposer)",
        "action": Action.APPROVE_RELEASE,
        "writes": True,
        "body": {
            "type": "object",
            "required": ["decision", "reason"],
            "properties": {"decision": {"enum": ["approve", "reject"]}, "reason": _TEXT},
        },
    },
)


async def _declared(api: FlowApi, call: Call, action: Action) -> dict[str, Any]:
    found = await declaration(api.deployments, call.params["name"])
    if found is None:
        raise ApiError("FLOW-API-NOT-FOUND")
    target = api._wf(found["folder"])
    call.guard.visible(Action.VIEW_WORKFLOW, target)
    if action is not Action.VIEW_WORKFLOW:
        call.guard.require(action, target)
    declared: dict[str, Any] = found["declared"]
    return declared


async def get_settings(api: FlowApi, call: Call) -> tuple[int, Any]:
    declared = await _declared(api, call, Action.VIEW_WORKFLOW)
    store = SettingsStore(api.access.pool)
    name = call.params["name"]
    stored = await store.in_force(name)
    return 200, {
        "workflow": name,
        "declared": declared,
        "version": stored["version"] if stored else 0,
        "values": setting_rules.effective(declared, stored["values"] if stored else None),
        "in_force": stored,
        "proposed": await store.proposed(name),
    }


async def propose_settings(api: FlowApi, call: Call) -> tuple[int, Any]:
    await _declared(api, call, Action.EDIT_DRAFT)
    values = call.body.get("values")
    if not isinstance(values, dict):
        raise ApiError("FLOW-API-INVALID-REQUEST", "values must be an object")
    if len(str(values)) > VALUES_MAX:
        raise ApiError("FLOW-API-INVALID-REQUEST", f"values larger than {VALUES_MAX} bytes")
    return 201, await api.control.send(
        "propose_settings",
        {"workflow": call.params["name"], "values": values, "actor": api._actor(call)},
        call.command,
    )


async def decide_settings(api: FlowApi, call: Call) -> tuple[int, Any]:
    await _declared(api, call, Action.APPROVE_RELEASE)
    decision = call.body.get("decision")
    if decision not in ("approve", "reject"):
        raise ApiError("FLOW-API-INVALID-REQUEST", "decision is approve or reject")
    reason = call.body.get("reason")
    if not isinstance(reason, str) or not reason:
        raise ApiError("FLOW-API-INVALID-REQUEST", "reason must be a string")
    try:
        version = int(call.params["version"])
    except ValueError as exc:
        raise ApiError("FLOW-API-INVALID-REQUEST", "version must be an integer") from exc
    return 200, await api.control.send(
        "decide_settings",
        {
            "workflow": call.params["name"],
            "version": version,
            "decision": decision,
            "reason": reason,
            "person": call.principal.person_id,
            "actor": api._actor(call),
        },
        call.command,
    )


Handler = Callable[["FlowApi", "Call"], Awaitable[tuple[int, Any]]]
HANDLERS: dict[str, Handler] = {
    "get_settings": get_settings,
    "propose_settings": propose_settings,
    "decide_settings": decide_settings,
}
