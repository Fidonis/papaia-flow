"""The inventory of workflows over the API (FL-36, GV-17; ADR 0164).

The check folder of the smoke and its workflows are no part of it (ADR 0176).
``GET /inventory/counts`` answers how many persons, workflows and connections
the installation has, without the check folder and its persons, so a smoke
can show it changed nothing (FLO-20-A3); administrators and the check
persons may ask.

``GET /inventory`` answers the part of Flow in ``papaia.inventory/1``: every
workflow with owner, deputy, approval, sharing, catalog entries, data class,
service accounts, last use and state, without content; the flag
``class_above_role`` compares the class with the ceilings of the build roles
(ADR 0167). Only ``flow-auditor`` and
``flow-admin`` hold the action ``audit`` it needs, checked on every request.
It writes nothing, so it leaves no entry in the governance chain.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from papaia_flow_access.codes import code
from papaia_flow_access.matrix import Action
from papaia_flow_access.model import RealmRole, SubjectKind, in_check_folder
from papaia_flow_definition.errors import DefinitionError
from papaia_flow_definition.strict_yaml import load
from papaia_flow_services import inventory, library
from papaia_flow_services.guard import workflow_target
from papaia_flow_services.problems import ApiError

if TYPE_CHECKING:
    from papaia_flow_services.api import Call, FlowApi

OPERATIONS: tuple[dict[str, Any], ...] = (
    {
        "method": "GET",
        "path": "/inventory",
        "name": "get_inventory",
        "resource": "workflows",
        "summary": "Inventory of the workflows in papaia.inventory/1: owner, deputy, approval,"
        " sharing,"
        " catalog entries, data class, service accounts, last use, state and flags; no content",
        "action": Action.AUDIT,
        "no_store": True,
    },
    {
        "method": "GET",
        "path": "/inventory/counts",
        "name": "inventory_counts",
        "resource": "workflows",
        "summary": "How many persons, workflows and connections the installation has, the"
        " check folder and its persons left out (FLO-20-A3); administrators and check persons",
        # Checked by the handler: flow-admin or the check grant (ADR 0176).
        "action": None,
        "no_store": True,
    },
)

# Persons of the directory that are active and hold no check grant, by
# person or by a group they are a member of.
_PERSONS = (
    "SELECT count(*) FROM flow_directory.persons p WHERE p.active AND NOT EXISTS ("
    " SELECT 1 FROM flow_access.check_grants g WHERE g.revoked_at IS NULL AND g.environment = $1"
    " AND ((g.kind = 'person' AND g.subject = p.person_id) OR (g.kind = 'group' AND EXISTS ("
    "  SELECT 1 FROM flow_directory.memberships m"
    "  WHERE m.person_id = p.person_id AND m.group_name = g.subject))))"
)
_WORKFLOWS = (
    "SELECT count(DISTINCT workflow) FROM flow_api.deployments"
    " WHERE NOT (folder = 'pruefordner' OR folder LIKE 'pruefordner/%')"
)
# Connections by the folder of their newest version (as ``folder_of``); the
# connections the smoke keeps in the check folder do not count.
_CONNECTIONS = (
    "SELECT count(*) FROM (SELECT DISTINCT ON (name) folder FROM flow_api.connections"
    " ORDER BY name, version DESC) c"
    " WHERE NOT (c.folder = '/pruefordner' OR c.folder LIKE '/pruefordner/%')"
)


def _day(value: dt.datetime | None) -> dt.date | None:
    return None if value is None else value.astimezone(dt.UTC).date()


async def _last_used(api: FlowApi, workflow: str) -> dt.date | None:
    """Day of the newest run; a test run is no run and never counts."""
    runs = await api.layer.runs(workflow=workflow, limit=1)
    return _day(runs[0].started_at) if runs else None


async def get_inventory(api: FlowApi, call: Call) -> tuple[int, Any]:
    if call.query:
        raise ApiError("FLOW-API-INVALID-REQUEST", f"unknown fields {sorted(call.query)}")
    now = call.guard.now
    environment = api.environment.name
    shares = [s for s in await api.access.shares_in(environment) if s.active(now)]
    items: list[dict[str, Any]] = []
    for dep in await api.deployments.inventory():
        if in_check_folder(str(dep["folder"])):
            continue  # the check folder is no part of the inventory (ADR 0176)
        try:
            data = load(dep["definition"]).data
        except DefinitionError:
            data = {}
        target = workflow_target(dep["folder"], environment, workflow=dep["workflow"])
        reach = [s for s in shares if s.covers(target)]
        groups = {inventory.group_name(s.subject) for s in reach if s.kind is SubjectKind.GROUP}
        facts = inventory.WorkflowFacts(
            workflow=dep["workflow"],
            status=library.status_of(dep["state"], dep["release_state"]),
            owner=str(dep["owner"] or ""),
            created_on=dep["first_created"].astimezone(dt.UTC).date(),
            data=data,
            capabilities=tuple(str(c) for c in dep["capabilities"] or ()),
            version=dep["version"],
            owner_active=dep["owner_active"],
            approver=dep["approver"],
            approved_on=_day(dep["approved_at"]),
            last_used_on=await _last_used(api, dep["workflow"]),
            groups=frozenset(g for g in groups if g),
            persons=len({s.subject for s in reach if s.kind is SubjectKind.PERSON}),
            deputy=dep["deputy"],
            deputy_active=dep["deputy_active"],
        )
        items.append(inventory.item(facts, today=now.date(), ceilings=api.build_ceilings))
    return 200, inventory.document(items, today=now.date())


async def inventory_counts(api: FlowApi, call: Call) -> tuple[int, Any]:
    if call.query:
        raise ApiError("FLOW-API-INVALID-REQUEST", f"unknown fields {sorted(call.query)}")
    who = call.guard.principal
    admin = RealmRole.ADMIN.value in who.roles and not who.deputy_for and not who.check
    if not (admin or (who.check and not who.deputy_for)):
        raise ApiError(code("no_role"))
    pool = api.deployments.pool
    return 200, {
        "persons": int(await pool.fetchval(_PERSONS, api.environment.name)),
        "workflows": int(await pool.fetchval(_WORKFLOWS)),
        "connections": int(await pool.fetchval(_CONNECTIONS)),
    }


Handler = Callable[["FlowApi", "Call"], Awaitable[tuple[int, Any]]]

HANDLERS: dict[str, Handler] = {
    "get_inventory": get_inventory,
    "inventory_counts": inventory_counts,
}
