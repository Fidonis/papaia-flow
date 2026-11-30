"""A platform catalog for the tests (format ``papaia.platform-services/1``):
the probe connection of the platform contract under an id no module knows,
with one reading, one writing and one deleting operation and one event. No
conftest: module names stay unique."""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path
from typing import Any

from papaia_kit.catalog import content_hash

TEXT = {"de": "Probe", "en": "Probe"}
OBJECT: dict[str, Any] = {"type": "object"}
ITEM_INPUT: dict[str, Any] = {
    "type": "object",
    "required": ["item_id"],
    "additionalProperties": False,
    "properties": {"item_id": {"type": "string", "maxLength": 64}},
}
RESOURCE = {"type": "item", "id_field": "item_id"}


def operation(name: str, effect: str, **extra: Any) -> dict[str, Any]:
    out: dict[str, Any] = {
        "name": name,
        "version": 1,
        "title": {"de": f"Probe {name}", "en": f"Probe {name}"},
        "via": "tools",
        "effect": effect,
        "retry": "safe" if effect == "read" else "at_most_once",
        "input_schema": copy.deepcopy(ITEM_INPUT),
        "output_schema": copy.deepcopy(OBJECT),
        "data_class_max": "internal",
        "rights_check": "server",
    }
    if effect in ("write", "delete", "check"):
        out["resource"] = dict(RESOURCE)
    out.update(extra)
    return out


def event(name: str = "item.added") -> dict[str, Any]:
    return {
        "name": name,
        "version": 1,
        "title": {"de": "Eintrag hinzugefügt", "en": "Item added"},
        "payload_schema": {"type": "object", "required": ["item_id"]},
        "data_class_max": "internal",
    }


def entry(entry_id: str, **extra: Any) -> dict[str, Any]:
    """An entry of kind ``mcp`` with what the probe connection declares."""
    out: dict[str, Any] = {
        "id": entry_id,
        "provider": "probe",
        "version": "0.1.0",
        "kind": "mcp",
        "state": "running",
        "trust": "addon",
        "title": dict(TEXT),
        "address": "http://probe-mcp:8000/mcp",
        "audience": "mcp-probe",
        "identity": ["person"],
        "operations": [
            operation("read_item", "read"),
            operation("write_item", "write"),
            operation("delete_item", "delete"),
        ],
        "events": [event()],
    }
    out.update(extra)
    return out


def surface(entry_id: str = "probe-ui") -> dict[str, Any]:
    """An entry of kind ``ui``: it declares neither operation nor event."""
    return {
        "id": entry_id,
        "provider": "probe",
        "version": "0.1.0",
        "kind": "ui",
        "state": "running",
        "trust": "addon",
        "title": dict(TEXT),
        "identity": ["person"],
        "ui": [
            {
                "id": entry_id,
                "title": dict(TEXT),
                "icon": "probe",
                "order": 900,
                "public_url": "https://probe.example.org/",
                "visible_for_roles": [],
                "opens_in": "same_tab",
            }
        ],
    }


def services(*entries: dict[str, Any]) -> bytes:
    """The catalog file with ``entries``; every entry gets its hash."""
    hashed = []
    for item in entries:
        body = {k: v for k, v in item.items() if k != "content_hash"}
        hashed.append({**body, "content_hash": content_hash(body)})
    document = {
        "format": "papaia.platform-services/1",
        "generated_at": "2026-11-21T09:00:00Z",
        "addon_api": 12,
        "identity": {
            "issuer": "https://auth.example.org/realms/papaia",
            "token_endpoint_internal": "http://keycloak:8080/realms/papaia/protocol/openid-connect/token",
            "jwks_uri_internal": "http://keycloak:8080/realms/papaia/protocol/openid-connect/certs",
        },
        "services": hashed,
        "models": [],
    }
    return json.dumps(document, ensure_ascii=False).encode()


def write(path: Path, *entries: dict[str, Any]) -> Path:
    """Replace the catalog file as the core does: a new file moved in place."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fresh = path.with_name(path.name + ".new")
    fresh.write_bytes(services(*entries))
    os.replace(fresh, path)
    return path
