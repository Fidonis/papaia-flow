"""Which workflows use a Studio app or an operation of the catalog (issue 289,
ADR 0234).

papaia Studio shows for every app the workflows that use it. Flow answers
the direction "workflow uses app" with two reading routes, which Studio's
gateway calls through the relay as the signed-in person:

* ``GET /studio-apps/{app}/workflows``: the workflows with a step served by
  the app (``studio_app.app_ref`` of an approval, FL-24);
* ``GET /catalog-operations/{entry}/{operation}/workflows``: the workflows
  with a step of that operation of a catalog entry (ADR 0136, ADR 0227),
  for example ``assign_entry`` of ``studio.api``. Each step names the app
  its input holds where it is a fixed value, so Studio can match its own
  app; a value computed in the run is no fixed value and stays ``null``.

Each answer lists the workflows the caller may see, by the same rule as the
library (``view_workflow``, shares included): a workflow the person may not
see is left out without a trace, and an app or operation nobody uses gives an
empty list, never ``404``. The check folder is never part of it (ADR 0176).
Per workflow the version the library shows is read: the active one where
there is one, else the newest. Nothing is written, so nothing is audited.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Iterator, Mapping
from typing import TYPE_CHECKING, Any, Final

from papaia_flow_access.matrix import Action
from papaia_flow_access.model import in_check_folder
from papaia_flow_contract import link
from papaia_flow_definition.errors import DefinitionError
from papaia_flow_definition.strict_yaml import load
from papaia_flow_definition.walk import iter_steps
from papaia_flow_services import library, platform_catalog, run_view
from papaia_flow_services.problems import ApiError
from papaia_flow_services.tasks import studio_app_of

if TYPE_CHECKING:
    from papaia_flow_services.api import Call, FlowApi

# The id of a Studio app as the definition keeps it (APP_REF_PATTERN).
APP_REF: Final = re.compile(r"[A-Za-z0-9._:-]{1,128}")
# The id of a catalog entry and the name of one of its operations, as the
# catalog spells them; the relay forwards nothing else (relay_routes).
ENTRY_ID: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
OPERATION: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
# Workflows in one answer at most; ``truncated`` says that more exist.
MAX_WORKFLOWS: Final = 200
_STEP_TYPE: Final = re.compile(r"^(?P<prefix>[^/@]+/[^/@]+)@[1-9][0-9]{0,3}$")

OPERATIONS: tuple[dict[str, Any], ...] = (
    {
        "method": "GET",
        "path": "/studio-apps/{app}/workflows",
        "name": "list_app_workflows",
        "resource": "workflows",
        "summary": "Workflows the caller may see with a step served by the Studio app"
        " (studio_app.app_ref): name, title, folder, status and the referencing steps",
        "action": Action.VIEW_WORKFLOW,
    },
    {
        "method": "GET",
        "path": "/catalog-operations/{entry}/{operation}/workflows",
        "name": "list_operation_workflows",
        "resource": "workflows",
        "summary": "Workflows the caller may see with a step of the operation of the catalog"
        " entry: name, title, folder, status and the referencing steps with a fixed app",
        "action": Action.VIEW_WORKFLOW,
    },
)


def _param(call: Call, name: str, pattern: re.Pattern[str]) -> str:
    value = call.params.get(name, "")
    if not pattern.fullmatch(value):
        raise ApiError("FLOW-API-INVALID-REQUEST", f"{name} is no valid id")
    return value


def _no_query(call: Call) -> None:
    if call.query:
        raise ApiError("FLOW-API-INVALID-REQUEST", f"unknown fields {sorted(call.query)}")


def operation_prefix(entry: str, operation: str) -> str | None:
    """``<provider>/<action>`` of the step type the operation ``operation`` of
    the catalog entry ``entry`` has in a definition (the derivation of
    :mod:`platform_catalog` and the type names of :mod:`link`); None when
    the catalog derives no action of that name."""
    addon = platform_catalog.link_name(entry)
    name = platform_catalog.capability_name(operation)
    if addon is None or name is None:
        return None
    return f"{link.provider_id(addon)}/{link.capability_id(name)}"


def _fixed_app(step: Mapping[str, Any]) -> str | None:
    """The app the input of a step names as a fixed value, else None (a value
    computed in the run, or none)."""
    given = step.get("input")
    value = given.get("app") if isinstance(given, Mapping) else None
    if isinstance(value, str) and "${" not in value and APP_REF.fullmatch(value):
        return value
    return None


def _shown(step: Mapping[str, Any], via: str) -> dict[str, Any]:
    sid = str(step.get("id", ""))
    return {
        "id": sid,
        "title": run_view.step_title(step) or sid,
        "type": str(step.get("type", "")),
        "via": via,
    }


def app_steps(data: Any, app: str) -> list[dict[str, Any]]:
    """The steps of a definition served by the Studio app ``app``."""
    return [
        _shown(ref.step, "studio_app") for ref in iter_steps(data) if studio_app_of(ref.step) == app
    ]


def operation_steps(data: Any, prefix: str) -> list[dict[str, Any]]:
    """The steps of a definition whose type is the action ``prefix`` in any
    version, each with the app its input fixes."""
    out = []
    for ref in iter_steps(data):
        found = _STEP_TYPE.match(str(ref.step.get("type", "")))
        if found is not None and found.group("prefix") == prefix:
            out.append(_shown(ref.step, "operation") | {"app": _fixed_app(ref.step)})
    return out


def _visible(api: FlowApi, call: Call, rows: list[dict[str, Any]]) -> Iterator[dict[str, Any]]:
    """The library rows the caller may see, the check folder left out."""
    for dep in rows:
        if in_check_folder(str(dep["folder"])):
            continue
        if call.guard.allows(Action.VIEW_WORKFLOW, api._wf(dep["folder"], dep["workflow"])):  # noqa: SLF001
            yield dep


async def _listed(
    api: FlowApi, call: Call, steps_of: Callable[[Any], list[dict[str, Any]]]
) -> dict[str, Any]:
    items: list[dict[str, Any]] = []
    truncated = False
    for dep in _visible(api, call, await api.deployments.library()):
        try:
            data = load(dep["definition"]).data
        except DefinitionError:
            continue
        steps = steps_of(data)
        if not steps:
            continue
        if len(items) >= MAX_WORKFLOWS:
            truncated = True
            break
        meta = data.get("metadata")
        title = meta.get("title") if isinstance(meta, Mapping) else None
        items.append(
            {
                "workflow": dep["workflow"],
                "title": str(title or dep["workflow"]),
                "folder": "/" + str(dep["folder"]),
                "status": library.status_of(dep["state"], dep["release_state"]),
                "has_active": dep["state"] == "active",
                "steps": steps,
            }
        )
    return {"workflows": items, "truncated": truncated}


async def list_app_workflows(api: FlowApi, call: Call) -> tuple[int, Any]:
    _no_query(call)
    app = _param(call, "app", APP_REF)
    return 200, {"app": app} | await _listed(api, call, lambda data: app_steps(data, app))


async def list_operation_workflows(api: FlowApi, call: Call) -> tuple[int, Any]:
    _no_query(call)
    entry = _param(call, "entry", ENTRY_ID)
    operation = _param(call, "operation", OPERATION)
    prefix = operation_prefix(entry, operation)
    head = {"entry": entry, "operation": operation}
    if prefix is None:
        # No action of a definition can name it: nobody uses it.
        return 200, head | {"workflows": [], "truncated": False}
    return 200, head | await _listed(api, call, lambda data: operation_steps(data, prefix))


Handler = Callable[["FlowApi", "Call"], Awaitable[tuple[int, Any]]]

HANDLERS: dict[str, Handler] = {
    "list_app_workflows": list_app_workflows,
    "list_operation_workflows": list_operation_workflows,
}
