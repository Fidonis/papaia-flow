"""The grant page reached through flow-api (FLO-29, PLT-58; ADR 0139, ADR 0172).

The ingress of both deliveries reaches flow-api only. flow-api passes the two
paths of the grant page, ``/delegation`` and ``/auth/delegation/callback``,
to the listener of the holder of the delegation key (flow-control) and
nothing else; only named headers go there and come back. The offline token
never passes flow-api: the holder redeems the code itself.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable

import httpx
import pytest
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import PlainTextResponse
from starlette.routing import Route

from papaia_flow_services import delegation_forward, edge

UPSTREAM = "https://flow-control:8448"


def _inner() -> Starlette:
    async def echo(request: Request) -> PlainTextResponse:
        return PlainTextResponse(f"inner {request.url.path}")

    return Starlette(routes=[Route("/{path:path}", echo, methods=["GET", "POST"])])


class Holder:
    """The listener of flow-control as an httpx transport: records what reaches it."""

    def __init__(self, answer: Callable[[httpx.Request], httpx.Response] | None = None) -> None:
        self.seen: list[httpx.Request] = []
        self.answer = answer or (lambda _r: httpx.Response(200, text="card"))

    def handler(self, request: httpx.Request) -> httpx.Response:
        request.read()
        self.seen.append(request)
        return self.answer(request)


def _call(
    holder: Holder,
    method: str,
    path: str,
    *,
    headers: dict[str, str] | None = None,
    content: bytes | None = None,
) -> httpx.Response:
    async def run() -> httpx.Response:
        async with httpx.AsyncClient(transport=httpx.MockTransport(holder.handler)) as upstream:
            app = delegation_forward.DelegationForward(_inner(), UPSTREAM, upstream)
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="https://flow.test") as c:
                return await c.request(method, path, headers=headers, content=content)

    return asyncio.run(run())


def test_the_page_goes_to_the_holder_with_its_query() -> None:
    holder = Holder()
    answer = _call(holder, "GET", "/delegation?return_to=me%3Adelegations%3A&pk_idem=a-1")
    assert answer.status_code == 200  # noqa: PLR2004
    assert answer.text == "card"
    (seen,) = holder.seen
    assert str(seen.url) == f"{UPSTREAM}/delegation?return_to=me%3Adelegations%3A&pk_idem=a-1"
    assert seen.method == "GET"


def test_the_form_and_its_headers_reach_the_holder() -> None:
    holder = Holder(
        lambda _r: httpx.Response(
            303,
            headers=[
                ("location", "https://idp.test/auth?state=s"),
                ("set-cookie", "__Host-flow-delegation=sealed; Path=/; Secure; HttpOnly"),
                ("cache-control", "no-store"),
                ("content-security-policy", "default-src 'none'; frame-ancestors 'none'"),
                ("x-frame-options", "DENY"),
                ("referrer-policy", "no-referrer"),
                ("server", "uvicorn"),
                ("x-internal", "never"),
            ],
        )
    )
    answer = _call(
        holder,
        "POST",
        "/delegation",
        headers={
            "content-type": "application/x-www-form-urlencoded",
            "origin": "https://flow.test",
            "sec-fetch-site": "same-origin",
            "accept-language": "de",
            "cookie": "a=b",
            "x-papaia-correlation-id": "0d6c1d7e-55c4-4a4e-9a52-0c4b6c1d2e3f",
            "authorization": "Bearer never-forwarded",
            "x-forwarded-for": "203.0.113.7",
        },
        content=b"action=grant&return_to=&pk_idem=",
    )
    (seen,) = holder.seen
    assert seen.content == b"action=grant&return_to=&pk_idem="
    for name in (
        "content-type",
        "origin",
        "sec-fetch-site",
        "accept-language",
        "cookie",
        "x-papaia-correlation-id",
    ):
        assert name in seen.headers
    assert "authorization" not in seen.headers
    assert "x-forwarded-for" not in seen.headers
    # The redirect is the holder's answer, never followed here.
    assert answer.status_code == 303  # noqa: PLR2004
    assert answer.headers["location"] == "https://idp.test/auth?state=s"
    assert answer.headers["set-cookie"].startswith("__Host-flow-delegation=sealed")
    assert answer.headers["x-frame-options"] == "DENY"
    assert answer.headers["content-security-policy"].startswith("default-src 'none'")
    assert "x-internal" not in answer.headers
    assert answer.headers.get("server") != "uvicorn"


def test_the_callback_goes_to_the_holder_and_every_cookie_comes_back() -> None:
    holder = Holder(
        lambda _r: httpx.Response(
            303,
            headers=[
                ("location", "https://me.test/delegations?delegation=granted"),
                ("set-cookie", "__Host-flow-delegation=; Max-Age=0; Path=/; Secure; HttpOnly"),
                ("set-cookie", "other=x; Path=/; Secure"),
            ],
        )
    )
    answer = _call(holder, "GET", "/auth/delegation/callback?state=s&code=c")
    (seen,) = holder.seen
    assert seen.url.path == "/auth/delegation/callback"
    assert seen.url.query == b"state=s&code=c"
    assert answer.status_code == 303  # noqa: PLR2004
    assert len(answer.headers.get_list("set-cookie")) == 2  # noqa: PLR2004


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", "/auth/delegation/callback"),
        ("PUT", "/delegation"),
        ("DELETE", "/delegation"),
    ],
)
def test_another_method_is_refused_here(method: str, path: str) -> None:
    holder = Holder()
    answer = _call(holder, method, path)
    assert answer.status_code == 405  # noqa: PLR2004
    assert holder.seen == []
    assert answer.headers["cache-control"] == "no-store"
    assert json.loads(answer.text)["code"] == delegation_forward.REFUSED


def test_a_body_over_the_bound_is_refused_unread() -> None:
    holder = Holder()
    body = b"action=grant&return_to=" + b"x" * delegation_forward.BODY_MAX
    answer = _call(
        holder,
        "POST",
        "/delegation",
        headers={"content-type": "application/x-www-form-urlencoded"},
        content=body,
    )
    assert answer.status_code == 413  # noqa: PLR2004
    assert holder.seen == []


def test_a_query_over_the_bound_is_refused() -> None:
    holder = Holder()
    answer = _call(holder, "GET", "/delegation?return_to=" + "x" * delegation_forward.QUERY_MAX)
    assert answer.status_code == 414  # noqa: PLR2004
    assert holder.seen == []


def test_a_holder_that_does_not_answer_is_a_bad_gateway() -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    answer = _call(Holder(down), "GET", "/delegation")
    assert answer.status_code == 502  # noqa: PLR2004
    assert answer.headers["cache-control"] == "no-store"
    assert json.loads(answer.text)["code"] == delegation_forward.UNAVAILABLE


@pytest.mark.parametrize("path", ["/", "/delegations", "/delegation/x", "/auth/callback"])
def test_every_other_path_stays_with_flow_api(path: str) -> None:
    holder = Holder()
    answer = _call(holder, "GET", path)
    assert answer.text == f"inner {path}"
    assert holder.seen == []


def test_the_upstream_is_an_https_host_and_port() -> None:
    assert delegation_forward.upstream_from({}) is None
    assert delegation_forward.upstream_from({delegation_forward.UPSTREAM_ENV: " "}) is None
    assert delegation_forward.upstream_from({delegation_forward.UPSTREAM_ENV: UPSTREAM}) == UPSTREAM


@pytest.mark.parametrize(
    "value",
    [
        "http://flow-control:8448",
        "https://flow-control",
        "https://flow-control:8448/delegation",
        "https://flow-control:8448?x=1",
        "https://user@flow-control:8448",
        "https://flow-control:0",
    ],
)
def test_a_wrong_upstream_stops_the_start(value: str) -> None:
    with pytest.raises(ValueError, match=delegation_forward.UPSTREAM_ENV):
        delegation_forward.upstream_from({delegation_forward.UPSTREAM_ENV: value})


# -- the way in from the core's proxy ---------------------------------------------------------


def _edge(path: str, *, console: bool, delegation: bool, method: str = "GET") -> httpx.Response:
    async def call() -> httpx.Response:
        app = edge.EdgeFilter(_inner(), console=console, delegation=delegation)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://flow-api") as client:
            return await client.request(method, path)

    return asyncio.run(call())


@pytest.mark.parametrize("path", sorted(delegation_forward.PATHS))
def test_the_edge_passes_the_grant_page_once_it_is_forwarded(path: str) -> None:
    assert _edge(path, console=False, delegation=True).status_code == 200  # noqa: PLR2004
    assert _edge(path, console=False, delegation=False).status_code == 404  # noqa: PLR2004


def test_the_grant_page_is_limited_per_client_address_at_the_edge() -> None:
    async def call() -> list[int]:
        app = edge.EdgeFilter(_inner(), console=False, delegation=True)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://flow-api") as client:
            return [
                (await client.get("/delegation")).status_code for _ in range(edge.AUTH_BURST + 1)
            ]

    codes = asyncio.run(call())
    assert codes[:-1] == [200] * edge.AUTH_BURST
    assert codes[-1] == 429  # noqa: PLR2004
