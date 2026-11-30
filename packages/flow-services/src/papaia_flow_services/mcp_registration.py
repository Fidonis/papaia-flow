"""Registration of an MCP server as a provider (AR-58, ADR 0075).

``flow provider mcp-manifest`` lists the server's tools with the
administrator's token and derives the manifest. The administrator sets effect
and repeatability per tool in the file, registers it with
``flow provider register`` and the endpoint of the bridge, and a second
person approves it (SE-96). The token is read from a file, used for this one
listing and never written anywhere.
"""

from __future__ import annotations

from typing import Any

import httpx

from papaia_flow_providers.mcp_bridge import Derived, McpClient, manifest_from_tools


async def derive(
    url: str, server: str, token: str, *, http: httpx.AsyncClient | None = None
) -> Derived:
    client = http or httpx.AsyncClient(timeout=30.0)
    async with client:
        mcp = McpClient(client, url, token)
        try:
            info = await mcp.open()
            tools: list[Any] = await mcp.tools()
        finally:
            await mcp.close()
    server_info = info.get("serverInfo")
    version = str(server_info.get("version", "")) if isinstance(server_info, dict) else ""
    return manifest_from_tools(server, tools, version)
