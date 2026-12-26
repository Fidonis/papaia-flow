"""The library and sharing over the API (FL-03, FLO-03; ADR 0156).

* ``GET /library``: the workflows the caller may see, with title, status,
  triggers, last run, owner and folder; search over title and description,
  filters status, trigger and folder.
* ``GET /shares``, ``POST /shares``, ``POST /shares/{share_id}/revoke``:
  shares of one workflow or of a folder. Sharing needs the right to edit
  the object, and nobody grants a level or a period beyond their own.
* ``POST /workflows/{name}/move``: the workflow as a draft in another
  folder. Its rights are those of the new folder; while a version in the
  old folder is active it stays there until the moved version is released.

Duplicating is ``POST /workflows/{name}/clone`` (a draft without active
triggers), archiving is ``POST /workflows/{name}/retire`` (no more runs).
Every right is read from the store on each request; every write leaves one
entry in the governance chain and one row for the audit of the platform.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from papaia_flow_access.codes import code
from papaia_flow_access.matrix import Action
from papaia_flow_access.model import (
    FolderError,
    RealmRole,
    SubjectKind,
    Target,
    definition_folder,
    folder_path,
    in_check_folder,
)
from papaia_flow_access.sharing import may_share
from papaia_flow_definition.errors import DefinitionError
from papaia_flow_definition.strict_yaml import load
from papaia_flow_release import bundle
from papaia_flow_services import library, submission_preview
from papaia_flow_services.access_store import AccessStoreError
from papaia_flow_services.guard import workflow_target
from papaia_flow_services.problems import ApiError

if TYPE_CHECKING:
    from papaia_flow_services.api import Call, FlowApi

_TEXT = {"type": "string"}
_PATH = {"type": "string", "description": "folder path like /sales/eu"}
_SHARE_QUERY = frozenset({"workflow", "folder"})


def _body(required: list[str], **props: Any) -> dict[str, Any]:
    return {"type": "object", "required": required, "properties": props}


# Keyword arguments of the operations (``papaia_flow_services.api.Op``).
OPERATIONS: tuple[dict[str, Any], ...] = (
    {
        "method": "GET",
        "path": "/library",
        "name": "list_library",
        "resource": "workflows",
        "summary": "Workflows the caller may see with status, triggers, last run, owner,"
        " folder and tags; search q over title and description, filters status, trigger,"
        " folder, tag;"
        " the check folder only for flow-admin with include_check=true",
        "action": Action.VIEW_WORKFLOW,
        "query": ("q", "status", "trigger", "folder", "tag", "limit", "include_check"),
    },
    {
        "method": "GET",
        "path": "/shares",
        "name": "list_shares",
        "resource": "workflows",
        "summary": "Shares of one workflow or one folder (who may edit it)",
        "action": Action.EDIT_DRAFT,
        "query": ("workflow", "folder"),
    },
    {
        "method": "POST",
        "path": "/shares",
        "name": "create_share",
        "resource": "workflows",
        "summary": "Share a workflow or a folder with a person or a group: run, edit or"
        " review, optionally until a point in time; never beyond the caller's own right",
        "action": Action.EDIT_DRAFT,
        "writes": True,
        "body": _body(
            ["kind", "subject", "level"],
            workflow=_TEXT,
            folder=_PATH,
            kind={"enum": ["person", "group"]},
            subject={"type": "string", "maxLength": 255},
            level={"enum": ["run", "edit", "review"]},
            until={"type": "string", "format": "date-time"},
        ),
        "status": 201,
    },
    {
        "method": "POST",
        "path": "/shares/{share_id}/revoke",
        "name": "revoke_share",
        "resource": "workflows",
        "summary": "Revoke a share; effective with the next request",
        "action": Action.EDIT_DRAFT,
        "writes": True,
        "body": _body([]),
    },
    {
        "method": "POST",
        "path": "/workflows/{name}/move",
        "name": "move_workflow",
        "resource": "workflows",
        "summary": "Move a workflow to another folder as a draft; it gets the rights of the"
        " new folder",
        "action": Action.EDIT_DRAFT,
        "writes": True,
        "body": _body(["folder"], folder=_PATH),
        "status": 201,
    },
)


def _invalid(exc: Exception) -> ApiError:
    return ApiError("FLOW-API-INVALID-REQUEST", str(exc))


async def _last_run(api: FlowApi, call: Call, workflow: str) -> dict[str, Any] | None:
    """The newest run of ``workflow`` if the caller may see its metadata."""
    runs = await api.layer.runs(workflow=workflow, limit=1)
    if not runs or not call.guard.allows(Action.VIEW_RUN_METADATA, api._run(runs[0])):  # noqa: SLF001
        return None
    run = runs[0]
    return {"run_id": run.run_id, "state": run.state, "started_at": run.started_at.isoformat()}


async def list_library(api: FlowApi, call: Call) -> tuple[int, Any]:
    try:
        query = library.parse_query(call.query)
    except library.LibraryError as exc:
        raise _invalid(exc) from exc
    listing_check = _lists_check_folder(call, query)
    items: list[dict[str, Any]] = []
    for dep in await api.deployments.library():
        target = api._wf(dep["folder"], dep["workflow"])  # noqa: SLF001
        check = in_check_folder(str(dep["folder"]))
        # The check folder is hidden from everybody, its persons included;
        # an administrator lists it on request and sees nothing more of it.
        if check and not listing_check:
            continue
        if not check and not call.guard.allows(Action.VIEW_WORKFLOW, target):
            continue
        try:
            data = load(dep["definition"]).data
        except DefinitionError:
            data = {}
        item = library.entry(
            dep,
            data,
            status=library.status_of(dep["state"], dep["release_state"]),
            owner=str(dep["owner"] or ""),
            last_run=None,
        )
        if not library.matches(item, query):
            continue
        item["last_run"] = await _last_run(api, call, dep["workflow"])
        # Whether the caller may submit its draft for review (FLOW-092).
        item |= await submission_preview.row_state(api, call, str(dep["workflow"]))
        # Whether the caller may move or copy it out of its folder: the own
        # right on the folder, never a share of the workflow (ADR 0156, 0210).
        own = api._wf(str(dep["folder"]))  # noqa: SLF001
        item["may_edit"] = not check and call.guard.allows(Action.EDIT_DRAFT, own)
        # Whether a version runs today, also while a newer one waits for its
        # review (the status then reads in_review or approved): the library
        # lists the active deployment of a workflow first.
        item["has_active"] = dep["state"] == "active"
        # The release that waits to be activated (status approved): the
        # library and the editor link it, so "Jetzt aktivieren" is one step
        # away (round 2, no. 10).
        if item["status"] == "approved" and dep.get("release_id") is not None:
            item["approved_release"] = int(dep["release_id"])
        if query.include_check:
            item["check"] = check
        items.append(item)
        if len(items) >= query.limit:
            break
    # The owner by the display name of the directory, as a release names its
    # submitter; never the user name or a mail address. Without one the field
    # is empty and the console says "Unbekannte Person".
    names = await api._display_names({str(i["owner"]) for i in items} - {""})  # noqa: SLF001
    for item in items:
        item["owner_name"] = names.get(str(item["owner"]), "")
    return 200, {"workflows": items, "folders": sorted({i["folder"] for i in items})}


def _lists_check_folder(call: Call, query: library.Query) -> bool:
    """``include_check=true`` is for administrators only (ADR 0176); a
    deputy and a check identity never list it, a check identity acts in
    the check folder only. Checked on the realm role of the token."""
    if not query.include_check:
        return False
    who = call.guard.principal
    if RealmRole.ADMIN.value not in who.roles or who.deputy_for or who.check:
        raise ApiError(code("no_role"))
    return True


async def _workflow_folder(api: FlowApi, name: str) -> str:
    active = await api.deployments.active(name)
    if active is not None:
        return str(active["folder"])
    history = await api.deployments.history(name)
    if not history:
        raise ApiError("FLOW-API-NOT-FOUND")
    return str(history[0]["folder"])


async def _object(api: FlowApi, call: Call, workflow: str, folder: str) -> Target:
    """The target of a share the caller may see; else not found."""
    if workflow:
        target = workflow_target(
            await _workflow_folder(api, workflow), api.environment.name, workflow=workflow
        )
    else:
        if folder not in await api.access.folders():
            raise ApiError("FLOW-API-NOT-FOUND")
        target = Target(folder=folder, environment=api.environment.name)
    call.guard.visible(Action.VIEW_WORKFLOW, target)
    return target


def _one_object(values: dict[str, Any]) -> tuple[str, str]:
    workflow, folder = values.get("workflow") or "", values.get("folder") or ""
    if (
        not isinstance(workflow, str)
        or not isinstance(folder, str)
        or (bool(workflow) == bool(folder))
    ):
        raise ApiError("FLOW-API-INVALID-REQUEST", "name either a workflow or a folder")
    if folder:
        try:
            folder_path(folder)
        except FolderError as exc:
            raise _invalid(exc) from exc
    return workflow, folder


async def list_shares(api: FlowApi, call: Call) -> tuple[int, Any]:
    unknown = sorted(set(call.query) - _SHARE_QUERY)
    if unknown:
        raise ApiError("FLOW-API-INVALID-REQUEST", f"unknown fields {unknown}")
    workflow, folder = _one_object(dict(call.query))
    target = await _object(api, call, workflow, folder)
    call.guard.require(Action.EDIT_DRAFT, target)
    shares = await api.access.shares_of(
        folder=folder, workflow=workflow, environment=api.environment.name
    )
    return 200, {"shares": shares}


async def create_share(api: FlowApi, call: Call) -> tuple[int, Any]:
    _one_object(call.body)
    try:
        share = library.parse_share(call.body, api.environment.name, call.guard.now)
    except library.LibraryError as exc:
        raise _invalid(exc) from exc
    target = await _object(api, call, share.workflow, share.folder)
    decision = may_share(
        call.guard.principal, share.level, target, until=share.until, now=call.guard.now
    )
    if not decision.allowed:
        raise ApiError(code(decision.reason))
    try:
        share_id = await api.access.share(share, actor=api._actor(call))  # noqa: SLF001
    except AccessStoreError as exc:
        raise ApiError("FLOW-API-ACCESS-CHANGE-REFUSED", exc.code) from exc
    out: dict[str, Any] = {"id": share_id}
    if share.kind is SubjectKind.GROUP and await _nobody_known(api, share.subject):
        # A hint, never a refusal: the share stands and takes effect with
        # the first member the directory learns of.
        out["nobody_known"] = True
    return 201, out


async def _nobody_known(api: FlowApi, group: str) -> bool:
    """Whether the directory knows persons, but no active member of
    ``group`` (by its path, or by its last part where it is a short name).
    A directory that was never filled says nothing here: the administration
    names that."""
    known: bool = await api.access.pool.fetchval(
        "SELECT NOT EXISTS (SELECT 1 FROM flow_directory.memberships m"
        "  JOIN flow_directory.persons p USING (person_id) WHERE p.active"
        "  AND (m.group_name = $1 OR (left($1, 1) <> '/'"
        "   AND regexp_replace(m.group_name, '^.*/', '') = $1)))"
        " AND EXISTS (SELECT 1 FROM flow_directory.persons WHERE active)",
        group,
    )
    return known


async def revoke_share(api: FlowApi, call: Call) -> tuple[int, Any]:
    raw = call.params["share_id"]
    if not raw.isdigit() or len(raw) > 18:  # noqa: PLR2004 - fits bigint
        raise ApiError("FLOW-API-INVALID-REQUEST", "share_id must be an integer")
    if call.body:
        raise ApiError("FLOW-API-INVALID-REQUEST", f"unknown fields {sorted(call.body)}")
    share = await api.access.share_by_id(int(raw))
    if share is None:
        raise ApiError("FLOW-API-NOT-FOUND")
    target = await _object(api, call, share.workflow, share.folder)
    call.guard.require(Action.EDIT_DRAFT, target)
    try:
        await api.access.revoke_share(int(raw), actor=api._actor(call))  # noqa: SLF001
    except AccessStoreError as exc:
        raise ApiError("FLOW-API-NOT-FOUND") from exc
    return 200, {"id": int(raw), "revoked": True}


async def move_workflow(api: FlowApi, call: Call) -> tuple[int, Any]:
    name = call.params["name"]
    unknown = sorted(set(call.body) - {"folder"})
    if unknown:
        raise ApiError("FLOW-API-INVALID-REQUEST", f"unknown fields {unknown}")
    path = call.body.get("folder")
    if not isinstance(path, str) or path == "/":
        raise ApiError("FLOW-API-INVALID-REQUEST", "folder is a path like /sales/eu")
    try:
        folder_path(path)
    except FolderError as exc:
        raise _invalid(exc) from exc
    history = await api.deployments.history(name)
    if not history:
        raise ApiError("FLOW-API-NOT-FOUND")
    call.guard.visible(Action.VIEW_WORKFLOW, api._wf(str(history[0]["folder"]), name))  # noqa: SLF001
    if path not in await api.access.folders():
        raise ApiError("FLOW-API-NOT-FOUND")
    # Never into or out of the check folder (ADR 0176).
    api.keep_check_folder(call, name, path[1:], history)
    # Only folder rights count for a move, never a share of the workflow:
    # nobody moves a workflow into a folder where they may not edit
    # themselves, nor out of a folder it lived in (ADR 0156, point 8).
    api.require_draft_rights(call, name, path[1:], history, move=True)
    newest = await api.deployments.get(int(history[0]["id"]))
    assert newest is not None  # noqa: S101 - read from the history just now
    if definition_folder(str(newest["folder"])) == path:
        raise ApiError("FLOW-API-INVALID-REQUEST", "the workflow is in this folder already")
    try:
        text = bundle.rename(str(newest["definition"]), name, path[1:])
    except bundle.BundleError as exc:
        raise ApiError("FLOW-API-INVALID-REQUEST", exc.detail) from exc
    return await api.apply_workflow(
        dataclasses.replace(call, body={"definition": text}), force_draft=True
    )


Handler = Callable[["FlowApi", "Call"], Awaitable[tuple[int, Any]]]

HANDLERS: dict[str, Handler] = {
    "list_library": list_library,
    "list_shares": list_shares,
    "create_share": create_share,
    "revoke_share": revoke_share,
    "move_workflow": move_workflow,
}
