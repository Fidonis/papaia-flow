"""Links of add-ons and the catalogue of usable types in the API and as
commands of flow-control (ADR 0115).

flow-api reads links, their quarantine and the catalogue with its own role;
every decision, suspension, secret and replay request is a command to
flow-control (ADR 0044). The handlers here take the API object and the call
of :mod:`papaia_flow_services.api`, which registers them.
"""

from __future__ import annotations

import base64
import json
import re
from collections.abc import Awaitable, Callable
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from papaia_flow_access.matrix import Action
from papaia_flow_access.model import RealmRole
from papaia_flow_contract import link
from papaia_flow_contract.tls import Peer
from papaia_flow_services import block_catalogue, links
from papaia_flow_services.guard import workflow_target
from papaia_flow_services.problems import ApiError

Handler = Callable[[dict[str, Any]], Awaitable[Any]]
DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
DECISION_FIELDS = frozenset({"decision", "reason", "declaration_digest", "functions"})
# At most this many functions in one release (a declaration names fewer).
FUNCTIONS_MAX = 64


def _text(body: dict[str, Any], name: str) -> str:
    value = body.get(name)
    if not isinstance(value, str) or not value:
        raise ApiError("FLOW-API-INVALID-REQUEST", f"{name} must be a string")
    return value


def _digest(body: dict[str, Any]) -> str:
    value = _text(body, "declaration_digest")
    if not DIGEST.match(value):
        raise ApiError("FLOW-API-INVALID-REQUEST", "declaration_digest must be a sha256 digest")
    return value


def _functions(body: dict[str, Any]) -> list[str] | None:
    """The functions a release names (ADR 0174): absent, or a list of one to
    FUNCTIONS_MAX distinct names of entries; only with an approval."""
    if "functions" not in body:
        return None
    value = body["functions"]
    if not isinstance(value, list) or not 1 <= len(value) <= FUNCTIONS_MAX:
        raise ApiError(
            "FLOW-API-INVALID-REQUEST", f"functions is a list of 1 to {FUNCTIONS_MAX} names"
        )
    for name in value:
        if (
            not isinstance(name, str)
            or len(name) > link.ENTRY_NAME_MAX
            or not link.ENTRY_NAME.fullmatch(name)
        ):
            raise ApiError("FLOW-API-INVALID-REQUEST", "functions names entries of the link")
    if len(set(value)) != len(value):
        raise ApiError("FLOW-API-INVALID-REQUEST", "functions names each entry once")
    if body.get("decision") != "approve":
        raise ApiError("FLOW-API-INVALID-REQUEST", "only an approval names functions")
    return sorted(value)


async def _known(api: Any, addon: str) -> dict[str, Any]:
    found = await links.show(api.access.pool, addon)
    if found is None:
        raise ApiError("FLOW-API-NOT-FOUND", addon)
    return found


async def registry(api: Any, base: Any) -> Any:
    """The planning registry with the links of this installation."""
    return await links.enrich(api.access.pool, base)


async def list_links(api: Any, _call: Any) -> tuple[int, Any]:
    return 200, {"links": await links.listing(api.access.pool)}


async def get_link(api: Any, call: Any) -> tuple[int, Any]:
    return 200, await _known(api, call.params["addon"])


async def catalogue(api: Any, call: Any) -> tuple[int, Any]:
    rows = await api.access.pool.fetch(
        "SELECT provider, addon, state, declaration, declaration_digest, approved_declaration,"
        " approved_digest, proposed_by, source_unsound FROM flow_api.links"
    )
    providers = [
        {**p, "manifest": (await api.catalog.provider(p["name"]))["manifest"]}
        for p in await api.catalog.providers()
    ]
    # Actions the catalog declares differently than approved are not offered.
    found = [
        {
            "provider": r["provider"],
            "addon": r["addon"],
            "state": r["state"],
            "approved_declaration": r["approved_declaration"],
            "held": links.held(r),
        }
        for r in rows
    ]
    listed = block_catalogue.entries(providers, found, model_gateway=api.environment.model_gateway)
    # The model aliases of the installation are for who builds workflows.
    if _builds(call):
        listed = block_catalogue.with_models(listed, list(api.environment.model_routes.routes))
    # Per person: blocks of an integration without a usable connection are
    # locked with their reason (FLO-04-A4); the right of use is read from
    # the store on this request.
    through: dict[str, set[str]] = {}
    for binding in api.environment.connections.values():
        if binding.provider:
            through.setdefault(binding.provider, set()).add(binding.name)
    anywhere = workflow_target("/", api.environment.name)

    def usable(connection: str) -> bool:
        return connection in call.guard.principal.use_rights or call.guard.allows(
            Action.USE_CONNECTION, anywhere.replace(connection=connection)
        )

    return 200, {"entries": block_catalogue.for_person(listed, through, usable)}


# Realm roles that build workflows in the editor.
BUILDERS = frozenset({RealmRole.AUTHOR.value, RealmRole.ADMIN.value})


def _builds(call: Any) -> bool:
    """Whether the caller may build workflows: an author or an administrator
    of the realm, not acting as a deputy or a check identity."""
    who = call.guard.principal
    return bool(BUILDERS & set(who.roles)) and not who.deputy_for and not who.check


async def decide_link(api: Any, call: Any) -> tuple[int, Any]:
    addon = call.params["addon"]
    await _known(api, addon)
    unknown = sorted(set(call.body) - DECISION_FIELDS)
    if unknown:
        raise ApiError("FLOW-API-INVALID-REQUEST", f"unknown field {unknown[0][:64]}")
    decision = _text(call.body, "decision")
    if decision not in ("approve", "reject"):
        raise ApiError("FLOW-API-INVALID-REQUEST", "decision is approve or reject")
    functions = _functions(call.body)
    args: dict[str, Any] = {
        "addon": addon,
        "decision": decision,
        "reason": _text(call.body, "reason"),
        # The declaration the person read (``decision_digest`` of the link).
        "declaration_digest": _digest(call.body),
        "actor": api._actor(call),  # noqa: SLF001 - the API's own actor rule
    }
    if functions is not None:
        args["functions"] = functions
    return 200, await api.control.send("decide_link", args, call.command)


async def approve_link_at_install(api: Any, call: Any) -> tuple[int, Any]:
    """The installer of the platform, with the token of the administrator
    who installs the add-on (ADR 0122)."""
    addon = call.params["addon"]
    await _known(api, addon)
    reason = call.body.get("reason")
    args = {
        "addon": addon,
        # The declaration and the version the administrator was shown.
        "declaration_digest": _digest(call.body),
        "addon_version": _text(call.body, "addon_version"),
        "reason": reason if isinstance(reason, str) else "",
        "actor": api._actor(call),  # noqa: SLF001 - the API's own actor rule
    }
    return 200, await api.control.send("approve_link_at_install", args, call.command)


async def suspend_link(api: Any, call: Any) -> tuple[int, Any]:
    addon = call.params["addon"]
    await _known(api, addon)
    args = {"addon": addon, "reason": _text(call.body, "reason"), "actor": api._actor(call)}  # noqa: SLF001
    return 200, await api.control.send("suspend_link", args, call.command)


async def set_link_secret(api: Any, call: Any) -> tuple[int, Any]:
    addon = call.params["addon"]
    await _known(api, addon)
    args = {"addon": addon, "value": _text(call.body, "value"), "actor": api._actor(call)}  # noqa: SLF001
    return 200, await api.control.send("set_link_secret", args, call.command)


async def list_link_events(api: Any, call: Any) -> tuple[int, Any]:
    addon = call.params["addon"]
    await _known(api, addon)
    return 200, {"events": await links.quarantine(api.access.pool, addon)}


async def replay_link_event(api: Any, call: Any) -> tuple[int, Any]:
    addon = call.params["addon"]
    await _known(api, addon)
    try:
        event = int(call.params["event"])
    except ValueError as exc:
        raise ApiError("FLOW-API-INVALID-REQUEST", "event must be an integer") from exc
    args = {"addon": addon, "event": event, "actor": api._actor(call)}  # noqa: SLF001
    return 200, await api.control.send("replay_link_event", args, call.command)


async def discard_link_event(api: Any, call: Any) -> tuple[int, Any]:
    addon = call.params["addon"]
    await _known(api, addon)
    try:
        event = int(call.params["event"])
    except ValueError as exc:
        raise ApiError("FLOW-API-INVALID-REQUEST", "event must be an integer") from exc
    args = {"addon": addon, "event": event, "actor": api._actor(call)}  # noqa: SLF001
    return 200, await api.control.send("discard_link_event", args, call.command)


def _named(value: Any) -> list[str] | None:
    """The functions of a command as flow-api sent them; anything else is
    a request flow-control refuses."""
    if value is None:
        return None
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ApiError("FLOW-API-INVALID-REQUEST", "functions is a list of names")
    return [str(v) for v in value]


def commands(registry_: links.Links, released: Callable[[], Awaitable[Any]]) -> dict[str, Handler]:
    """The commands of flow-control. ``released`` lets runs that halted
    before a capability of a link be checked again at their next claim."""

    def refuse(exc: links.LinkError) -> ApiError:
        return ApiError(links.ERROR_CODES[exc.reason], exc.detail)

    async def decide(args: dict[str, Any]) -> Any:
        try:
            answer = await registry_.decide(
                str(args["addon"]),
                approve=args["decision"] == "approve",
                actor=str(args.get("actor", "")),
                reason=str(args.get("reason", "")),
                digest=str(args.get("declaration_digest", "")),
                functions=_named(args.get("functions")),
            )
        except links.LinkError as exc:
            raise refuse(exc) from exc
        await released()
        return answer

    async def at_install(args: dict[str, Any]) -> Any:
        try:
            answer = await registry_.approve_at_install(
                str(args["addon"]),
                actor=str(args.get("actor", "")),
                digest=str(args.get("declaration_digest", "")),
                version=str(args.get("addon_version", "")),
                reason=str(args.get("reason", "")),
            )
        except links.LinkError as exc:
            raise refuse(exc) from exc
        if answer["approved_at_install"]:
            await released()
        return answer

    async def suspend(args: dict[str, Any]) -> Any:
        try:
            return await registry_.suspend(
                str(args["addon"]),
                actor=str(args.get("actor", "")),
                reason=str(args.get("reason", "")),
            )
        except links.LinkError as exc:
            raise refuse(exc) from exc

    async def set_secret(args: dict[str, Any]) -> Any:
        try:
            return await registry_.set_secret(
                str(args["addon"]), str(args["value"]), actor=str(args.get("actor", ""))
            )
        except links.LinkError as exc:
            raise refuse(exc) from exc

    async def replay(args: dict[str, Any]) -> Any:
        try:
            return await registry_.request_replay(
                str(args["addon"]), int(args["event"]), actor=str(args.get("actor", ""))
            )
        except links.LinkError as exc:
            raise refuse(exc) from exc

    async def discard(args: dict[str, Any]) -> Any:
        try:
            return await registry_.discard(
                str(args["addon"]), int(args["event"]), actor=str(args.get("actor", ""))
            )
        except links.LinkError as exc:
            raise refuse(exc) from exc

    return {
        "discard_link_event": discard,
        "decide_link": decide,
        "approve_link_at_install": at_install,
        "suspend_link": suspend,
        "set_link_secret": set_secret,
        "replay_link_event": replay,
    }


# Where flow-control answers flow-ingress with the signing secrets of a link.
LINK_SECRETS_PATH = "/control/v1/link-secrets"
SECRETS_MAX_BYTES = 1024


def secrets_endpoint(registry_: links.Links) -> Callable[[Any], Awaitable[Any]]:
    """The signing secrets of a link for the receiver in flow-ingress: only
    the service client certificate ``service/ingress``. Unknown add-ons and
    links without a secret answer alike."""

    async def endpoint(request: Request) -> Response:
        peer = request.scope.get("state", {}).get("peer")
        if not isinstance(peer, Peer) or peer.kind != "service" or peer.id != "ingress":
            return JSONResponse({"reason": "wrong_identity"}, status_code=403)
        raw = await request.body()
        try:
            body = json.loads(raw) if len(raw) <= SECRETS_MAX_BYTES else None
        except ValueError:
            body = None
        if not isinstance(body, dict) or not isinstance(body.get("addon"), str):
            return JSONResponse({"reason": "invalid_request"}, status_code=400)
        secrets = await registry_.signing_secrets(body["addon"])
        return JSONResponse(
            {"secrets": [base64.b64encode(s).decode() for s in secrets]},
            headers={"cache-control": "no-store"},
        )

    return endpoint
