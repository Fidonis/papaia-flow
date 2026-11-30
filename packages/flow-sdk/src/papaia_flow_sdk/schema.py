"""JSON Schema from Python type annotations (AR-35).

A provider declares the input and output of an action, the configuration of
a trigger and the data of its events as ordinary types; the SDK derives the
schemas of the manifest from them. Supported:

* ``str``, ``int``, ``float``, ``bool``, ``None``, ``Any``, ``bytes``
  (base64 text);
* ``list[T]``, ``tuple[T, ...]``, ``dict[str, T]``;
* ``T | None``, ``Union[...]``, ``Literal[...]``, :class:`enum.Enum`;
* ``TypedDict`` (with ``Required`` / ``NotRequired``) and dataclasses (a
  field without default is required);
* ``Annotated[T, {...}]``: the dict is merged into the schema of ``T``, for
  bounds and descriptions, e.g. ``Annotated[int, {"minimum": 1}]``.

Nested types are inlined; a type that refers to itself is refused, since the
manifest schemas carry no ``$ref`` of their own.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import enum
import re
import types
import typing
from typing import Any, Literal, NotRequired, Required, Union, get_args, get_origin

_PRIMITIVE: dict[Any, dict[str, Any]] = {
    str: {"type": "string"},
    int: {"type": "integer"},
    float: {"type": "number"},
    bool: {"type": "boolean"},
    type(None): {"type": "null"},
    bytes: {"type": "string", "contentEncoding": "base64"},
    dt.datetime: {"type": "string", "format": "date-time"},
    dt.date: {"type": "string", "format": "date"},
}


class SchemaError(TypeError):
    """A type the SDK cannot express as JSON Schema."""


def schema_of(tp: Any) -> dict[str, Any]:
    """The JSON Schema (draft 2020-12 subset) of a type annotation."""
    return _schema(tp, ())


def _hints(tp: Any) -> dict[str, Any]:
    return typing.get_type_hints(tp, include_extras=True)


def _schema(tp: Any, seen: tuple[Any, ...]) -> dict[str, Any]:  # noqa: PLR0911, PLR0912 - one return per kind
    if tp is Any or tp is object:
        return {}
    origin = get_origin(tp)
    args = get_args(tp)
    if origin is typing.Annotated:
        # Before any lookup: an annotation with a dict is not hashable.
        base = _schema(args[0], seen)
        for extra in tp.__metadata__:
            if isinstance(extra, dict):
                base.update(extra)
        return base
    if isinstance(tp, type) and tp in _PRIMITIVE:
        return dict(_PRIMITIVE[tp])
    if origin in (Required, NotRequired):
        return _schema(args[0], seen)
    if origin is Literal:
        return {"enum": list(args)}
    if origin in (Union, types.UnionType):
        options = [_schema(a, seen) for a in args]
        if len(options) == 2 and {"type": "null"} in options:  # noqa: PLR2004
            other = next(o for o in options if o != {"type": "null"})
            if set(other) == {"type"} and isinstance(other["type"], str):
                return {"type": [other["type"], "null"]}
        return {"anyOf": options}
    if origin in (list, set, frozenset) or tp in (list, set):
        return {"type": "array", "items": _schema(args[0], seen) if args else {}}
    if origin is tuple:
        if len(args) == 2 and args[1] is Ellipsis:  # noqa: PLR2004
            return {"type": "array", "items": _schema(args[0], seen)}
        return {
            "type": "array",
            "prefixItems": [_schema(a, seen) for a in args],
            "minItems": len(args),
            "maxItems": len(args),
        }
    if origin is dict or tp is dict:
        if args and args[0] is not str:
            raise SchemaError("object keys are text: use dict[str, T]")
        return {"type": "object", "additionalProperties": _schema(args[1], seen) if args else {}}
    if isinstance(tp, type) and issubclass(tp, enum.Enum):
        return {"enum": [m.value for m in tp]}
    if tp in seen:
        raise SchemaError(f"{tp.__name__} refers to itself")
    if typing.is_typeddict(tp):
        hints = _hints(tp)
        # From the resolved hints: with postponed annotations the class's own
        # __required_keys__ cannot see NotRequired.
        total = bool(getattr(tp, "__total__", True))
        required = sorted(
            k
            for k, v in hints.items()
            if get_origin(v) is Required or (total and get_origin(v) is not NotRequired)
        )
        out: dict[str, Any] = {
            "type": "object",
            "properties": {k: _schema(v, (*seen, tp)) for k, v in hints.items()},
        }
        if required:
            out["required"] = required
        return out
    if dataclasses.is_dataclass(tp) and isinstance(tp, type):
        hints = _hints(tp)
        props: dict[str, Any] = {}
        req: list[str] = []
        for f in dataclasses.fields(tp):
            props[f.name] = _schema(hints[f.name], (*seen, tp))
            if f.default is dataclasses.MISSING and f.default_factory is dataclasses.MISSING:
                req.append(f.name)
        out = {"type": "object", "properties": props}
        if req:
            out["required"] = req
        if tp.__doc__ and not tp.__doc__.startswith(tp.__name__ + "("):
            out["description"] = " ".join(tp.__doc__.split())
        return out
    raise SchemaError(f"no JSON Schema for {tp!r}")


def to_value(tp: Any, data: Any) -> Any:
    """The handler's argument from JSON: a dataclass is built from its object,
    everything else is passed as it is."""
    if dataclasses.is_dataclass(tp) and isinstance(tp, type):
        if not isinstance(data, dict):
            raise ValueError(f"{tp.__name__} is an object")
        hints = _hints(tp)
        names = {f.name for f in dataclasses.fields(tp)}
        unknown = set(data) - names
        if unknown:
            raise ValueError(f"unknown fields {sorted(unknown)}")
        return tp(**{k: to_value(_bare(hints[k]), v) for k, v in data.items()})
    return data


def _bare(tp: Any) -> Any:
    while get_origin(tp) in (typing.Annotated, Required, NotRequired):
        tp = get_args(tp)[0]
    return tp


def to_json(value: Any) -> Any:
    """A handler's result as JSON: dataclasses become objects, enums their value."""
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {f.name: to_json(getattr(value, f.name)) for f in dataclasses.fields(value)}
    if isinstance(value, enum.Enum):
        return value.value
    if isinstance(value, (dt.datetime, dt.date)):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(k): to_json(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [to_json(v) for v in value]
    return value


def check(schema: dict[str, Any], value: Any, where: str = "input") -> None:
    """A small check of a value against a derived schema: types, required
    fields, enums. Flow validates the full schema before the call; this
    guards the handler against a call that bypassed it."""
    problem = _problem(schema, value, where)
    if problem:
        raise ValueError(problem)


_JSON_TYPES: dict[str, tuple[type, ...]] = {
    "string": (str,),
    "integer": (int,),
    "number": (int, float),
    "boolean": (bool,),
    "null": (type(None),),
    "array": (list,),
    "object": (dict,),
}


def _type_ok(name: str, value: Any) -> bool:
    if name in ("integer", "number") and isinstance(value, bool):
        return False
    return isinstance(value, _JSON_TYPES[name])


def _bounds(schema: dict[str, Any], value: Any, where: str) -> str | None:  # noqa: PLR0911 - one return per rule
    """The bounds an ``Annotated`` type adds: lengths, ranges, pattern."""
    if isinstance(value, str | list | dict):
        if "minLength" in schema and isinstance(value, str) and len(value) < schema["minLength"]:
            return f"{where}: shorter than {schema['minLength']}"
        if "maxLength" in schema and isinstance(value, str) and len(value) > schema["maxLength"]:
            return f"{where}: longer than {schema['maxLength']}"
        if "minItems" in schema and isinstance(value, list) and len(value) < schema["minItems"]:
            return f"{where}: fewer than {schema['minItems']} items"
        if "maxItems" in schema and isinstance(value, list) and len(value) > schema["maxItems"]:
            return f"{where}: more than {schema['maxItems']} items"
        pattern = schema.get("pattern")
        if isinstance(value, str) and pattern and not re.search(pattern, value):
            return f"{where}: does not match {pattern}"
    elif isinstance(value, int | float) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            return f"{where}: below {schema['minimum']}"
        if "maximum" in schema and value > schema["maximum"]:
            return f"{where}: above {schema['maximum']}"
    return None


def _problem(schema: dict[str, Any], value: Any, where: str) -> str | None:  # noqa: PLR0911 - one return per rule
    kind = schema.get("type")
    if kind is not None:
        names = kind if isinstance(kind, list) else [kind]
        if not any(_type_ok(n, value) for n in names):
            return f"{where}: expected {' or '.join(names)}"
    if "enum" in schema and value not in schema["enum"]:
        return f"{where}: not one of {schema['enum']}"
    if "anyOf" in schema and all(_problem(s, value, where) for s in schema["anyOf"]):
        return f"{where}: matches none of the allowed shapes"
    if bound := _bounds(schema, value, where):
        return bound
    if isinstance(value, dict):
        missing = [k for k in schema.get("required", []) if k not in value]
        if missing:
            return f"{where}: missing {', '.join(missing)}"
        for key, sub in schema.get("properties", {}).items():
            if key in value and (p := _problem(sub, value[key], f"{where}.{key}")):
                return p
    if isinstance(value, list) and isinstance(schema.get("items"), dict):
        for i, item in enumerate(value):
            if p := _problem(schema["items"], item, f"{where}[{i}]"):
                return p
    return None
