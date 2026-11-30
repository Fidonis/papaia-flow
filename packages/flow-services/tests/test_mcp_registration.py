"""``flow provider mcp-manifest`` derives a manifest from the tool list (AR-58)."""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from papaia_flow_contract import spec
from papaia_flow_services import cli, mcp_registration

TOOLS = [
    {
        "name": "find_knowledge_source",
        "description": "Find sources",
        "inputSchema": {"type": "object"},
    },
    {"name": "list_topics", "description": "List topics", "inputSchema": {"type": "object"}},
]


def _server(seen: list[str]) -> httpx.MockTransport:
    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get("authorization", ""))
        if request.method == "DELETE":
            return httpx.Response(204)
        msg = json.loads(request.content)
        if "id" not in msg:
            return httpx.Response(202)
        result: dict[str, Any] = {}
        if msg["method"] == "initialize":
            result = {
                "protocolVersion": "2025-06-18",
                "serverInfo": {"name": "m", "version": "2.1.0"},
            }
        elif msg["method"] == "tools/list":
            result = {"tools": TOOLS}
        return httpx.Response(
            200,
            json={"jsonrpc": "2.0", "id": msg["id"], "result": result},
            headers={"Mcp-Session-Id": "s"},
        )

    return httpx.MockTransport(handle)


def test_derive_uses_the_token_and_the_server_version() -> None:
    import asyncio  # noqa: PLC0415

    seen: list[str] = []
    http = httpx.AsyncClient(transport=_server(seen))
    derived = asyncio.run(mcp_registration.derive("http://m/mcp", "KnowledgeMap", "adm", http=http))
    assert spec.manifest_errors(derived.manifest) == []
    assert derived.manifest["metadata"]["name"] == "knowledgemap"
    assert derived.manifest["metadata"]["version"] == "2.1.0"
    assert {a["name"] for a in derived.manifest["spec"]["actions"]} == {
        "find_knowledge_source",
        "list_topics",
    }
    assert set(seen) == {"Bearer adm"}


def test_cli_prints_the_manifest(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    token = tmp_path / "token"
    token.write_text("adm\n")
    seen: list[str] = []
    original = mcp_registration.derive

    async def derive(url: str, server: str, tok: str, **_: Any) -> Any:
        return await original(url, server, tok, http=httpx.AsyncClient(transport=_server(seen)))

    monkeypatch.setattr(mcp_registration, "derive", derive)
    out, err = io.StringIO(), io.StringIO()
    argv = ["provider", "mcp-manifest", "KnowledgeMap", "http://m/mcp", "--token-file", str(token)]
    status = cli.main(argv, out=out, err=err)
    assert status == 0, err.getvalue()
    manifest = json.loads(out.getvalue())
    assert manifest["metadata"]["name"] == "knowledgemap"
    assert set(seen) == {"Bearer adm"}
    assert "adm" not in out.getvalue()
