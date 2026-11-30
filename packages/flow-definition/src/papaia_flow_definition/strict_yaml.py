"""Strict YAML reader for definitions (AR-10).

Rules:

* exactly one document whose root is a mapping;
* no anchors, aliases, explicit tags or merge keys;
* mapping keys are strings and unique;
* scalars follow the YAML 1.2 core schema (``true``/``false`` only, no
  timestamps, no sexagesimal or underscore numbers); everything else is a
  string; ``.nan`` and ``.inf`` are rejected because the canonical form is JSON.

The result is plain JSON data plus a map from JSON Pointer to the 1-based
position of the key (for mapping entries) or the node (for sequence items).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

import yaml
from yaml.composer import Composer
from yaml.nodes import MappingNode, Node, ScalarNode, SequenceNode
from yaml.parser import Parser
from yaml.reader import Reader
from yaml.resolver import BaseResolver
from yaml.scanner import Scanner

from papaia_flow_definition.errors import DefinitionError, Issue

JSONValue = Any

_STR = "tag:yaml.org,2002:str"
_NULL = "tag:yaml.org,2002:null"
_BOOL = "tag:yaml.org,2002:bool"
_INT = "tag:yaml.org,2002:int"
_FLOAT = "tag:yaml.org,2002:float"

_INT_RE = re.compile(r"^(?:[-+]?[0-9]+|0o[0-7]+|0x[0-9a-fA-F]+)$")
_FLOAT_RE = re.compile(
    r"^(?:[-+]?(?:\.[0-9]+|[0-9]+(?:\.[0-9]*)?)(?:[eE][-+]?[0-9]+)?"
    r"|[-+]?\.(?:inf|Inf|INF)|\.(?:nan|NaN|NAN))$"
)
_NULL_RE = re.compile(r"^(?:~|null|Null|NULL|)$")
_BOOL_RE = re.compile(r"^(?:true|True|TRUE|false|False|FALSE)$")


class _CoreResolver(BaseResolver):
    """YAML 1.2 core schema resolver (PyYAML's default is YAML 1.1)."""

    yaml_implicit_resolvers: dict[str | None, list[tuple[str, re.Pattern[str]]]] = {}


_CORE_SCALARS = (
    (_BOOL, _BOOL_RE, list("tTfF")),
    (_INT, _INT_RE, list("-+0123456789")),
    (_FLOAT, _FLOAT_RE, list("-+0123456789.")),
    (_NULL, _NULL_RE, ["~", "n", "N", ""]),
)
for _tag, _regexp, _first in _CORE_SCALARS:
    _CoreResolver.add_implicit_resolver(_tag, _regexp, _first)


class _Loader(Reader, Scanner, Parser, Composer, _CoreResolver):
    def __init__(self, stream: str) -> None:
        Reader.__init__(self, stream)
        Scanner.__init__(self)
        Parser.__init__(self)
        Composer.__init__(self)
        _CoreResolver.__init__(self)


def escape(token: str) -> str:
    return token.replace("~", "~0").replace("/", "~1")


@dataclass(frozen=True)
class ScalarSpan:
    """Where a string scalar's text starts (1-based) and whether offsets into
    the value map one-to-one onto the source line."""

    line: int
    column: int
    exact: bool


@dataclass
class Document:
    data: dict[str, JSONValue]
    positions: dict[str, tuple[int, int]] = field(default_factory=dict)
    scalars: dict[str, ScalarSpan] = field(default_factory=dict)

    def locate(self, pointer: str, line: int, column: int) -> tuple[int, int]:
        """Position of ``line``/``column`` (1-based) inside the string at ``pointer``."""
        span = self.scalars.get(pointer)
        if span is None:
            return self.position(pointer)
        if span.exact and line == 1:
            return span.line, span.column + column - 1
        return span.line, span.column

    def position(self, pointer: str) -> tuple[int, int]:
        """Position of the pointer, else of its nearest known ancestor."""
        current = pointer
        while current:
            if current in self.positions:
                return self.positions[current]
            current = current.rsplit("/", 1)[0]
        return self.positions.get("", (1, 1))


def _fail(code: str, message: str, mark: Any, path: str = "") -> DefinitionError:
    line = mark.line + 1 if mark is not None else 1
    column = mark.column + 1 if mark is not None else 1
    return DefinitionError(Issue(code, path, line, column, message))


def _check_events(text: str) -> None:
    try:
        loader = _Loader(text)
        events: list[yaml.Event] = []
        while loader.check_event():
            events.append(loader.get_event())  # type: ignore[no-untyped-call]  # untyped in the stubs
    except yaml.MarkedYAMLError as exc:
        raise _fail("FLOW-YAML-SYNTAX", str(exc.problem), exc.problem_mark) from exc
    documents = 0
    for event in events:
        if isinstance(event, yaml.DocumentStartEvent):
            documents += 1
            if documents > 1:
                raise _fail(
                    "FLOW-YAML-MULTI-DOCUMENT", "only one document is allowed", event.start_mark
                )
        if isinstance(event, yaml.AliasEvent) or getattr(event, "anchor", None):
            raise _fail("FLOW-YAML-ANCHOR", "anchors and aliases are not allowed", event.start_mark)
        tag = getattr(event, "tag", None)
        if tag is not None and tag != "!":
            raise _fail("FLOW-YAML-TAG", f"explicit tag {tag!r} is not allowed", event.start_mark)


def _scalar(node: ScalarNode, path: str) -> JSONValue:
    value = node.value
    if node.tag == _NULL:
        return None
    if node.tag == _BOOL:
        return value.lower() == "true"
    if node.tag == _INT:
        return int(value, 0) if value[:2] in ("0o", "0x") else int(value, 10)
    if node.tag == _FLOAT:
        if "inf" in value.lower() or "nan" in value.lower():
            raise _fail(
                "FLOW-YAML-FLOAT", "infinite and NaN numbers are not allowed", node.start_mark, path
            )
        return float(value)
    return value


def _span(node: ScalarNode) -> ScalarSpan:
    quoted = node.style in ("'", '"')
    single_line = node.start_mark.line == node.end_mark.line
    exact = single_line and node.style in (None, "", "'", '"') and "\\" not in node.value
    if node.style == "'" and "'" in node.value:
        exact = False
    if node.style == '"':
        raw = node.end_mark.column - node.start_mark.column - 2
        exact = exact and raw == len(node.value)
    return ScalarSpan(node.start_mark.line + 1, node.start_mark.column + 1 + int(quoted), exact)


def _build(
    node: Node, path: str, positions: dict[str, tuple[int, int]], scalars: dict[str, ScalarSpan]
) -> JSONValue:
    if isinstance(node, ScalarNode):
        value = _scalar(node, path)
        if isinstance(value, str):
            scalars[path] = _span(node)
        return value
    if isinstance(node, SequenceNode):
        items = []
        for index, item in enumerate(node.value):
            child = f"{path}/{index}"
            positions[child] = (item.start_mark.line + 1, item.start_mark.column + 1)
            items.append(_build(item, child, positions, scalars))
        return items
    if isinstance(node, MappingNode):
        result: dict[str, JSONValue] = {}
        for key_node, value_node in node.value:
            if isinstance(key_node, ScalarNode) and key_node.value == "<<" and not key_node.style:
                raise _fail(
                    "FLOW-YAML-MERGE-KEY", "merge keys are not allowed", key_node.start_mark, path
                )
            if not isinstance(key_node, ScalarNode) or key_node.tag != _STR:
                raise _fail(
                    "FLOW-YAML-KEY-TYPE", "mapping keys must be strings", key_node.start_mark, path
                )
            key = key_node.value
            child = f"{path}/{escape(key)}"
            if key in result:
                raise _fail(
                    "FLOW-YAML-DUPLICATE-KEY", f"duplicate key {key!r}", key_node.start_mark, child
                )
            positions[child] = (key_node.start_mark.line + 1, key_node.start_mark.column + 1)
            result[key] = _build(value_node, child, positions, scalars)
        return result
    raise _fail("FLOW-YAML-SYNTAX", "unsupported node", node.start_mark, path)  # pragma: no cover


def load(text: str) -> Document:
    """Parse a definition text strictly; raises :class:`DefinitionError`."""
    _check_events(text)
    try:
        root = _Loader(text).get_single_node()
    except yaml.MarkedYAMLError as exc:  # pragma: no cover - caught by the event pass
        raise _fail("FLOW-YAML-SYNTAX", str(exc.problem), exc.problem_mark) from exc
    if root is None:
        raise DefinitionError(Issue("FLOW-YAML-EMPTY", "", 1, 1, "the document is empty"))
    if not isinstance(root, MappingNode):
        raise _fail("FLOW-YAML-ROOT", "the document root must be a mapping", root.start_mark)
    positions: dict[str, tuple[int, int]] = {
        "": (root.start_mark.line + 1, root.start_mark.column + 1)
    }
    scalars: dict[str, ScalarSpan] = {}
    data = _build(root, "", positions, scalars)
    return Document(data=data, positions=positions, scalars=scalars)


class _Dumper(yaml.SafeDumper):
    """A block-style writer whose plain scalars mean the same in YAML 1.1 and
    in the 1.2 core schema of :func:`load`."""


def _represent_str(dumper: yaml.SafeDumper, value: str) -> yaml.ScalarNode:
    # PyYAML quotes what YAML 1.1 reads as no string ("no", "1_000", dates);
    # quote what the 1.2 core schema reads otherwise as well ("0o17").
    if any(regexp.match(value) for _, regexp, _ in _CORE_SCALARS):
        return dumper.represent_scalar(_STR, value, style="'")
    return dumper.represent_str(value)


_Dumper.add_representer(str, _represent_str)


def dump(data: dict[str, JSONValue]) -> str:
    """The YAML text of the JSON data ``data`` that :func:`load` reads back as
    the same data; keys keep their order. Comments and layout of a text the
    data came from are not kept. Raises :class:`ValueError` for data that is
    not JSON (sets, infinite or NaN numbers)."""
    try:
        canonical = json.loads(json.dumps(data, allow_nan=False))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"not JSON data: {exc}") from exc
    text = yaml.dump(canonical, Dumper=_Dumper, sort_keys=False, allow_unicode=True)
    if load(text).data != canonical:  # pragma: no cover - guard against a writer change
        raise ValueError("the YAML text does not read back as the same JSON data")
    return text
