"""Server check of the settings of provider and link blocks (FLO-05, FL-04 no. 6).

The editor builds the form of a block from the settings schema the catalogue
serves: the manifest's ``input_schema`` of an action (the step's ``input``)
and ``config_schema`` of a trigger (its ``config``). The client form is no
control, so the same schema is applied here, for ``POST /workflows/validate``
and for every plan a submission goes through:

* ``FLOW-REQUIRED-MISSING``: a required setting is missing or an empty text;
  the same code and wording as the editor;
* the literal values (not given by an expression) against the schema, with
  the codes of the definition check: ``FLOW-SCHEMA-TYPE``, ``-VALUE``,
  ``-RANGE``, ``-PATTERN``, ``-UNKNOWN-FIELD``, ``-ONE-OF`` and ``-INVALID``.

A value holding an expression (``${…}``) is filled at run time and is only
counted as present. The settings of a built-in block are fields of the step
and are checked by the definition schema itself. A block the registry does
not know is the release check's finding (``FLOW-REL-UNKNOWN-CAPABILITY``).
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from jsonschema.exceptions import SchemaError, ValidationError

from papaia_flow_definition import closed_schema
from papaia_flow_definition.errors import Issue
from papaia_flow_definition.strict_yaml import load
from papaia_flow_definition.validator import ValidationReport
from papaia_flow_definition.walk import iter_steps, iter_triggers
from papaia_flow_release.registry import Registry, split_type

REQUIRED = "FLOW-REQUIRED-MISSING"
_CODES = {
    "type": "FLOW-SCHEMA-TYPE",
    "enum": "FLOW-SCHEMA-VALUE",
    "const": "FLOW-SCHEMA-VALUE",
    "minimum": "FLOW-SCHEMA-RANGE",
    "maximum": "FLOW-SCHEMA-RANGE",
    "exclusiveMinimum": "FLOW-SCHEMA-RANGE",
    "exclusiveMaximum": "FLOW-SCHEMA-RANGE",
    "minLength": "FLOW-SCHEMA-RANGE",
    "maxLength": "FLOW-SCHEMA-RANGE",
    "minItems": "FLOW-SCHEMA-RANGE",
    "maxItems": "FLOW-SCHEMA-RANGE",
    "pattern": "FLOW-SCHEMA-PATTERN",
    "additionalProperties": "FLOW-SCHEMA-UNKNOWN-FIELD",
    "oneOf": "FLOW-SCHEMA-ONE-OF",
}
_INVALID = "FLOW-SCHEMA-INVALID"


def _has_expression(value: Any) -> bool:
    if isinstance(value, str):
        return "${" in value
    if isinstance(value, dict):
        return any(_has_expression(v) for v in value.values())
    if isinstance(value, list):
        return any(_has_expression(v) for v in value)
    return False


def _empty(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _blocks(data: Any) -> Iterator[tuple[str, str, Any, str]]:
    """Provider blocks as (type, kind, settings, pointer of the settings)."""
    for trigger, pointer in iter_triggers(data):
        yield str(trigger.get("type", "")), "trigger", trigger.get("config"), f"{pointer}/config"
    for ref in iter_steps(data):
        yield ref.type, "action", ref.step.get("input"), f"{ref.pointer}/input"


def _literal_issues(
    schema: dict[str, Any], settings: dict[str, Any], pointer: str
) -> Iterator[tuple[str, str, str]]:
    # Required settings are counted above, expressions only at run time.
    literal = {k: v for k, v in settings.items() if not _has_expression(v)}
    shape = {k: v for k, v in schema.items() if k not in ("required", "oneOf", "anyOf")}
    try:
        # A link's manifest is foreign data: nothing outside it is fetched.
        errors = sorted(
            closed_schema.errors(shape, literal), key=lambda e: [str(p) for p in e.absolute_path]
        )
    except SchemaError:
        return
    for error in errors:
        yield _map(error, pointer)


def _map(error: ValidationError, pointer: str) -> tuple[str, str, str]:
    path = pointer + "".join(f"/{p}" for p in error.absolute_path)
    kind = str(error.validator)
    if kind == "additionalProperties" and isinstance(error.instance, dict):
        shape = error.schema if isinstance(error.schema, dict) else {}
        allowed = set(shape.get("properties", {}))
        extra = sorted(k for k in error.instance if k not in allowed)
        if extra:
            return _CODES[kind], f"{path}/{extra[0]}", f"unknown setting {extra[0]!r}"
    return _CODES.get(kind, _INVALID), path, error.message


def check(text: str, report: ValidationReport, registry: Registry) -> list[Issue]:
    """Findings in the settings of the definition's provider and link blocks."""
    if not report.ok:
        return []
    doc = load(text)
    issues: list[Issue] = []

    def add(code: str, path: str, message: str) -> None:
        line, column = doc.position(path)
        issues.append(Issue(code, path, line, column, message))

    for type_name, kind, raw, pointer in _blocks(doc.data):
        descriptor = registry.get(type_name) if split_type(type_name) else None
        if descriptor is None or descriptor.kind != kind:
            continue
        schema = descriptor.config_schema if kind == "trigger" else descriptor.input_schema
        settings = raw if isinstance(raw, dict) else {}
        required = schema.get("required")
        for name in required if isinstance(required, list) else []:
            if _empty(settings.get(name)):
                add(REQUIRED, f"{pointer}/{name}", f"{name!r} is required")
        for code, path, message in _literal_issues(schema, settings, pointer):
            add(code, path, message)
    return issues
