"""The administration pages of the console over the API (FL-10, FL-34, FL-40;
FLO-12-A1/A3/A5, FLO-55-A5, PLT-77).

* ``GET /admin/connections``: the page "Verbindungen". Per connection its
  folder, provider, effect class, hosts, data class, the version in force,
  the newest version with its state and the active rights of use. A secret
  is never part of it: secrets are set with ``POST
  /connections/{name}/secrets`` and only their names are ever read
  (FLO-12-A1).
* ``GET /admin/emergency-stop``: the page "Not-Aus". Whether Flow is
  stopped and every switch that is on. It needs the right to set a kill
  switch at the root of the installation (``flow-admin``, or
  ``flow-operator`` with a binding at the root); everyone else gets 403
  before any store is read (FLO-55-A5). Setting and clearing go through the
  existing ``POST /switches``.
* ``GET /editor/connections?folder=/a/b``: what the editor offers under
  "Verbindung" of a step in a workflow of that folder. A connection in force
  whose folder holds the workflow's folder and which the caller may use
  (a right of use of the person, one of their groups, or an administrator).
  A connection of the installation file (the shared directory of the
  delivery) belongs to no folder and is offered under the same right.
  It names nothing else of the connection.

Every page reads; every write behind them is one of the existing operations
and leaves its audit row there.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from papaia_flow_access.matrix import Action
from papaia_flow_access.model import FolderError, Target, folder_path, within
from papaia_flow_release.environment import ConnectionBinding
from papaia_flow_services import me_settings
from papaia_flow_services.connections import ConnectionStore, UseRights
from papaia_flow_services.limits import search_bucket
from papaia_flow_services.problems import ApiError

if TYPE_CHECKING:
    from papaia_flow_engine.interface import AuditRow
    from papaia_flow_services.api import Call, FlowApi

FOLDER_MAX = 255

OPERATIONS: tuple[dict[str, Any], ...] = (
    {
        "method": "GET",
        "path": "/admin/connections",
        "name": "admin_connections",
        "resource": "connections",
        "summary": "Connections with folder, effect, hosts, data class, state and rights of"
        " use; never a secret (FLO-12-A1)",
        "action": Action.CREATE_CONNECTION,
    },
    {
        "method": "GET",
        "path": "/admin/emergency-stop",
        "name": "admin_emergency_stop",
        "resource": "switches",
        "summary": "The emergency stop page: whether Flow is stopped and every switch that is"
        " on; needs the kill switch at the root (FLO-55-A5)",
        "action": Action.KILL_SWITCH,
    },
    {
        "method": "GET",
        "path": "/editor/directory",
        "name": "editor_directory",
        "resource": "workflows",
        "summary": "Persons (id and display name) or groups of the directory an author may"
        " name as who decides or is told, found by name (q, at most 20), or the display"
        " names of stored person ids (ids, at most 50)",
        "action": Action.EDIT_DRAFT,
        "query": ("kind", "q", "ids"),
        "no_store": True,
    },
    {
        "method": "GET",
        "path": "/editor/connections",
        "name": "editor_connections",
        "resource": "connections",
        "summary": "Connections in force the caller may choose for a step of a workflow in"
        " the folder (FLO-12-A1)",
        "action": Action.EDIT_DRAFT,
        "query": ("folder",),
    },
)


def _only(call: Call, *allowed: str) -> None:
    unknown = sorted(set(call.query) - set(allowed))
    if unknown:
        raise ApiError("FLOW-API-INVALID-REQUEST", f"unknown query parameters {unknown}")


def overview(
    rows: list[dict[str, Any]], rights: dict[str, list[dict[str, Any]]]
) -> list[dict[str, Any]]:
    """One entry per connection from the rows of all its versions (oldest
    first): what the page shows, never ``config`` or anything secret."""
    out: dict[str, dict[str, Any]] = {}
    for row in rows:
        entry = out.setdefault(row["name"], {"name": row["name"], "in_force": None})
        if row["state"] == "approved":
            entry["in_force"] = row["version"]
        entry.update(
            {
                "latest": row["version"],
                "state": row["state"],
                "folder": row["folder"],
                "provider": row["provider"],
                "effect": row["effect"],
                "hosts": list(row["hosts"]),
                "data_class": row["data_class"],
            }
        )
    return [
        out[name]
        | {
            "use_rights": [
                {"id": r["id"], "kind": r["kind"], "subject": r["subject"]}
                for r in rights.get(name, [])
            ]
        }
        for name in sorted(out)
    ]


async def admin_connections(api: FlowApi, call: Call) -> tuple[int, Any]:
    _only(call)
    store: ConnectionStore = api._connection_store()  # noqa: SLF001 - the API's own store
    rows = await store.all_versions()
    uses = UseRights(api.deployments.pool)
    rights = {name: await uses.of_connection(name) for name in {r["name"] for r in rows}}
    connections = overview(rows, rights)
    # A person a connection is shared with is named by the directory's display
    # name; a group keeps its name, a person without one keeps the id.
    persons = {
        str(r["subject"]) for c in connections for r in c["use_rights"] if r["kind"] == "person"
    }
    names = await api._display_names(persons)  # noqa: SLF001 - the API's own directory read
    for c in connections:
        c["use_rights"] = [r | {"name": names.get(str(r["subject"]), "")} for r in c["use_rights"]]
    return 200, {"connections": connections}


async def admin_emergency_stop(api: FlowApi, call: Call) -> tuple[int, Any]:
    _only(call)
    call.guard.require(Action.KILL_SWITCH, Target(folder="/", environment=api.environment.name))
    status, answer = await api.list_switches(call)
    scopes = list(answer.get("switches", []))
    return status, {**answer, "switches": scopes, "details": await _switch_details(api, scopes)}


async def _switch_details(api: FlowApi, scopes: list[str]) -> list[dict[str, Any]]:
    """Since when, by whom and why each switch is on: the newest ``kill_on``
    of its scope in the audit (AR-48); a switch without one names none."""
    if not scopes:
        return []
    rows = await api.layer.audit(limit=500, action="kill_on")
    newest: dict[str, AuditRow] = {}
    for row in rows:  # oldest first: the last one wins
        if row.scope in scopes:
            newest[row.scope] = row
    names = await api._display_names({r.actor for r in newest.values()})  # noqa: SLF001
    out: list[dict[str, Any]] = []
    for scope in scopes:
        found = newest.get(scope)
        if found is None:
            out.append({"scope": scope, "at": None, "by": "", "reason": ""})
            continue
        out.append(
            {
                "scope": scope,
                "at": found.at.isoformat() if found.at is not None else None,
                "by": names.get(found.actor, ""),
                "reason": found.reason or "",
            }
        )
    return out


def usable(rows: list[dict[str, Any]], folder: str, may_use: Any) -> list[dict[str, str]]:
    """Connections in force whose folder holds ``folder`` and that
    ``may_use(name)`` allows, by name."""
    found: dict[str, dict[str, str]] = {}
    for row in rows:
        if row["state"] != "approved":
            continue
        try:
            inside = within(folder, row["folder"])
        except FolderError:
            continue
        if inside and may_use(row["name"]):
            found[row["name"]] = {
                "name": row["name"],
                "provider": row["provider"],
                "effect": row["effect"],
            }
    return [found[name] for name in sorted(found)]


def installed(
    bindings: Mapping[str, ConnectionBinding], rows: list[dict[str, Any]], may_use: Any
) -> list[dict[str, str]]:
    """The connections of the installation file that ``may_use(name)`` allows.
    A name that is also a connection object is the object's alone, whatever
    its state: a withdrawn one does not come back by this way."""
    objects = {row["name"] for row in rows}
    return [
        {"name": name, "provider": binding.provider_name(), "effect": binding.effect}
        for name, binding in bindings.items()
        if name not in objects and may_use(name)
    ]


async def editor_connections(api: FlowApi, call: Call) -> tuple[int, Any]:
    _only(call, "folder")
    folder = str(call.query.get("folder") or "")
    if not folder.startswith("/") or len(folder) > FOLDER_MAX:
        raise ApiError("FLOW-API-INVALID-REQUEST", "folder must be a path like /a/b")
    try:
        folder_path(folder)
        target = api._wf(folder.strip("/"))  # noqa: SLF001 - the API's own target rule
    except FolderError as exc:
        raise ApiError("FLOW-API-INVALID-REQUEST", str(exc)) from exc
    call.guard.require(Action.EDIT_DRAFT, target)
    store: ConnectionStore = api._connection_store()  # noqa: SLF001 - the API's own store
    rows = await store.all_versions()

    def may_use(name: str) -> bool:
        return name in call.guard.principal.use_rights or call.guard.allows(
            Action.USE_CONNECTION, target.replace(connection=name)
        )

    found = usable(rows, folder, may_use)
    found += installed(api.base_environment.connections, rows, may_use)
    return 200, {"folder": folder, "connections": sorted(found, key=lambda c: c["name"])}


# The person search of the editor (round 2, no. 4): bounded like the search
# of a deputy, and charged to the same bucket of the caller.
QUERY_MIN, QUERY_MAX = 2, 64
FOUND_MAX = 20
IDS_MAX = 50
ID_MAX = 128


def _like(text: str) -> str:
    return "%" + text.lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


async def editor_directory(api: FlowApi, call: Call) -> tuple[int, Any]:
    """Who an author may name in an approval or a notice: active persons
    by display name with a hint of their login (never a mail address as the
    name), groups as the draft check knows them (memberships), or the names
    of person ids a stored draft holds. The draft keeps ids; this only shows
    names (FL-16, FLO-30)."""
    _only(call, "kind", "q", "ids")
    call.guard.capable(Action.EDIT_DRAFT)
    kind = str(call.query.get("kind") or "persons")
    if kind not in {"persons", "groups"}:
        raise ApiError("FLOW-API-INVALID-REQUEST", "kind is persons or groups")
    raw_ids = call.query.get("ids")
    if raw_ids is not None:
        ids = [i for i in str(raw_ids).split(",") if i]
        if kind != "persons" or not 0 < len(ids) <= IDS_MAX or any(len(i) > ID_MAX for i in ids):
            raise ApiError("FLOW-API-INVALID-REQUEST", f"ids names 1 to {IDS_MAX} person ids")
        names = await api._display_names(set(ids))  # noqa: SLF001 - the API's own directory read
        return 200, {"persons": [{"id": i, "display": names[i]} for i in ids if i in names]}
    text = str(call.query.get("q") or "").strip()
    if not QUERY_MIN <= len(text) <= QUERY_MAX:
        raise ApiError("FLOW-API-INVALID-REQUEST", f"q needs {QUERY_MIN} to {QUERY_MAX} characters")
    person = call.principal.person_id or call.principal.azp or "service"
    await me_settings._charge(  # noqa: SLF001 - the shared search bucket of a person
        api,
        search_bucket(person),
        me_settings.SEARCH_RATE,
        f"at most {me_settings.SEARCHES_PER_MINUTE} searches a minute",
    )
    pool = api.access.pool
    if kind == "groups":
        rows = await pool.fetch(
            "SELECT DISTINCT group_name FROM flow_directory.memberships"
            " WHERE lower(group_name) LIKE $1 ORDER BY group_name LIMIT $2",
            _like(text),
            FOUND_MAX,
        )
        return 200, {"groups": [str(r["group_name"]) for r in rows]}
    rows = await pool.fetch(
        "SELECT person_id, user_name, display_name FROM flow_directory.persons WHERE active"
        " AND locked_at IS NULL AND strpos(display_name, '@') = 0"
        " AND lower(display_name) LIKE $1 ORDER BY display_name, person_id LIMIT $2",
        _like(text),
        FOUND_MAX,
    )
    return 200, {
        "persons": [
            {
                "id": str(r["person_id"]),
                "display": me_settings.picked(
                    r["display_name"], r["user_name"], str(r["person_id"])
                ),
            }
            for r in rows
        ]
    }


HANDLERS = {
    "admin_connections": admin_connections,
    "admin_emergency_stop": admin_emergency_stop,
    "editor_connections": editor_connections,
    "editor_directory": editor_directory,
}
