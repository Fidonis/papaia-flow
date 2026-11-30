"""The grant page reached through flow-api (FL-15, FL-22; FLO-29, PLT-58;
ADR 0139, ADR 0172).

The ingress of both deliveries reaches flow-api only: the core's proxy its
way in (``FLOW_API_EDGE_PORT``), the edge of the standalone delivery its main
listener. The grant page and its callback are served by flow-control, the
holder of the delegation key, on ``FLOW_DELEGATION_PORT``. With
``FLOW_DELEGATION_UPSTREAM`` (``https://flow-control:<port>``) flow-api passes
exactly the two paths of the page there and nothing else:

* ``GET``/``POST /delegation`` and ``GET /auth/delegation/callback``; any
  other method is ``405`` here;
* a query of at most :data:`QUERY_MAX` and a body of at most
  :data:`BODY_MAX` bytes (the bound of the page itself), refused unread
  above it;
* only the named request headers (:data:`REQUEST_HEADERS`) go there: no
  bearer token, no forwarded address; only the named answer headers
  (:data:`ANSWER_HEADERS`) come back, every ``Set-Cookie`` among them;
* a redirect of the holder is handed to the browser, never followed here.

flow-api sees the code of the identity provider and the sealed cookie of the
pending grant, never the offline token: the holder redeems the code with its
own key and the verifier only it can open. TLS to the holder is verified
with the issuer of flow-control's certificate (``FLOW_SERVICE_CA``).
"""

from __future__ import annotations

import json
import urllib.parse
from collections.abc import Awaitable, Callable, Mapping, MutableMapping
from typing import Any

import httpx

from papaia_flow_services.delegation_page import BODY_MAX, CALLBACK_PATH, PATH

__all__ = [
    "BODY_MAX",
    "PATHS",
    "QUERY_MAX",
    "REFUSED",
    "UNAVAILABLE",
    "UPSTREAM_ENV",
    "DelegationForward",
    "upstream_from",
]

UPSTREAM_ENV = "FLOW_DELEGATION_UPSTREAM"
PATHS = frozenset({PATH, CALLBACK_PATH})
METHODS: Mapping[str, tuple[str, ...]] = {PATH: ("GET", "POST"), CALLBACK_PATH: ("GET",)}
# The answer of the IdP: a code of up to 4 KiB, state, iss and a bounded description.
QUERY_MAX = 8192
ANSWER_MAX = 256 * 1024
TIMEOUT_S = 15.0
REFUSED = "FLOW-DELEGATION-PAGE-REFUSED"
UNAVAILABLE = "FLOW-DELEGATION-PAGE-UNAVAILABLE"
REQUEST_HEADERS = frozenset(
    {
        b"accept-language",
        b"content-type",
        b"cookie",
        b"origin",
        b"sec-fetch-site",
        b"x-papaia-correlation-id",
    }
)
ANSWER_HEADERS = frozenset(
    {
        "cache-control",
        "content-security-policy",
        "content-type",
        "location",
        "referrer-policy",
        "set-cookie",
        "vary",
        "x-frame-options",
    }
)
_MAX_PORT = 65535

Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]
App = Callable[[Scope, Receive, Send], Awaitable[None]]


def upstream_from(env: Mapping[str, str]) -> str | None:
    """``https://<host>:<port>`` of the holder's listener, ``None`` when unset.
    Anything else stops the start (ValueError), never corrected."""
    text = env.get(UPSTREAM_ENV, "").strip()
    if not text:
        return None
    wrong = ValueError(f"{UPSTREAM_ENV} must be https://<host>:<port>, not {text!r}")
    try:
        parts = urllib.parse.urlsplit(text)
        port = parts.port
    except ValueError as exc:
        raise wrong from exc
    if (
        parts.scheme != "https"
        or not parts.hostname
        or parts.username is not None
        or port is None
        or not 1 <= port <= _MAX_PORT
        or parts.path not in ("", "/")
        or parts.query
        or parts.fragment
    ):
        raise wrong
    return f"https://{parts.hostname}:{port}"


def _problem(code: str, status: int, detail: str) -> bytes:
    return json.dumps(
        {"type": f"urn:papaia:flow:error:{code}", "status": status, "code": code, "detail": detail}
    ).encode()


async def _answer(send: Send, status: int, body: bytes, *extra: tuple[bytes, bytes]) -> None:
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/problem+json"),
                (b"content-length", str(len(body)).encode()),
                (b"cache-control", b"no-store"),
                *extra,
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


class _TooLargeError(Exception):
    pass


async def _body(receive: Receive) -> bytes:
    """The request body, refused once it passes :data:`BODY_MAX`."""
    body = b""
    while True:
        message = await receive()
        if message["type"] == "http.disconnect":
            return body
        body += bytes(message.get("body", b""))
        if len(body) > BODY_MAX:
            raise _TooLargeError
        if not message.get("more_body", False):
            return body


class DelegationForward:
    """ASGI wrapper: the two paths of the grant page go to the holder, every
    other request to ``app``."""

    def __init__(self, app: App, upstream: str, http: httpx.AsyncClient) -> None:
        self.app = app
        self.upstream = upstream.rstrip("/")
        self.http = http

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        path = str(scope.get("path", ""))
        if scope.get("type") != "http" or path not in PATHS:
            await self.app(scope, receive, send)
            return
        method = str(scope.get("method", ""))
        allowed = METHODS[path]
        if method not in allowed:
            body = _problem(REFUSED, 405, "the grant page takes GET and POST only")
            await _answer(send, 405, body, (b"allow", ", ".join(allowed).encode()))
            return
        query = bytes(scope.get("query_string", b""))
        if len(query) > QUERY_MAX:
            await _answer(send, 414, _problem(REFUSED, 414, "the address is too long"))
            return
        try:
            content = await _body(receive) if method == "POST" else b""
        except _TooLargeError:
            await _answer(send, 413, _problem(REFUSED, 413, "the form is too large"))
            return
        headers = [
            (bytes(name).lower(), bytes(value))
            for name, value in scope.get("headers") or []
            if bytes(name).lower() in REQUEST_HEADERS
        ]
        try:
            reply = await self.http.request(
                method,
                httpx.URL(self.upstream + path, query=query),
                headers=headers,
                content=content,
                timeout=TIMEOUT_S,
                follow_redirects=False,
            )
        except httpx.HTTPError:
            body = _problem(UNAVAILABLE, 502, "the grant page does not answer")
            await _answer(send, 502, body)
            return
        if len(reply.content) > ANSWER_MAX:
            body = _problem(UNAVAILABLE, 502, "the grant page answered out of bounds")
            await _answer(send, 502, body)
            return
        kept = [
            (name.encode("latin-1"), value.encode("latin-1"))
            for name, value in reply.headers.multi_items()
            if name.lower() in ANSWER_HEADERS
        ]
        await send(
            {
                "type": "http.response.start",
                "status": reply.status_code,
                "headers": [*kept, (b"content-length", str(len(reply.content)).encode())],
            }
        )
        await send({"type": "http.response.body", "body": reply.content})
