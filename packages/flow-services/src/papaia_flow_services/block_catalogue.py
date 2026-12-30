"""The catalogue of usable types (ADR 0115): every trigger type and step
type a definition of this installation may use — built in, from an accepted
provider, or from an active link of an add-on — with titles in German and
English, schemas, effect, identity, data class and origin.

It is the list an editor and the build tools start from. A type of a
provider that is not accepted, or of a link that is not active, is not in
it: what the catalogue shows passes the release analysis.
"""

from __future__ import annotations

import copy
from collections.abc import Callable
from typing import Any

from papaia_flow_contract import link
from papaia_flow_definition.schema import BUILTIN_STEP_TYPES, BUILTIN_TRIGGER_TYPES, CONTROL_TYPES
from papaia_flow_providers.file_fields import takes_file
from papaia_flow_providers.form_texts import block_texts
from papaia_flow_services.block_texts import texts_of
from papaia_flow_services.builtin_forms import SETTINGS_ON_STEP, form_of, output_of
from papaia_flow_services.connected_services import NOT_CONFIGURED_CODE
from papaia_flow_services.problems import describe

# The code of a block whose integration the person may not use (FLO-04-A4).
NO_USE_RIGHT_CODE = "FLOW-ACCESS-NO-USE-RIGHT"

# The code of the tool block while no MCP server is registered: a step of it
# would be refused by the release analysis (FLOW-REL-UNKNOWN-CAPABILITY).
NO_MCP_SERVER_CODE = "FLOW-REL-UNKNOWN-CAPABILITY"
NO_MCP_SERVER = {
    "de": "Es ist kein MCP-Server angemeldet.",
    "en": "No MCP server is registered.",
}
# An action of an add-on whose bridge is not deployed (no endpoint in
# FLOW_LINK_BRIDGES): a step of it would fail with no_endpoint at run time.
NO_BRIDGE_CODE = "FLOW-REL-UNKNOWN-CAPABILITY"
NO_BRIDGE = {
    "de": "Die Anbindung führt Aktionen dieser Anwendung in dieser Installation nicht aus.",
    "en": "The integration does not carry out actions of this application in this installation.",
}

# Triggers whose name is also a step's: German and English title.
TRIGGER_TITLES: dict[str, tuple[str, str]] = {
    "mcp": ("Start als Funktion (MCP)", "Start as a function (MCP)"),
    "webhook": ("Aufruf durch eine Person (Webhook)", "Call by a person (webhook)"),
    "workflow": ("Fehler eines anderen Ablaufs", "Failure of another workflow"),
}

# Built-in types by name: German and English title.
TITLES: dict[str, tuple[str, str]] = {
    "manual": ("Von Hand starten", "Start by hand"),
    "api": ("Start über die Schnittstelle", "Start over the interface"),
    "mcp": ("Funktion aufrufen", "Call a function"),
    "form": ("Formular", "Form"),
    "workflow": ("Start durch einen Ablauf", "Start by a workflow"),
    "switch": ("Verzweigung", "Branch"),
    "for": ("Für jedes Element", "For each element"),
    "repeat": ("Wiederholen", "Repeat"),
    "parallel": ("Gleichzeitig", "In parallel"),
    "try": ("Versuch mit Fehlerpfad", "Try with an error path"),
    "block": ("Abschnitt", "Section"),
    "batch": ("Stapel", "Batch"),
    "wait": ("Warten", "Wait"),
    "wait_signal": ("Auf ein Signal warten", "Wait for a signal"),
    "subflow": ("Unterablauf", "Subflow"),
    "validate": ("Prüfen", "Validate"),
    "end": ("Ende", "End"),
    "set": ("Werte setzen", "Set values"),
    "transform": ("Umformen", "Transform"),
    "data": ("Listen bearbeiten", "Work on lists"),
    "llm.tools": ("Modell mit Funktionen", "Model with functions"),
    "llm": ("Modell befragen", "Ask a model"),
    "approval": ("Freigabe", "Approval"),
    "notify": ("Benachrichtigen", "Notify"),
    "artifact.put": ("Zwischenergebnis ablegen", "Store an intermediate result"),
    "artifact.get": ("Zwischenergebnis lesen", "Read an intermediate result"),
    "state.get": ("Zustand lesen", "Read state"),
    "state.set": ("Zustand schreiben", "Write state"),
    "emit": ("Ereignis melden", "Emit an event"),
    "answer": ("Dem Absender antworten", "Answer the caller"),
}


def _title(name: str, title: Any) -> dict[str, str]:
    if isinstance(title, dict) and title:
        return {str(k): str(v) for k, v in sorted(title.items())}
    return {"en": name}


def _builtin() -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for kind, names in (("trigger", BUILTIN_TRIGGER_TYPES), ("action", BUILTIN_STEP_TYPES)):
        for name in names:
            titles = TRIGGER_TITLES if kind == "trigger" and name in TRIGGER_TITLES else TITLES
            de, en = titles.get(name, (name, name))
            # The editor's form (FLO-05-A1): the block's own fields of the
            # step, checked again by the definition schema on the server.
            schema = "config_schema" if kind == "trigger" else "input_schema"
            entry: dict[str, Any] = {
                "type": f"{name}@1",
                "kind": kind,
                "origin": "builtin",
                "group": "control" if name in CONTROL_TYPES else kind,
                "title": {"de": de, "en": en},
                "settings": SETTINGS_ON_STEP,
                schema: form_of(kind, name),
            }
            # What the step passes on to later steps, for the value picker.
            output = output_of(name) if kind == "action" else None
            if output is not None:
                entry["output_schema"] = output
            # What the block does, an example and its effect (FLO-05-A1).
            entry.update(texts_of(kind, name))
            out.append(entry)
    return out


def _with_files(schema: Any) -> Any:
    """The input schema of an action a bridge executes: a field the bridge
    fills with a file of the run says so (``x-accepts: file``, ADR 0228), so
    the editor offers one. The registration and its hash stay as they are."""
    fields = schema.get("properties") if isinstance(schema, dict) else None
    if not isinstance(fields, dict):
        return schema
    marked = {
        name: {**field, "x-accepts": "file"}
        for name, field in fields.items()
        if isinstance(field, dict) and takes_file(field, schema)
    }
    return {**schema, "properties": {**fields, **marked}} if marked else schema


def _manifest(
    manifest: dict[str, Any], origin: str, declaration: dict[str, Any] | None = None
) -> list[dict[str, Any]]:
    provider = str(manifest["metadata"]["name"])
    spec = manifest.get("spec", {})
    declared = link.actions(declaration)
    # The provider acts through a connection (its account or server): the
    # editor says so when the folder offers none (``connects``).
    connects = "connection" in spec
    # Actions of links and MCP servers run in a bridge of Flow (ADR 0228); a
    # provider reads its input itself.
    bridged = origin == "link" or manifest["metadata"].get("vendor") == "mcp"
    out: list[dict[str, Any]] = []

    def own(name: str) -> dict[str, Any]:
        # Only a shipped provider has texts of its blocks here; a link has none.
        return block_texts(provider, name) if origin == "provider" else {}

    for trigger in spec.get("triggers", []):
        schemas = [e.get("data_schema", {}) for e in trigger.get("events", [])]
        out.append(
            own(str(trigger["name"]))
            | {
                "type": f"{provider}/{trigger['name']}@{trigger['version']}",
                "kind": "trigger",
                "origin": origin,
                "provider": provider,
                "title": _title(trigger["name"], trigger.get("title")),
                "effect": "read",
                "delivery": trigger.get("delivery"),
                # Event data is foreign content, whoever sends it.
                "trust": "untrusted",
                "data_class_hint": trigger.get("data_class_hint"),
                "connects": connects,
                "config_schema": trigger.get("config_schema", {}),
                "output_schema": schemas[0] if len(schemas) == 1 else {"anyOf": schemas},
            }
        )
    for action in spec.get("actions", []):
        declaration_of = declared.get(str(action["name"]), {})
        out.append(
            own(str(action["name"]))
            | {
                "type": f"{provider}/{action['name']}@{action['version']}",
                "kind": "action",
                "origin": origin,
                "provider": provider,
                "title": _title(action["name"], action.get("title")),
                "effect": action["effect"],
                "repeatability": action["retry"],
                # Links say with whose rights an action acts and up to which
                # data class it may be used; providers act with the run's.
                "identity": declaration_of.get("identity"),
                "data_class_max": declaration_of.get("data_class_max"),
                # What a link says the action is for (ADR 0194).
                "tags": sorted(declaration_of.get("tags") or []),
                "connects": connects,
                "input_schema": _with_files(action.get("input_schema", {}))
                if bridged
                else action.get("input_schema", {}),
                "output_schema": action.get("output_schema", {}),
            }
        )
    return out


def _without_gateway(entry: dict[str, Any]) -> dict[str, Any]:
    """The language-model blocks stay listed, locked with their reason (FLO-24);
    the release refuses both without a gateway."""
    if entry["type"] not in ("llm@1", "llm.tools@1"):
        return entry
    reason = {lang: describe(NOT_CONFIGURED_CODE, lang)["title"] for lang in ("de", "en")}
    return {**entry, "locked": {"code": NOT_CONFIGURED_CODE, "reason": reason}}


def _is_mcp(provider: dict[str, Any]) -> bool:
    return provider.get("state") == "accepted" and (
        provider.get("manifest", {}).get("metadata", {}).get("vendor") == "mcp"
    )


def with_models(listed: list[dict[str, Any]], aliases: list[str]) -> list[dict[str, Any]]:
    """The built-in blocks of a language model offer the model aliases of the
    installation at their ``model`` setting (``x-suggestions``): the editor
    lists them while the person types; another name stays possible and the
    release check decides (ADR 0083)."""
    if not aliases:
        return listed
    out = []
    for entry in listed:
        model = ((entry.get("input_schema") or {}).get("properties") or {}).get("model")
        builtin = entry.get("origin") == "builtin"
        if builtin and isinstance(model, dict) and model.get("type") == "string":
            schema = copy.deepcopy(entry["input_schema"])
            schema["properties"]["model"]["x-suggestions"] = sorted(aliases)
            out.append({**entry, "input_schema": schema})
        else:
            out.append(entry)
    return out


def entries(
    providers: list[dict[str, Any]], links: list[dict[str, Any]], *, model_gateway: bool = True
) -> list[dict[str, Any]]:
    """``providers``: name, state and manifest of each registered provider.
    ``links``: provider, add-on, state and approved declaration of each link,
    and under ``held`` the actions of it that are not offered at present;
    an action of a link whose provider has no ``endpoint`` (no bridge) is
    listed locked.
    Without a ``model_gateway`` the language-model blocks are locked, without
    an accepted MCP server the tool block."""
    by_provider = {str(row["provider"]): row for row in links}
    out = _builtin() if model_gateway else [_without_gateway(e) for e in _builtin()]
    # The tool block needs a registered MCP server to call (ADR 0075).
    if not any(_is_mcp(p) for p in providers):
        out = [
            {**e, "locked": {"code": NO_MCP_SERVER_CODE, "reason": dict(NO_MCP_SERVER)}}
            if e["type"] == "mcp@1" and e["kind"] == "action"
            else e
            for e in out
        ]
    for provider in sorted(providers, key=lambda p: str(p["name"])):
        row = by_provider.get(str(provider["name"]))
        if row is None:
            if provider["state"] == "accepted":
                out.extend(_manifest(provider["manifest"], "provider"))
        elif row["state"] == "active" and provider["state"] == "accepted":
            found = _manifest(provider["manifest"], "link", row["approved_declaration"])
            held = {f"{provider['name']}/{name}" for name in row.get("held", ())}
            # Events reach Flow without a bridge; actions need one (ADR 0136).
            bridged = bool(provider.get("endpoint"))
            out.extend(
                {**entry, "addon": row["addon"]}
                | (
                    {}
                    if bridged or entry["kind"] != "action"
                    else {"locked": {"code": NO_BRIDGE_CODE, "reason": dict(NO_BRIDGE)}}
                )
                for entry in found
                if entry["kind"] != "action" or entry["type"].rpartition("@")[0] not in held
            )
    return out


def for_person(
    entries: list[dict[str, Any]],
    connections: dict[str, set[str]],
    usable: Callable[[str], bool],
) -> list[dict[str, Any]]:
    """The catalogue as one person sees it in the editor (FLO-04-A4): an
    action of a provider or link that acts through connections stays listed
    but is locked, with the integration's name in the reason, when the
    person may use none of them. ``connections``: provider name to the
    connections approved for it; ``usable``: whether the person holds the
    right of use of a connection. The server refuses such a draft again
    (``papaia_flow_services.drafts``); this is only what the palette shows."""
    out: list[dict[str, Any]] = []
    for entry in entries:
        provider = str(entry.get("provider", ""))
        through = connections.get(provider, set())
        if (
            entry["kind"] != "action"
            or "locked" in entry
            or not through
            or any(usable(c) for c in sorted(through))
        ):
            out.append(entry)
            continue
        name = str(entry.get("addon") or provider)
        reason = {"de": f"Sie dürfen „{name}“ nicht nutzen.", "en": f"You may not use “{name}”."}
        out.append({**entry, "locked": {"code": NO_USE_RIGHT_CODE, "reason": reason}})
    return out
