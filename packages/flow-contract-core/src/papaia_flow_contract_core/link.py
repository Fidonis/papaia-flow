"""The ``flow:`` section of an add-on manifest: a link (ADR 0115).

An add-on of the platform declares events that start or signal a flow and
actions a flow can call, without implementing the provider contract. Flow
reads the section, a second person approves it, and Flow then treats it as a
provider registration derived by :func:`manifest_of`:

* an event ``document.added`` of the add-on ``archive-standin`` becomes the
  trigger type ``archive_standin/document_added@<version>``;
* an action becomes the step type ``<add-on>/<action>@<version>``.

The names follow the manifest name rule of the contract (lower-case letters,
digits and ``_``), so ``-`` and ``.`` become ``_``; two names of one section
that collide under the rule are refused, never merged.

This module has no dependency on any Flow service (AR-51): the bridge that
executes the actions imports it as a provider does.
"""

from __future__ import annotations

import copy
import hashlib
import re
from collections.abc import Collection, Mapping
from functools import cache
from typing import Any
from urllib.parse import quote

from jsonschema import Draft202012Validator
from referencing import Registry
from referencing.exceptions import NoSuchResource

from papaia_flow_contract_core import limits, spec

SCHEMA_FILE = "link.v1.schema.json"
SECTION = "flow"
SOURCE_PREFIX = "urn:papaia:addon:"
# 53 characters: the registry keeps the signing secret of a link under
# ``flow-link-<add-on>``, and a connection name has 63.
# ``\Z``: a name ends where the text ends, also before a line feed.
ADDON_NAME = re.compile(r"^[a-z][a-z0-9-]{0,52}\Z")
# The name of an event or action as the schema of the section defines it.
ENTRY_NAME = re.compile(r"[a-z][a-z0-9]*([._-][a-z0-9]+)*")
ENTRY_NAME_MAX = 63
DEFAULT_RETRY = "at_most_once"
DEFAULT_SECRET = "api_key"  # noqa: S105 - the name of a secret, not a value
DEFAULT_TIMEOUT = "30s"
ERRORS = [
    "invalid_input",
    "auth",
    "forbidden",
    "not_found",
    "rate_limited",
    "retryable",
    "permanent",
    "unknown_outcome",
]
# Why flow-control hands a step of a link no call, with the catalogue code.
REFUSAL_CODES = {
    "link_suspended": "FLOW-LINK-SUSPENDED",
    "link_data_class": "FLOW-LINK-DATA-CLASS",
    "link_identity": "FLOW-LINK-IDENTITY",
    "link_action": "FLOW-LINK-ACTION-NOT-DECLARED",
    "link_token": "FLOW-LINK-NO-RUN-TOKEN",
    # Links derived from the platform catalog (ADR 0136).
    "link_changed": "FLOW-CAPABILITY-CHANGED",
    "link_gone": "FLOW-BLOCK-GONE",
    # A REST operation of the catalog runs only as a person (ADR 0227).
    "link_person": "FLOW-LINK-PERSON-ONLY",
}


def service_run_token_actions(declaration: Mapping[str, Any]) -> list[str]:
    """The actions of ``declaration`` that carry the run token of a service
    account (identity ``service`` with an ``audience``, ADR 0239). Only a
    declaration derived from the platform catalog may hold one: an add-on's
    own section never does."""
    return [
        str(a.get("name"))
        for a in declaration.get("actions", [])
        if isinstance(a, Mapping) and a.get("identity") == "service" and "audience" in a
    ]


def carries_run_token(action: Mapping[str, Any]) -> bool:
    """Whether the bridge sends the token of the run for ``action``: the
    person's, or the service account's for an action that names an audience
    (ADR 0239). Such an action never uses the secret of a connection."""
    return action.get("identity") == "person" or (
        action.get("identity") == "service" and "audience" in action
    )


# A segment ``{name}`` of a REST path, filled from the input (ADR 0227).
PLACEHOLDER = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]{0,63})\}")
# Fields of the body Flow fills from the run (ADR 0227); never the author.
RUN_FIELDS = ("data_class",)
DATA_CLASSES = (
    "public",
    "internal",
    "partner_contact",
    "personal",
    "employee",
    "confidential",
    "special",
    "professional_secret",
)
_SEGMENT_MAX = 256
_NO_SEGMENT = re.compile(r"[/\\\x00-\x1f\x7f]")
_SEMVER = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+([-+][0-9A-Za-z.-]+)?$")
_INVALID = re.compile(r"[^a-z0-9_]")


def _refuse(uri: str) -> Any:
    raise NoSuchResource(uri)


# A declared schema is foreign data: what it refers to outside itself is
# never fetched, neither from a file nor from an address.
_CLOSED: Registry[Any] = Registry(retrieve=_refuse)  # type: ignore[call-arg]  # attrs field, unseen by the stubs
_REFS = ("$ref", "$dynamicRef", "$recursiveRef")
_SCHEMAS = (("events", "data_schema"), ("actions", "input_schema"), ("actions", "output_schema"))


def foreign_refs(node: Any) -> list[str]:
    """Every reference in a schema that leaves the schema (anything but
    ``#...``)."""
    found: list[str] = []
    stack = [node]
    while stack:
        item = stack.pop()
        if isinstance(item, dict):
            for key, value in item.items():
                if key in _REFS and isinstance(value, str):
                    if not value.startswith("#"):
                        found.append(value)
                else:
                    stack.append(value)
        elif isinstance(item, list):
            stack.extend(item)
    return found


@cache
def _validator() -> Draft202012Validator:
    return Draft202012Validator(spec.schema(SCHEMA_FILE))


def provider_id(addon: str) -> str:
    """Name of the add-on in type names and in the provider registry."""
    return _INVALID.sub("_", addon.lower())[:64]


def capability_id(name: str) -> str:
    """Name of a declared event or action in type names."""
    return _INVALID.sub("_", name.lower())[:64]


def type_name(addon: str, entry: dict[str, Any]) -> str:
    """``<add-on>/<name>@<version>`` as a definition writes it."""
    return f"{provider_id(addon)}/{capability_id(str(entry['name']))}@{int(entry['version'])}"


def declaration_errors(declaration: Any) -> list[str]:
    """Violations of the strict schema and of the name rule (empty: valid)."""
    found = sorted(_validator().iter_errors(declaration), key=lambda e: list(e.absolute_path))
    errors = [
        "/".join(str(p) for p in e.absolute_path) + ": " + str(e.validator) for e in found[:20]
    ]
    if errors:
        return errors
    for kind, part in _SCHEMAS:
        errors.extend(
            f"{kind}/{index}/{part}: $ref"
            for index, entry in enumerate(declaration.get(kind, []))
            if foreign_refs(entry.get(part))
        )
    if errors:
        return errors
    for kind in ("events", "actions"):
        seen: dict[tuple[str, int], str] = {}
        for entry in declaration.get(kind, []):
            key = (capability_id(entry["name"]), int(entry["version"]))
            if key in seen:
                errors.append(
                    f"{kind}: {seen[key]} and {entry['name']} collide under the name rule"
                )
            seen[key] = entry["name"]
    return errors


def is_clear_text(address: str) -> bool:
    """Whether what is sent to ``address`` travels readable."""
    return address.strip().lower().startswith("http:")


def clear_text(declaration: dict[str, Any], *, every: bool = False) -> list[str]:
    """The ``via: rest`` actions whose address is ``http://`` although they
    carry the token of the person; with ``every`` (profile kritis) whoever's
    key they carry."""
    return [
        str(action["name"])
        for action in declaration.get("actions", [])
        if is_clear_text(str(action.get("base_url", ""))) and (every or carries_run_token(action))
    ]


def problems(addon: str, declaration: dict[str, Any]) -> list[str]:
    """What keeps a valid declaration of ``addon`` from being proposed: a
    source that names another add-on, a schema that is still a file, a
    schema that refers to something outside itself, or an address in clear
    text for the token of a person."""
    out = []
    if declaration.get("source") != SOURCE_PREFIX + addon:
        out.append("source names another add-on")
    out.extend(
        f"data_schema of {event['name']} is a file"
        for event in declaration.get("events", [])
        if not isinstance(event.get("data_schema"), dict)
    )
    # A schema file is inlined after the strict check: looked at again here.
    out.extend(
        f"{key} of {entry['name']} refers outside itself"
        for kind, key in _SCHEMAS
        for entry in declaration.get(kind, [])
        if foreign_refs(entry.get(key))
    )
    out.extend(f"base_url of {name} is clear text" for name in clear_text(declaration))
    out.extend(
        f"path of {action['name']} names {field} that the input does not require"
        for action in declaration.get("actions", [])
        for field in placeholders(str(action.get("path", "")))
        if field not in _required(action.get("input_schema"))
    )
    return out


def _required(schema: Any) -> set[str]:
    """The fields an input schema declares and requires."""
    if not isinstance(schema, dict):
        return set()
    required = schema.get("required")
    declared = schema.get("properties")
    if not isinstance(required, list) or not isinstance(declared, dict):
        return set()
    return {str(name) for name in required if name in declared}


def placeholders(path: str) -> list[str]:
    """The names of the ``{name}`` segments of a REST path, in order."""
    return PLACEHOLDER.findall(path)


def fill_path(path: str, data: Any) -> tuple[str, dict[str, Any]]:
    """The path with every ``{name}`` segment filled from ``data`` and the
    rest of ``data`` (ADR 0227). A value is a string or an integer without
    ``/``, ``\\`` or control characters, percent-encoded as one segment: it
    can add no segment, query or fragment and never move the call
    elsewhere. A missing, empty or dot value, or any other type, raises
    ``ValueError`` naming the field, never the value (it may be personal
    data)."""
    names = placeholders(path)
    if not names:
        return path, dict(data) if isinstance(data, dict) else data
    if not isinstance(data, dict):
        raise ValueError("value: the input of a path with fields is an object")
    rest = dict(data)

    def one(found: re.Match[str]) -> str:
        name = found.group(1)
        value = rest.pop(name, None)
        if isinstance(value, bool) or not isinstance(value, str | int):
            raise ValueError(f"{name}: a path field is a string or an integer")
        text = str(value)
        # An encoded slash is decoded by many servers before they route, so a
        # value with one could reach another route: refused, as is a dot
        # segment, a backslash or a control character.
        if (
            text in ("", ".", "..")
            or len(text) > _SEGMENT_MAX
            or _NO_SEGMENT.search(text) is not None
        ):
            raise ValueError(f"{name}: no path segment")
        return quote(text, safe="")

    return PLACEHOLDER.sub(one, path), rest


def schema_problem(
    schema: dict[str, Any], value: Any, *, skip: Collection[tuple[str | int, ...]] = ()
) -> str | None:
    """The first violation of a declared schema by ``value``: its place and
    the rule, never the value itself (it may be personal data). Violations
    at a place in ``skip`` do not count: its value is not there yet."""
    try:
        found = sorted(
            Draft202012Validator(schema, registry=_CLOSED).iter_errors(value),
            key=lambda e: list(e.absolute_path),
        )
    except Exception:  # noqa: BLE001 - a schema that cannot be used admits nothing
        return "schema: unusable"
    found = [e for e in found if tuple(e.absolute_path) not in skip]
    if not found:
        return None
    place = "/".join(str(p) for p in found[0].absolute_path) or "value"
    return f"{place}: {found[0].validator}"


def digest(declaration: Any) -> str:
    """Digest of the declaration a decision approves."""
    return "sha256:" + hashlib.sha256(spec.canonical(declaration)).hexdigest()


def events(declaration: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    """Declared events by their name in type names (latest version last)."""
    return {capability_id(e["name"]): e for e in (declaration or {}).get("events", [])}


def actions(declaration: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    return {capability_id(a["name"]): a for a in (declaration or {}).get("actions", [])}


def _trigger(event: dict[str, Any]) -> dict[str, Any]:
    schema = event["data_schema"] if isinstance(event["data_schema"], dict) else {}
    out: dict[str, Any] = {
        "name": capability_id(event["name"]),
        "version": int(event["version"]),
        "title": copy.deepcopy(event["title"]),
        # Flow's receiver hands the events over; no instance holds a lease.
        "delivery": "push",
        "guarantee": "at_least_once",
        "replay": "none",
        "config_schema": {"type": "object", "additionalProperties": False},
        "events": [
            {
                "type": event["name"],
                "data_schema": copy.deepcopy(schema),
                "envelope": ["subject", "time"],
            }
        ],
        "trust": "untrusted",
    }
    if "data_class_hint" in event:
        out["data_class_hint"] = event["data_class_hint"]
    return out


def _action(action: dict[str, Any]) -> dict[str, Any]:
    return {
        "name": capability_id(action["name"]),
        "version": int(action["version"]),
        "title": copy.deepcopy(action["title"]),
        "effect": action["effect"],
        "retry": action.get("retry", DEFAULT_RETRY),
        "timeout": action.get("timeout", DEFAULT_TIMEOUT),
        "input_schema": copy.deepcopy(action["input_schema"]),
        "output_schema": copy.deepcopy(action["output_schema"]),
        "errors": list(ERRORS),
    }


def manifest_of(addon: str, version: str, declaration: dict[str, Any]) -> dict[str, Any]:
    """The provider registration Flow derives from an approved declaration.

    Effect and repeatability come from the declaration; an action without a
    declared repeatability is ``at_most_once``. Identity, data class limit
    and the way an action is executed are not part of a provider manifest;
    Flow reads them from the approved declaration itself.
    """
    body: dict[str, Any] = {"endpoint": {"base_path": "/v1", "auth": ["mtls"]}}
    secrets = sorted(
        {
            str(a.get("secret", DEFAULT_SECRET))
            for a in declaration.get("actions", [])
            if a["identity"] == "service" and "audience" not in a
        }
    )
    if secrets:
        body["connection"] = {"schema": {"type": "object"}, "secrets": secrets}
    if declaration.get("events"):
        body["triggers"] = [_trigger(e) for e in declaration["events"]]
    if declaration.get("actions"):
        body["actions"] = [_action(a) for a in declaration["actions"]]
    manifest = {
        "apiVersion": "provider.flow.papaia/v1alpha",
        "kind": "Provider",
        "metadata": {
            "name": provider_id(addon),
            "vendor": "addon",
            "version": version if _SEMVER.match(version) else "0.0.0",
            "license": "NOASSERTION",
            "contract": limits.CONTRACT_VERSION,
        },
        "spec": body,
    }
    errors = spec.manifest_errors(manifest)
    if errors:
        raise ValueError("derived registration is invalid: " + "; ".join(errors[:5]))
    return manifest
