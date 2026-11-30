"""Checking a value against a schema that a definition carries.

Such a schema is foreign data: a definition can come from a file, a bundle
of another installation or a tool call. What it refers to outside itself is
never fetched, neither from a file nor from an address; a reference that
leaves the schema is a violation of its own (``$ref``), whatever the value.
References inside the schema (``#/...``) work as usual.
"""

from __future__ import annotations

from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError
from referencing import Registry
from referencing.exceptions import NoSuchResource, Unresolvable


def _refuse(uri: str) -> Any:
    raise NoSuchResource(uri)


_CLOSED: Registry[Any] = Registry(retrieve=_refuse)  # type: ignore[call-arg]  # attrs field, unseen by the stubs


def errors(schema: Any, value: Any) -> list[ValidationError]:
    """The violations of ``schema`` by ``value`` in the order found. A
    schema that is no schema raises ``jsonschema.SchemaError`` as before."""
    found: list[ValidationError] = []
    try:
        found.extend(Draft202012Validator(schema, registry=_CLOSED).iter_errors(value))
    except Unresolvable as exc:
        # Names the reference, never a value.
        found.append(
            ValidationError(
                f"the schema refers outside itself: {str(exc.ref)[:200]}", validator="$ref"
            )
        )
    return found


def valid(schema: Any, value: Any) -> bool:
    return not errors(schema, value)
