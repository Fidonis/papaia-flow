"""Static check of trigger fields against the provider manifest.

A definition reads its start event as ``trigger``. When every trigger of the
definition is served by a registered provider, each ``trigger.…`` read of an
expression must be supplied by every one of them:

* envelope attributes: the required ones (``specversion``, ``id``,
  ``source``, ``type``), ``data``, and the optional ones the manifest lists
  under ``events[].envelope``;
* ``trigger.data.<field>``: declared under ``properties`` of the data schema
  of every event of the trigger (a schema without ``properties`` is open).

Definitions with a built-in trigger (``manual@1`` and the like) are not
checked: their input has no manifest.
"""

from __future__ import annotations

from typing import Any

from papaia_flow_definition.errors import Issue
from papaia_flow_definition.strict_yaml import load
from papaia_flow_definition.validator import ValidationReport
from papaia_flow_release.registry import CapabilityDescriptor, Registry, split_type

CODE = "FLOW-TRIGGER-FIELD-UNKNOWN"
REQUIRED = frozenset({"specversion", "id", "source", "type", "data"})


def _data_fields(schema: dict[str, Any]) -> set[str] | None:
    """Declared fields of a data schema; None if the schema is open."""
    variants = schema.get("anyOf") if "anyOf" in schema else [schema]
    fields: set[str] | None = None
    for variant in variants or []:
        props = variant.get("properties") if isinstance(variant, dict) else None
        if not isinstance(props, dict):
            return None
        keys = set(props)
        fields = keys if fields is None else fields & keys
    return fields


def _triggers(data: Any, registry: Registry) -> list[CapabilityDescriptor]:
    """Descriptors of all triggers, or none if one is built in or unknown."""
    out: list[CapabilityDescriptor] = []
    for trig in data["spec"].get("triggers", []):
        kind = str(trig["type"])
        descriptor = registry.get(kind) if split_type(kind) else None
        if descriptor is None or descriptor.kind != "trigger":
            return []
        out.append(descriptor)
    return out


def _message(
    read: str, envelope: frozenset[str] | set[str], data_fields: set[str] | None
) -> str | None:
    root, _, rest = read.partition(".")
    if root != "trigger" or not rest:
        return None
    attribute, _, field = rest.partition(".")
    if attribute not in envelope:
        return f"the trigger does not supply '{attribute}'"
    if attribute == "data" and field and data_fields is not None:
        name = field.split(".", 1)[0]
        if name not in data_fields:
            return f"the trigger data has no field '{name}'"
    return None


def check(text: str, report: ValidationReport, registry: Registry) -> list[Issue]:
    if not report.ok:
        return []
    doc = load(text)
    triggers = _triggers(doc.data, registry)
    if not triggers:
        return []
    envelope = REQUIRED | set.intersection(*(set(t.envelope) for t in triggers))
    data_fields: set[str] | None = None
    for descriptor in triggers:
        fields = _data_fields(descriptor.output_schema)
        if fields is not None:
            data_fields = fields if data_fields is None else data_fields & fields
    issues: list[Issue] = []
    for expr in report.expressions:
        for read in sorted(expr.reads):
            message = _message(read, envelope, data_fields)
            if message:
                line, column = doc.position(expr.path)
                issues.append(Issue(CODE, expr.path, line, column, f"{read}: {message}"))
    return issues
