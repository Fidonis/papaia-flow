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

Clear text. An action with the person's identity is never served over
``http://`` (neither its REST address nor its tool server): the token of the
person would travel readable. Under the profile ``kritis``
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
it. ``service``: the key comes from the connection of the step (a one-time
secret reference redeemed for this call, SE-93); without it nothing is
called. The decision whether a step may use a service action at all is
Flow's (release analysis and claim), not the bridge's.

Error classes (AR-57): before the call was sent nothing happened
(``retryable``); 401, 403, 404, 409 and 429 map to ``auth``, ``forbidden``,
``not_found``, ``conflict`` and ``rate_limited``; a lost answer or a 5xx of a
call that does not only read is ``unknown_outcome``.
"""

from __future__ import annotations

import json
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
from papaia_flow_providers.mcp_bridge import McpClient, McpError
from papaia_flow_providers.outbound import read_limited
from papaia_flow_sdk import ActionFailure, provider_app

ANSWER_MAX_BYTES = 1024 * 1024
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


def _check_input(action: Mapping[str, Any], data: Any) -> None:
    """The input against the declared schema; the message names the place,
    never a value."""
    problem = link.schema_problem(action["input_schema"], data)
    if problem:
        raise ActionFailure("invalid_input", problem)


def _bearer(action: Mapping[str, Any], call: Mapping[str, Any]) -> str:
    if action["identity"] == "person":
        token = str(call.get("bearer") or "")
        if not token:
            raise ActionFailure("auth", "no run token for an action with the person's identity")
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
        raise ActionFailure(exc.error_class, exc.message) from exc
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


async def _rest(
    http: httpx.AsyncClient,
    action: Mapping[str, Any],
    data: Any,
    bearer: str,
    call: Mapping[str, Any],
) -> Any:
    method = str(action["method"])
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
    try:
        # The address is the declared one, whatever the input holds.
        status, content, encoding = await _answer(
            http,
            method,
            str(action["base_url"]) + str(action["path"]),
            request | {"headers": headers},
        )
    except httpx.ConnectError as exc:
        if _untrusted(exc):
            raise _tls_refused(str(action["base_url"])) from exc
        raise ActionFailure("retryable", "not connected") from exc
    except httpx.HTTPError as exc:
        raise ActionFailure(lost, type(exc).__name__) from exc
    if status in _HTTP_CLASS:
        raise ActionFailure(_HTTP_CLASS[status], f"the application answered {status}")
    if status >= 500:  # noqa: PLR2004
        raise ActionFailure(lost, f"the application answered {status}")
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
) -> Starlette:
    """The bridge of the link ``addon`` for its approved ``declaration``.
    ``servers`` maps the name of each declared tool server to its address.
    ``platform`` is the client for addresses inside the installation, which
    trusts the platform CA and nothing else; None: they get no call."""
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
        if a["via"] == "tools"
        and link.is_clear_text(servers[a["server"]])
        and (every or a["identity"] == "person")
    ]
    if readable:
        raise ValueError(
            "clear text (http) is refused for the person's token"
            + (" and under the profile kritis" if every else "")
            + ": "
            + ", ".join(sorted(readable))
        )

    def client(url: str) -> httpx.AsyncClient:
        """The client for ``url``: inside the installation the one of the
        platform CA, which must exist before anything is sent."""
        if not inside(url):
            return http
        if platform is None:
            raise ActionFailure(
                "permanent",
                f"tls: no platform CA to check {_host(url)} ({PLATFORM_CA_SETTING});"
                " nothing was sent",
            )
        return platform

    def handler(action: Mapping[str, Any]) -> Any:
        async def run(data: Any, call: dict[str, Any]) -> Any:
            _check_input(action, data)
            if action["via"] == "tools":
                url = servers[action["server"]]
                through = client(url)
                return await _tool(through, url, action, data, _bearer(action, call))
            through = client(str(action["base_url"]))
            return await _rest(through, action, data, _bearer(action, call), call)

        return run

    return provider_app(
        link.manifest_of(addon, version, declaration),
        actions={name: handler(action) for name, action in declared.items()},
        redeem=redeem,
        context=context,
        context_mode=context_mode,
        forward_bearer=True,
    )
