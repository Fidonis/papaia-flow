"""The editor's draft of a workflow over the API (FL-04 no. 9 and 14,
FLO-04-A4, FLO-04-A8; ADR 0166).

* ``GET /workflows/{name}/draft``: the newest stored version of a workflow
  the caller may see, as text and as parsed document, with its revision and
  the edit lock in force.
* ``PUT /workflows/{name}/draft``: store a new draft. ``If-Match`` names the
  revision the editor started from (``428`` without it, ``412``
  ``FLOW-DRAFT-CONFLICT`` when someone stored a newer one); the first save of
  a new workflow sends ``If-None-Match: *`` instead. The save takes or
  renews the caller's edit lock.
* ``POST /workflows/{name}/edit-lock``: take or renew the edit lock;
  ``409`` ``FLOW-DRAFT-LOCKED`` with the name of the holder while another
  person holds it.
* ``POST /workflows/{name}/edit-lock/release``: end the caller's own lock.
* ``PUT|GET|DELETE /workflows/{name}/draft/scratch`` and ``GET
  /me/draft-scratch``: the caller's scratch copy of a draft that is not
  valid yet (ADR 0215), the text only, for its author only.

Every draft save of a workflow, on any route, is refused while another
person holds its lock, and a draft that names a connection the caller has no
right of use for is refused with ``403`` ``FLOW-ACCESS-NO-USE-RIGHT``: the
palette only shows such blocks as locked, the server decides. Every write
leaves one entry in the governance chain and so one ``papaia.audit/1`` row;
a renewal of the caller's own lock changes only its end and writes none.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

import asyncpg

from papaia_flow_access.matrix import Action
from papaia_flow_definition.errors import DefinitionError
from papaia_flow_definition.strict_yaml import load
from papaia_flow_services import workflows
from papaia_flow_services.api_store import Deployments
from papaia_flow_services.governance import append
from papaia_flow_services.problems import ApiError
from papaia_flow_services.recertification import Recertification

if TYPE_CHECKING:
    from papaia_flow_services.api import Call, FlowApi

# A lock that is not renewed ends after this long (the editor renews it
# every 30 s while it stays open, and with every save).
LOCK_TTL_S = 120
NAME = re.compile(r"[a-z][a-z0-9-]{0,62}")
# A strong entity tag of a revision: the id of the newest stored version.
_TAG = re.compile(r'"([0-9]{1,18})"')
DEFINITION_MAX_BYTES = 1024 * 1024
# A scratch copy not written for this long is deleted (ADR 0215).
SCRATCH_DAYS = 30
_SAVE_FIELDS = frozenset({"definition"})

_TEXT = {"type": "string"}
_EMPTY: dict[str, Any] = {"type": "object", "properties": {}, "additionalProperties": False}

# Keyword arguments of the operations (``papaia_flow_services.api.Op``).
OPERATIONS: tuple[dict[str, Any], ...] = (
    {
        "method": "GET",
        "path": "/workflows/{name}/draft",
        "name": "get_draft",
        "resource": "workflows",
        "summary": "The newest stored version of a workflow for the editor, with its"
        " revision and the edit lock in force",
        "action": Action.VIEW_WORKFLOW,
    },
    {
        "method": "PUT",
        "path": "/workflows/{name}/draft",
        "name": "save_draft",
        "resource": "workflows",
        "summary": "Store a draft under If-Match (the revision it was read with) or, for a"
        " new workflow, If-None-Match: *; takes or renews the caller's edit lock",
        "action": Action.EDIT_DRAFT,
        "writes": True,
        "body": {
            "type": "object",
            "required": ["definition"],
            "additionalProperties": False,
            "properties": {"definition": {**_TEXT, "description": "the definition (YAML or JSON)"}},
        },
    },
    {
        "method": "PUT",
        "path": "/workflows/{name}/draft/scratch",
        "name": "save_draft_scratch",
        "resource": "workflows",
        "summary": "Keep the caller's scratch copy of a draft that is not valid yet"
        " (ADR 0215); refused while another person holds the edit lock",
        "action": Action.EDIT_DRAFT,
        "writes": True,
        "body": {
            "type": "object",
            "required": ["definition"],
            "additionalProperties": False,
            "properties": {
                "definition": {**_TEXT, "description": "the definition as the editor holds it"},
                "revision": {**_TEXT, "description": "the revision the editor read, or empty"},
            },
        },
    },
    {
        "method": "GET",
        "path": "/workflows/{name}/draft/scratch",
        "name": "get_draft_scratch",
        "resource": "workflows",
        "summary": "The caller's scratch copy of a workflow's draft (ADR 0215)",
        "action": Action.EDIT_DRAFT,
    },
    {
        "method": "DELETE",
        "path": "/workflows/{name}/draft/scratch",
        "name": "delete_draft_scratch",
        "resource": "workflows",
        "summary": "Discard the caller's scratch copy of a workflow's draft (ADR 0215)",
        "action": Action.EDIT_DRAFT,
        "writes": True,
    },
    {
        "method": "GET",
        "path": "/me/draft-scratch",
        "name": "list_my_draft_scratch",
        "resource": "workflows",
        "summary": "The caller's scratch copies of drafts that are not valid yet (ADR 0215)",
        "action": Action.EDIT_DRAFT,
    },
    {
        "method": "POST",
        "path": "/workflows/{name}/edit-lock",
        "name": "take_edit_lock",
        "resource": "workflows",
        "summary": "Take or renew the edit lock of a workflow; 409 FLOW-DRAFT-LOCKED with"
        " the holder's name while another person holds it",
        "action": Action.EDIT_DRAFT,
        "writes": True,
        "body": _EMPTY,
    },
    {
        "method": "POST",
        "path": "/workflows/{name}/edit-lock/release",
        "name": "release_edit_lock",
        "resource": "workflows",
        "summary": "End the caller's own edit lock of a workflow",
        "action": Action.EDIT_DRAFT,
        "writes": True,
        "body": _EMPTY,
    },
)


def _name(call: Call) -> str:
    name = call.params["name"]
    if not NAME.fullmatch(name):
        raise ApiError("FLOW-API-NOT-FOUND")
    return name


def _closed(body: Mapping[str, Any], allowed: frozenset[str]) -> None:
    unknown = sorted(set(body) - allowed)
    if unknown:
        raise ApiError("FLOW-API-INVALID-REQUEST", "unknown field " + ", ".join(unknown))


def _person(call: Call) -> str:
    """Only a person edits; a service account has no lock to hold."""
    person = call.principal.person_id
    if not person:
        raise ApiError("FLOW-RELEASE-PERSON-REQUIRED", "the editor is used by a person")
    return person


async def _holder_name(api: FlowApi, holder: str) -> str:
    names = await api._display_names({holder})  # noqa: SLF001 - the API's own lookup
    return names.get(holder, holder)


async def _lock_of(con: asyncpg.Connection | asyncpg.Pool, name: str) -> asyncpg.Record | None:
    """The lock in force of ``name``; an expired one is none."""
    row: asyncpg.Record | None = await con.fetchrow(
        "SELECT holder, expires_at FROM flow_api.edit_locks"
        " WHERE workflow = $1 AND expires_at > clock_timestamp()",
        name,
    )
    return row


async def _serialise(con: asyncpg.Connection, name: str) -> None:
    """Saves and lock changes of one workflow one after the other."""
    await con.execute("SELECT pg_advisory_xact_lock(hashtext('flow-draft:' || $1))", name)


async def _refuse_foreign_lock(
    api: FlowApi, con: asyncpg.Connection, name: str, person: str
) -> None:
    held = await _lock_of(con, name)
    if held is not None and held["holder"] != person:
        holder = await _holder_name(api, str(held["holder"]))
        raise ApiError("FLOW-DRAFT-LOCKED", holder, holder=holder)


async def _keep_lock(con: asyncpg.Connection, name: str, person: str) -> bool:
    """Take or renew ``person``'s lock (the caller holds the advisory lock
    of ``name``); True when it was newly taken."""
    held = await _lock_of(con, name)
    renewal = held is not None and held["holder"] == person
    await con.execute(
        "INSERT INTO flow_api.edit_locks AS l (workflow, holder, expires_at)"
        " VALUES ($1, $2, clock_timestamp() + make_interval(secs => $3))"
        " ON CONFLICT (workflow) DO UPDATE SET holder = excluded.holder,"
        " expires_at = excluded.expires_at,"
        " taken_at = CASE WHEN $4 THEN l.taken_at ELSE clock_timestamp() END",
        name,
        person,
        float(LOCK_TTL_S),
        renewal,
    )
    return not renewal


def require_block_rights(api: FlowApi, call: Call, folder: str, planned: Mapping[str, Any]) -> None:
    """FLO-04-A4: every connection the draft names needs the caller's right
    of use; a block of an integration the person may not use is refused."""
    lock = planned.get("lock") or {}
    for connection in sorted(lock.get("connections") or {}):
        call.guard.require(
            Action.USE_CONNECTION,
            api._wf(folder).replace(connection=str(connection)),  # noqa: SLF001
        )


async def store(  # noqa: PLR0913 - the facts of one save
    api: FlowApi,
    call: Call,
    text: str,
    meta: Mapping[str, str],
    planned: Mapping[str, Any],
    *,
    revision: str | None = None,
) -> dict[str, Any]:
    """Store ``text`` as a draft in one transaction with the checks of the
    lock and, for the editor (``revision``: the id it read, ``""`` for a new
    workflow), of the revision. The editor's save keeps its lock."""
    name = meta["name"]
    person = call.principal.person_id
    async with api.deployments.pool.acquire() as con, con.transaction():
        await _serialise(con, name)
        await _refuse_foreign_lock(api, con, name, person)
        if revision is not None:
            newest = await con.fetchrow(
                "SELECT id, created_by FROM flow_api.deployments WHERE workflow = $1"
                " ORDER BY id DESC LIMIT 1",
                name,
            )
            current = "" if newest is None else str(newest["id"])
            if current != revision:
                by = "" if newest is None else await _holder_name(api, str(newest["created_by"]))
                raise ApiError("FLOW-DRAFT-CONFLICT", by, by=by, revision=current)
        dep = await Deployments.add_on(
            con,
            workflow=name,
            folder=meta["folder"],
            state="draft",
            definition=text,
            definition_digest=planned["definition_digest"],
            deployment_digest=planned["deployment_digest"],
            lock=planned["lock"],
            capabilities=planned["capabilities"],
            actor=api._actor(call),  # noqa: SLF001 - the API's own actor rule
        )
        if revision is not None and person:
            await _keep_lock(con, name, person)
            # A valid draft stored: the author's scratch copy of it is done (ADR 0215).
            await con.execute(
                "DELETE FROM flow_api.draft_scratch WHERE workflow = $1 AND person = $2",
                name,
                person,
            )
    return dep


def _document(text: str) -> Any:
    try:
        data = load(text).data
    except DefinitionError:
        return None
    # Plain JSON: a value YAML reads as a date goes out as its text.
    return json.loads(json.dumps(data, default=str))


async def _newest(api: FlowApi, name: str) -> asyncpg.Record | None:
    row: asyncpg.Record | None = await api.deployments.pool.fetchrow(
        "SELECT id, folder, state, definition FROM flow_api.deployments WHERE workflow = $1"
        " ORDER BY id DESC LIMIT 1",
        name,
    )
    return row


async def _visible(api: FlowApi, call: Call, name: str) -> list[dict[str, Any]]:
    history = await api.deployments.history(name)
    if not history:
        raise ApiError("FLOW-API-NOT-FOUND")
    for folder in {h["folder"] for h in history}:
        call.guard.visible(Action.VIEW_WORKFLOW, api._wf(folder, name))  # noqa: SLF001
    return history


async def _lock_view(api: FlowApi, call: Call, name: str) -> dict[str, Any] | None:
    held = await _lock_of(api.deployments.pool, name)
    if held is None:
        return None
    return {
        "holder": await _holder_name(api, str(held["holder"])),
        "mine": held["holder"] == call.principal.person_id,
        "expires_at": held["expires_at"].isoformat(),
    }


async def get_draft(api: FlowApi, call: Call) -> tuple[int, Any]:
    name = _name(call)
    await _visible(api, call, name)
    row = await _newest(api, name)
    if row is None:
        raise ApiError("FLOW-API-NOT-FOUND")
    return 200, {
        "workflow": name,
        "folder": row["folder"],
        "state": row["state"],
        "revision": str(row["id"]),
        "etag": f'"{row["id"]}"',
        "definition": row["definition"],
        "document": _document(row["definition"]),
        "lock": await _lock_view(api, call, name),
        "scratch": await _scratch_view(api, call, name),
    }


async def _scratch_view(api: FlowApi, call: Call, name: str) -> dict[str, Any] | None:
    """The caller's scratch copy of ``name``, without its text, or None."""
    person = call.principal.person_id
    if not person:
        return None
    row = await api.deployments.pool.fetchrow(
        "SELECT base_revision, saved_at FROM flow_api.draft_scratch"
        " WHERE workflow = $1 AND person = $2",
        name,
        person,
    )
    if row is None:
        return None
    base = row["base_revision"]
    return {
        "saved_at": row["saved_at"].isoformat(),
        "base_revision": "" if base is None else str(base),
    }


def _revision(call: Call) -> str:
    """The revision the editor read: ``If-Match`` with one strong tag, or
    ``If-None-Match: *`` for a workflow that has no stored version yet."""
    match = call.headers.get("if-match", "").strip()
    none_match = call.headers.get("if-none-match", "").strip()
    if match and none_match:
        raise ApiError("FLOW-API-INVALID-REQUEST", "If-Match or If-None-Match, not both")
    if none_match == "*":
        return ""
    if not match:
        raise ApiError("FLOW-DRAFT-PRECONDITION-REQUIRED", "send If-Match")
    tag = _TAG.fullmatch(match)
    if tag is None:
        raise ApiError("FLOW-API-INVALID-REQUEST", "If-Match is one strong tag of GET .../draft")
    return tag.group(1)


async def save_draft(api: FlowApi, call: Call) -> tuple[int, Any]:
    name = _name(call)
    _person(call)
    _closed(call.body, _SAVE_FIELDS)
    text = call.body.get("definition")
    if not isinstance(text, str) or not 0 < len(text.encode()) <= DEFINITION_MAX_BYTES:
        raise ApiError("FLOW-API-INVALID-REQUEST", "definition is a text of at most 1 MiB")
    revision = _revision(call)
    if workflows.workflow_name(text) != name:
        raise ApiError("FLOW-API-INVALID-REQUEST", "metadata.name must be the workflow of the path")
    planned = workflows.plan(text, await api._registry(), await api._plan_env(text))  # noqa: SLF001
    if not planned["ok"]:
        raise ApiError("FLOW-API-DEFINITION-INVALID", "see issues", issues=planned["issues"])
    meta = workflows.metadata(text)
    history = await api.deployments.history(name)
    api.require_draft_rights(call, name, meta["folder"], history)
    await api.require_folder(call, meta["folder"], history)
    require_block_rights(api, call, meta["folder"], planned)
    api._account_selectable(call, text)  # noqa: SLF001
    if await Recertification(api.access.pool).blocked(meta["folder"]):
        raise ApiError("FLOW-ACCESS-RECERT-OVERDUE", meta["folder"])  # T-21
    dep = await store(api, call, text, meta, planned, revision=revision)
    return 200, {
        "workflow": name,
        "folder": dep["folder"],
        "state": dep["state"],
        "revision": str(dep["id"]),
        "etag": f'"{dep["id"]}"',
        "saved_at": dep["created_at"],
    }


def _scratch_meta(text: str) -> tuple[str, str]:
    """Name and folder of a draft that need not be valid otherwise."""
    try:
        data = load(text).data
    except DefinitionError as exc:
        raise ApiError("FLOW-API-INVALID-REQUEST", "definition is no readable document") from exc
    meta = data.get("metadata")
    name = meta.get("name") if isinstance(meta, dict) else None
    folder = meta.get("folder") if isinstance(meta, dict) else None
    return (name if isinstance(name, str) else "", folder if isinstance(folder, str) else "")


async def save_draft_scratch(api: FlowApi, call: Call) -> tuple[int, Any]:
    name = _name(call)
    person = _person(call)
    _closed(call.body, frozenset({"definition", "revision"}))
    text = call.body.get("definition")
    if not isinstance(text, str) or not 0 < len(text.encode()) <= DEFINITION_MAX_BYTES:
        raise ApiError("FLOW-API-INVALID-REQUEST", "definition is a text of at most 1 MiB")
    revision = call.body.get("revision", "")
    if not isinstance(revision, str) or (revision and not revision.isdigit()):
        raise ApiError("FLOW-API-INVALID-REQUEST", "revision is the id the editor read")
    named, folder = _scratch_meta(text)
    if named != name:
        raise ApiError("FLOW-API-INVALID-REQUEST", "metadata.name must be the workflow of the path")
    history = await api.deployments.history(name)
    # The rights of a draft: in the folder the workflow lives in, or for a new
    # one in the folder its metadata names.
    folder = str(history[0]["folder"]) if history else folder
    if not folder:
        raise ApiError("FLOW-API-INVALID-REQUEST", "metadata.folder names the folder")
    api.require_draft_rights(call, name, folder, history)
    await api.require_folder(call, folder, history)
    async with api.deployments.pool.acquire() as con, con.transaction():
        await _serialise(con, name)
        await _refuse_foreign_lock(api, con, name, person)
        saved = await con.fetchval(
            "INSERT INTO flow_api.draft_scratch (workflow, person, definition, base_revision)"
            " VALUES ($1, $2, $3, $4) ON CONFLICT (workflow, person) DO UPDATE SET"
            " definition = excluded.definition, base_revision = excluded.base_revision,"
            " saved_at = clock_timestamp() RETURNING saved_at",
            name,
            person,
            text,
            int(revision) if revision else None,
        )
    return 200, {"workflow": name, "saved_at": saved.isoformat()}


async def get_draft_scratch(api: FlowApi, call: Call) -> tuple[int, Any]:
    name = _name(call)
    person = _person(call)
    row = await api.deployments.pool.fetchrow(
        "SELECT definition, base_revision, saved_at FROM flow_api.draft_scratch"
        " WHERE workflow = $1 AND person = $2",
        name,
        person,
    )
    if row is None:
        raise ApiError("FLOW-API-NOT-FOUND")
    base = row["base_revision"]
    return 200, {
        "workflow": name,
        "definition": row["definition"],
        "document": _document(row["definition"]),
        "base_revision": "" if base is None else str(base),
        "saved_at": row["saved_at"].isoformat(),
    }


async def delete_draft_scratch(api: FlowApi, call: Call) -> tuple[int, Any]:
    name = _name(call)
    person = _person(call)
    gone = await api.deployments.pool.fetchval(
        "DELETE FROM flow_api.draft_scratch WHERE workflow = $1 AND person = $2 RETURNING workflow",
        name,
        person,
    )
    return 200, {"workflow": name, "deleted": gone is not None}


async def list_my_draft_scratch(api: FlowApi, call: Call) -> tuple[int, Any]:
    person = _person(call)
    rows = await api.deployments.pool.fetch(
        "SELECT s.workflow, s.definition, s.saved_at,"
        " EXISTS (SELECT 1 FROM flow_api.deployments d WHERE d.workflow = s.workflow) AS stored"
        " FROM flow_api.draft_scratch s WHERE s.person = $1 ORDER BY s.saved_at DESC LIMIT 50",
        person,
    )
    items = []
    for r in rows:
        doc = _document(r["definition"])
        meta = doc.get("metadata") if isinstance(doc, dict) else None
        title = meta.get("title") if isinstance(meta, dict) else None
        items.append(
            {
                "workflow": r["workflow"],
                "title": title if isinstance(title, str) and title else r["workflow"],
                "saved_at": r["saved_at"].isoformat(),
                "stored": r["stored"],
            }
        )
    return 200, {"scratch": items}


async def purge_draft_scratch(pool: asyncpg.Pool, days: int = SCRATCH_DAYS) -> int:
    """Scratch copies not written for ``days`` and those of persons no longer
    active in the directory (ADR 0215); the number deleted."""
    gone = await pool.fetch(
        "DELETE FROM flow_api.draft_scratch s WHERE s.saved_at < clock_timestamp()"
        " - make_interval(days => $1) OR EXISTS (SELECT 1 FROM flow_directory.persons p"
        " WHERE p.person_id = s.person AND NOT p.active) RETURNING 1",
        days,
    )
    return len(gone)


async def take_edit_lock(api: FlowApi, call: Call) -> tuple[int, Any]:
    name = _name(call)
    person = _person(call)
    _closed(call.body, frozenset())
    history = await api.deployments.history(name)
    if not history:
        raise ApiError("FLOW-API-NOT-FOUND")
    api.require_draft_rights(call, name, str(history[0]["folder"]), history)
    async with api.deployments.pool.acquire() as con, con.transaction():
        await _serialise(con, name)
        await _refuse_foreign_lock(api, con, name, person)
        if await _keep_lock(con, name, person):
            await append(
                con,
                "workflow.edit_locked",
                object_kind="workflow",
                object_id=name,
                actor=api._actor(call),  # noqa: SLF001
                detail={"ttl_s": LOCK_TTL_S},
            )
    return 200, {"workflow": name, "lock": await _lock_view(api, call, name)}


async def release_edit_lock(api: FlowApi, call: Call) -> tuple[int, Any]:
    name = _name(call)
    person = _person(call)
    _closed(call.body, frozenset())
    async with api.deployments.pool.acquire() as con, con.transaction():
        await _serialise(con, name)
        ended = await con.fetchval(
            "DELETE FROM flow_api.edit_locks WHERE workflow = $1 AND holder = $2"
            " AND expires_at > clock_timestamp() RETURNING workflow",
            name,
            person,
        )
        if ended is not None:
            await append(
                con,
                "workflow.edit_unlocked",
                object_kind="workflow",
                object_id=name,
                actor=api._actor(call),  # noqa: SLF001
            )
    return 200, {"workflow": name, "released": ended is not None}


HANDLERS = {
    "get_draft": get_draft,
    "save_draft": save_draft,
    "save_draft_scratch": save_draft_scratch,
    "get_draft_scratch": get_draft_scratch,
    "delete_draft_scratch": delete_draft_scratch,
    "list_my_draft_scratch": list_my_draft_scratch,
    "take_edit_lock": take_edit_lock,
    "release_edit_lock": release_edit_lock,
}
