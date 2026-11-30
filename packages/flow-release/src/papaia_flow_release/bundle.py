"""Bundle of a workflow for people and other installations, format 2 (ADR 0114).

A bundle is one JSON document in canonical form (sorted members, no white
space, UTF-8, integers only), so the same deployment always gives the same
bytes::

    {"content": {...}, "format": 2, "kind": "FlowBundle",
     "manifest": {"content": "sha256:...", "definitions": {"<name>": "sha256:..."}},
     "signature": {"algorithm": "ed25519", "key_id": "...", "value": "..."} | null}

``content`` holds the definitions (the workflow and the subflows it pins),
version and changelog, and what the workflow needs where it is imported:
provider actions and trigger types, connections by name and contract, roles,
data class and capability list. It holds no person from the records of the
installation (authors are a count), no run data and no value of a
connection. The definitions are exported as they are: a person identifier an
author wrote into one (:func:`literal_persons`) is in the bundle only when
the exporter said so, and ``content.persons`` then names the places.
``manifest`` holds the
digests; the signature is made over the manifest only and can be taken off
or replaced without touching what it covers. The digest of the manifest is
the digest of the bundle.

This module reads and builds the document; keys and trust are the
installation's (``papaia_flow_services.bundles``).
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from jsonschema import Draft202012Validator

from papaia_flow_definition import settings as setting_rules
from papaia_flow_definition.digest import canonical_json
from papaia_flow_definition.errors import DefinitionError
from papaia_flow_definition.mcp import capability_type
from papaia_flow_definition.schema import FOLDER_PATTERN, NAME_PATTERN
from papaia_flow_definition.settings import NAME_PATTERN as SETTING_PATTERN
from papaia_flow_definition.settings import TYPES as SETTING_TYPES
from papaia_flow_definition.settings import declared as declared_settings
from papaia_flow_definition.strict_yaml import load
from papaia_flow_definition.validator import validate_text
from papaia_flow_definition.walk import iter_steps, iter_triggers
from papaia_flow_release.registry import split_type
from papaia_flow_release.versioning import _outline
from papaia_flow_release.versioning import connections as connection_names

KIND = "FlowBundle"
FORMAT = 2
MAX_BYTES = 512 * 1024
MAX_DEPTH = 16
MAX_DEFINITIONS = 32
SIGNED_PREFIX = b"papaia-flow-bundle-v2\n"
# The channel every installation has (ADR 0113).
BUILT_IN_CHANNEL = "tasklist"

_DIGEST = {"type": "string", "pattern": "^sha256:[0-9a-f]{64}$"}
_NAME = {"type": "string", "pattern": NAME_PATTERN}
_VERSION = {"type": "string", "pattern": r"^[1-9][0-9]{0,8}\.(0|[1-9][0-9]{0,8})$"}
_SHORT = {"type": "string", "maxLength": 255}
_TYPE = {"type": "string", "pattern": r"^[a-z][a-z0-9_-]*/[a-z][a-z0-9_-]*@[1-9][0-9]*$"}


def _obj(_optional: dict[str, Any] | None = None, **props: Any) -> dict[str, Any]:
    return {
        "type": "object",
        "required": sorted(props),
        "properties": {**props, **(_optional or {})},
        "additionalProperties": False,
    }


def _list(items: dict[str, Any], limit: int = 500) -> dict[str, Any]:
    return {"type": "array", "items": items, "maxItems": limit}


SCHEMA: dict[str, Any] = _obj(
    kind={"const": KIND},
    format={"const": FORMAT},
    content=_obj(
        workflow=_NAME,
        version=_VERSION,
        environment={"enum": ["prod", "dev", "test"]},
        origin=_obj(installation={"type": ["string", "null"], "maxLength": 64}),
        data_class=_SHORT,
        capabilities=_list(_SHORT),
        # How many persons wrote the release; who they are stays at home.
        authors={"type": "integer", "minimum": 0},
        changelog=_list(
            _obj(
                version=_VERSION,
                bump={"enum": ["first", "major", "minor"]},
                reasons=_list(_SHORT),
                change_note=_SHORT,
                changes=_list(_SHORT),
            )
        ),
        definitions={
            **_list(
                _obj(
                    workflow=_NAME,
                    role={"enum": ["root", "subflow"]},
                    version={"oneOf": [_VERSION, {"type": "null"}]},
                    definition={"type": "string", "maxLength": MAX_BYTES},
                    definition_digest=_DIGEST,
                ),
                MAX_DEFINITIONS,
            ),
            "minItems": 1,
        },
        requires=_obj(
            # Present only when the workflow has such a part (ADR 0118), so
            # a bundle without them keeps the bytes it always had.
            {
                # Settings by name and type; the default is in the definition,
                # a value of the installation is never exported.
                "settings": _list(
                    _obj(
                        workflow=_NAME,
                        name={"type": "string", "pattern": SETTING_PATTERN},
                        type={"enum": list(SETTING_TYPES)},
                    )
                ),
                # Types that come from a link of an add-on where it was exported.
                "links": _list(
                    _obj(
                        addon={"type": "string", "pattern": "^[a-z][a-z0-9-]{0,52}$"},
                        types=_list(_TYPE),
                    )
                ),
            },
            actions=_list(_TYPE),
            triggers=_list(_TYPE),
            connections=_list(_obj(name=_NAME, contract=_SHORT)),
            roles=_list(_SHORT),
        ),
    ),
    manifest=_obj(
        content=_DIGEST,
        definitions={
            "type": "object",
            "propertyNames": {"pattern": NAME_PATTERN},
            "additionalProperties": _DIGEST,
            "maxProperties": MAX_DEFINITIONS,
        },
    ),
    signature={
        "oneOf": [
            {"type": "null"},
            _obj(
                algorithm={"const": "ed25519"},
                key_id={"type": "string", "pattern": "^ed25519:[0-9a-f]{16}$"},
                value={"type": "string", "pattern": "^[A-Za-z0-9_-]{86}$"},
            ),
        ]
    },
)
# Members a bundle has only when there is something to say; a bundle without
# them reads as before.
# What a definition names beside provider actions and connections: the
# workflow that handles its failures (ADR 0116) and the channels of its
# notifications (ADR 0113).
_REQUIRES = SCHEMA["properties"]["content"]["properties"]["requires"]["properties"]
_REQUIRES["workflows"] = {**_list(_NAME), "minItems": 1}
_REQUIRES["channels"] = {**_list(_NAME), "minItems": 1}
# The directory groups a definition addresses, apart from its roles: a role
# is never a group (addendum to ADR 0077).
_REQUIRES["groups"] = {**_list(_SHORT), "minItems": 1}
# Places of literal person identifiers the exporter chose to include: a
# workflow and a step or setting of it, never the identifier.
PERSONS_PLACE = r"^[a-z][a-z0-9-]{0,62}: (step|setting) '[^']{1,150}'$"
SCHEMA["properties"]["content"]["properties"]["persons"] = {
    **_list({"type": "string", "pattern": PERSONS_PLACE}),
    "minItems": 1,
}
_VALIDATOR = Draft202012Validator(SCHEMA)


class BundleError(ValueError):
    """A bundle that cannot be read or does not hold; ``reason`` is one of
    size, syntax, duplicate, number, depth, canonical, shape, tampered, rename."""

    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason
        self.detail = detail


def _no_floats(value: Any, depth: int = 0) -> None:
    if depth > MAX_DEPTH:
        raise BundleError("depth", f"nested deeper than {MAX_DEPTH}")
    if isinstance(value, float):
        raise BundleError("number", "only integers")
    if isinstance(value, dict):
        for item in value.values():
            _no_floats(item, depth + 1)
    elif isinstance(value, list):
        for item in value:
            _no_floats(item, depth + 1)


def canonical(value: Any) -> bytes:
    """The canonical bytes of a JSON value: members sorted, no white space,
    UTF-8 without escapes beyond the required ones, integers only."""
    _no_floats(value)
    return canonical_json(value)


def text_of(document: dict[str, Any]) -> str:
    return canonical(document).decode("utf-8")


def _sha(value: Any) -> str:
    return "sha256:" + hashlib.sha256(canonical(value)).hexdigest()


def digest_of(manifest: dict[str, Any]) -> str:
    """The digest of a bundle: the digest of its manifest."""
    return _sha(manifest)


def signed_message(manifest: dict[str, Any]) -> bytes:
    """What the publisher signs: a prefix of its own, then the manifest."""
    return SIGNED_PREFIX + canonical(manifest)


def _pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise BundleError("duplicate", f"member {key!r} twice")
        out[key] = value
    return out


def _number(text: str) -> Any:
    raise BundleError("number", f"{text} is not an integer")


def _shape(document: Any) -> None:
    if not isinstance(document, dict):
        raise BundleError("shape", "a bundle is a JSON object")
    error = next(iter(_VALIDATOR.iter_errors(document)), None)
    if error is not None:
        where = "/".join(str(p) for p in error.absolute_path)
        raise BundleError("shape", f"{where}: {error.message[:120]}")


def parse(text: str) -> dict[str, Any]:
    """Read a bundle strictly: bounded size and depth, no member twice, no
    float, exactly the canonical bytes, and the shape of format 2."""
    if len(text.encode("utf-8", "replace")) > MAX_BYTES:
        raise BundleError("size", f"at most {MAX_BYTES} bytes")
    try:
        # Half a surrogate pair has no UTF-8 bytes, so no canonical form.
        text.encode("utf-8")
        document = json.loads(
            text, object_pairs_hook=_pairs, parse_float=_number, parse_constant=_number
        )
    except RecursionError as exc:
        raise BundleError("depth", f"nested deeper than {MAX_DEPTH}") from exc
    except ValueError as exc:
        if isinstance(exc, BundleError):
            raise
        raise BundleError("syntax", "not JSON") from exc
    try:
        same = canonical(document).decode("utf-8") == text
    except UnicodeError as exc:  # an escaped half of a surrogate pair
        raise BundleError("syntax", "not text in UTF-8") from exc
    if not same:
        raise BundleError("canonical", "not in canonical form")
    _shape(document)
    out: dict[str, Any] = document
    return out


def settings(definitions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The settings the definitions declare, with their defaults."""
    out = []
    for data in definitions:
        meta = data.get("metadata")
        workflow = str(meta.get("name", "")) if isinstance(meta, dict) else ""
        for name, declaration in sorted(declared_settings(data).items()):
            out.append(
                {
                    "workflow": workflow,
                    "name": name,
                    "type": str(declaration.get("type", "")),
                    "default": declaration.get("default"),
                }
            )
    return sorted(out, key=lambda s: (s["workflow"], s["name"]))


def link_types(types: list[str], links: dict[str, str]) -> list[dict[str, Any]]:
    """``types`` grouped by the add-on whose link offers them; ``links``
    names the add-on of a provider name."""
    grouped: dict[str, list[str]] = {}
    for type_name in types:
        addon = links.get(type_name.split("/", 1)[0])
        if addon is not None:
            grouped.setdefault(addon, []).append(type_name)
    return [{"addon": addon, "types": sorted(set(grouped[addon]))} for addon in sorted(grouped)]


def requirements(
    definitions: list[dict[str, Any]],
    contracts: dict[str, str],
    links: dict[str, str] | None = None,
) -> dict[str, list[Any]]:
    """What the definitions need where they run: provider actions and trigger
    types, connections by name with the contract ``contracts`` names for
    them, and the groups and roles they address (two kinds: a role is never
    a group). Names only, never a value.

    ``workflows`` and ``channels`` are there only when a definition names
    one: the failure handler (``on_failure``), unless it is one of the
    definitions, and the channels of ``notify`` steps and of the handler.
    The task list is built in and never listed.

    Where the definitions have them, also the settings they declare (name
    and type) and, with ``links`` (provider name to add-on), the types that
    come from links of add-ons (ADR 0118)."""
    actions: set[str] = set()
    triggers: set[str] = set()
    names: set[str] = set()
    roles: set[str] = set()
    groups: set[str] = set()
    handlers: set[Any] = set()
    channels: set[Any] = set()
    own = {str((data.get("metadata") or {}).get("name")) for data in definitions}

    def collect(node: Any) -> None:
        if isinstance(node, dict):
            for key, found in (("roles", roles), ("groups", groups)):
                listed = node.get(key)
                if isinstance(listed, list):
                    found.update(r for r in listed if isinstance(r, str) and "${" not in r)
            for value in node.values():
                collect(value)
        elif isinstance(node, list):
            for value in node:
                collect(value)

    for data in definitions:
        for trigger, _ in iter_triggers(data):
            if split_type(str(trigger.get("type", ""))) is not None:
                triggers.add(str(trigger["type"]))
        for ref in iter_steps(data):
            if ref.type.split("@", 1)[0] == "notify":
                channels.add(ref.step.get("channel"))
            if split_type(ref.type) is not None:
                actions.add(ref.type)
            elif ref.type.split("@", 1)[0] == "mcp":
                target = (str(ref.step.get("server")), str(ref.step.get("tool")))
                if not any("${" in part for part in target):
                    actions.add(capability_type(*target))
        names.update(connection_names(data))
        collect(data.get("spec"))
        handler = (data.get("spec") or {}).get("on_failure")
        if isinstance(handler, dict):
            handlers.add(handler.get("workflow"))
            channels.add(handler.get("channel"))
    out: dict[str, list[Any]] = {
        "actions": sorted(actions),
        "triggers": sorted(triggers),
        "connections": [{"name": n, "contract": contracts.get(n, "")} for n in sorted(names)],
        "roles": sorted(roles),
    }
    extra: dict[str, list[Any]] = {
        "groups": sorted(groups),
        "workflows": sorted(h for h in handlers if isinstance(h, str) and h not in own),
        "channels": sorted(c for c in channels if isinstance(c, str) and c != BUILT_IN_CHANNEL),
        "settings": [
            {k: s[k] for k in ("workflow", "name", "type")} for s in settings(definitions)
        ],
        "links": link_types(sorted(actions | triggers), links or {}),
    }
    out.update({name: listed for name, listed in extra.items() if listed})
    return out


def _persons_in(node: Any) -> list[str]:
    """Literal entries of every ``persons`` list below ``node``."""
    found: list[str] = []
    if isinstance(node, dict):
        listed = node.get("persons")
        if isinstance(listed, list):
            found += [p for p in listed if isinstance(p, str) and "${" not in p]
        for value in node.values():
            found += _persons_in(value)
    elif isinstance(node, list):
        for value in node:
            found += _persons_in(value)
    return found


def literal_persons(data: Any) -> dict[str, list[str]]:
    """Person identifiers a definition states itself, by place: the literal
    entries of a ``persons`` list of a step (``step '<id>'``; recipients of a
    notification, assignees of an approval and its escalation stages) and
    the default of a setting of type ``person`` (``setting '<name>'``).

    An entry computed by an expression is not one, and what an expression
    holds as a text is not examined."""
    places: dict[str, list[str]] = {}
    for name, declaration in setting_rules.declared(data).items():
        default = declaration.get("default")
        if declaration.get("type") == "person" and isinstance(default, str) and default:
            places[f"setting '{name}'"] = [default]
    for ref in iter_steps(data):
        found = _persons_in(_outline(ref.step))
        if found:
            places[f"step '{ref.id}'"] = sorted(set(found))
    return places


def build(content: dict[str, Any]) -> dict[str, Any]:
    """The unsigned bundle of ``content`` with its manifest of digests."""
    document = {
        "kind": KIND,
        "format": FORMAT,
        "content": content,
        "manifest": {"content": "sha256:" + "0" * 64, "definitions": {}},
        "signature": None,
    }
    _no_floats(content)
    _shape(document)
    document["manifest"] = {
        "content": _sha(content),
        "definitions": {d["workflow"]: d["definition_digest"] for d in content["definitions"]},
    }
    return document


def verify_digests(document: dict[str, Any]) -> dict[str, Any]:
    """The content of a bundle whose digests hold: the content digest, one
    entry per definition, and every definition read again with the digest
    the manifest names for it."""
    _shape(document)
    content, manifest = document["content"], document["manifest"]
    if _sha(content) != manifest["content"]:
        raise BundleError("tampered", "the content does not have the digest of the manifest")
    listed = {d["workflow"]: d["definition_digest"] for d in content["definitions"]}
    if listed != manifest["definitions"] or len(listed) != len(content["definitions"]):
        raise BundleError("tampered", "the definitions are not those of the manifest")
    roots = [d for d in content["definitions"] if d["role"] == "root"]
    if len(roots) != 1 or roots[0]["workflow"] != content["workflow"]:
        raise BundleError("shape", "exactly one root definition, the workflow of the bundle")
    for item in content["definitions"]:
        report = validate_text(item["definition"])
        name = _metadata(item["definition"]).get("name")
        if report.definition_digest != item["definition_digest"] or name != item["workflow"]:
            raise BundleError("tampered", f"definition {item['workflow']!r} has another digest")
    out: dict[str, Any] = content
    return out


def _metadata(text: str) -> dict[str, Any]:
    try:
        meta = load(text).data.get("metadata")
    except DefinitionError:
        return {}
    return meta if isinstance(meta, dict) else {}


def _replace(text: str, pointer: str, old: str, new: str) -> str:
    span = load(text).scalars.get(pointer)
    lines = text.split("\n")
    if span is None or not span.exact:
        raise BundleError("rename", f"{pointer} cannot be rewritten in place")
    line, start = lines[span.line - 1], span.column - 1
    if line[start : start + len(old)] != old:
        raise BundleError("rename", f"{pointer} cannot be rewritten in place")
    lines[span.line - 1] = line[:start] + new + line[start + len(old) :]
    return "\n".join(lines)


def rename(text: str, name: str, folder: str | None) -> str:
    """``text`` under another name (and folder): only these two scalars
    change, the rest of the text stays byte for byte."""
    if not re.match(NAME_PATTERN, name) or (
        folder is not None and not re.match(FOLDER_PATTERN, folder)
    ):
        raise BundleError("rename", "not a workflow name or folder")
    try:
        meta = dict(load(text).data["metadata"])
    except (DefinitionError, KeyError, TypeError) as exc:
        raise BundleError("rename", "the definition cannot be read") from exc
    out = _replace(text, "/metadata/name", str(meta["name"]), name)
    if folder is not None:
        out = _replace(out, "/metadata/folder", str(meta["folder"]), folder)
    expected = load(text).data
    expected["metadata"] = {**meta, "name": name, **({"folder": folder} if folder else {})}
    if load(out).data != expected:
        raise BundleError("rename", "the definition cannot be rewritten in place")
    return out
