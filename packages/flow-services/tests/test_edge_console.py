"""The console on the way in from the core's proxy (FLO-01, ADR 0147, ADR 0149).

With the console turned on (``FLOW_CONSOLE_CLIENT_KEY``), the listener of
``FLOW_API_EDGE_PORT`` also passes the console: its pages under ``/`` (the
kit's files under ``/_kit/`` among them), the sign-in under ``/auth/`` and the
bundle under ``/assets/``. Probes, metrics and every other ``/.well-known/``
address still end at the edge. ``/auth/`` is limited per client address, as
ADR 0147 asks of the reverse proxy: the core's proxy cannot be told a limit,
so the way in of flow-api holds it.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import MutableMapping
from typing import Any

import httpx
import pytest
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import PlainTextResponse
from starlette.routing import Route

from papaia_flow_services import edge

BURST = edge.AUTH_BURST


def _inner() -> Starlette:
    async def echo(request: Request) -> PlainTextResponse:
        return PlainTextResponse(f"inner {request.url.path}")

    return Starlette(routes=[Route("/{path:path}", echo, methods=["GET", "POST"])])


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _calls(
    app: edge.EdgeFilter, paths: list[str], *, forwarded: str | None = None
) -> list[httpx.Response]:
    async def run() -> list[httpx.Response]:
        transport = httpx.ASGITransport(app=app, client=("10.0.0.9", 50000))
        headers = {"x-forwarded-for": forwarded} if forwarded is not None else {}
        async with httpx.AsyncClient(transport=transport, base_url="http://flow-api") as client:
            return [await client.get(p, headers=headers) for p in paths]

    return asyncio.run(run())


def _raw(app: edge.EdgeFilter, path: str) -> tuple[int, dict[str, Any]]:
    """Status and body for ``path`` as the server hands it on, without the
    normalising of a client (dot segments and double slashes stay)."""
    sent: list[MutableMapping[str, Any]] = []

    async def receive() -> MutableMapping[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: MutableMapping[str, Any]) -> None:
        sent.append(message)

    scope = {
        "type": "http",
        "method": "GET",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "headers": [],
        "client": ("10.0.0.9", 50000),
    }
    asyncio.run(app(scope, receive, send))
    return int(sent[0]["status"]), json.loads(sent[1]["body"])


def _console(clock: Clock | None = None) -> edge.EdgeFilter:
    return edge.EdgeFilter(_inner(), console=True, clock=clock or Clock())


CONSOLE_PATHS = [
    "/",
    "/workflows",
    "/tasks/7f0c",
    "/runs/0b5d/steps",
    "/help",
    "/admin/settings",
    "/auth/login",
    "/auth/callback",
    "/auth/session",
    "/assets/index-3f9a.js",
    "/assets/index-3f9a.css",
    "/_kit/0.4.1/kit.css",
    "/_kit/signed-out",
]


@pytest.mark.parametrize("path", CONSOLE_PATHS)
def test_the_console_passes_when_it_is_turned_on(path: str) -> None:
    (answer,) = _calls(_console(), [path])
    assert answer.status_code == 200  # noqa: PLR2004
    assert answer.text == f"inner {path}"


@pytest.mark.parametrize("path", CONSOLE_PATHS)
def test_without_the_console_its_paths_end_at_the_edge(path: str) -> None:
    (answer,) = _calls(edge.EdgeFilter(_inner()), [path])
    assert answer.status_code == 404  # noqa: PLR2004
    assert answer.json()["code"] == edge.NOT_SERVED


@pytest.mark.parametrize(
    "path",
    [
        "/readyz",
        "/metrics",
        "/.well-known/openid-configuration",
        "/.well-known/",
        "//workflows",
        "/workflows//x",
        "/auth/../healthz",
        "/assets/./index.js",
        "/runs/..",
    ],
)
def test_readiness_metrics_and_odd_paths_still_end_at_the_edge(path: str) -> None:
    assert not edge.served(path, console=True)
    status, body = _raw(_console(), path)
    assert status == 404  # noqa: PLR2004
    assert body["code"] == edge.NOT_SERVED


@pytest.mark.parametrize(
    "path", ["/api/v1/runs", "/mcp/use", "/.well-known/security.txt", "/healthz"]
)
def test_api_mcp_and_security_txt_pass_with_the_console(path: str) -> None:
    assert edge.served(path, console=True)
    assert edge.served(path)


def test_auth_is_limited_per_client_address() -> None:
    clock = Clock()
    app = _console(clock)
    answers = _calls(app, ["/auth/login"] * (BURST + 1), forwarded="203.0.113.7")
    assert [a.status_code for a in answers[:BURST]] == [200] * BURST
    refused = answers[BURST]
    assert refused.status_code == 429  # noqa: PLR2004
    assert refused.json()["code"] == "FLOW-API-RATE-LIMITED"
    assert refused.headers["content-type"] == "application/problem+json"
    assert int(refused.headers["retry-after"]) >= 1
    # Another address has its own bucket.
    (other,) = _calls(app, ["/auth/login"], forwarded="203.0.113.8")
    assert other.status_code == 200  # noqa: PLR2004
    # The bucket fills again with the rate.
    clock.now += 1.0
    again = _calls(app, ["/auth/login"] * edge.AUTH_RATE_PER_S, forwarded="203.0.113.7")
    assert [a.status_code for a in again] == [200] * edge.AUTH_RATE_PER_S


def test_only_auth_is_limited() -> None:
    app = _console()
    paths = ["/assets/index-3f9a.js", "/", "/api/v1/runs"] * BURST
    answers = _calls(app, paths, forwarded="203.0.113.7")
    assert {a.status_code for a in answers} == {200}


def test_the_address_is_the_last_one_the_proxy_added() -> None:
    # The core's proxy appends the address it saw; earlier entries come from
    # the caller and are not trusted.
    app = _console()
    first = _calls(app, ["/auth/login"] * (BURST + 1), forwarded="198.51.100.1, 203.0.113.7")
    assert first[BURST].status_code == 429  # noqa: PLR2004
    # A changed first entry does not open a new bucket.
    (spoofed,) = _calls(app, ["/auth/login"], forwarded="198.51.100.2, 203.0.113.7")
    assert spoofed.status_code == 429  # noqa: PLR2004


def test_without_a_forwarded_address_the_peer_counts() -> None:
    app = _console()
    answers = _calls(app, ["/auth/login"] * (BURST + 1))
    assert answers[BURST].status_code == 429  # noqa: PLR2004


def test_the_limiter_keeps_a_bounded_number_of_addresses() -> None:
    clock = Clock()
    limiter = edge.AuthLimiter(clock=clock, max_clients=3)
    for address in ("a", "b", "c", "d"):
        assert limiter.take(address) is None
    assert len(limiter) == 3  # noqa: PLR2004
    # The oldest gave way and starts with a full bucket again.
    assert limiter.take("a") is None


def test_the_console_is_on_with_its_client_key_only() -> None:
    assert edge.console_on({"FLOW_CONSOLE_CLIENT_KEY": "/run/flow/flow-console.pem"})
    assert not edge.console_on({"FLOW_CONSOLE_CLIENT_KEY": " "})
    assert not edge.console_on({})


def test_of_several_forwarded_headers_the_last_one_counts() -> None:
    scope = {
        "headers": [
            (b"x-forwarded-for", b"198.51.100.9"),
            (b"X-Forwarded-For", b"198.51.100.1, 203.0.113.7 "),
        ],
        "client": ("10.0.0.9", 50000),
    }
    assert edge.client_address(scope) == "203.0.113.7"
    assert edge.client_address({"headers": [(b"x-forwarded-for", b" ")], "client": None}) == "-"
    assert edge.client_address({"headers": [], "client": ("10.0.0.9", 1)}) == "10.0.0.9"
