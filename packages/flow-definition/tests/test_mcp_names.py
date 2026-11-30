"""Names of MCP servers and tools as providers and capabilities (ADR 0075)."""

from __future__ import annotations

import pytest

from papaia_flow_definition.mcp import capability_type, permitted, provider_name


@pytest.mark.parametrize(
    ("text", "name"),
    [
        ("KnowledgeMap", "knowledgemap"),
        ("CRM", "crm"),
        ("tickets-mcp", "tickets_mcp"),
        ("find_knowledge_source", "find_knowledge_source"),
        ("search.pages", "search_pages"),
        ("2fa", "t_2fa"),
        ("x" * 80, "x" * 64),
    ],
)
def test_provider_name_follows_the_manifest_name_rule(text: str, name: str) -> None:
    assert provider_name(text) == name


def test_capability_type_of_a_tool() -> None:
    assert capability_type("KnowledgeMap", "find_knowledge_source") == (
        "knowledgemap/find_knowledge_source@1"
    )


def test_permitted_without_allow_is_the_literal_target() -> None:
    assert permitted("Wiki", "search_pages", None)


def test_permitted_needs_an_allow_entry_for_the_resolved_target() -> None:
    allow = ["Wiki/search_pages", "Paperless/search_documents"]
    assert permitted("wiki", "search_pages", allow)
    assert permitted("Paperless", "search_documents", allow)
    assert not permitted("Wiki", "delete_page", allow)
    assert not permitted("Other", "search_pages", allow)


@pytest.mark.parametrize("bad", [None, "", 3, ["x"], {"a": 1}])
def test_unresolved_target_is_never_permitted(bad: object) -> None:
    assert not permitted(bad, "search_pages", ["Wiki/search_pages"])
    assert not permitted("Wiki", bad, ["Wiki/search_pages"])
