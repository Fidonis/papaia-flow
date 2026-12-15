"""MCP surfaces use and build (WP9, FA-20, FA-11, T-19)."""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Any

import httpx
from api_support import HELLO, api_rig, auth
from engine_support import dsn, run  # noqa: F401 - fixture

from papaia_flow_services.mcp import BUILD_TOOLS, USE_TOOLS

# Words of tools that release, activate or decide (FA-20, T-19).
DECIDING = re.compile(r"approv|activat|decid|deploy|releas|apply|promot|review|reject|accept")


def test_no_surface_offers_a_tool_that_releases_activates_or_decides() -> None:
    for tool in (*BUILD_TOOLS, *USE_TOOLS):
        assert not DECIDING.search(tool.name), tool.name


async def _rpc(
    http: httpx.AsyncClient, surface: str, method: str, params: Any = None, **who: Any
) -> Any:
    answer = await http.post(
        f"/mcp/{surface}",
        json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
        headers=auth(*who.get("roles", ("flow-author",)), sub=who.get("sub", "u-1")),
    )
    assert answer.status_code == 200, answer.text  # noqa: PLR2004
    return answer.json()


async def _tool(
    http: httpx.AsyncClient, surface: str, tool: str, roles: tuple[str, ...], **args: Any
) -> Any:
    answer = await _rpc(http, surface, "tools/call", {"name": tool, "arguments": args}, roles=roles)
    return answer["result"]


def test_build_surface_creates_drafts_only(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            init = await _rpc(r.http, "build", "initialize", {"protocolVersion": "2026-07-28"})
            assert init["result"]["protocolVersion"] == "2026-07-28"
            listed = await _rpc(r.http, "build", "tools/list")
            names = {t["name"] for t in listed["result"]["tools"]}
            assert names == {
                "validate_workflow",
                "plan_workflow",
                "diff_workflows",
                "list_workflows",
                "get_workflow",
                "create_draft",
                "evaluate_expression",
                "test_workflow",
                "list_catalogue",
                "import_draft",
            }
            roles = ("flow-admin",)  # even an administrator gets no activation here
            checked = await _tool(r.http, "build", "validate_workflow", roles, definition=HELLO)
            assert checked["structuredContent"]["ok"] is True
            draft = await _tool(
                r.http, "build", "create_draft", roles, definition=HELLO, idempotency_key="d1"
            )
            assert draft["structuredContent"]["state"] == "draft"
            again = await _tool(
                r.http, "build", "create_draft", roles, definition=HELLO, idempotency_key="d1"
            )
            assert again["structuredContent"]["id"] == draft["structuredContent"]["id"]
            got = await _tool(r.http, "build", "get_workflow", roles, name="hello")
            assert got["structuredContent"]["active"] is None
            assert [d["state"] for d in got["structuredContent"]["history"]] == ["draft"]
            # A run cannot start from a draft.
            started = await r.http.post(
                "/api/v1/runs", json={"workflow": "hello"}, headers=auth("flow-user", key="x")
            )
            assert started.json()["code"] == "FLOW-API-NOT-ACTIVE"
            # Without an author role the build surface lists nothing.
            empty = await _rpc(r.http, "build", "tools/list", roles=("flow-user",))
            assert empty["result"]["tools"] == []

    run(body())


def test_use_surface_is_trimmed_per_caller_and_runs_workflows(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await r.apply()
            auditor_roles = ("flow-auditor",)
            auditor = await _rpc(r.http, "use", "tools/list", roles=auditor_roles)
            assert "run_workflow" not in {t["name"] for t in auditor["result"]["tools"]}
            user = ("flow-user",)
            listed = await _rpc(r.http, "use", "tools/list", roles=user)
            assert {t["name"] for t in listed["result"]["tools"]} == {
                "find_workflows",
                "run_workflow",
                "get_run",
                "list_tasks",
                "list_notifications",
                "describe_access",
                "check_access",
            }
            found = await _tool(r.http, "use", "find_workflows", user, purpose="say hello")
            content = found["structuredContent"]
            assert content["format"] == "papaia.find/1"
            assert [(i["name"], i["team"], i["may_start"]) for i in content["items"]] == [
                ("hello", "demo", True)
            ]
            assert content["items"][0]["invocation"] == ["manual"]
            assert content["items"][0]["score"] == 0.5  # noqa: PLR2004 - "say" misses
            looked = await _tool(r.http, "use", "find_workflows", auditor_roles, purpose="hello")
            assert looked["structuredContent"]["items"][0]["may_start"] is False
            # Without a folder binding nothing is described, not even the name.
            stranger = await r.http.get(
                "/api/v1/find/workflows",
                params={"purpose": "hello", "limit": "1"},
                headers=auth("flow-user", groups=()),
            )
            assert stranger.status_code == 200  # noqa: PLR2004
            assert stranger.json()["items"] == []
            bad = await _tool(r.http, "use", "find_workflows", user, purpose="hi")
            assert bad["isError"] is True
            started = await _tool(
                r.http, "use", "run_workflow", user, workflow="hello", idempotency_key="r1"
            )
            run_id = started["structuredContent"]["run_id"]
            repeated = await _tool(
                r.http, "use", "run_workflow", user, workflow="hello", idempotency_key="r1"
            )
            assert repeated["structuredContent"]["run_id"] == run_id
            assert len(await r.env.layer.runs()) == 1
            view = await _tool(r.http, "use", "get_run", user, run_id=run_id)
            assert view["structuredContent"]["state"] == "queued"
            assert "input" not in view["structuredContent"]
            tasks = await _tool(r.http, "use", "list_tasks", user)
            assert tasks["structuredContent"] == {"format": "papaia.task-item/1", "tasks": []}
            missing = await _tool(r.http, "use", "get_run", user, run_id=999)
            assert missing["isError"] is True
            assert missing["structuredContent"]["code"] == "FLOW-API-NOT-FOUND"
            hidden = await _rpc(
                r.http,
                "use",
                "tools/call",
                {
                    "name": "run_workflow",
                    "arguments": {"workflow": "hello", "idempotency_key": "a"},
                },
                roles=("flow-auditor",),
            )
            assert hidden["error"]["code"] == -32602
            lacking = await _rpc(
                r.http, "use", "tools/call", {"name": "get_run", "arguments": {}}, roles=user
            )
            assert "missing run_id" in lacking["error"]["message"]

    run(body())


def test_the_standard_operations_name_rights_and_nothing_else(dsn: str) -> None:  # noqa: F811
    """describe_access and check_access of the surface use in the form of the
    kit's conformance contract (V-05): names and rights of the workflows the
    caller may see, ``read`` to see and ``write`` to start; a workflow the
    caller may not see is not allowed, whether it exists or not."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            await r.apply()
            user = ("flow-user",)
            described = await _tool(r.http, "use", "describe_access", user)
            assert described["isError"] is False
            answer = described["structuredContent"]
            assert set(answer) == {"scopes", "as_of"}
            as_of = datetime.fromisoformat(answer["as_of"])
            assert as_of.tzinfo is not None
            assert as_of.utcoffset() == timedelta(0)
            assert answer["scopes"] == [
                {
                    "resource_type": "workflow",
                    "ids_or_pattern": ["hello"],
                    "rights": ["read", "write"],
                }
            ]
            auditor = await _tool(r.http, "use", "describe_access", ("flow-auditor",))
            assert auditor["structuredContent"]["scopes"] == [
                {"resource_type": "workflow", "ids_or_pattern": ["hello"], "rights": ["read"]}
            ]
            for scope in (*answer["scopes"], *auditor["structuredContent"]["scopes"]):
                assert set(scope) == {"resource_type", "ids_or_pattern", "rights"}
                assert len(set(scope["rights"])) == len(scope["rights"])
                assert set(scope["rights"]) <= {"read", "write", "delete"}
            asked = [
                {"type": "workflow", "id": "nope"},
                {"type": "workflow", "id": "hello"},
                {"type": "note", "id": "hello"},
                {"type": "workflow", "id": "hello"},
            ]
            checked = await _tool(
                r.http, "use", "check_access", user, resources=asked, right="write"
            )
            assert checked["isError"] is False
            assert checked["structuredContent"] == {
                "results": [
                    {"type": "workflow", "id": "nope", "allowed": False},
                    {"type": "workflow", "id": "hello", "allowed": True},
                    {"type": "note", "id": "hello", "allowed": False},
                    {"type": "workflow", "id": "hello", "allowed": True},
                ]
            }
            for right, allowed in (("read", True), ("delete", False)):
                one = await _tool(
                    r.http, "use", "check_access", user, resources=asked[1:2], right=right
                )
                assert one["structuredContent"] == {
                    "results": [{"type": "workflow", "id": "hello", "allowed": allowed}]
                }
            seen = await _tool(
                r.http,
                "use",
                "check_access",
                ("flow-auditor",),
                resources=asked[1:2],
                right="write",
            )
            assert seen["structuredContent"]["results"][0]["allowed"] is False
            # No title, no description, no content in either answer.
            for given in (described, checked):
                assert "title" not in str(given["structuredContent"])
            too_many = await _tool(
                r.http,
                "use",
                "check_access",
                user,
                resources=[{"type": "workflow", "id": f"w{i}"} for i in range(101)],
                right="read",
            )
            assert too_many["isError"] is True
            for resources, right in (
                (asked[1:2], "start"),
                (["hello"], "read"),
                ([{"type": "workflow", "id": "hello", "title": "x"}], "read"),
                ([{"type": "workflow"}], "read"),
                ([], "read"),
            ):
                wrong = await _tool(
                    r.http, "use", "check_access", user, resources=resources, right=right
                )
                assert wrong["isError"] is True, (resources, right)

    run(body())


def test_protocol_frames_and_authentication(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            assert (await r.http.post("/mcp/use", json={})).status_code == 401
            who = auth("flow-user")
            note = await r.http.post(
                "/mcp/use",
                json={"jsonrpc": "2.0", "method": "notifications/initialized"},
                headers=who,
            )
            assert note.status_code == 202
            assert (await _rpc(r.http, "use", "ping"))["result"] == {}
            assert (await _rpc(r.http, "use", "nope"))["error"]["code"] == -32601
            old = await _rpc(r.http, "use", "initialize", {"protocolVersion": "1999-01-01"})
            assert old["result"]["protocolVersion"] == "2026-07-28"
            bad = await r.http.post("/mcp/use", content=b"{", headers=who)
            assert bad.json()["error"]["code"] == -32700
            invalid = await r.http.post("/mcp/use", json=[1], headers=who)
            assert invalid.json()["error"]["code"] == -32600

    run(body())


CHAT = HELLO.replace("name: hello", "name: chat-order").replace(
    "      type: manual@1\n",
    "      type: mcp@1\n"
    "      title: Order office supplies\n"
    "      examples: [new order, Bestellung auslösen]\n"
    "      input_schema:\n"
    "        type: object\n"
    "        required: [item]\n"
    "        additionalProperties: false\n"
    "        properties: {item: {type: string, maxLength: 50}}\n",
)


def test_each_exposed_workflow_is_a_typed_tool(dsn: str) -> None:  # noqa: F811
    """FA-11: one typed tool per deployment with an mcp trigger, only for a
    caller who may start it; its arguments are checked against the schema."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            await r.apply()
            await r.apply(CHAT)
            user = ("flow-user",)
            listed = await _rpc(r.http, "use", "tools/list", roles=user)
            tools = {t["name"]: t for t in listed["result"]["tools"]}
            assert "start_hello" not in tools  # no mcp trigger, not exposed
            typed = tools["start_chat-order"]
            assert typed["description"].startswith("Start the workflow chat-order: Order office")
            assert typed["inputSchema"]["properties"]["input"]["required"] == ["item"]
            auditor = await _rpc(r.http, "use", "tools/list", roles=("flow-auditor",))
            assert "start_chat-order" not in {t["name"] for t in auditor["result"]["tools"]}
            wrong = await _tool(
                r.http, "use", "start_chat-order", user, input={"item": 5}, idempotency_key="t1"
            )
            assert wrong["isError"] is True
            assert wrong["structuredContent"]["code"] == "FLOW-API-INVALID-REQUEST"
            assert await r.env.layer.runs() == []
            started = await _tool(
                r.http,
                "use",
                "start_chat-order",
                user,
                input={"item": "paper"},
                idempotency_key="t1",
            )
            assert started["isError"] is False
            (view,) = await r.env.layer.runs()
            assert view.workflow == "chat-order"
            # The REST list carries what a chat client needs to find the workflow
            # and to notice that it changed since it was shown.
            who = auth("flow-user")
            listed = (await r.http.get("/api/v1/exposed/workflows", headers=who)).json()
            (entry,) = listed["workflows"]
            assert entry["examples"] == ["new order", "Bestellung auslösen"]
            assert entry["digest"].startswith("sha256:")
            await r.apply(CHAT.replace("new order", "office order"))
            again = (await r.http.get("/api/v1/exposed/workflows", headers=who)).json()
            assert again["workflows"][0]["digest"] != entry["digest"]

    run(body())


def test_each_surface_audience_opens_its_own_surface_only(dsn: str) -> None:  # noqa: F811
    """ADR 0183: the chat's token for papaia-flow-use opens the MCP surface
    use and neither the API nor the personal area; the personal area's token
    for papaia-flow-me opens its routes and no tool; flow opens all."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            rpc = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
            use = auth("flow-user", aud=["papaia-flow-use", "mcp-qdrant"])
            me = auth("flow-user", aud="papaia-flow-me")
            listed = await r.http.post("/mcp/use", json=rpc, headers=use)
            assert listed.status_code == 200, listed.text  # noqa: PLR2004
            assert "result" in listed.json()
            for headers in (use, me):
                refused = await r.http.get("/api/v1/workflows", headers=headers)
                assert refused.status_code == 401, refused.text  # noqa: PLR2004
            settings = await r.http.get("/api/v1/me/settings", headers=me)
            assert settings.status_code == 200, settings.text  # noqa: PLR2004
            not_hers = await r.http.get("/api/v1/me/settings", headers=use)
            assert not_hers.status_code == 401, not_hers.text  # noqa: PLR2004
            tool = await r.http.post("/mcp/use", json=rpc, headers=me)
            assert tool.status_code == 401, tool.text  # noqa: PLR2004
            for path in ("/api/v1/workflows", "/api/v1/me/settings"):
                own = await r.http.get(path, headers=auth("flow-user"))
                assert own.status_code == 200, own.text  # noqa: PLR2004

    run(body())
