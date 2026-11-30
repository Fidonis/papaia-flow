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
from papaia_flow_services import four_eyes, guided_start, links_api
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
            },
        },
        "status": 201,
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
    return 200, {"templates": guided_start.gallery(catalogue["entries"])}


async def create_start_draft(api: FlowApi, call: Call) -> tuple[int, Any]:
    # An event trigger is one of the person's catalogue, read on this request.
    entries: list[dict[str, Any]] = []
    if isinstance(call.body.get("guided"), dict) and "event" in call.body["guided"]:
        _status, catalogue = await links_api.catalogue(api, call)
        entries = catalogue["entries"]
    try:
        text = guided_start.definition(call.body, entries)
    except StartError as exc:
        raise ApiError(exc.code, exc.detail) from exc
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
    return 200, {"service_accounts": overview(rights, targets, library)}


async def admin_settings(api: FlowApi, call: Call) -> tuple[int, Any]:
    _no_query(call)
    report = await api.services_report()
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
    "admin_service_accounts": admin_service_accounts,
    "admin_settings": admin_settings,
}
