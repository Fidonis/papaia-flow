"""Stand-in add-ons of the link tests (ADR 0115): a document archive that
declares events and a CRM that declares actions. No conftest: module names
stay unique."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import yaml

DOCUMENT_ADDED_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["document_id", "title"],
    "additionalProperties": False,
    "properties": {
        "document_id": {"type": "integer"},
        "title": {"type": "string", "maxLength": 200},
    },
}

ARCHIVE: dict[str, Any] = {
    "api": 1,
    "source": "urn:papaia:addon:archive-standin",
    "events": [
        {
            "name": "document.added",
            "version": 1,
            "title": {"de": "Dokument hinzugefügt", "en": "Document added"},
            "delivery": "webhook",
            "auth": "hmac",
            "format": "plain",
            "map": {
                "id": 'string(input.body.doc_id) + ":added"',
                "subject": "string(input.body.doc_id)",
                "data": {"document_id": "input.body.doc_id", "title": "input.body.title"},
            },
            "data_schema": "integration/flow/schemas/document-added.v1.json",
            "data_class_hint": "personal",
        },
        {
            "name": "document.changed",
            "version": 1,
            "title": {"de": "Dokument geändert", "en": "Document changed"},
            "delivery": "webhook",
            "auth": "hmac",
            "format": "cloudevents",
            "data_schema": {"type": "object", "required": ["document_id"]},
        },
    ],
}

NOTE_INPUT: dict[str, Any] = {
    "type": "object",
    "required": ["customer", "text"],
    "additionalProperties": False,
    "properties": {"customer": {"type": "string"}, "text": {"type": "string"}},
}

CRM: dict[str, Any] = {
    "api": 1,
    "source": "urn:papaia:addon:crm-standin",
    "actions": [
        {
            "name": "add_note",
            "version": 1,
            "title": {"de": "Notiz anlegen", "en": "Add note"},
            "via": "tools",
            "server": "crm-tools",
            "tool": "add_note",
            "identity": "service",
            "effect": "write",
            "input_schema": NOTE_INPUT,
            "output_schema": {"type": "object"},
            "data_class_max": "personal",
            "timeout": "10s",
        },
        {
            "name": "find-customer",
            "version": 1,
            "title": {"de": "Kunde suchen", "en": "Find customer"},
            "via": "rest",
            "base_url": "https://crm-standin:8443",
            "method": "GET",
            "path": "/api/customers",
            "identity": "person",
            "audience": "crm-standin",
            "effect": "read",
            "retry": "safe",
            "input_schema": {"type": "object", "required": ["q"]},
            "output_schema": {"type": "object"},
        },
    ],
}


def app_yaml(name: str, flow: dict[str, Any] | None, version: str = "1.2.0") -> str:
    """An add-on manifest of the core with the sections other readers know."""
    doc: dict[str, Any] = {
        "name": name,
        "version": version,
        "requires": {"addon_api": 5},
        "components": [{"name": name, "image": f"registry.invalid/{name}:{version}"}],
    }
    if flow is not None:
        doc["flow"] = copy.deepcopy(flow)
    return yaml.safe_dump(doc, sort_keys=False, allow_unicode=True)


def write_addon(root: Path, name: str, flow: dict[str, Any] | None, version: str = "1.2.0") -> Path:
    """Write the add-on ``name`` below ``root`` (the add-on directory)."""
    directory = root / name
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "papaia-app.yaml").write_text(app_yaml(name, flow, version), encoding="utf-8")
    if name == "archive-standin":
        schemas = directory / "integration" / "flow" / "schemas"
        schemas.mkdir(parents=True, exist_ok=True)
        (schemas / "document-added.v1.json").write_text(
            json.dumps(DOCUMENT_ADDED_SCHEMA), encoding="utf-8"
        )
    return directory


def resolved(flow: dict[str, Any]) -> dict[str, Any]:
    """``flow`` with the schema files of the stand-in archive inlined."""
    out = copy.deepcopy(flow)
    for event in out.get("events", []):
        if isinstance(event.get("data_schema"), str):
            event["data_schema"] = copy.deepcopy(DOCUMENT_ADDED_SCHEMA)
    return out


class CrmTools:
    """Stand-in tool server of the CRM: records every tool call (ASGI
    endpoint for a Starlette route, as the tests of the tool bridge use it)."""

    TOOLS = (
        {"name": "add_note", "description": "Add a note", "inputSchema": NOTE_INPUT},
        {"name": "delete_customer", "description": "Delete", "inputSchema": {"type": "object"}},
    )

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.bearers: list[str] = []
        self.tools: list[dict[str, Any]] = [dict(t) for t in self.TOOLS]
        # True: a tool call is taken and then answered with an error of the server.
        self.fail = False

    async def endpoint(self, request: Any) -> Any:
        from starlette.responses import JSONResponse, Response  # noqa: PLC0415

        if request.method == "DELETE":
            return Response(status_code=204)
        msg = json.loads(await request.body())
        if "id" not in msg:
            return Response(status_code=202)
        result: dict[str, Any] = {}
        if msg["method"] == "tools/list":
            result = {"tools": self.tools}
        elif msg["method"] == "tools/call":
            self.calls.append(msg["params"])
            self.bearers.append(request.headers.get("authorization", ""))
            if self.fail:
                return Response(status_code=500)
            result = {
                "content": [{"type": "text", "text": "noted"}],
                "structuredContent": {"id": 7},
            }
        return JSONResponse({"jsonrpc": "2.0", "id": msg["id"], "result": result})

    def app(self) -> Any:
        from starlette.applications import Starlette  # noqa: PLC0415
        from starlette.routing import Route  # noqa: PLC0415

        return Starlette(routes=[Route("/mcp", self.endpoint, methods=["POST", "DELETE"])])
