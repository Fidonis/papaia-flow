"""Link bridge: executes the actions an add-on declares (ADR 0115).

An add-on of the platform declares actions in the ``flow:`` section of its
manifest and does not speak the provider contract. The bridge speaks it for
the add-on: one bridge per link, serving exactly the approved declaration,
in the network the operator opened for that link.

``via: tools``. The declared tool of the declared tool server is called
(the same client as the tool bridge, ADR 0075). The tool must be offered by
the server when it is called; a tool that is gone is refused before anything
is sent.

``via: rest``. Exactly the declared method, base address and path are
called. The input travels as the query of a reading method (scalar values
only) or as the JSON body; it can never change the address. A redirect is
never followed. The answer is read up to 1 MiB and no further.

REST operations of the platform catalog (ADR 0227) name their entry as
``server`` instead of a base address. The address is the one the operator
names for that server (``FLOW_LINK_SERVERS``), else the one flow-control
hands over with the call from the platform catalog (``address``); without
either nothing is sent. A segment ``{name}`` of the path is filled from the
input field of that name, percent-encoded as one segment, and the field
leaves the body: a value cannot add a segment, a query or a fragment. The
fields of ``run_fields`` (``data_class``) are written by flow-control from
the run; the input is checked against the declared schema without them.

Clear text. An action that carries the token of a run (the person's, or a
service account's with an ``audience``) is never served over ``http://``
(neither its REST address nor its tool server): the token would travel
readable. Under the profile ``kritis``
(``FLOW_SECURITY_PROFILE``) no action is; the bridge then does not start.

Trust inside the installation (ADR 0198). An ``https`` address whose host
is one service name (a TLS bridge the core runs in front of a tool server)
carries a certificate of the platform PKI: the bridge checks it against
the platform CA and nothing else
(``platform``, the client the host process builds from
``FLOW_LINK_PLATFORM_CA``). Without that client such an address gets no
call, and nothing is sent. A certificate the platform CA did not sign for the
name ends the step with ``permanent`` and a message starting ``tls:``; the
handshake fails before the request, so the token never leaves. Addresses
with a dotted name keep the public trust store.

Identity. ``person``: the bridge forwards the run's token and never stores
it. ``service`` with an ``audience`` (a REST operation of an entry that offers
service identities only, ADR 0239): the same, with the token of the run's
service account, and never a secret; the clear-text rule above holds for it.
``service`` otherwise: the key comes from the connection of the step (a one-time
secret reference redeemed for this call, SE-93); without it nothing is
called. The decision whether a step may use a service action at all is
Flow's (release analysis and claim), not the bridge's.

Files (ADR 0228). A string field declared with ``contentEncoding: base64``
also takes an artifact reference of the run; the bridge fetches the content
over ``artifacts`` and fills the field right before the call
(:mod:`papaia_flow_providers.file_fields`). A file never goes into a path or
the query of a reading method.

Error classes (AR-57): before the call was sent nothing happened
(``retryable``); 401, 403, 404, 409 and 429 map to ``auth``, ``forbidden``,
``not_found``, ``conflict`` and ``rate_limited``; a lost answer or a 5xx of a
call that does not only read is ``unknown_outcome``. 413 is refused before
the target does anything: ``permanent``, for a call with a file
``invalid_input`` (``file_too_large``).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import ssl
from collections.abc import Awaitable, Callable, Mapping
from typing import Any
from urllib.parse import urlsplit

import httpx
from starlette.applications import Starlette

from papaia_flow_contract import link
from papaia_flow_contract.context import ContextVerifier
from papaia_flow_providers.file_fields import Files, TooLargeForTarget
from papaia_flow_providers.mcp_bridge import McpClient, McpError
from papaia_flow_providers.outbound import read_limited
from papaia_flow_sdk import ActionFailure, provider_app
from papaia_flow_sdk.artifacts import Fetcher

ANSWER_MAX_BYTES = 1024 * 1024
log = logging.getLogger("flow.link-bridge")
# The correlation id in the line of a direct call is cut here.
CORRELATION_MAX = 128
QUERY_METHODS = ("GET", "DELETE")
_HTTP_CLASS = {
    401: "auth",
    403: "forbidden",
    404: "not_found",
    409: "conflict",
    429: "rate_limited",
}
_SCALARS = (str, int, float, bool)
# One service name inside the installation, as the platform PKI issues them;
# an address in any notation starts with a digit and is no such name.
_SERVICE_NAME = re.compile(r"[a-z][a-z0-9-]{0,62}")
PLATFORM_CA_SETTING = "FLOW_LINK_PLATFORM_CA"


def inside(url: str) -> bool:
    """Whether ``url`` is an ``https`` address of a service inside the
    installation: its host is one service name, no dotted name and no
    address. Its certificate comes from the platform PKI."""
    try:
        parts = urlsplit(url.strip())
        host = (parts.hostname or "").lower()
    except ValueError:
        return False
    return parts.scheme.lower() == "https" and bool(_SERVICE_NAME.fullmatch(host))


def _host(url: str) -> str:
    return (urlsplit(url).hostname or "").lower()


def _untrusted(exc: BaseException) -> bool:
    """Whether the handshake behind ``exc`` failed the certificate check."""
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        if isinstance(current, ssl.SSLCertVerificationError):
            return True
        seen.add(id(current))
        current = current.__cause__ or current.__context__
    return False


def _tls_refused(url: str) -> ActionFailure:
    return ActionFailure(
        "permanent",
        f"tls: the certificate of {_host(url)} is not one the platform CA issued for that"
        " name; nothing was sent",
    )


def _checked(action: Mapping[str, Any], data: Any) -> Files:
    """The input against the declared schema, with the files of the run it
    names; a message names the place, never a value."""
    files = Files(action["input_schema"], data)
    files.check()
    return files


def _bearer(action: Mapping[str, Any], call: Mapping[str, Any]) -> str:
    if link.carries_run_token(action):
        # The person's token, or the service account's own for an action that
        # names an audience (ADR 0239); never the secret of a connection.
        token = str(call.get("bearer") or "")
        if not token:
            raise ActionFailure("auth", "no run token for a run-token action")
        return token
    connection = call.get("connection")
    secrets = connection.get("secrets") if isinstance(connection, Mapping) else None
    name = str(action.get("secret", link.DEFAULT_SECRET))
    key = str(secrets.get(name) or "") if isinstance(secrets, Mapping) else ""
    if not key:
        raise ActionFailure("auth", f"the connection of the step holds no secret {name!r}")
    return key


async def _tool(
    http: httpx.AsyncClient, url: str, action: Mapping[str, Any], data: Any, bearer: str
) -> Any:
    client = McpClient(http, url, bearer)
    try:
        await client.open()
        offered = [t for t in await client.tools() if t.get("name") == action["tool"]]
        if len(offered) != 1:
            raise ActionFailure("forbidden", "tool_changed: not offered by the server")
        result = await client.request(
            "tools/call", {"name": action["tool"], "arguments": data}, sent_effect=True
        )
    except McpError as exc:
        if _untrusted(exc):
            raise _tls_refused(url) from exc
        raise exc.failure() from exc
    finally:
        await client.close()
    content = result.get("content", [])
    if result.get("isError"):
        texts = [c.get("text", "") for c in content if isinstance(c, dict)]
        raise ActionFailure("permanent", " ".join(texts)[:1000] or "tool error")
    output: dict[str, Any] = {"content": content}
    if "structuredContent" in result:
        output["structured"] = result["structuredContent"]
    return output


async def _answer(
    http: httpx.AsyncClient, method: str, url: str, request: dict[str, Any]
) -> tuple[int, bytes | None, str]:
    """Status, body and encoding of the answer; the body is read up to
    :data:`ANSWER_MAX_BYTES` and no further (None: it is larger)."""
    async with http.stream(method, url, follow_redirects=False, **request) as answer:
        announced = answer.headers.get("content-length", "")
        if announced.isdigit() and int(announced) > ANSWER_MAX_BYTES:
            return answer.status_code, None, ""
        try:
            content = await read_limited(answer, ANSWER_MAX_BYTES)
        except ActionFailure:
            return answer.status_code, None, ""
        return answer.status_code, content, answer.encoding or "utf-8"


def _run_fields(action: Mapping[str, Any], data: Any) -> tuple[Any, dict[str, Any]]:
    """The input without the fields Flow fills from the run, and those
    fields (ADR 0227). A field that is missing or holds no data class was
    not written by flow-control: nothing is sent."""
    fields = [str(f) for f in action.get("run_fields", ())]
    if not fields:
        return data, {}
    if not isinstance(data, Mapping):
        raise ActionFailure("invalid_input", "value: type")
    rest = dict(data)
    run = {field: rest.pop(field, None) for field in fields}
    if run.get("data_class") not in link.DATA_CLASSES:
        raise ActionFailure("permanent", "data_class: the class of the run is missing")
    return rest, run


def _rest_address(
    action: Mapping[str, Any],
    call: Mapping[str, Any],
    servers: Mapping[str, str],
    *,
    every: bool,
) -> tuple[str, bool]:
    """The base address of a REST action and whether it is the one of the
    platform catalog: the declared one, else the one the operator names for
    its server, else the one flow-control handed over from the platform
    catalog (ADR 0227). Only the last is a catalog address (ADR 0198)."""
    if action.get("base_url"):
        return str(action["base_url"]), False
    server = str(action["server"])
    named = servers.get(server)
    url = named or call.get("address")
    if not isinstance(url, str) or not url.strip():
        raise ActionFailure("permanent", f"no address for {server}; nothing was sent")
    url = url.strip().rstrip("/")
    try:
        parts = urlsplit(url)
        host = parts.hostname
    except ValueError:
        host = None
    if (
        host is None
        or parts.scheme.lower() not in ("http", "https")
        or parts.username is not None
        or parts.password is not None
        or parts.query
        or parts.fragment
    ):
        raise ActionFailure("permanent", f"the address of {server} is not usable; nothing was sent")
    if link.is_clear_text(url) and (every or link.carries_run_token(action)):
        raise ActionFailure(
            "permanent",
            f"clear text: the address of {server} is http, which never carries the token"
            " of a run"
            + (" nor anything under the profile kritis" if every else "")
            + "; nothing was sent",
        )
    return url, not named


async def _direct(  # noqa: PLR0913, PLR0917 - the parts of one call
    http: httpx.AsyncClient,
    action: Mapping[str, Any],
    body: Any,
    bearer: str,
    call: Mapping[str, Any],
    base: str,
    path: str,
) -> Any:
    """:func:`_rest` at an address of the catalog that is called without the
    proxy of the environment. The proxy wrote one line per connection; the
    bridge writes that line here: target name and port, correlation id, byte
    counts and outcome, never a token and never a body (ADR 0198,
    amendment)."""
    parts = urlsplit(base)
    stats: dict[str, Any] = {}
    outcome = "ok"
    try:
        return await _rest(http, action, body, bearer, call, base=base, path=path, stats=stats)
    except ActionFailure as exc:
        outcome = exc.error_class
        raise
    except Exception:
        outcome = "error"
        raise
    finally:
        log.info(
            json.dumps(
                {
                    "event": "link_direct",
                    "target": f"{(parts.hostname or '').lower()}:{parts.port or 443}",
                    "correlation": str(call.get("execution_id", ""))[:CORRELATION_MAX],
                    "outcome": outcome,
                    "status": stats.get("status"),
                    "sent": stats.get("sent", 0),
                    "received": stats.get("received", 0),
                },
                separators=(",", ":"),
            )
        )


def _route(action: Mapping[str, Any], data: Any, run: Mapping[str, Any]) -> tuple[str, Any]:
    """The path with its fields filled and the rest of the input together
    with the fields Flow filled from the run (ADR 0227)."""
    try:
        path, rest = link.fill_path(str(action["path"]), data)
    except ValueError as exc:
        raise ActionFailure("invalid_input", str(exc)) from exc
    return path, ({**rest, **run} if run else rest)


async def _rest(  # noqa: PLR0912, PLR0913 - one branch per answer, the parts of one call
    http: httpx.AsyncClient,
    action: Mapping[str, Any],
    data: Any,
    bearer: str,
    call: Mapping[str, Any],
    *,
    base: str | None = None,
    path: str | None = None,
    stats: dict[str, Any] | None = None,
) -> Any:
    method = str(action["method"])
    base = base if base is not None else str(action["base_url"])
    path = path if path is not None else str(action["path"])
    reads = action["effect"] == "read"
    lost = "retryable" if reads else "unknown_outcome"
    request: dict[str, Any] = {}
    if method in QUERY_METHODS:
        if not isinstance(data, Mapping) or not all(isinstance(v, _SCALARS) for v in data.values()):
            raise ActionFailure("invalid_input", "a query takes scalar values only")
        request["params"] = {str(k): v for k, v in data.items()}
    else:
        request["content"] = json.dumps(data, separators=(",", ":")).encode()
    headers = {
        "Authorization": "Bearer " + bearer,
        "Accept": "application/json",
        "Idempotency-Key": str(call.get("idempotency_key", "")),
    }
    if "content" in request:
        headers["Content-Type"] = "application/json"
        if stats is not None:
            stats["sent"] = len(request["content"])
    try:
        # The address is the declared one, whatever the input holds.
        status, content, encoding = await _answer(
            http,
            method,
            base + path,
            request | {"headers": headers},
        )
    except httpx.ConnectError as exc:
        if _untrusted(exc):
            raise _tls_refused(base) from exc
        raise ActionFailure("retryable", "not connected", nothing_sent=True) from exc
    except httpx.HTTPError as exc:
        raise ActionFailure(lost, type(exc).__name__) from exc
    if stats is not None:
        stats["status"] = status
        stats["received"] = 0 if content is None else len(content)
    if status in _HTTP_CLASS:
        raise ActionFailure(_HTTP_CLASS[status], f"the application answered {status}")
    if status >= 500:  # noqa: PLR2004
        raise ActionFailure(lost, f"the application answered {status}")
    if status == httpx.codes.REQUEST_ENTITY_TOO_LARGE:
        raise TooLargeForTarget(f"the application answered {status}")
    if status >= 300:  # noqa: PLR2004 - redirects and other client errors
        raise ActionFailure("permanent", f"the application answered {status}")
    if content is None:
        raise ActionFailure("permanent", "answer larger than the bridge takes")
    try:
        body: Any = json.loads(content) if content else None
    except ValueError:
        body = {"text": content.decode(encoding, "replace")}
    return {"status": status, "body": body}


def create_app(  # noqa: PLR0913 - the settings of one bridge
    addon: str,
    version: str,
    declaration: dict[str, Any],
    http: httpx.AsyncClient,
    *,
    servers: Mapping[str, str],
    redeem: Callable[[str], Awaitable[dict[str, str]]] | None = None,
    context: ContextVerifier | None = None,
    context_mode: str = "enforce",
    platform: httpx.AsyncClient | None = None,
    direct: httpx.AsyncClient | None = None,
    direct_peer: str = "",
    artifacts: Fetcher | None = None,
) -> Starlette:
    """The bridge of the link ``addon`` for its approved ``declaration``.
    ``servers`` maps the name of each declared tool server to its address.
    ``platform`` is the client for addresses inside the installation, which
    trusts the platform CA and nothing else; None: they get no call.
    ``direct`` is the same client without the proxy of the environment; only
    an address of the platform catalog that flow-control hands over with the
    call, whose host is exactly ``direct_peer`` (the one service of the
    add-on this bridge serves), is called with it (ADR 0198, amendment), and
    one line says so per call. Any other address, and every address while
    ``direct_peer`` is empty, keeps ``platform``.
    ``artifacts`` is the way to the files of the run (ADR 0228); None: a call
    that names one is refused."""
    errors = link.declaration_errors(declaration) or link.problems(addon, declaration)
    if errors:
        raise ValueError("invalid declaration: " + "; ".join(errors[:5]))
    declared = link.actions(declaration)
    missing = sorted({a["server"] for a in declared.values() if a["via"] == "tools"} - set(servers))
    if missing:
        raise ValueError(f"no address for the tool server {', '.join(missing)}")
    every = os.environ.get("FLOW_SECURITY_PROFILE") == "kritis"
    readable = link.clear_text(declaration, every=every) + [
        str(a["name"])
        for a in declared.values()
        if "server" in a
        and a["server"] in servers
        and link.is_clear_text(servers[a["server"]])
        and (every or link.carries_run_token(a))
    ]
    if readable:
        raise ValueError(
            "clear text (http) is refused for the token of a run"
            + (" and under the profile kritis" if every else "")
            + ": "
            + ", ".join(sorted(readable))
        )

    # Calls with files are made one at a time: each holds its content.
    turn = asyncio.Lock()

    def client(url: str, *, catalog: bool = False) -> httpx.AsyncClient:
        """The client for ``url``: inside the installation the one of the
        platform CA, which must exist before anything is sent. An address of
        the catalog is called direct when the bridge has that client."""
        if not inside(url):
            return http
        if platform is None:
            raise ActionFailure(
                "permanent",
                f"tls: no platform CA to check {_host(url)} ({PLATFORM_CA_SETTING});"
                " nothing was sent",
            )
        if catalog and direct is not None and direct_peer and _host(url) == direct_peer:
            return direct
        return platform

    def handler(action: Mapping[str, Any]) -> Any:
        async def run(data: Any, call: dict[str, Any]) -> Any:
            if action["via"] == "tools":
                files = _checked(action, data)
                url = servers[action["server"]]
                through = client(url)
                bearer = _bearer(action, call)

                async def tool(complete: Any) -> Any:
                    return await _tool(through, url, action, complete, bearer)

                return await files.send(tool, artifacts, turn, call)
            data, filled = _run_fields(action, data)
            files = _checked(action, data)
            base, from_catalog = _rest_address(action, call, servers, every=every)
            # Refuses a file in the path: the reference is no segment.
            _route(action, files.data, filled)
            if files.fields and action["method"] in QUERY_METHODS:
                raise ActionFailure(
                    "invalid_input", f"{files.fields[0].name}: a query takes no file"
                )
            through = client(base, catalog=from_catalog)
            is_direct = direct is not None and through is direct
            bearer = _bearer(action, call)

            async def rest(complete: Any) -> Any:
                path, body = _route(action, complete, filled)
                if not is_direct:
                    return await _rest(through, action, body, bearer, call, base=base, path=path)
                return await _direct(through, action, body, bearer, call, base, path)

            return await files.send(rest, artifacts, turn, call)

        return run

    return provider_app(
        link.manifest_of(addon, version, declaration),
        actions={name: handler(action) for name, action in declared.items()},
        redeem=redeem,
        context=context,
        context_mode=context_mode,
        forward_bearer=True,
    )
