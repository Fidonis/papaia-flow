"""The delegations ``flow.run`` of a person over the module API of the
personal area ("In meinem Namen"; ME-14, PLT-58, FLO-41; ADR 0137, ADR 0139).

Beside the settings (``/api/v1/me/settings``) the personal area finds the
delegations Flow holds for the signed-in person:

* ``GET /me/delegations``: every delegation of the caller, newest first, at
  most 100, with purpose, grant time, last use and both ends; never material.
* ``GET /me/delegations/{id}``: one of them.
* ``GET /me/owner-workflows``: the active workflows that run as the caller
  because the caller submitted their release in mode ``owner`` (ADR 0214),
  so the person sees what their delegation is used for.
* ``DELETE /me/delegations/{id}`` and ``DELETE /me/delegations/{id}/flow.run``
  (the form per purpose the personal area sends; Flow holds one purpose):
  the person revokes it. The sealed offline token is deleted, the IdP ends
  the offline session (RFC 7009), and every unfinished run acting as the
  person halts with ``identity_revoked`` before its next call. Revoking needs
  no fresh sign-in, granting does (ME-14-A5): the grant stays on the grant
  page of ADR 0139.

The person always comes from the token; the id of another person's
delegation is not found, as is an id of the wrong shape. The delegation key
and the renewal stay in flow-control (ISB-P13): flow-api asks it with a
command and never sees material. Every revocation that ends an active
delegation is one entry ``run_delegation.revoked`` of the governance chain
and so one ``papaia.audit/1`` row ``delegation_revoked`` with the
correlation id of the request; a repeat of the same ``Idempotency-Key``
answers the first answer again and writes nothing.
"""

from __future__ import annotations

import secrets
import uuid
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from papaia_flow_definition.errors import DefinitionError
from papaia_flow_definition.strict_yaml import load

from papaia_flow_services.me_settings import not_found, operation_id, person_of
from papaia_flow_services.problems import ApiError
from papaia_flow_services.run_delegation import (
    PURPOSE,
    Delegation,
    DelegationError,
    Revocation,
    RunDelegations,
)

if TYPE_CHECKING:
    from papaia_flow_services.api import Call, FlowApi

PATH = "/me/delegations"
OWNER_PATH = "/me/owner-workflows"
LISTED = "me_delegations"
ONE = "me_delegation"
REVOKE = "me_delegation_revoke"
# Reads are built on every call and never kept under a command id.
UNSTORED = frozenset({LISTED, ONE})

Command = Callable[[dict[str, Any]], Awaitable[Any]]
Handler = Callable[[Any, Any], Awaitable[tuple[int, Any]]]


def _unknown() -> ApiError:
    return not_found("unknown_item", "no such delegation of yours")


def _delegation_id(call: Call) -> str:
    """The id as Flow wrote it (a UUID); anything else is not found."""
    raw = call.params.get("delegation_id", "")
    try:
        return str(uuid.UUID(raw))
    except ValueError as exc:
        raise _unknown() from exc


def view(delegation: Delegation) -> dict[str, Any]:
    """A delegation as the person sees it: no material, no client."""
    shown = delegation.to_json()
    shown.pop("client_id", None)
    return shown


# -- flow-api -----------------------------------------------------------------------------


async def list_my_delegations(api: FlowApi, call: Call) -> tuple[int, Any]:
    person = person_of(call)
    return 200, await api.control.send(LISTED, {"person": person}, secrets.token_hex(32))


def _title(definition: str, name: str) -> str:
    try:
        meta = load(definition).data.get("metadata") or {}
    except DefinitionError:
        return name
    title = meta.get("title")
    return title if isinstance(title, str) and title else name


async def list_my_owner_workflows(api: FlowApi, call: Call) -> tuple[int, Any]:
    """The active workflows that run as the caller (ADR 0214): only those
    whose active release the caller submitted, never another person's."""
    person = person_of(call)
    rows = await api.deployments.all_active()
    owned = [
        {
            "workflow": dep["workflow"],
            "title": _title(str(dep["definition"]), str(dep["workflow"])),
            "folder": dep["folder"],
            "since": dep["created_at"],
        }
        for dep in rows
        if dep.get("run_owner") == person
    ]
    owned.sort(key=lambda w: (str(w["title"]).casefold(), str(w["workflow"])))
    return 200, {"workflows": owned}


async def get_my_delegation(api: FlowApi, call: Call) -> tuple[int, Any]:
    person = person_of(call)
    args = {"person": person, "delegation_id": _delegation_id(call)}
    return 200, await api.control.send(ONE, args, secrets.token_hex(32))


async def revoke_my_delegation(api: FlowApi, call: Call) -> tuple[int, Any]:
    """The person revokes their delegation; no fresh sign-in (ME-14-A5)."""
    person = person_of(call)
    if call.body:
        raise ApiError(
            "FLOW-API-INVALID-REQUEST",
            "a revocation takes no fields",
            contract_code="malformed_request",
        )
    delegation_id = _delegation_id(call)
    purpose = call.params.get("purpose")
    if purpose is not None and purpose != PURPOSE:
        raise _unknown()
    args = {"person": person, "delegation_id": delegation_id, "operation_id": operation_id()}
    return 200, await api.control.send(REVOKE, args, call.command)


# -- flow-control -------------------------------------------------------------------------


def commands(
    store: Callable[[], RunDelegations | None],
    revocation: Callable[[], Revocation | None],
) -> dict[str, Command]:
    """The commands of flow-control. Without a delegation key the
    installation holds no delegation: the list is empty, an id not found."""

    async def listed(args: dict[str, Any]) -> Any:
        found = store()
        rows = [] if found is None else await found.of_person(str(args["person"]))
        return {"delegations": [view(d) for d in rows]}

    async def one(args: dict[str, Any]) -> Any:
        found = store()
        delegation = (
            None
            if found is None
            else await found.one(str(args["person"]), uuid.UUID(str(args["delegation_id"])))
        )
        if delegation is None:
            raise _unknown()
        return view(delegation)

    async def revoke(args: dict[str, Any]) -> Any:
        ends = revocation()
        if ends is None:
            raise _unknown()
        try:
            ended = await ends.by_person(str(args["delegation_id"]), owner=str(args["person"]))
        except DelegationError as exc:
            raise _unknown() from exc
        return {"operation_id": str(args["operation_id"]), "delegation": view(ended)}

    return {LISTED: listed, ONE: one, REVOKE: revoke}


_PERSONAL = "the caller only; the person comes from the token (ADR 0124)"
_REVOKE = (
    "Revoke a delegation of the caller: the material is deleted, the IdP ends the"
    " offline session and the caller's unfinished runs halt with identity_revoked;"
    " no fresh sign-in"
)
OPERATIONS: tuple[dict[str, Any], ...] = (
    {
        "method": "GET",
        "path": PATH,
        "name": "list_my_delegations",
        "resource": "tasks",
        "summary": "Delegations flow.run Flow holds for the caller, newest first, at most"
        " 100, without material; " + _PERSONAL,
        "no_store": True,
    },
    {
        "method": "GET",
        "path": OWNER_PATH,
        "name": "list_my_owner_workflows",
        "resource": "tasks",
        "summary": "Active workflows that run as the caller because the caller submitted"
        " their release in mode owner (ADR 0214); " + _PERSONAL,
        "no_store": True,
    },
    {
        "method": "GET",
        "path": PATH + "/{delegation_id}",
        "name": "get_my_delegation",
        "resource": "tasks",
        "summary": "One delegation of the caller; another person's is not found",
        "no_store": True,
    },
    {
        "method": "DELETE",
        "path": PATH + "/{delegation_id}",
        "name": "revoke_my_delegation",
        "resource": "tasks",
        "summary": _REVOKE,
        "writes": True,
        "no_store": True,
    },
    {
        "method": "DELETE",
        "path": PATH + "/{delegation_id}/{purpose}",
        "name": "revoke_my_delegation_purpose",
        "resource": "tasks",
        "summary": _REVOKE + "; per purpose (Flow holds flow.run only)",
        "writes": True,
        "no_store": True,
    },
)

HANDLERS: dict[str, Handler] = {
    "list_my_delegations": list_my_delegations,
    "list_my_owner_workflows": list_my_owner_workflows,
    "get_my_delegation": get_my_delegation,
    "revoke_my_delegation": revoke_my_delegation,
    "revoke_my_delegation_purpose": revoke_my_delegation,
}
