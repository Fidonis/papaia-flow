"""The settings block of a definition (ADR 0117).

``spec.settings`` declares named, typed values with a default. An
installation sets its own values on the workflow without changing the
definition, so a branch office or a partner adapts an imported workflow
without editing steps. Steps read them as ``settings.<name>``.

A declaration::

    settings:
      approver_role:
        type: role                 # string, number, integer, boolean,
        title: {de: ..., en: ...}  # person, role, connection
        default: sales-lead
      region: {type: string, enum: [north, south], default: north}

``person`` and ``role`` are references by id or name, ``connection`` is the
name of a connection; whether such a reference exists is a question for the
installation, not for the definition.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

TYPES = ("string", "number", "integer", "boolean", "person", "role", "connection")
# Names are identifiers of the expression language.
NAME_PATTERN = r"^[a-z][a-z0-9_]{0,62}$"
MAX_SETTINGS = 50
REFERENCE_MAX = 200
_REFERENCES = frozenset({"person", "role", "connection"})


def declared(data: Any) -> dict[str, dict[str, Any]]:
    """The declarations of a definition by name; empty without the block."""
    spec = data.get("spec") if isinstance(data, Mapping) else None
    block = spec.get("settings") if isinstance(spec, Mapping) else None
    if not isinstance(block, Mapping):
        return {}
    return {str(k): dict(v) for k, v in block.items() if isinstance(v, Mapping)}


def defaults(declarations: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    return {name: decl.get("default") for name, decl in declarations.items()}


def type_problem(kind: Any, value: Any) -> str | None:  # noqa: PLR0911 - one rule per type
    """Why ``value`` is not of the setting type ``kind``; None when it is."""
    if kind == "boolean":
        return None if isinstance(value, bool) else "must be true or false"
    if kind == "integer":
        ok = isinstance(value, int) and not isinstance(value, bool)
        return None if ok else "must be an integer"
    if kind == "number":
        ok = isinstance(value, int | float) and not isinstance(value, bool)
        return None if ok else "must be a number"
    if kind == "string":
        return None if isinstance(value, str) else "must be a string"
    if kind in _REFERENCES:
        ok = isinstance(value, str) and 0 < len(value.strip()) <= REFERENCE_MAX
        return None if ok else f"must name a {kind}"
    return f"unknown type {kind!r}"


def value_problem(declaration: Mapping[str, Any], value: Any) -> str | None:
    """Why ``value`` does not fit ``declaration``; None when it does."""
    problem = type_problem(declaration.get("type"), value)
    if problem is not None:
        return problem
    allowed = declaration.get("enum")
    if isinstance(allowed, list) and not any(
        value == a and isinstance(value, bool) == isinstance(a, bool) for a in allowed
    ):
        return "must be one of " + ", ".join(str(a) for a in allowed)
    return None


def problems(declarations: Mapping[str, Mapping[str, Any]], values: Mapping[str, Any]) -> list[str]:
    """Findings for the values an installation wants to set, sorted by name."""
    out = []
    for name in sorted(values):
        if name not in declarations:
            out.append(f"{name}: not declared by the workflow")
            continue
        problem = value_problem(declarations[name], values[name])
        if problem is not None:
            out.append(f"{name}: {problem}")
    return out


def effective(
    declarations: Mapping[str, Mapping[str, Any]], stored: Mapping[str, Any] | None
) -> dict[str, Any]:
    """The values in force: the default of every declared setting, replaced
    by the stored value where one is stored and still fits the declaration."""
    out = defaults(declarations)
    for name, value in (stored or {}).items():
        if name in declarations and value_problem(declarations[name], value) is None:
            out[name] = value
    return out
