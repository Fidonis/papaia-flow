"""Requests for workflows (issue 290, ADR 0235).

A person who needs a workflow asks for it: papaia Studio's gateway submits the
request on her behalf through the relay, the console of Flow shows it to the
people who build workflows, and they decide it.

* ``POST /workflow-requests``: a person submits title, description and,
  optionally, the Studio app it concerns. The requester is the person of the
  token, never a field of the body; a service account submits nothing. At
  most ``OPEN_MAX`` of her requests are undecided at a time.
* ``GET /me/workflow-requests``: the caller's own requests with state and
  reason; a linked workflow only by name when she may see it.
* ``GET /workflow-requests``, ``GET /workflow-requests/{request}``: the inbox
  of the people who build workflows (realm role ``flow-author``,
  ``flow-deployer`` or ``flow-admin``), with the requester's display name. A
  requester reads her own request by its id, as on her own list.
* ``POST /workflow-requests/{request}/decision``: ``accept`` (it will be
  built), ``decline`` with a reason, or ``link`` a workflow the decider may
  see (the request is done). A declined or done request is closed.

Requests belong to no folder, so the inbox is installation-wide: the roles
decide, not the folder rights. Title, description and reason stay in the
table; the governance chain and the audit of the platform get one entry per
submission and decision with ids, states and the linked workflow, never the
texts. flow-api reads the table; every change is a command to flow-control
(ADR 0044), chained in the transaction that makes it. The person's requests
are part of her export and are deleted with her erasure (ADR 0087).
"""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Awaitable, Callable, Mapping
from typing import TYPE_CHECKING, Any, Final

import asyncpg

from papaia_flow_access.codes import code
from papaia_flow_access.matrix import Action
from papaia_flow_services import governance, library, relay_routes
from papaia_flow_services.problems import ApiError

if TYPE_CHECKING:
    from papaia_flow_services.api import Call, FlowApi

TITLE_MAX: Final = 200
DESCRIPTION_MAX: Final = 4000
REASON_MAX: Final = 500
# Undecided requests of one person at a time: enough to ask, too few to flood.
OPEN_MAX: Final = 20
LIST_MAX: Final = 200
STATES: Final = ("open", "accepted", "declined", "done")
UNDECIDED: Final = ("open", "accepted")
DECISIONS: Final = ("accept", "decline", "link")
# Realm roles of the people who see the inbox and decide.
DECIDERS: Final = frozenset({"flow-author", "flow-deployer", "flow-admin"})
INVALID: Final = "FLOW-REQUEST-INVALID"
LIMIT: Final = "FLOW-REQUEST-LIMIT"
CLOSED: Final = "FLOW-REQUEST-CLOSED"
# The id of a Studio app as the definition keeps it (APP_REF_PATTERN).
_APP_REF: Final = re.compile(r"[A-Za-z0-9._:-]{1,128}")
_WORKFLOW: Final = re.compile(r"[a-z][a-z0-9-]{0,62}")
_ID: Final = re.compile(r"[0-9]{1,18}")
# A line: no control character. A text: line breaks and tabs allowed.
_LINE_CONTROL: Final = re.compile(r"[\x00-\x1f\x7f]")
_TEXT_CONTROL: Final = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_COLUMNS: Final = (
    "id, title, description, app_ref, origin, requested_by, state, reason, workflow,"
    " decided_by, decided_at, created_at"
)


# -- checks at the boundary ------------------------------------------------------------


def _line(value: object, field: str, limit: int) -> str:
    if not isinstance(value, str):
        raise ApiError(INVALID, f"{field} is text")
    text = " ".join(value.split())
    if not text or len(text) > limit or _LINE_CONTROL.search(value.replace("\t", " ")):
        raise ApiError(INVALID, f"{field} is one line of 1 to {limit} characters")
    return text


def _text(value: object, field: str, limit: int, *, required: bool) -> str:
    if value is None and not required:
        return ""
    if not isinstance(value, str):
        raise ApiError(INVALID, f"{field} is text")
    text = value.strip()
    if (required and not text) or len(text) > limit or _TEXT_CONTROL.search(text):
        raise ApiError(INVALID, f"{field} has at most {limit} characters")
    return text


def submission(body: Mapping[str, Any]) -> dict[str, Any]:
    """Title, description and app of a submission, checked."""
    unknown = sorted(set(body) - {"title", "description", "app_ref"})
    if unknown:
        raise ApiError(INVALID, f"unknown field {unknown[0]}")
    app = body.get("app_ref")
    if app is not None and (not isinstance(app, str) or not _APP_REF.fullmatch(app)):
        raise ApiError(INVALID, "app_ref is the id of a Studio app")
    return {
        "title": _line(body.get("title"), "title", TITLE_MAX),
        "description": _text(
            body.get("description"), "description", DESCRIPTION_MAX, required=False
        ),
        "app_ref": app,
    }


def decision(body: Mapping[str, Any]) -> dict[str, Any]:
    """The decision of a request, checked: ``decline`` needs a reason, ``link``
    names a workflow; a reason is optional otherwise."""
    unknown = sorted(set(body) - {"decision", "reason", "workflow"})
    if unknown:
        raise ApiError(INVALID, f"unknown field {unknown[0]}")
    chosen = body.get("decision")
    if chosen not in DECISIONS:
        raise ApiError(INVALID, f"decision is one of {', '.join(DECISIONS)}")
    reason = _text(body.get("reason"), "reason", REASON_MAX, required=chosen == "decline")
    workflow = body.get("workflow")
    if chosen == "link":
        if not isinstance(workflow, str) or not _WORKFLOW.fullmatch(workflow):
            raise ApiError(INVALID, "workflow is the name of a workflow")
    elif workflow is not None:
        raise ApiError(INVALID, "only a link names a workflow")
    return {"decision": chosen, "reason": reason or None, "workflow": workflow}


def _person(call: Call) -> str:
    who = call.principal
    if not who.person_id or who.service or call.guard.principal.check:
        raise ApiError("FLOW-API-FORBIDDEN", "a person only")
    return who.person_id


def is_decider(call: Call) -> bool:
    who = call.guard.principal
    return bool(DECIDERS & set(who.roles)) and not who.deputy_for and not who.check


def _decider(call: Call) -> None:
    if not is_decider(call):
        raise ApiError(code("no_role"))


def _request_id(call: Call) -> int:
    raw = call.params.get("request", "")
    if not _ID.fullmatch(raw):
        raise ApiError("FLOW-API-INVALID-REQUEST", "request must be an integer")
    return int(raw)


# -- the store of flow-control ---------------------------------------------------------


def _chain_detail(row: Mapping[str, Any]) -> dict[str, Any]:
    """What the chain keeps of a request: ids and state, never its texts."""
    return {
        "state": row["state"],
        "requester": row["requested_by"],
        "app_ref": row["app_ref"],
        "workflow": row["workflow"],
    }


class Requests:
    """The writes of flow-control; ``pool`` holds the owner's role."""

    def __init__(self, pool: asyncpg.Pool) -> None:
        self.pool = pool

    async def submit(self, args: Mapping[str, Any]) -> dict[str, Any]:
        person = str(args["person"])
        checked = submission(args["request"])
        origin = args.get("origin")
        async with self.pool.acquire() as con, con.transaction():
            # One person at a time: two submissions never both pass the limit.
            await con.execute(
                "SELECT pg_advisory_xact_lock(hashtext('flow-request:' || $1))", person
            )
            undecided = await con.fetchval(
                "SELECT count(*) FROM flow_api.workflow_requests"
                " WHERE requested_by = $1 AND state = ANY($2::text[])",
                person,
                list(UNDECIDED),
            )
            if undecided >= OPEN_MAX:
                raise ApiError(LIMIT, f"at most {OPEN_MAX} undecided requests")
            row = await con.fetchrow(
                "INSERT INTO flow_api.workflow_requests"  # noqa: S608 - fixed columns
                " (title, description, app_ref, origin, requested_by)"
                f" VALUES ($1, $2, $3, $4, $5) RETURNING {_COLUMNS}",
                checked["title"],
                checked["description"],
                checked["app_ref"],
                origin if isinstance(origin, str) else None,
                person,
            )
            await governance.append(
                con,
                "workflow_request.submitted",
                object_kind="workflow_request",
                object_id=str(row["id"]),
                actor=person,
                detail=_chain_detail(row) | {"origin": row["origin"]},
            )
        return {"id": int(row["id"]), "state": row["state"]}

    async def decide(self, args: Mapping[str, Any]) -> dict[str, Any]:
        chosen = decision(args["decision"])
        request_id, actor = int(args["request"]), str(args["actor"])
        state = {"accept": "accepted", "decline": "declined", "link": "done"}[chosen["decision"]]
        async with self.pool.acquire() as con, con.transaction():
            current = await con.fetchrow(
                "SELECT state FROM flow_api.workflow_requests WHERE id = $1 FOR UPDATE",
                request_id,
            )
            if current is None:
                raise ApiError("FLOW-API-NOT-FOUND", f"request {request_id}")
            if current["state"] not in UNDECIDED or (
                state == "accepted" and current["state"] == "accepted"
            ):
                raise ApiError(CLOSED, f"the request is {current['state']}")
            row = await con.fetchrow(
                "UPDATE flow_api.workflow_requests SET state = $2,"  # noqa: S608
                " reason = COALESCE($3, reason), workflow = $4, decided_by = $5,"
                " decided_at = clock_timestamp()"
                f" WHERE id = $1 RETURNING {_COLUMNS}",
                request_id,
                state,
                chosen["reason"],
                chosen["workflow"],
                actor,
            )
            action = {"accepted": "accepted", "declined": "declined", "done": "linked"}[state]
            await governance.append(
                con,
                f"workflow_request.{action}",
                object_kind="workflow_request",
                object_id=str(request_id),
                actor=actor,
                detail=_chain_detail(row),
            )
        return {"id": request_id, "state": state}


def commands(pool: asyncpg.Pool) -> dict[str, Callable[[dict[str, Any]], Awaitable[Any]]]:
    """The commands of flow-control."""
    store = Requests(pool)
    return {"submit_workflow_request": store.submit, "decide_workflow_request": store.decide}


async def of_person(pool: asyncpg.Pool, person: str, limit: int = LIST_MAX) -> list[Any]:
    """The part ``workflow_requests`` of the person's export (Art. 15)."""
    rows = await pool.fetch(
        f"SELECT {_COLUMNS} FROM flow_api.workflow_requests"  # noqa: S608 - fixed columns
        " WHERE requested_by = $1 ORDER BY id LIMIT $2",
        person,
        limit,
    )
    return [
        {k: (v.isoformat() if isinstance(v, dt.datetime) else v) for k, v in dict(r).items()}
        for r in rows
    ]


async def erase_person(con: asyncpg.Pool | asyncpg.Connection, person: str) -> int:
    """Erasure (Art. 17): the person's requests go with their texts; the
    chain keeps that they existed, by id."""
    gone: int = await con.fetchval(
        "WITH d AS (DELETE FROM flow_api.workflow_requests WHERE requested_by = $1"
        " RETURNING 1) SELECT count(*) FROM d",
        person,
    )
    return gone


# -- API ------------------------------------------------------------------------------


def _when(value: dt.datetime | None) -> str | None:
    return value.astimezone(dt.UTC).isoformat() if value is not None else None


async def _workflow(api: FlowApi, call: Call, name: str | None) -> dict[str, Any] | None:
    """Name and title of a linked workflow, only when the caller may see it."""
    if not name:
        return None
    history = await api.deployments.history(name)
    if not history:
        return None
    if not call.guard.allows(Action.VIEW_WORKFLOW, api._wf(str(history[0]["folder"]), name)):  # noqa: SLF001
        return None
    newest = await api.deployments.get(int(history[0]["id"]))
    title = library.title_of(str(newest["definition"])) if newest else None
    return {"name": name, "title": title or name}


async def _shown(
    api: FlowApi, call: Call, row: Mapping[str, Any], *, inbox: bool, names: Mapping[str, str]
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": int(row["id"]),
        "title": row["title"],
        "description": row["description"],
        "app_ref": row["app_ref"],
        "origin": row["origin"],
        "state": row["state"],
        "reason": row["reason"],
        "workflow": await _workflow(api, call, row["workflow"]),
        "created_at": _when(row["created_at"]),
        "decided_at": _when(row["decided_at"]),
    }
    if inbox:
        # Who asked and who decided, by the display name of the directory
        # (never a mail address); the requester's own view leaves both out.
        out["requested_by"] = row["requested_by"]
        out["requested_by_name"] = names.get(str(row["requested_by"]), "")
        out["decided_by_name"] = names.get(str(row["decided_by"] or ""), "")
    return out


async def _names(api: FlowApi, rows: list[Any]) -> dict[str, str]:
    persons = {str(r["requested_by"]) for r in rows} | {str(r["decided_by"] or "") for r in rows}
    return await api._display_names(persons - {""})  # noqa: SLF001


async def submit_workflow_request(api: FlowApi, call: Call) -> tuple[int, Any]:
    person = _person(call)
    submission(call.body)  # refused here before a command is sent
    # The origin a module of the platform names ("Studio / <App>"), as a run
    # keeps it (FL-22); a label from anyone else is not taken.
    label = relay_routes.origin_label(call.headers.get(relay_routes.ORIGIN_HEADER))
    origin = label if label is not None and call.principal.azp in relay_routes.clients() else None
    args = {"request": dict(call.body), "person": person, "origin": origin}
    return 201, await api.control.send("submit_workflow_request", args, call.command)


async def list_my_workflow_requests(api: FlowApi, call: Call) -> tuple[int, Any]:
    if call.query:
        raise ApiError("FLOW-API-INVALID-REQUEST", f"unknown fields {sorted(call.query)}")
    person = _person(call)
    rows = await api.access.pool.fetch(
        f"SELECT {_COLUMNS} FROM flow_api.workflow_requests"  # noqa: S608 - fixed columns
        " WHERE requested_by = $1 ORDER BY id DESC LIMIT $2",
        person,
        LIST_MAX,
    )
    return 200, {
        "requests": [await _shown(api, call, r, inbox=False, names={}) for r in rows],
        "open_max": OPEN_MAX,
    }


def _states(query: Mapping[str, str]) -> list[str]:
    unknown = sorted(set(query) - {"state"})
    if unknown:
        raise ApiError("FLOW-API-INVALID-REQUEST", f"unknown fields {unknown}")
    raw = query.get("state", "undecided")
    if raw == "undecided":
        return list(UNDECIDED)
    if raw == "all":
        return list(STATES)
    if raw not in STATES:
        raise ApiError("FLOW-API-INVALID-REQUEST", "state is undecided, all or a state")
    return [raw]


async def list_workflow_requests(api: FlowApi, call: Call) -> tuple[int, Any]:
    _decider(call)
    states = _states(call.query)
    rows = await api.access.pool.fetch(
        f"SELECT {_COLUMNS} FROM flow_api.workflow_requests"  # noqa: S608 - fixed columns
        " WHERE state = ANY($1::text[]) ORDER BY id DESC LIMIT $2",
        states,
        LIST_MAX,
    )
    names = await _names(api, rows)
    counted = await api.access.pool.fetchval(
        "SELECT count(*) FROM flow_api.workflow_requests WHERE state = 'open'"
    )
    return 200, {
        "requests": [await _shown(api, call, r, inbox=True, names=names) for r in rows],
        "open": int(counted),
    }


async def get_workflow_request(api: FlowApi, call: Call) -> tuple[int, Any]:
    request_id = _request_id(call)
    row = await api.access.pool.fetchrow(
        f"SELECT {_COLUMNS} FROM flow_api.workflow_requests WHERE id = $1",  # noqa: S608
        request_id,
    )
    # Through the relay a module asks for the person's own request only; the
    # inbox is Flow's console (ADR 0235), whoever the person is.
    inbox = is_decider(call) and call.principal.azp not in relay_routes.clients()
    own = row is not None and row["requested_by"] == call.principal.person_id
    if row is None or not (inbox or own):
        raise ApiError("FLOW-API-NOT-FOUND", f"request {request_id}")
    names = await _names(api, [row]) if inbox else {}
    return 200, await _shown(api, call, row, inbox=inbox, names=names)


async def decide_workflow_request(api: FlowApi, call: Call) -> tuple[int, Any]:
    _decider(call)
    request_id = _request_id(call)
    chosen = decision(call.body)
    if chosen["workflow"] is not None:
        # Only a workflow the decider may see can be linked; any other is unknown.
        history = await api.deployments.history(chosen["workflow"])
        if not history:
            raise ApiError("FLOW-API-NOT-FOUND", f"workflow {chosen['workflow']}")
        folder = str(history[0]["folder"])
        call.guard.visible(Action.VIEW_WORKFLOW, api._wf(folder, chosen["workflow"]))  # noqa: SLF001
    args = {"request": request_id, "decision": dict(call.body), "actor": api._actor(call)}  # noqa: SLF001
    return 200, await api.control.send("decide_workflow_request", args, call.command)


_TEXT = {"type": "string"}

# Keyword arguments of the operations (``papaia_flow_services.api.Op``).
OPERATIONS: tuple[dict[str, Any], ...] = (
    {
        "method": "POST",
        "path": "/workflow-requests",
        "name": "submit_workflow_request",
        "resource": "workflows",
        "summary": "Ask for a workflow: title, description and the Studio app it concerns;"
        " the requester is the person of the token",
        "writes": True,
        "body": {
            "type": "object",
            "required": ["title"],
            "properties": {
                "title": {"type": "string", "maxLength": TITLE_MAX},
                "description": {"type": "string", "maxLength": DESCRIPTION_MAX},
                "app_ref": _TEXT,
            },
            "additionalProperties": False,
        },
        "status": 201,
    },
    {
        "method": "GET",
        "path": "/me/workflow-requests",
        "name": "list_my_workflow_requests",
        "resource": "workflows",
        "summary": "The caller's own requests for workflows with state and reason",
    },
    {
        "method": "GET",
        "path": "/workflow-requests",
        "name": "list_workflow_requests",
        "resource": "workflows",
        "summary": "Requests for workflows for the people who build them (flow-author,"
        " flow-deployer, flow-admin); state undecided (default), all or one state",
        "query": ("state",),
    },
    {
        "method": "GET",
        "path": "/workflow-requests/{request}",
        "name": "get_workflow_request",
        "resource": "workflows",
        "summary": "One request: for the people who build workflows, or the requester's own",
    },
    {
        "method": "POST",
        "path": "/workflow-requests/{request}/decision",
        "name": "decide_workflow_request",
        "resource": "workflows",
        "summary": "Accept a request, decline it with a reason, or link the workflow that"
        " answers it",
        "writes": True,
        "body": {
            "type": "object",
            "required": ["decision"],
            "properties": {
                "decision": {"enum": list(DECISIONS)},
                "reason": {"type": "string", "maxLength": REASON_MAX},
                "workflow": _TEXT,
            },
            "additionalProperties": False,
        },
    },
)

Handler = Callable[["FlowApi", "Call"], Awaitable[tuple[int, Any]]]

HANDLERS: dict[str, Handler] = {
    "submit_workflow_request": submit_workflow_request,
    "list_my_workflow_requests": list_my_workflow_requests,
    "list_workflow_requests": list_workflow_requests,
    "get_workflow_request": get_workflow_request,
    "decide_workflow_request": decide_workflow_request,
}
