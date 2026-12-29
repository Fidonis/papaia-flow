"""Folders as the console offers them (ADR 0210).

* ``GET /folders?for=create|view``: the folders the caller may create
  workflows in (``edit_draft``) or may see (``view_workflow``), with their
  display name. Bindings of the person and of their groups count, and so do
  inheritance down the tree and shares of a folder: the guard decides each
  folder as it decides every other request. The root and the check folder
  are never listed; a folder above one the caller reaches is not listed
  either, so no name of a folder out of reach leaks. The answer names the
  caller's default folder only while it is one of the folders to create in.
* ``PUT /access/folders/title``: the display name of a folder. Only the
  name changes; the path stays the key of rights, releases, connections and
  the governance chain. The owner of the folder (``manage_bindings``)
  changes it; each change leaves one entry ``folder.titled``.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from papaia_flow_access.matrix import Action
from papaia_flow_access.model import FolderError, Target, folder_path
from papaia_flow_services import person_settings
from papaia_flow_services.access_store import AccessStoreError
from papaia_flow_services.problems import ApiError

if TYPE_CHECKING:
    from papaia_flow_services.api import Call, FlowApi

TITLE_MAX = 80
PURPOSES = ("create", "view")

OPERATIONS: tuple[dict[str, Any], ...] = (
    {
        "method": "GET",
        "path": "/folders",
        "name": "list_folders",
        "resource": "workflows",
        "summary": "Folders the caller may create workflows in (for=create) or may see"
        " (for=view, the default), with display name, parent, whether they are private"
        " and what the caller may do there; bindings of persons and groups count. Never"
        " the root or the check folder",
        "action": Action.VIEW_WORKFLOW,
        "query": ("for",),
    },
    {
        "method": "PUT",
        "path": "/access/folders/title",
        "name": "set_folder_title",
        "resource": "access",
        "summary": "Set the display name of a folder (empty: the last segment of the path);"
        " the path, its rights and its releases stay",
        "action": Action.MANAGE_BINDINGS,
        "writes": True,
        "body": {
            "type": "object",
            "required": ["path", "title"],
            "additionalProperties": False,
            "properties": {
                "path": {"type": "string", "description": "folder path like /sales/eu"},
                "title": {"type": ["string", "null"], "maxLength": TITLE_MAX},
            },
        },
    },
)


def _target(api: FlowApi, path: str) -> Target:
    return Target(folder=path, environment=api.environment.name)


async def folders_of(api: FlowApi, call: Call, purpose: str = "view") -> list[dict[str, Any]]:
    """The folders of the answer of ``GET /folders`` for ``purpose``."""
    rows = await api.access.folder_rows()
    out: list[dict[str, Any]] = []
    for row in rows:
        path = str(row["path"])
        target = _target(api, path)
        may_create = call.guard.allows(Action.EDIT_DRAFT, target)
        if purpose == "create" and not may_create:
            continue
        if not may_create and not call.guard.allows(Action.VIEW_WORKFLOW, target):
            continue
        out.append(
            {
                "path": path,
                "title": row["title"],
                "parent": str(row["parent"]),
                "depth": path.count("/"),
                "may_create": may_create,
                "may_manage": call.guard.allows(Action.MANAGE_BINDINGS, target),
            }
        )
    holders = await api.access.private_holders([f["path"] for f in out], api.environment.name)
    me = call.principal.person_id
    # Whose private folder it is, for those who manage it and are not that
    # person (the administration halting one person's workflows, ADR 0225).
    named = {
        holders[f["path"]]
        for f in out
        if f["path"] in holders and f["may_manage"] and holders[f["path"]] != me
    }
    names = await api._display_names(named)  # noqa: SLF001 - the API's own directory read
    for folder in out:
        holder = holders.get(folder["path"])
        folder["private"] = holder is not None
        if holder in named:
            folder["holder"] = {"id": holder, "name": names.get(str(holder), "")}
    return out


async def list_folders(api: FlowApi, call: Call) -> tuple[int, Any]:
    unknown = sorted(set(call.query) - {"for"})
    if unknown:
        raise ApiError("FLOW-API-INVALID-REQUEST", f"unknown fields {unknown}")
    purpose = call.query.get("for", "view")
    if purpose not in PURPOSES:
        raise ApiError("FLOW-API-INVALID-REQUEST", "for is create or view")
    folders = await folders_of(api, call, purpose)
    default = None
    person = call.principal.person_id
    if person and not call.principal.service:
        values, _ = await person_settings.read(api.access.pool, person)
        default = values.get("default_folder")
    creatable = {f["path"] for f in folders if f["may_create"]}
    return 200, {
        "folders": folders,
        "default_folder": default if default in creatable else None,
        # A folder on the top level is created below the root (POST /access/folders).
        "may_create_top": call.guard.allows(Action.MANAGE_BINDINGS, _target(api, "/")),
    }


def _title(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ApiError("FLOW-API-INVALID-REQUEST", "title is a text or null")
    title = " ".join(value.split())
    if len(title) > TITLE_MAX or any(ord(c) < 32 for c in title):  # noqa: PLR2004
        raise ApiError("FLOW-API-INVALID-REQUEST", f"title has at most {TITLE_MAX} characters")
    return title or None


async def set_folder_title(api: FlowApi, call: Call) -> tuple[int, Any]:
    unknown = sorted(set(call.body) - {"path", "title"})
    if unknown:
        raise ApiError("FLOW-API-INVALID-REQUEST", f"unknown fields {unknown}")
    path = call.body.get("path")
    if not isinstance(path, str) or path == "/":
        raise ApiError("FLOW-API-INVALID-REQUEST", "path is a folder like /sales/eu")
    try:
        folder_path(path)
    except FolderError as exc:
        raise ApiError("FLOW-API-INVALID-REQUEST", str(exc)) from exc
    title = _title(call.body.get("title"))
    call.guard.require(Action.MANAGE_BINDINGS, _target(api, path))
    try:
        await api.access.set_title(path, title, actor=api._actor(call))  # noqa: SLF001
    except AccessStoreError as exc:
        # The same code as a draft into a missing folder (ADR 0210); only who
        # may manage the folder's place in the tree gets this far.
        if exc.code == "folder_unknown":
            raise ApiError("FLOW-API-FOLDER-UNKNOWN", path) from exc
        raise ApiError("FLOW-API-ACCESS-CHANGE-REFUSED", exc.code) from exc
    return 200, {"path": path, "title": title}


Handler = Callable[["FlowApi", "Call"], Awaitable[tuple[int, Any]]]

HANDLERS: dict[str, Handler] = {
    "list_folders": list_folders,
    "set_folder_title": set_folder_title,
}
