"""The workflow settings of a person and the one deputy record of the suite
(FL-28; FLO-41-A1, A5; N-08; ADR 0175).

* The group "Abläufe" (``workflows``): whether the start page shows the
  greeting and the folder a new workflow starts in. One row per person in
  ``flow_api.person_settings``; the personal area (group ``workflows`` of
  :mod:`papaia_flow_services.me_settings`) and Flow's own route
  ``/me/workflow-settings`` read and write the same row, so a change made in
  one place is read in the other. The revision is the entity tag.
* The deputy record: Flow holds the deputy of a person (its delegations,
  ADR 0058, ADR 0086), with a start and an end. Studio reads it over
  ``GET /deputies/{sub}``: only the person and their deputy get an answer,
  and only ``deputy_sub`` and ``until`` of the deputy in force today; every
  other caller gets the same 404 as for a person without a deputy. Each
  answer leaves one entry ``deputy.read`` in the governance chain (one
  ``papaia.audit/1`` row in the stack).

The person always comes from the token; a service identity is refused.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import secrets
from collections.abc import Awaitable, Callable, Mapping
from typing import TYPE_CHECKING, Any

import asyncpg

from papaia_flow_services import governance
from papaia_flow_services.oidc import PERSON_ID
from papaia_flow_services.problems import ApiError

if TYPE_CHECKING:
    from papaia_flow_services.api import Call, FlowApi

KEYS = ("greeting", "default_folder")
DEFAULTS: dict[str, Any] = {"greeting": True, "default_folder": None}
FOLDER_MAX = 255
READ = "deputy.read"
SETTINGS_REPLACED = "me.settings_replaced"
GROUP = "workflows"

Errors = list[dict[str, str]]
Handler = Callable[[Any, Any], Awaitable[tuple[int, Any]]]


class StaleError(Exception):
    """The row changed since the revision the caller read."""

    def __init__(self, revision: int) -> None:
        super().__init__(str(revision))
        self.revision = revision


def etag_of(revision: int, values: Mapping[str, Any]) -> str:
    text = json.dumps([revision, [values.get(k) for k in KEYS]], sort_keys=True)
    return '"w' + hashlib.sha256(text.encode()).hexdigest()[:31] + '"'


async def read(pool: asyncpg.Pool | asyncpg.Connection, person: str) -> tuple[dict[str, Any], int]:
    """The values of ``person`` (the defaults without a row) and the revision (0: none)."""
    row = await pool.fetchrow(
        "SELECT greeting, default_folder, revision FROM flow_api.person_settings"
        " WHERE person_id = $1",
        person,
    )
    if row is None:
        return dict(DEFAULTS), 0
    return {"greeting": row["greeting"], "default_folder": row["default_folder"]}, int(
        row["revision"]
    )


async def write(
    pool: asyncpg.Pool, person: str, values: Mapping[str, Any], expected: int | None = None
) -> tuple[dict[str, Any], int]:
    """Store ``values`` for ``person`` (every key of :data:`KEYS`); with
    ``expected`` only while the revision is still that one (0: no row yet),
    else :class:`StaleError` with the revision of today."""
    async with pool.acquire() as con, con.transaction():
        await con.execute(
            "SELECT pg_advisory_xact_lock(hashtext('person_settings'), hashtext($1))", person
        )
        _, current = await read(con, person)
        if expected is not None and expected != current:
            raise StaleError(current)
        revision: int = await con.fetchval(
            "INSERT INTO flow_api.person_settings (person_id, greeting, default_folder)"
            " VALUES ($1, $2, $3) ON CONFLICT (person_id) DO UPDATE SET greeting = $2,"
            " default_folder = $3, revision = flow_api.person_settings.revision + 1,"
            " updated_at = clock_timestamp() RETURNING revision",
            person,
            values["greeting"],
            values["default_folder"],
        )
    return {k: values[k] for k in KEYS}, revision


def check(body: Mapping[str, Any], offered: list[str], *, whole: bool) -> Errors:
    """Every field that breaks the group, with a JSON pointer and Flow's own
    code (the personal area maps it to the contract's); ``whole``: every key
    must be named (a PUT of the contract replaces the group)."""
    errors: Errors = [{"pointer": f"/{k}", "code": "unknown_field"} for k in body if k not in KEYS]
    if whole:
        errors += [{"pointer": f"/{k}", "code": "required"} for k in KEYS if k not in body]
    if "greeting" in body and not isinstance(body["greeting"], bool):
        errors.append({"pointer": "/greeting", "code": "invalid_type"})
    folder = body.get("default_folder")
    if folder is not None:
        if not isinstance(folder, str) or len(folder) > FOLDER_MAX:
            errors.append({"pointer": "/default_folder", "code": "invalid_type"})
        elif folder not in offered:
            errors.append({"pointer": "/default_folder", "code": "not_offered"})
    return errors


async def offered_folders(api: FlowApi, call: Call) -> list[str]:
    """Folders a person may choose: those they may create workflows in, by
    a binding of their own or of a group, also inherited (ADR 0210). Never
    the root, where no workflow can lie, nor the check folder."""
    from papaia_flow_services import folders_api  # noqa: PLC0415 - imports this module

    return [f["path"] for f in await folders_api.folders_of(api, call, "create")]


async def replaced(
    con: asyncpg.Pool | asyncpg.Connection, person: str, keys: list[str], operation: str
) -> None:
    """The entry of a write: the group and the changed keys, never values."""
    await governance.append(
        con,
        SETTINGS_REPLACED,
        object_kind="me_group",
        object_id=GROUP,
        actor=person,
        detail={"keys": keys, "operation_id": operation},
    )


def changed(before: Mapping[str, Any], after: Mapping[str, Any]) -> list[str]:
    return sorted(k for k in KEYS if before.get(k) != after.get(k))


async def of_person(pool: asyncpg.Pool, person: str) -> list[dict[str, Any]]:
    """The part ``workflow_settings`` of the own export: the row, if any."""
    values, revision = await read(pool, person)
    return [values] if revision else []


async def erase_person(con: asyncpg.Pool | asyncpg.Connection, person: str) -> None:
    await con.execute("DELETE FROM flow_api.person_settings WHERE person_id = $1", person)


# -- Flow's own routes ------------------------------------------------------------------


def _person(call: Call) -> str:
    person = call.principal.person_id
    if not person or call.principal.service:
        raise ApiError("FLOW-API-FORBIDDEN", "a person only")
    return person


def _invalid(errors: Errors) -> ApiError:
    return ApiError("FLOW-ME-SETTINGS-INVALID", "see errors", errors=errors)


async def get_workflow_settings(api: FlowApi, call: Call) -> tuple[int, Any]:
    values, _ = await read(api.access.pool, _person(call))
    return 200, values


async def set_workflow_settings(api: FlowApi, call: Call) -> tuple[int, Any]:
    """Change some keys of the caller's group; the others stay."""
    person = _person(call)
    errors = check(call.body, await offered_folders(api, call), whole=False)
    if errors:
        raise _invalid(errors)
    before, _ = await read(api.access.pool, person)
    after = {**before, **{k: call.body[k] for k in KEYS if k in call.body}}
    saved, _ = await write(api.access.pool, person, after)
    keys = changed(before, saved)
    if keys:
        await replaced(api.access.pool, person, keys, "op-" + secrets.token_hex(8))
    return 200, saved


def _day(value: dt.datetime) -> str:
    """The last day a deputy covers: it ends at midnight UTC after it."""
    return (value.astimezone(dt.UTC) - dt.timedelta(microseconds=1)).date().isoformat()


async def get_deputy(api: FlowApi, call: Call) -> tuple[int, Any]:
    """The deputy in force today of ``sub``, for that person or their deputy only."""
    caller = _person(call)
    sub = str(call.params["sub"])
    unknown = ApiError("FLOW-API-NOT-FOUND", "no deputy")
    if not PERSON_ID.fullmatch(sub):
        raise unknown
    found = await api.access.deputy_record(sub, api.environment.name)
    if found is None or caller not in {sub, found["delegate"]}:
        raise unknown
    await governance.append(
        api.access.pool, READ, object_kind="person", object_id=sub, actor=caller, detail={}
    )
    return 200, {"deputy_sub": str(found["delegate"]), "until": _day(found["until"])}


_PERSONAL = "the caller only; the person comes from the token (ADR 0175)"
OPERATIONS: tuple[dict[str, Any], ...] = (
    {
        "method": "GET",
        "path": "/me/workflow-settings",
        "name": "get_workflow_settings",
        "resource": "tasks",
        "summary": "The caller's start page greeting and default folder; " + _PERSONAL,
        "no_store": True,
    },
    {
        "method": "PUT",
        "path": "/me/workflow-settings",
        "name": "set_workflow_settings",
        "resource": "tasks",
        "summary": "Change the caller's start page greeting or default folder (a folder"
        " the caller may create workflows in, ADR 0210); the personal area shows the change",
        "writes": True,
        "body": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "greeting": {"type": "boolean"},
                "default_folder": {"type": ["string", "null"], "maxLength": FOLDER_MAX},
            },
        },
    },
    {
        "method": "GET",
        "path": "/deputies/{sub}",
        "name": "get_deputy",
        "resource": "tasks",
        "summary": "The deputy in force today of a person, for that person and their deputy"
        " only (Studio reads the one deputy record of the suite, N-08); otherwise 404",
        "no_store": True,
    },
)

HANDLERS: dict[str, Handler] = {
    "get_workflow_settings": get_workflow_settings,
    "set_workflow_settings": set_workflow_settings,
    "get_deputy": get_deputy,
}
