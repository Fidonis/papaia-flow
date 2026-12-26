"""Guided start, template gallery and the administration pages over the API
(FL-02, FL-10; FLO-11, FLO-12).

* ``GET /start/templates``: the gallery (:mod:`guided_start`) against the
  catalogue of usable types of this installation; a template with a missing
  or locked block carries ``locked`` with the reason.
* ``POST /start/drafts``: a draft from a template or from the answers of
  the guided start. The definition goes the way of every draft
  (``POST /workflows`` with ``state: draft``): checked against this
  installation, rights on the folder and on the service account, one entry
  of the governance chain and so one ``papaia.audit/1`` row.
* ``POST /workflows/{name}/template``, ``DELETE /start/templates/{template}``:
  own templates of the installation (ADR 0189). An admin of the folder saves
  the signed bundle of the active version; every author sees it in the
  gallery and makes a draft of it with ``own_template``.
* ``GET /admin/service-accounts``: per service account its purpose, the
  persons who assign it, who may use it, the connections it may reach and
  the workflows that act as it (FLO-12-A2).
* ``GET /admin/settings``: the page "Einstellungen" with the connected
  services (FLO-12-A3), the same report as ``GET /services``, and the
  settings of a release in force: four eyes and the release at install
  (FLO-58-A2).

The administration pages need the installation-wide right of ``flow-admin``
(``create_connection``); everyone else gets 403 before any store is read
(FLO-12-A5).
"""

from __future__ import annotations

import dataclasses
from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING, Any

from papaia_flow_access.matrix import Action
from papaia_flow_access.model import in_check_folder
from papaia_flow_definition.errors import DefinitionError
from papaia_flow_definition.strict_yaml import load
from papaia_flow_release import bundle
from papaia_flow_services import (
    bundle_api,
    connected_services,
    four_eyes,
    governance,
    guided_start,
    links_api,
    own_templates,
)
from papaia_flow_services.bundles import OWN
from papaia_flow_services.guided_start import StartError
from papaia_flow_services.problems import ApiError
from papaia_flow_services.service_accounts import declared_account

if TYPE_CHECKING:
    from papaia_flow_services.api import Call, FlowApi

_TEXT = {"type": "string"}
_PREFIX = "svc-flow-"

OPERATIONS: tuple[dict[str, Any], ...] = (
    {
        "method": "GET",
        "path": "/start/templates",
        "name": "list_start_templates",
        "resource": "workflows",
        "summary": "Template gallery of the guided start; a template whose block this"
        " installation lacks is locked with the reason (FLO-11-A3)",
        "action": Action.EDIT_DRAFT,
    },
    {
        "method": "POST",
        "path": "/start/drafts",
        "name": "create_start_draft",
        "resource": "workflows",
        "summary": "Store a draft from a template of the gallery or from the answers of the"
        " guided start (FLO-11-A2/A3)",
        "action": Action.EDIT_DRAFT,
        "writes": True,
        "body": {
            "type": "object",
            "required": ["name", "folder", "title"],
            "additionalProperties": False,
            "properties": {
                "template": _TEXT,
                "guided": {"type": "object"},
                "name": _TEXT,
                "folder": _TEXT,
                "title": {"type": "string", "maxLength": guided_start.TITLE_MAX},
                "service_account": _TEXT,
                # Placeholder of the template -> name of a connection.
                "connections": {"type": "object", "additionalProperties": _TEXT},
                # Placeholder group -> {kind: person | group, subject}.
                "who": {"type": "object", "additionalProperties": {"type": "object"}},
                # An own template of the installation (ADR 0189).
                "own_template": {"type": "integer", "minimum": 1},
            },
        },
        "status": 201,
    },
    {
        "method": "POST",
        "path": "/workflows/{name}/template",
        "name": "save_template",
        "resource": "workflows",
        "summary": "Keep the signed bundle of the active version as a template for every author"
        " of the installation; needs the admin right of its folder (ADR 0189)",
        "action": Action.EDIT_DRAFT,
        "writes": True,
        "body": {
            "type": "object",
            "required": ["title"],
            "additionalProperties": False,
            "properties": {
                "title": {"type": "string", "maxLength": own_templates.TITLE_MAX},
                "description": {"type": "string", "maxLength": own_templates.DESCRIPTION_MAX},
            },
        },
        "status": 201,
    },
    {
        "method": "DELETE",
        "path": "/start/templates/{template}",
        "name": "remove_template",
        "resource": "workflows",
        "summary": "Remove an own template; the person who saved it or an admin of its folder."
        " Drafts made from it stay (ADR 0189)",
        "action": Action.EDIT_DRAFT,
        "writes": True,
    },
    {
        "method": "GET",
        "path": "/admin/service-accounts",
        "name": "admin_service_accounts",
        "resource": "access",
        "summary": "Service accounts with purpose, responsible persons, allowed targets and the"
        " workflows that act as them (FLO-12-A2)",
        "action": Action.CREATE_CONNECTION,
    },
    {
        "method": "GET",
        "path": "/admin/settings",
        "name": "admin_settings",
        "resource": "providers",
        "summary": "Settings of the installation with the state of every connected service"
        " (FLO-12-A3)",
        "action": Action.CREATE_CONNECTION,
    },
)


def _no_query(call: Call) -> None:
    if call.query:
        raise ApiError("FLOW-API-INVALID-REQUEST", "no query parameter is known")


async def list_start_templates(api: FlowApi, call: Call) -> tuple[int, Any]:
    _no_query(call)
    _status, catalogue = await links_api.catalogue(api, call)
    entries = catalogue["entries"]
    return 200, {
        "templates": guided_start.gallery(entries),
        "own": [_own_entry(api, call, row, entries) for row in await _own(api)],
    }


async def _own(api: FlowApi) -> list[dict[str, Any]]:
    return await own_templates.listed(api.deployments.pool)


def _own_entry(
    api: FlowApi, call: Call, row: Mapping[str, Any], entries: Iterable[Mapping[str, Any]]
) -> dict[str, Any]:
    """An own template in the gallery: locked like a shipped one when this
    installation lacks one of its blocks (ADR 0189 decision 5)."""
    data = load(own_templates.root_definition(bundle.parse(row["bundle"]))).data
    out: dict[str, Any] = {
        "own_template": row["id"],
        "title": {"de": row["title"], "en": row["title"]},
        "description": {"de": row["description"], "en": row["description"]},
        "workflow": row["workflow"],
        "version": row["version"],
        "removable": _may_remove(api, call, row),
    }
    catalogue = {str(e["type"]): e for e in entries}
    for block in guided_start.blocks_of(data):
        entry = catalogue.get(block)
        locked = None if entry is None else entry.get("locked")
        if entry is None or isinstance(locked, Mapping):
            out["locked"] = {
                "block": block,
                "reason": dict(locked["reason"])
                if isinstance(locked, Mapping)
                else {
                    "de": f"Nicht verfügbar: {block} ist in dieser Installation nicht vorhanden.",
                    "en": f"Not available: {block} is not present in this installation.",
                },
            }
            break
    return out


def _may_remove(api: FlowApi, call: Call, row: Mapping[str, Any]) -> bool:
    return row["saved_by"] == api._actor(call) or call.guard.allows(  # noqa: SLF001
        Action.MANAGE_BINDINGS,
        api._wf(row["folder"]),  # noqa: SLF001
    )


def _shown_text(value: Any, name: str, limit: int) -> str:
    """A text shown in the gallery: 1 to ``limit`` characters, no control
    character, no expression."""
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ApiError("FLOW-API-INVALID-REQUEST", f"{name} is text of 1 to {limit} characters")
    if not value.isprintable() or "${" in value:
        raise ApiError("FLOW-API-INVALID-REQUEST", f"{name} holds a control character or ${{")
    return value.strip()


def _template_id(value: Any) -> int:
    try:
        ident = int(value)
    except (TypeError, ValueError):
        ident = 0
    if ident < 1:
        raise ApiError("FLOW-API-NOT-FOUND")
    return ident


async def save_template(api: FlowApi, call: Call) -> tuple[int, Any]:
    """ADR 0189 decisions 1-3: the active version, signed by this
    installation, without persons; only an admin of its folder."""
    name = call.params["name"]
    title = _shown_text(call.body.get("title"), "title", own_templates.TITLE_MAX)
    description = call.body.get("description", "")
    if description:
        description = _shown_text(description, "description", own_templates.DESCRIPTION_MAX)
    dep = await api.deployments.active(name)
    if dep is None:
        await bundle_api._see(api, call, name)  # noqa: SLF001 - the same refusal as an export
        raise ApiError("FLOW-API-NOT-ACTIVE", name)
    call.guard.visible(Action.VIEW_WORKFLOW, api._wf(dep["folder"], name))  # noqa: SLF001
    call.guard.require(Action.MANAGE_BINDINGS, api._wf(dep["folder"]))  # noqa: SLF001
    checked = await bundle_api._see_all(api, call, name, None)  # noqa: SLF001
    # Persons named in the definition stay home: such an export is refused.
    out = await bundle_api._exported(api, call, name, None, checked=checked)  # noqa: SLF001
    document, signer = await bundle_api._verified(api, call, out["bundle"])  # noqa: SLF001
    if signer.trust != OWN:
        raise ApiError("FLOW-BUNDLE-TAMPERED", "not signed by this installation")
    actor = api._actor(call)  # noqa: SLF001
    try:
        ident = await own_templates.save(
            api.deployments.pool,
            title=title,
            description=str(description),
            folder=str(dep["folder"]),
            workflow=name,
            version=str(document["content"]["version"]),
            saved_by=actor,
            bundle=out["bundle"],
            bundle_digest=out["bundle_digest"],
        )
    except own_templates.TemplateTakenError as exc:
        raise ApiError("FLOW-API-CONFLICT", "this version is a template already") from exc
    await governance.append(
        api.deployments.pool,
        "template.saved",
        object_kind="workflow",
        object_id=name,
        actor=actor,
        detail={"template": ident, "bundle": out["bundle_digest"]},
    )
    return 201, {"own_template": ident, "workflow": name, "bundle_digest": out["bundle_digest"]}


async def remove_template(api: FlowApi, call: Call) -> tuple[int, Any]:
    ident = _template_id(call.params["template"])
    row = await own_templates.one(api.deployments.pool, ident)
    if row is None:
        raise ApiError("FLOW-API-NOT-FOUND")
    if not _may_remove(api, call, row):
        call.guard.require(Action.MANAGE_BINDINGS, api._wf(row["folder"]))  # noqa: SLF001
    await own_templates.remove(api.deployments.pool, ident)
    await governance.append(
        api.deployments.pool,
        "template.removed",
        object_kind="workflow",
        object_id=str(row["workflow"]),
        actor=api._actor(call),  # noqa: SLF001
        detail={"template": ident, "bundle": row["bundle_digest"]},
    )
    return 200, {"own_template": ident, "removed": True}


async def _free_name(api: FlowApi, name: str) -> None:
    """A start makes a new workflow: a name in use is refused, else the draft
    would become the newest version of the workflow that has it."""
    if await api.deployments.history(name):
        raise ApiError("FLOW-CLONE-NAME-TAKEN", name)


async def _from_own_template(api: FlowApi, call: Call) -> tuple[int, Any]:
    """A draft from an own template (ADR 0189 decision 3): the bundle is
    checked again, then the root definition under the new place goes the
    way of every draft."""
    rest = set(call.body) - {"own_template", "name", "folder", "title"}
    if rest:
        raise ApiError("FLOW-API-INVALID-REQUEST", f"unknown fields {sorted(rest)}")
    row = await own_templates.one(api.deployments.pool, _template_id(call.body["own_template"]))
    if row is None:
        raise ApiError("FLOW-API-NOT-FOUND")
    try:
        metadata = guided_start.placement(call.body)
    except StartError as exc:
        raise ApiError(exc.code, exc.detail) from exc
    document, signer = await bundle_api._verified(api, call, row["bundle"])  # noqa: SLF001
    if signer.trust != OWN:
        raise ApiError("FLOW-BUNDLE-TAMPERED", "not signed by this installation")
    await _free_name(api, metadata["name"])
    text = own_templates.draft_text(own_templates.root_definition(document), metadata)
    status, stored = await api.apply_workflow(
        dataclasses.replace(call, body={"definition": text}), force_draft=True
    )
    return status, {**stored, "start": "own_template", "own_template": row["id"]}


async def create_start_draft(api: FlowApi, call: Call) -> tuple[int, Any]:
    if "own_template" in call.body:
        return await _from_own_template(api, call)
    # An event trigger is one of the person's catalogue, read on this request.
    entries: list[dict[str, Any]] = []
    if isinstance(call.body.get("guided"), dict) and "event" in call.body["guided"]:
        _status, catalogue = await links_api.catalogue(api, call)
        entries = catalogue["entries"]
    try:
        text = guided_start.definition(call.body, entries)
    except StartError as exc:
        raise ApiError(exc.code, exc.detail) from exc
    await _free_name(api, str(call.body["name"]))
    # The same path, rights and chain entry as every other draft.
    status, stored = await api.apply_workflow(
        dataclasses.replace(call, body={"definition": text}), force_draft=True
    )
    way = "template" if "template" in call.body else "guided"
    return status, {**stored, "start": way}


def overview(
    rights: Iterable[Mapping[str, Any]],
    targets: Iterable[Mapping[str, Any]],
    library: Iterable[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """One entry per service account: the accounts with a right, a target or
    a workflow acting as them. ``rights`` are rows of the rights of service
    accounts, ``targets`` rows (connection, subject) of connections shared
    with a service account, ``library`` the newest deployment of each
    workflow with its definition."""
    accounts: dict[str, dict[str, Any]] = {}

    def entry(account: str) -> dict[str, Any]:
        purpose = account.removeprefix(_PREFIX)
        return accounts.setdefault(
            account,
            {
                "account": account,
                "purpose": purpose,
                "responsible": [],
                "users": [],
                "targets": [],
                "workflows": [],
            },
        )

    for right in rights:
        item = entry(str(right["account"]))
        if right["right"] == "assign":
            item["responsible"].append(str(right["subject"]))
        else:
            item["users"].append({"kind": str(right["kind"]), "subject": str(right["subject"])})
    for target in targets:
        entry(str(target["subject"]))["targets"].append(str(target["connection"]))
    for dep in library:
        try:
            account = declared_account(load(str(dep["definition"])).data)
        except DefinitionError:
            continue
        if account is not None:
            entry(account)["workflows"].append(
                {"workflow": str(dep["workflow"]), "folder": str(dep["folder"])}
            )
    out = []
    for account in sorted(accounts):
        item = accounts[account]
        item["responsible"] = sorted(set(item["responsible"]))
        item["users"] = sorted(item["users"], key=lambda u: (u["kind"], u["subject"]))
        item["targets"] = sorted(set(item["targets"]))
        item["workflows"] = sorted(item["workflows"], key=lambda w: w["workflow"])
        out.append(item)
    return out


async def admin_service_accounts(api: FlowApi, call: Call) -> tuple[int, Any]:
    _no_query(call)
    env = api.environment.name
    rights = await api.access.pool.fetch(
        'SELECT account, "right", kind, subject FROM flow_access.service_account_rights'
        " WHERE revoked_at IS NULL AND environment = $1",
        env,
    )
    targets = await api.access.pool.fetch(
        "SELECT connection, subject FROM flow_access.use_rights"
        " WHERE revoked_at IS NULL AND kind = 'service' AND environment = $1",
        env,
    )
    # The workflows of the check folder are named nowhere (ADR 0176).
    library = [d for d in await api.deployments.library() if not in_check_folder(str(d["folder"]))]
    accounts = overview(rights, targets, library)
    # The persons responsible by the directory's display name (round 2,
    # no. 13); a person without one keeps the id.
    names = await api._display_names(  # noqa: SLF001 - the API's own directory read
        {p for a in accounts for p in a["responsible"]}
    )
    for a in accounts:
        a["responsible_names"] = [names.get(p, p) for p in a["responsible"]]
    return 200, {"service_accounts": accounts}


async def admin_settings(api: FlowApi, call: Call) -> tuple[int, Any]:
    _no_query(call)
    report = await api.services_report()
    # For the administration alone: whether the directory of persons was ever
    # filled (ADR 0061). Without it nobody is notified and no name is shown.
    filled = await api.access.pool.fetchval("SELECT EXISTS (SELECT 1 FROM flow_directory.persons)")
    report = {
        **report,
        "services": [*report["services"], connected_services.directory_line(bool(filled))],
    }
    return 200, {
        "environment": api.environment.name,
        "connected_services": report,
        # The settings of a release in force, as flow-control follows them
        # (FLO-58-A2, ADR 0174); never a setting of flow-api's own.
        "approvals": await four_eyes.shown(api.deployments.pool),
    }


HANDLERS = {
    "list_start_templates": list_start_templates,
    "create_start_draft": create_start_draft,
    "save_template": save_template,
    "remove_template": remove_template,
    "admin_service_accounts": admin_service_accounts,
    "admin_settings": admin_settings,
}
