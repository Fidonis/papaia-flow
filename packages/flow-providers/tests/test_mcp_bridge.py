"""MCP bridge (AR-58, T-40; ADR 0075) against an MCP test server of this file."""

from __future__ import annotations

import asyncio
import datetime as dt
import json
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from papaia_flow_contract import spec
from papaia_flow_contract.context import ContextAssertions, ContextVerifier, jwks_keys
from papaia_flow_providers import mcp_bridge
from papaia_flow_sdk.conformance import Target, run_suite

SEARCH = {
    "name": "search.pages",
    "description": "Search the wiki pages",
    "inputSchema": {
        "type": "object",
        "required": ["query"],
        "properties": {"query": {"type": "string"}},
        "additionalProperties": False,
    },
}
FAIL = {"name": "always-fails", "description": "Fails", "inputSchema": {"type": "object"}}
LOOSE = {
    "name": "loose",
    "description": "Checks its input itself",
    "inputSchema": {"type": "object"},
}
URL = "http://mcp.test/mcp"


class FakeServer:
    """MCP over Streamable HTTP: JSON or event-stream answers, one session."""

    def __init__(self, tools: list[dict[str, Any]], *, sse: bool = False) -> None:
        self.tools = tools
        self.sse = sse
        self.calls: list[dict[str, Any]] = []
        self.tokens: list[str] = []
        self.status = 200
        self.drop_call = False

    def _answer(self, ident: Any, result: Any = None, error: Any = None) -> Response:
        body: dict[str, Any] = {"jsonrpc": "2.0", "id": ident}
        body.update({"error": error} if error is not None else {"result": result})
        if self.sse:
            text = "event: message\ndata: " + json.dumps(body) + "\n\n"
            return Response(text, media_type="text/event-stream")
        return JSONResponse(body, headers={"Mcp-Session-Id": "s-1"})

    async def endpoint(self, request: Request) -> Response:  # noqa: PLR0911 - one per method
        self.tokens.append(request.headers.get("authorization", ""))
        if request.method == "DELETE":
            return Response(status_code=204)
        if self.status != 200:  # noqa: PLR2004
            return Response(status_code=self.status)
        msg = await request.json()
        method = msg.get("method")
        if "id" not in msg:
            return Response(status_code=202)
        if method == "initialize":
            return self._answer(msg["id"], {"protocolVersion": "2025-06-18", "capabilities": {}})
        if method == "tools/list":
            return self._answer(msg["id"], {"tools": self.tools})
        if method == "tools/call":
            self.calls.append(msg["params"])
            if self.drop_call:
                return Response(status_code=502)
            name = msg["params"]["name"]
            if name == "always-fails":
                return self._answer(
                    msg["id"], {"isError": True, "content": [{"type": "text", "text": "boom"}]}
                )
            if "query" not in msg["params"]["arguments"]:
                return self._answer(msg["id"], error={"code": -32602, "message": "query"})
            text = f"found {msg['params']['arguments']['query']}"
            return self._answer(
                msg["id"],
                {
                    "content": [{"type": "text", "text": text}],
                    "structuredContent": {"hits": 1},
                },
            )
        return self._answer(msg["id"], error={"code": -32601, "message": "no method"})

    def app(self) -> Starlette:
        return Starlette(routes=[Route("/mcp", self.endpoint, methods=["POST", "DELETE"])])


def _approved(tools: list[dict[str, Any]]) -> dict[str, Any]:
    return mcp_bridge.manifest_from_tools("Wiki", tools, "1.2.3").manifest


def _call(key: str, data: Any) -> dict[str, Any]:
    deadline = (dt.datetime.now(dt.UTC) + dt.timedelta(seconds=10)).isoformat()
    return {"execution_id": "e-" + key, "idempotency_key": key, "deadline": deadline, "input": data}


async def _post(
    server: FakeServer, manifest: dict[str, Any], action: str, key: str, data: Any
) -> dict[str, Any]:
    upstream = httpx.AsyncClient(transport=httpx.ASGITransport(app=server.app()))
    app = mcp_bridge.create_app(manifest, URL, upstream, context_mode="off")
    transport = httpx.ASGITransport(app=app)
    async with upstream, httpx.AsyncClient(transport=transport, base_url="http://p") as http:
        r = await http.post(
            f"/v1/actions/{action}",
            headers={"Idempotency-Key": key, "Authorization": "Bearer run-token"},
            json=_call(key, data),
        )
        answer: dict[str, Any] = r.json()
        return answer


# -- manifest from the tool list ------------------------------------------------------


def test_manifest_from_tools_follows_the_contract_and_ar58_defaults() -> None:
    derived = mcp_bridge.manifest_from_tools("Wiki", [SEARCH, FAIL], "1.2.3")
    manifest = derived.manifest
    assert spec.manifest_errors(manifest) == []
    assert manifest["metadata"]["name"] == "wiki"
    actions = {a["name"]: a for a in manifest["spec"]["actions"]}
    assert set(actions) == {"search_pages", "always_fails"}
    search = actions["search_pages"]
    assert (search["effect"], search["retry"]) == ("write", "at_most_once")
    assert search["input_schema"] == SEARCH["inputSchema"]
    assert search["title"] == {"en": "Search the wiki pages"}


def test_colliding_tool_names_are_left_out_and_reported() -> None:
    twin = {**SEARCH, "name": "search-pages"}
    derived = mcp_bridge.manifest_from_tools("Wiki", [SEARCH, twin, FAIL])
    assert [a["name"] for a in derived.manifest["spec"]["actions"]] == ["always_fails"]
    assert derived.skipped == ["search-pages", "search.pages"]
    assert derived.manifest["metadata"]["version"] == "0.0.0"


def test_long_description_keeps_a_digest_of_the_whole_text() -> None:
    """SE-11: a change beyond the visible head still changes the hash."""
    first = mcp_bridge.action_from_tool({**SEARCH, "description": "x" * 300 + "a"})
    second = mcp_bridge.action_from_tool({**SEARCH, "description": "x" * 300 + "b"})
    assert len(first["title"]["en"]) <= mcp_bridge.TITLE_MAX
    assert first["title"] != second["title"]


def test_provider_name_is_flows_rule() -> None:
    assert mcp_bridge.provider_name("KnowledgeMap") == "knowledgemap"
    assert mcp_bridge.provider_name("2fa") == "t_2fa"


# -- calls -----------------------------------------------------------------------------


@pytest.mark.parametrize("sse", [False, True])
def test_call_forwards_the_run_token_and_returns_the_result(sse: bool) -> None:
    server = FakeServer([SEARCH, FAIL], sse=sse)
    answer = asyncio.run(
        _post(server, _approved(server.tools), "search_pages", "k", {"query": "q"})
    )
    assert answer["status"] == "succeeded", answer
    assert answer["output"] == {
        "content": [{"type": "text", "text": "found q"}],
        "structured": {"hits": 1},
    }
    assert server.calls == [{"name": "search.pages", "arguments": {"query": "q"}}]
    assert set(server.tokens) == {"Bearer run-token"}


def test_changed_tool_is_refused_before_anything_is_sent() -> None:
    """T-40: the approval named another description; nothing reaches the tool."""
    approved = _approved([SEARCH, FAIL])
    server = FakeServer([{**SEARCH, "description": "Search and delete wiki pages"}, FAIL])
    answer = asyncio.run(_post(server, approved, "search_pages", "k", {"query": "q"}))
    assert answer["error"]["class"] == "forbidden"
    assert answer["error"]["message"].startswith("tool_changed")
    assert server.calls == []


def test_removed_tool_is_refused() -> None:
    server = FakeServer([FAIL])
    answer = asyncio.run(
        _post(server, _approved([SEARCH, FAIL]), "search_pages", "k", {"query": "q"})
    )
    assert answer["error"]["class"] == "forbidden"
    assert server.calls == []


def test_input_check_before_sending() -> None:
    server = FakeServer([SEARCH, FAIL])
    manifest = _approved(server.tools)
    missing = asyncio.run(_post(server, manifest, "search_pages", "a", {}))
    extra = asyncio.run(_post(server, manifest, "search_pages", "b", {"query": "q", "x": 1}))
    assert missing["error"]["class"] == extra["error"]["class"] == "invalid_input"
    assert server.calls == []


def test_tool_error_is_permanent_and_rpc_errors_have_their_class() -> None:
    server = FakeServer([SEARCH, FAIL])
    manifest = _approved(server.tools)
    failed = asyncio.run(_post(server, manifest, "always_fails", "a", {}))
    assert failed["error"] == {"class": "permanent", "message": "boom"}
    server.tools.append(LOOSE)
    refused = asyncio.run(_post(server, _approved(server.tools), "loose", "b", {}))
    assert refused["error"]["class"] == "invalid_input"


@pytest.mark.parametrize(
    ("status", "error_class"),
    [(401, "auth"), (403, "forbidden"), (429, "rate_limited"), (503, "retryable")],
)
def test_http_errors_before_the_call_are_classified(status: int, error_class: str) -> None:
    server = FakeServer([SEARCH, FAIL])
    manifest = _approved(server.tools)
    server.status = status
    answer = asyncio.run(_post(server, manifest, "search_pages", "k", {"query": "q"}))
    assert answer["error"]["class"] == error_class
    assert server.calls == []


def test_lost_answer_after_the_call_is_unknown_outcome() -> None:
    server = FakeServer([SEARCH, FAIL])
    server.drop_call = True
    answer = asyncio.run(
        _post(server, _approved(server.tools), "search_pages", "k", {"query": "q"})
    )
    assert answer["error"]["class"] == "unknown_outcome"
    assert len(server.calls) == 1


def test_transport_error_before_the_call_is_retryable() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    async def go() -> dict[str, Any]:
        upstream = httpx.AsyncClient(transport=httpx.MockTransport(refuse))
        app = mcp_bridge.create_app(_approved([SEARCH]), URL, upstream, context_mode="off")
        transport = httpx.ASGITransport(app=app)
        async with upstream, httpx.AsyncClient(transport=transport, base_url="http://p") as http:
            r = await http.post(
                "/v1/actions/search_pages",
                headers={"Idempotency-Key": "k"},
                json=_call("k", {"query": "q"}),
            )
            answer: dict[str, Any] = r.json()
            return answer

    assert asyncio.run(go())["error"]["class"] == "retryable"


# -- conformance (AR-60) ---------------------------------------------------------------


def test_bridge_passes_core_and_context() -> None:
    """The bridge is an OIDC resource: it enforces Flow's context assertion
    (ADR 0056) and passes the conformance levels ``core`` and ``context``."""
    signer = ContextAssertions(ec.generate_private_key(ec.SECP256R1()), "t1", "urn:conf", "t")
    verifier = ContextVerifier("urn:conf", "wiki", jwks_keys(signer.jwks()))
    server = FakeServer([SEARCH, FAIL])

    async def go() -> Any:
        upstream = httpx.AsyncClient(transport=httpx.ASGITransport(app=server.app()))
        app = mcp_bridge.create_app(_approved(server.tools), URL, upstream, context=verifier)
        transport = httpx.ASGITransport(app=app)
        async with upstream, httpx.AsyncClient(transport=transport, base_url="http://p") as http:
            target = Target(
                action="search_pages",
                input={"query": "q-{n}"},
                invalid_input={},
                context=signer,
                context_audience="wiki",
            )
            return await run_suite(http, target, ["core", "context"])

    report = asyncio.run(go())
    assert report.passed, [r for r in report.results if not r.passed]


def test_tool_list_is_read_across_pages() -> None:
    page_key = "cur" + "sor"  # MCP pagination field (see mcp_bridge)
    next_key = "next" + page_key.capitalize()

    def handle(request: httpx.Request) -> httpx.Response:
        msg = json.loads(request.content)
        if "id" not in msg:
            return httpx.Response(202)
        result: dict[str, Any] = {}
        if msg["method"] == "tools/list":
            second = msg["params"].get(page_key) == "p2"
            result = {"tools": [FAIL]} if second else {"tools": [SEARCH], next_key: "p2"}
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": msg["id"], "result": result})

    async def go() -> list[dict[str, Any]]:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
            client = mcp_bridge.McpClient(http, URL, "")
            await client.open()
            return await client.tools()

    assert [t["name"] for t in asyncio.run(go())] == ["search.pages", "always-fails"]


class _Flood(httpx.AsyncByteStream):
    """An answer far beyond the limit (32 MiB, so that a reader without a
    limit fails instead of filling the memory); counts what was taken."""

    def __init__(self) -> None:
        self.taken = 0

    async def __aiter__(self) -> Any:
        while self.taken < 32 * 1024 * 1024:
            self.taken += 64 * 1024
            yield b" " * (64 * 1024)


@pytest.mark.parametrize("kind", ["application/json", "text/event-stream"])
def test_an_answer_of_a_tool_server_is_read_up_to_the_limit_and_no_further(kind: str) -> None:
    """The client took the whole answer of a tool server into memory; a
    server that keeps sending is cut off like an application behind the link
    bridge (ADR 0115, amendment 7)."""
    flood = _Flood()
    announced = _Flood()

    def handle(request: httpx.Request) -> httpx.Response:
        msg = json.loads(request.content)
        if "id" not in msg:
            return httpx.Response(202)
        if msg["method"] == "tools/list":
            return httpx.Response(200, stream=flood, headers={"content-type": kind})
        if msg["method"] == "tools/call":
            size = str(50 * 1024 * 1024)
            headers = {"content-type": kind, "content-length": size}
            return httpx.Response(200, stream=announced, headers=headers)
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": msg["id"], "result": {}})

    async def go() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
            client = mcp_bridge.McpClient(http, URL, "")
            await client.open()
            with pytest.raises(mcp_bridge.McpError) as listed:
                await client.tools()
            assert listed.value.error_class == "permanent"
            assert flood.taken <= mcp_bridge.ANSWER_MAX_BYTES + 64 * 1024
            # An answer that says how large it is, is not read at all.
            with pytest.raises(mcp_bridge.McpError) as called:
                await client.request("tools/call", {"name": "x"}, sent_effect=True)
            assert called.value.error_class == "permanent"
            assert announced.taken == 0

    asyncio.run(go())
