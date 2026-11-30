"""The strict content policy on every answer of the public surfaces (FLO-56-A6, P4)."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.routing import Route

from papaia_flow_contract import answer as answers
from papaia_flow_services.api import FlowApi

SCRIPT = "<script>alert(1)</script>"


def _get(app: Any, path: str) -> httpx.Response:
    async def go() -> httpx.Response:
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://flow") as http:
            return await http.get(path)

    return asyncio.run(go())


def test_the_policy_allows_no_script_no_frame_and_no_other_origin() -> None:
    directives = dict(d.strip().split(" ", 1) for d in answers.CONTENT_POLICY.split(";"))
    assert directives == {
        "default-src": "'none'",
        "frame-ancestors": "'none'",
        "base-uri": "'none'",
        "form-action": "'none'",
    }
    assert "unsafe" not in answers.CONTENT_POLICY


def test_every_answer_carries_the_policy_whatever_the_handler_sets() -> None:
    async def echo(request: Request) -> Response:
        return JSONResponse({"name": request.query_params.get("name", "")})

    async def loose(_request: Request) -> Response:
        return HTMLResponse(SCRIPT, headers={"Content-Security-Policy": "script-src *"})

    async def broken(_request: Request) -> Response:
        raise RuntimeError("boom")

    app = answers.SafeApp(
        routes=[Route("/echo", echo), Route("/loose", loose), Route("/broken", broken)]
    )
    for path, status in (("/echo", 200), ("/loose", 200), ("/missing", 404), ("/broken", 500)):
        resp = _get(app, path)
        assert resp.status_code == status
        assert resp.headers.get_list("content-security-policy") == [answers.CONTENT_POLICY]
        assert resp.headers.get_list("x-content-type-options") == ["nosniff"]
        assert resp.headers.get_list("referrer-policy") == ["no-referrer"]
    # An injected name comes back as JSON text, never as a document.
    injected = _get(app, "/echo?name=" + SCRIPT)
    assert injected.headers["content-type"] == "application/json"
    assert injected.json() == {"name": SCRIPT}


def test_the_api_sets_the_policy_on_every_route() -> None:
    api = FlowApi.__new__(FlowApi)  # routes are built without a database
    app = api.app()
    for path in ("/healthz", "/.well-known/security.txt", "/api/v1/openapi.json", "/nowhere"):
        resp = _get(app, path)
        assert resp.headers["content-security-policy"] == answers.CONTENT_POLICY, path
        assert resp.headers["x-content-type-options"] == "nosniff"
    unauthenticated = _get(app, "/api/v1/workflows")
    assert unauthenticated.status_code == 401  # noqa: PLR2004
    assert unauthenticated.headers["content-security-policy"] == answers.CONTENT_POLICY
