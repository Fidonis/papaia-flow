"""Storing knowledge through a link (ADR 0194): the catalogue carries the
tags a link gives its actions. No database."""

from __future__ import annotations

from typing import Any

from papaia_flow_services import block_catalogue

MANIFEST: dict[str, Any] = {
    "metadata": {"name": "nextcloud"},
    "spec": {
        "actions": [
            {"name": "store_note", "version": 1, "effect": "write", "retry": "at_most_once"},
            {"name": "read_note", "version": 1, "effect": "read", "retry": "safe"},
        ]
    },
}
DECLARATION: dict[str, Any] = {
    "actions": [
        {"name": "store_note", "identity": "person", "tags": ["knowledge.store"]},
        {"name": "read_note", "identity": "person"},
    ]
}


def test_the_catalogue_names_the_tags_of_a_link_action() -> None:
    providers = [{"name": "nextcloud", "state": "accepted", "manifest": MANIFEST}]
    links = [
        {
            "provider": "nextcloud",
            "addon": "nextcloud",
            "state": "active",
            "approved_declaration": DECLARATION,
            "held": [],
        }
    ]
    found = {
        e["type"]: e
        for e in block_catalogue.entries(providers, links)
        if e.get("provider") == "nextcloud"
    }
    assert found["nextcloud/store_note@1"]["tags"] == ["knowledge.store"]
    assert found["nextcloud/read_note@1"]["tags"] == []
