"""Flow and the MCP bridge map server and tool names the same way (ADR 0075);
the bridge keeps its own copy because a provider imports only the contract."""

from __future__ import annotations

import pytest

from papaia_flow_definition.mcp import provider_name as flow_name
from papaia_flow_providers.mcp_bridge import provider_name as bridge_name


@pytest.mark.parametrize(
    "text",
    ["KnowledgeMap", "CRM", "tickets-mcp", "search.pages", "2fa", "Ünïcode", "", "x" * 90, "_a"],
)
def test_same_mapping(text: str) -> None:
    assert flow_name(text) == bridge_name(text)
