"""The catalogue the console's form tests run against (FLO-05-A1).

``apps/console/test/fixtures/catalogue.json`` is ``GET /api/v1/catalogue`` as
flow-api answers it with every built-in block, every shipped provider, the
built-in provider ``workflow`` that flow-control registers at its start (the
trigger ``workflow/event@1``, ADR 0119) and two add-on links as in the
system test: K1 (the archive, an event and an action by the person's
rights) and K2 (the vector search, actions by a service key).
The console's per-block test opens the form of every entry; this script
writes the file from ``papaia_flow_services.block_catalogue`` and ``--check``
fails when it is stale, so the test always sees what the server serves.

    uv run --locked python scripts/catalogue_fixture.py [--check]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from papaia_flow_contract import link
from papaia_flow_providers import (
    docs,
    files,
    http_provider,
    mail,
    modbus,
    mqtt,
    schedule,
    soap,
    sql,
    webhook,
)
from papaia_flow_services import block_catalogue, workflow_events

FIXTURE = Path("apps/console/test/fixtures/catalogue.json")
SHIPPED = [
    docs.MANIFEST,
    files.MANIFEST,
    http_provider.MANIFEST,
    mail.MANIFEST,
    modbus.MANIFEST,
    mqtt.MANIFEST,
    schedule.MANIFEST,
    soap.MANIFEST,
    sql.MANIFEST,
    webhook.MANIFEST,
    workflow_events.MANIFEST,
]


def _texts(de: str, en: str, help_de: str, help_en: str) -> dict[str, Any]:
    return {"x-title": {"de": de, "en": en}, "x-description": {"de": help_de, "en": help_en}}


# K1: the archive add-on. Its event brings document metadata; its actions
# tag, read and file documents with the rights of the person of the run.
K1: dict[str, Any] = {
    "api": 1,
    "source": "urn:papaia:addon:paperless",
    "events": [
        {
            "name": "document.added",
            "version": 1,
            "title": {"de": "Dokument hinzugefügt", "en": "Document added"},
            "delivery": "webhook",
            "auth": "hmac",
            "format": "plain",
            "map": {
                "id": 'string(input.body.document_id) + ":added"',
                "subject": "string(input.body.document_id)",
                "data": {
                    "document_id": "input.body.document_id",
                    "title": "has(input.body.title) ? input.body.title : ''",
                    "added": "has(input.body.added) ? input.body.added : ''",
                },
            },
            "data_schema": {
                "type": "object",
                "required": ["document_id"],
                "properties": {
                    "document_id": {
                        "type": "integer",
                        "examples": [88],
                        **_texts("Dokumentnummer", "Document number", "", ""),
                    },
                    "title": {
                        "type": "string",
                        "maxLength": 512,
                        "examples": ["Angebot 2026-114"],
                        **_texts("Titel", "Title", "", ""),
                    },
                    "added": {
                        "type": "string",
                        "format": "date",
                        "maxLength": 64,
                        **_texts("Hinzugefügt am", "Added on", "", ""),
                    },
                },
            },
            "data_class_hint": "personal",
        }
    ],
    "actions": [
        {
            "name": "add_tags",
            "version": 1,
            "title": {"de": "Schlagworte setzen", "en": "Set tags"},
            "via": "tools",
            "server": "paperless-mcp",
            "tool": "add_tags",
            "identity": "person",
            "audience": "mcp-paperless",
            "effect": "write",
            "retry": "safe",
            "input_schema": {
                "type": "object",
                "required": ["id", "tags"],
                "additionalProperties": False,
                "properties": {
                    "id": {
                        "type": "integer",
                        **_texts(
                            "Dokument",
                            "Document",
                            "Nummer des Dokuments im Archiv.",
                            "Number of the document in the archive.",
                        ),
                    },
                    "tags": {
                        "type": "string",
                        "maxLength": 500,
                        **_texts(
                            "Schlagworte",
                            "Tags",
                            "Schlagworte, durch Komma getrennt.",
                            "Tags, separated by commas.",
                        ),
                    },
                },
            },
            "output_schema": {"type": "object"},
            "data_class_max": "personal",
            "timeout": "30s",
        },
        {
            "name": "get_document",
            "version": 1,
            "title": {"de": "Dokument lesen", "en": "Read document"},
            "via": "tools",
            "server": "paperless-mcp",
            "tool": "get_document",
            "identity": "person",
            "audience": "mcp-paperless",
            "effect": "read",
            "retry": "safe",
            "input_schema": {
                "type": "object",
                "required": ["id"],
                "additionalProperties": False,
                "properties": {
                    "id": {
                        "type": "integer",
                        **_texts(
                            "Dokument",
                            "Document",
                            "Nummer des Dokuments im Archiv.",
                            "Number of the document in the archive.",
                        ),
                    },
                },
            },
            "output_schema": {"type": "object"},
            "data_class_max": "personal",
            "timeout": "30s",
        },
        {
            "name": "post_document",
            "version": 1,
            "title": {"de": "Dokument ablegen", "en": "File document"},
            "via": "tools",
            "server": "paperless-mcp",
            "tool": "post_document",
            "identity": "person",
            "audience": "mcp-paperless",
            "effect": "write",
            "retry": "at_most_once",
            "input_schema": {
                "type": "object",
                "required": ["title", "content"],
                "additionalProperties": False,
                "properties": {
                    "title": {
                        "type": "string",
                        "maxLength": 128,
                        **_texts(
                            "Titel",
                            "Title",
                            "Titel des Dokuments im Archiv.",
                            "Title of the document in the archive.",
                        ),
                    },
                    "content": {
                        "type": "string",
                        "maxLength": 20000,
                        **_texts(
                            "Inhalt",
                            "Content",
                            "Text, der abgelegt wird; Werte fügen Sie mit der Werteauswahl ein.",
                            "Text that is filed; insert values with the value picker.",
                        ),
                    },
                },
            },
            "output_schema": {"type": "object"},
            "data_class_max": "personal",
            "timeout": "30s",
        },
    ],
}

# K2: the vector search add-on, searched and written with the key of its
# service account.
K2: dict[str, Any] = {
    "api": 1,
    "source": "urn:papaia:addon:qdrant",
    "actions": [
        {
            "name": "search",
            "version": 1,
            "title": {"de": "Ähnliche Einträge suchen", "en": "Search similar entries"},
            "via": "tools",
            "server": "qdrant-mcp",
            "tool": "search",
            "identity": "service",
            "secret": "qdrant_key",
            "effect": "read",
            "retry": "safe",
            "input_schema": {
                "type": "object",
                "required": ["collection", "query"],
                "additionalProperties": False,
                "properties": {
                    "collection": {
                        "type": "string",
                        "maxLength": 100,
                        **_texts(
                            "Sammlung",
                            "Collection",
                            "Die Sammlung, in der gesucht wird.",
                            "The collection that is searched.",
                        ),
                    },
                    "query": {
                        "type": "string",
                        "maxLength": 2000,
                        **_texts(
                            "Suchtext",
                            "Search text",
                            "Wonach gesucht wird; Werte fügen Sie mit der Werteauswahl ein.",
                            "What is searched for; insert values with the value picker.",
                        ),
                    },
                    "limit": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 50,
                        **_texts("Treffer", "Hits", "Höchstzahl der Treffer.", "Most hits."),
                    },
                },
            },
            "output_schema": {"type": "object"},
            "data_class_max": "internal",
            "timeout": "30s",
        },
        {
            "name": "upsert",
            "version": 1,
            "title": {"de": "Eintrag speichern", "en": "Store entry"},
            "via": "tools",
            "server": "qdrant-mcp",
            "tool": "upsert",
            "identity": "service",
            "secret": "qdrant_key",
            "effect": "write",
            "retry": "safe",
            "input_schema": {
                "type": "object",
                "required": ["collection", "text"],
                "additionalProperties": False,
                "properties": {
                    "collection": {
                        "type": "string",
                        "maxLength": 100,
                        **_texts(
                            "Sammlung",
                            "Collection",
                            "Die Sammlung, in die gespeichert wird.",
                            "The collection the entry is stored in.",
                        ),
                    },
                    "text": {
                        "type": "string",
                        "maxLength": 20000,
                        **_texts(
                            "Text",
                            "Text",
                            "Der gespeicherte Text; Werte fügen Sie mit der Werteauswahl ein.",
                            "The stored text; insert values with the value picker.",
                        ),
                    },
                },
            },
            "output_schema": {"type": "object"},
            "data_class_max": "personal",
            "timeout": "30s",
        },
    ],
}
LINKS = {"paperless": K1, "qdrant": K2}


def entries() -> list[dict[str, Any]]:
    providers = [
        {"name": m["metadata"]["name"], "state": "accepted", "manifest": m} for m in SHIPPED
    ] + [
        # Each add-on with its bridge deployed: its actions are offered.
        {
            "name": name,
            "state": "accepted",
            "manifest": link.manifest_of(name, "1.0.0", decl),
            "endpoint": f"https://{name}-bridge:8443",
        }
        for name, decl in LINKS.items()
    ]
    rows = [
        {
            "provider": name,
            "addon": name,
            "state": "active",
            "approved_declaration": decl,
            "held": (),
        }
        for name, decl in LINKS.items()
    ]
    return block_catalogue.entries(providers, rows)


def render() -> str:
    return json.dumps({"entries": entries()}, ensure_ascii=False, indent=1, sort_keys=True) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=Path())
    parser.add_argument("--check", action="store_true", help="fail when the file is stale")
    args = parser.parse_args(argv)
    path = args.root / FIXTURE
    text = render()
    if args.check:
        if not path.is_file() or path.read_text(encoding="utf-8") != text:
            print(
                f"catalogue-fixture: {FIXTURE} is stale;"
                " run uv run --locked python scripts/catalogue_fixture.py",
                file=sys.stderr,
            )
            return 1
        print(f"catalogue-fixture: {FIXTURE} is current.")
        return 0
    path.write_text(text, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
