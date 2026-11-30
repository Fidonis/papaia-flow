"""``mcp@1`` at run time (AR-58, ADR 0072 condition, ADR 0075): the worker
calls the MCP bridge, the bridge calls the MCP server. A target outside the
step's ``allow`` halts the run at the claim; nothing reaches the bridge or
the server. Needs ``FLOW_TEST_DSN`` (``make test-db``)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from engine_support import dsn, require_dsn, run  # noqa: F401
from interpreter_support import definition
from services_support import rig
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from papaia_flow_interpreter.evaluator import Evaluator
from papaia_flow_providers import mcp_bridge
from papaia_flow_services.capability_approval import hashes

TOOLS = [
    {
        "name": "search.pages",
        "description": "Search the wiki",
        "inputSchema": {"type": "object", "required": ["query"]},
    },
    {"name": "delete_page", "description": "Delete a page", "inputSchema": {"type": "object"}},
]


class Wiki:
    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []

    async def endpoint(self, request: Request) -> Response:
        if request.method == "DELETE":
            return Response(status_code=204)
        msg = json.loads(await request.body())
        self.requests.append(msg)
        if "id" not in msg:
            return Response(status_code=202)
        result: dict[str, Any] = {}
        if msg["method"] == "tools/list":
            result = {"tools": TOOLS}
        elif msg["method"] == "tools/call":
            query = msg["params"]["arguments"].get("query")
            result = {"content": [{"type": "text", "text": f"page about {query}"}]}
        return JSONResponse({"jsonrpc": "2.0", "id": msg["id"], "result": result})

    def calls(self) -> list[dict[str, Any]]:
        return [m["params"] for m in self.requests if m.get("method") == "tools/call"]


@pytest.fixture(scope="module")
def evaluator() -> Iterator[Evaluator]:
    require_dsn()
    ev = Evaluator()
    try:
        yield ev
    finally:
        ev.close()


STATIC = definition(
    """
- {id: look, type: mcp@1, server: Wiki, tool: search.pages, input: {query: invoices}}
""",
    name="static-lookup",
)
DYNAMIC = definition(
    """
- id: look
  type: mcp@1
  server: "${trigger.data.server}"
  tool: "${trigger.data.tool}"
  allow: [Wiki/search.pages]
  input: {query: invoices}
""",
    name="dynamic-lookup",
)


def test_mcp_step_runs_through_the_bridge_and_unpinned_target_halts(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        wiki = Wiki()
        upstream = httpx.AsyncClient(
            transport=httpx.ASGITransport(
                app=Starlette(routes=[Route("/mcp", wiki.endpoint, methods=["POST", "DELETE"])])
            )
        )
        manifest = mcp_bridge.manifest_from_tools("Wiki", TOOLS, "1.0.0").manifest
        async with upstream, rig(dsn, tmp_path, evaluator) as r:
            app = mcp_bridge.create_app(manifest, "http://wiki/mcp", upstream, context_mode="off")
            url = await r.provider("wiki", app)
            await r.registry.register(manifest, endpoint=url, registered_by="alice")
            pins = hashes(manifest)
            worker = await r.worker()

            done = await r.start(STATIC, capabilities=pins)
            assert await r.until(worker, done, {"succeeded", "failed", "paused"}) == "succeeded"
            assert wiki.calls() == [{"name": "search.pages", "arguments": {"query": "invoices"}}]

            allowed = await r.start(
                DYNAMIC,
                {"id": "e-2", "data": {"server": "Wiki", "tool": "search.pages"}},
                capabilities=pins,
            )
            assert await r.until(worker, allowed, {"succeeded", "failed", "paused"}) == "succeeded"
            assert len(wiki.calls()) == 2

            before = len(wiki.requests)
            outside = await r.start(
                DYNAMIC,
                {"id": "e-3", "data": {"server": "Wiki", "tool": "delete_page"}},
                capabilities=pins,
            )
            assert await r.until(worker, outside, {"succeeded", "failed", "paused"}) == "paused"
            journal = await r.env.layer.journal(outside)
            assert journal[-1].cause == "unapproved"
            assert await r.env.marks(outside) == 0
            assert len(wiki.requests) == before

    run(body())
