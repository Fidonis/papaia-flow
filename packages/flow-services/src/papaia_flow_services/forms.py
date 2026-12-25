"""Built-in forms: a ``form@1`` trigger as a page of the console (FL-09, FLO-10).

The fields of a form are the properties of the trigger's ``input_schema``.
The console checks them first in the browser; flow-api checks them again
on every submission and answers ``422`` with the errors per field before any
run starts. An error names the field and the rule it breaks, never the value
that was entered.

A property with ``writeOnly: true`` is a secret field ("geheim", FLO-53-A6):
the console masks it, and the API redacts its value wherever it shows the run
(:mod:`papaia_flow_services.redaction`).
"""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Mapping
from typing import Any, Final

from jsonschema.exceptions import SchemaError

from papaia_flow_definition import closed_schema

FORM_TRIGGER: Final = "form@1"
# A start by hand is listed with the forms too: its start fields are a form
# the person fills in, and it starts over POST /runs (ADR 0202).
MANUAL_TRIGGER: Final = "manual@1"
# Kinds of field the console renders; any other property is "other" and makes
# the form one the console cannot fill in.
KINDS: Final = ("text", "number", "integer", "date", "choice", "boolean", "other")
MAX_FIELDS: Final = 50
MAX_LABEL: Final = 200
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
# Names of unknown fields are shown only when they are plain names.
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")


def form_trigger(data: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """The first ``form@1`` trigger of a definition, or None."""
    triggers = (data.get("spec") or {}).get("triggers") or []
    return next((t for t in triggers if t.get("type") == FORM_TRIGGER), None)


def _schema(trigger: Mapping[str, Any]) -> Mapping[str, Any]:
    schema = trigger.get("input_schema")
    return schema if isinstance(schema, Mapping) else {"type": "object"}


def _kind(prop: Mapping[str, Any]) -> str:
    if isinstance(prop.get("enum"), list):
        return "choice"
    kind = prop.get("type")
    if kind == "string":
        return "date" if prop.get("format") == "date" else "text"
    if kind in ("number", "integer", "boolean"):
        return str(kind)
    return "other"


def _number(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def _secret(prop: Mapping[str, Any]) -> bool:
    return prop.get("writeOnly") is True


def secret_names(schema: Mapping[str, Any]) -> set[str]:
    """The names of the secret fields of a form (``writeOnly: true``)."""
    props = schema.get("properties") or {}
    return {
        str(name) for name, prop in props.items() if isinstance(prop, Mapping) and _secret(prop)
    }


def secret_fields_of(data: Mapping[str, Any]) -> set[str]:
    """The secret fields of the form trigger of a definition; none without one."""
    trigger = form_trigger(data)
    return set() if trigger is None else secret_names(_schema(trigger))


def fields(schema: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The fields of a form in the order of the schema's properties."""
    props = schema.get("properties") or {}
    required = set(schema.get("required") or [])
    out: list[dict[str, Any]] = []
    for name, raw in list(props.items())[:MAX_FIELDS]:
        prop = raw if isinstance(raw, Mapping) else {}
        label = prop.get("title") if isinstance(prop.get("title"), str) else name
        field: dict[str, Any] = {
            "name": name,
            "label": str(label)[:MAX_LABEL],
            "kind": _kind(prop),
            "required": name in required,
        }
        if field["kind"] in ("number", "integer"):
            bounds = (("min", "minimum"), ("max", "maximum"))
            field |= {k: prop[s] for k, s in bounds if _number(prop.get(s))}
        if field["kind"] == "text" and isinstance(prop.get("maxLength"), int):
            field["max_length"] = prop["maxLength"]
        if field["kind"] == "choice":
            field["options"] = [o for o in prop["enum"] if isinstance(o, str | int | float)]
        if _secret(prop):
            field["secret"] = True
        out.append(field)
    return out


def manual_trigger(data: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """The first ``manual@1`` trigger of a definition, or None."""
    triggers = (data.get("spec") or {}).get("triggers") or []
    return next((t for t in triggers if t.get("type") == MANUAL_TRIGGER), None)


def describe(data: Mapping[str, Any], *, digest: str, version: Any = None) -> dict[str, Any] | None:
    """A form as the console lists and renders it: the form trigger, else the
    start by hand (``start: manual``); None without either."""
    trigger = form_trigger(data)
    start = "form"
    if trigger is None:
        trigger = manual_trigger(data)
        start = "manual"
    if trigger is None:
        return None
    meta = data.get("metadata") or {}
    return {
        "start": start,
        "workflow": meta.get("name"),
        "trigger": trigger.get("id"),
        "title": trigger.get("title") or meta.get("title") or meta.get("name"),
        "description": trigger.get("description") or meta.get("description"),
        "fields": fields(_schema(trigger)),
        "digest": digest,
        "version": version,
    }


def _number_error(
    name: str, kind: str, prop: Mapping[str, Any], value: Any
) -> dict[str, Any] | None:
    if not _number(value) or (kind == "integer" and not float(value).is_integer()):
        return {"field": name, "rule": "type"}
    low, high = prop.get("minimum"), prop.get("maximum")
    if (_number(low) and value < low) or (_number(high) and value > high):
        bounds = {k: v for k, v in (("min", low), ("max", high)) if _number(v)}
        return {"field": name, "rule": "range"} | bounds
    return None


def _date_ok(value: Any) -> bool:
    if not isinstance(value, str) or not _DATE.fullmatch(value):
        return False
    try:
        dt.date.fromisoformat(value)
    except ValueError:
        return False
    return True


def _text_error(name: str, prop: Mapping[str, Any], value: Any) -> dict[str, Any] | None:
    if not isinstance(value, str):
        return {"field": name, "rule": "type"}
    high, low = prop.get("maxLength"), prop.get("minLength")
    if isinstance(high, int) and len(value) > high:
        return {"field": name, "rule": "length", "max": high}
    if isinstance(low, int) and len(value) < low:
        return {"field": name, "rule": "length", "min": low}
    return None


def _check(field: Mapping[str, Any], prop: Mapping[str, Any], value: Any) -> dict[str, Any] | None:
    """The error of one entered value, or None."""
    name, kind = field["name"], field["kind"]
    if kind in ("number", "integer"):
        return _number_error(name, kind, prop, value)
    if kind == "text":
        return _text_error(name, prop, value)
    ok = {
        "date": lambda: _date_ok(value),
        "choice": lambda: value in prop["enum"],
        "boolean": lambda: isinstance(value, bool),
    }.get(kind, lambda: True)()
    if ok:
        return None
    return {"field": name, "rule": {"date": "date", "choice": "choice"}.get(kind, "type")}


def _asked_for(
    schema: Mapping[str, Any], value: Mapping[str, Any], known: set[str]
) -> list[dict[str, Any]]:
    """The empty fields a filled one asks for (``dependentRequired``), named
    here because the schema's own error names no field."""
    needs = schema.get("dependentRequired") or {}
    asked = (
        other
        for name, others in needs.items()
        if value.get(name) not in (None, "")
        for other in others
    )
    missing = dict.fromkeys(o for o in asked if value.get(o) in (None, "") and o not in known)
    return [{"field": o, "rule": "required"} for o in missing]


def field_errors(schema: Mapping[str, Any], value: Any) -> list[dict[str, Any]]:
    """The errors of a submission per field, in the order of the form.

    Each error is ``{"field", "rule"}`` with ``min``/``max`` where the rule has
    bounds: ``required`` (missing or empty), ``type``, ``range``, ``length``,
    ``date``, ``choice``, ``unknown`` (a field the form does not have) and
    ``invalid`` (any other rule of the schema).
    """
    if not isinstance(value, dict):
        return [{"field": "", "rule": "type"}]
    props = schema.get("properties") or {}
    errors: list[dict[str, Any]] = []
    for field in fields(schema):
        entered = value.get(field["name"])
        if entered is None or entered == "":
            if field["required"]:
                errors.append({"field": field["name"], "rule": "required"})
            continue
        found = _check(field, props.get(field["name"]) or {}, entered)
        if found is not None:
            errors.append(found)
    errors += _asked_for(schema, value, {e["field"] for e in errors})
    if schema.get("additionalProperties") is False:
        for name in value:
            if name not in props:
                shown = name if isinstance(name, str) and _NAME.fullmatch(name) else ""
                errors.append({"field": shown, "rule": "unknown"})
    if errors:
        return errors
    # Empty optional fields are left out; what remains must fit the schema.
    filled = {k: v for k, v in value.items() if v is not None and v != ""}
    try:
        rest = closed_schema.errors(dict(schema), filled)
    except SchemaError:
        return [{"field": "", "rule": "invalid"}]
    return [
        {"field": str(e.path[0]) if e.path and str(e.path[0]) in props else "", "rule": "invalid"}
        for e in rest[:1]
    ]


def submitted(value: Mapping[str, Any]) -> dict[str, Any]:
    """The values a run starts with: empty optional fields are left out."""
    return {k: v for k, v in value.items() if v is not None and v != ""}
