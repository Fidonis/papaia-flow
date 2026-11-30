"""The deputy of a workflow and the ceiling of the build roles over the API
(OPS-24-A2, OPS-24-A3; GV-18, GV-20; ADR 0167).

``PUT /workflows/{name}/deputy`` names the deputy of a workflow that has a
version; whoever may store its drafts may name it. The deputy must be a
person the directory has as active and not the owner. flow-control writes it
(command ``set_deputy``, entry ``workflow.deputy_set`` of the governance
chain). A submission may carry ``deputy`` as well; it is checked the same way
and stored with the submission.

:func:`require_deputy` and :func:`require_class` are the checks of the
submission and the activation; both run on the server for every caller.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable
from typing import TYPE_CHECKING, Any

from papaia_flow_access.matrix import Action
from papaia_flow_definition.errors import DefinitionError
from papaia_flow_definition.strict_yaml import load
from papaia_flow_services import inventory, responsibility
from papaia_flow_services.problems import ApiError
from papaia_flow_services.responsibility import Deputies

if TYPE_CHECKING:
    from papaia_flow_services.api import Call, FlowApi

OPERATIONS: tuple[dict[str, Any], ...] = (
    {
        "method": "PUT",
        "path": "/workflows/{name}/deputy",
        "name": "set_deputy",
        "resource": "workflows",
        "summary": "Name the deputy of a workflow: an active person who is not the owner"
        " (needed to submit a workflow that writes, sends or deletes)",
        "action": Action.EDIT_DRAFT,
        "writes": True,
        "body": {
            "type": "object",
            "required": ["deputy"],
            "properties": {"deputy": {"type": "string", "minLength": 1, "maxLength": 255}},
            "additionalProperties": False,
        },
    },
)

# GV-18: what the refusal says, by reason of :func:`responsibility.deputy_problem`.
_DETAIL = {
    responsibility.MISSING: "no deputy is named",
    responsibility.SAME_PERSON: "the deputy is the owner",
    responsibility.DEPUTY_INACTIVE: "the deputy is not an active person",
    responsibility.OWNER_INACTIVE: "the owner is not an active person",
}


def deputy_of_body(body: dict[str, Any]) -> str:
    """The optional ``deputy`` of a request; a value of another shape is refused."""
    if "deputy" not in body:
        return ""
    found = responsibility.valid_person(body["deputy"])
    if not found:
        raise ApiError("FLOW-API-INVALID-REQUEST", "deputy must be a person id")
    return found


async def owner_of(api: FlowApi, call: Call, workflow: str) -> str:
    """Who saved the first version (as the library and the inventory name
    the owner); for a workflow without one the caller."""
    history = await api.deployments.history(workflow)
    return str(history[-1]["created_by"]) if history else api._actor(call)


async def _problem(api: FlowApi, call: Call, workflow: str, deputy: str) -> str:
    deputies = Deputies(api.access.pool)
    owner = await owner_of(api, call, workflow)
    owner_active = await deputies.active(owner)
    if owner_active is None and owner == call.principal.person_id:
        # A caller with a valid token is active; the directory may not know them yet.
        owner_active = True
    deputy_active = await deputies.active(deputy) if deputy else None
    return responsibility.deputy_problem(owner, owner_active, deputy, deputy_active)


async def require_deputy(
    api: FlowApi, call: Call, workflow: str, capabilities: Iterable[str], deputy: str = ""
) -> None:
    """GV-18: a workflow that writes, sends or deletes needs owner and
    deputy as two different active persons. ``deputy``: named with the
    request; else the one stored for the workflow."""
    if not inventory.writes(capabilities):
        return
    named = deputy or await Deputies(api.access.pool).of(workflow)
    problem = await _problem(api, call, workflow, named)
    if problem:
        raise ApiError("FLOW-DEPUTY-REQUIRED", _DETAIL[problem], reason=problem)


async def require_named_deputy(api: FlowApi, call: Call, workflow: str, deputy: str) -> None:
    """GV-18 for a deputy named with a request: the owner's own person or a
    person the directory does not have as active is refused. An inactive
    owner is not refused here; it is handed over (GV-19)."""
    problem = await _problem(api, call, workflow, deputy)
    if problem in (responsibility.SAME_PERSON, responsibility.DEPUTY_INACTIVE):
        raise ApiError("FLOW-DEPUTY-REQUIRED", _DETAIL[problem], reason=problem)


def require_class(api: FlowApi, call: Call, text: str) -> None:
    """GV-20: the class of the definition is at most the ceiling of a build
    role of the caller. A definition that cannot be read counts as the
    highest class."""
    try:
        data = load(text).data
    except DefinitionError:
        data = {}
    data_class = inventory.data_class(data)
    # The roles of the access check: a check identity builds with the roles
    # of the check grant, whatever the token names (ADR 0176).
    roles = call.guard.principal.acting_roles()
    if not api.build_ceilings.allows(roles, data_class):
        ceiling = api.build_ceilings.of(roles) or "none"
        raise ApiError(
            "FLOW-CLASS-ABOVE-ROLE",
            f"class {data_class} is above {ceiling}",
            data_class=data_class,
            ceiling=ceiling,
        )


async def set_deputy(api: FlowApi, call: Call) -> tuple[int, Any]:
    unknown = sorted(set(call.body) - {"deputy"})
    if unknown:
        raise ApiError("FLOW-API-INVALID-REQUEST", f"unknown fields {unknown}")
    deputy = deputy_of_body(call.body)
    if not deputy:
        raise ApiError("FLOW-API-INVALID-REQUEST", "deputy is required")
    name = call.params["name"]
    history = await api.deployments.history(name)
    if not history:
        raise ApiError("FLOW-API-NOT-FOUND")
    current = str(history[0]["folder"])
    call.guard.visible(Action.VIEW_WORKFLOW, api._wf(current, name))
    api.require_draft_rights(call, name, current, history)
    await require_named_deputy(api, call, name, deputy)
    args = {"workflow": name, "deputy": deputy, "actor": api._actor(call)}
    return 200, await api.control.send("set_deputy", args, call.command)


Handler = Callable[["FlowApi", "Call"], Awaitable[tuple[int, Any]]]

HANDLERS: dict[str, Handler] = {"set_deputy": set_deputy}
