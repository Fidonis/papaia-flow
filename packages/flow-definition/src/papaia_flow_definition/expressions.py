"""CEL expressions: compile, subset check and referenced paths (AR-07, AR-08).

One implementation (ADR 0002): ``cel-expr-python``. Compilation type-checks
against the declared roots. The checked syntax tree comes back as a serialized
``cel.expr.CheckedExpr`` in a ``google.protobuf.Any``; it is decoded with a
minimal protobuf wire-format reader using the field numbers of the published
CEL ``syntax.proto`` and ``checked.proto`` (no protobuf runtime needed).

Evaluation is not done here: it runs in its own process with a hard time limit
(P-42) in the execution layer.

An expression is bounded before anything else looks at it (FLO-54): at most
:data:`MAX_LENGTH` characters and at most :data:`MAX_NESTING` levels of
operators, calls, member accesses and literals around its innermost operand.
"""

from __future__ import annotations

import functools
import re
from dataclasses import dataclass, field
from typing import Any

from cel_expr_python import cel

from papaia_flow_definition import functions

# `item` is the current element inside for and batch (`loop` is reserved in CEL).
# `previous` holds the steps of the round before inside a repeat body (ADR 0105).
# `settings` holds the values of the settings block, pinned per run (ADR 0117).
ROOTS = ("trigger", "steps", "env", "input", "now", "item", "previous", "settings")

# Functions and operators of the subset (see docs/cel-subset.md).
ALLOWED_FUNCTIONS = frozenset(
    {
        "_==_",
        "_!=_",
        "_<_",
        "_<=_",
        "_>_",
        "_>=_",
        "_&&_",
        "_||_",
        "!_",
        "_?_:_",
        "_+_",
        "_-_",
        "_*_",
        "_/_",
        "_%_",
        "-_",
        "@in",
        "_in_",
        "_[_]",
        "size",
        "startsWith",
        "endsWith",
        "contains",
        "matches",
        "string",
        "int",
        "double",
        "timestamp",
        "duration",
    }
    | functions.NAMES  # bounded text functions (AR-09, ADR 0103)
)

# Bounds of one expression (FLO-54, docs/cel-subset.md).
MAX_LENGTH = 4096  # characters
MAX_NESTING = 32  # levels of the syntax tree around the innermost operand

_POSITION = re.compile(r"<input>:(\d+):(\d+): (.*)")
_CODES = (
    # The parser has a recursion limit and a size limit of its own.
    ("recursion limit exceeded", "FLOW-EXPR-TOO-DEEP"),
    ("larger than codepoint limit", "FLOW-EXPR-TOO-LONG"),
    ("undeclared reference", "FLOW-EXPR-UNDECLARED"),
    ("found no matching overload", "FLOW-EXPR-TYPE"),
    ("Syntax error", "FLOW-EXPR-SYNTAX"),
)


class ExpressionError(Exception):
    def __init__(self, code: str, message: str, line: int = 1, column: int = 1) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.line = line
        self.column = column


@dataclass(frozen=True)
class CheckedExpression:
    source: str
    reads: frozenset[str]


# ----------------------------------------------------------------------------------------
# Neutral syntax tree
# ----------------------------------------------------------------------------------------
@dataclass
class Node:
    kind: str  # ident, select, index, call, const, list, map, comprehension
    name: str = ""
    value: Any = None
    children: list[Node] = field(default_factory=list)


def _varint(buf: bytes, pos: int) -> tuple[int, int]:
    result = shift = 0
    while True:
        byte = buf[pos]
        pos += 1
        result |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return result, pos
        shift += 7


_VARINT, _I64, _LEN, _I32 = 0, 1, 2, 5


def _fields(buf: bytes) -> list[tuple[int, Any]]:
    out: list[tuple[int, Any]] = []
    pos = 0
    while pos < len(buf):
        key, pos = _varint(buf, pos)
        number, wire = key >> 3, key & 7
        value: Any
        if wire == _VARINT:
            value, pos = _varint(buf, pos)
        elif wire == _I64:
            value, pos = buf[pos : pos + 8], pos + 8
        elif wire == _LEN:
            length, pos = _varint(buf, pos)
            value, pos = buf[pos : pos + length], pos + length
        elif wire == _I32:
            value, pos = buf[pos : pos + 4], pos + 4
        else:  # pragma: no cover - not produced by CEL
            raise ValueError(f"unsupported wire type {wire}")
        out.append((number, value))
    return out


def _get(fields: list[tuple[int, Any]], number: int) -> list[Any]:
    return [v for n, v in fields if n == number]


# cel.expr.Constant: 1 null, 2 bool, 3 int64, 4 uint64, 5 double, 6 string, 7 bytes
_CONST_UINT, _CONST_STRING, _CONST_BYTES = 4, 6, 7


def _const(buf: bytes) -> Node:
    for number, value in _fields(buf):
        if number == _CONST_STRING:
            return Node("const", value=value.decode("utf-8"))
        if number in (_CONST_UINT, _CONST_BYTES):
            return Node("const", name="uint" if number == _CONST_UINT else "bytes")
        if number == 3:  # noqa: PLR2004 - int64
            return Node("const", value=value if value < 1 << 63 else value - (1 << 64))
    return Node("const")


def _expr(buf: bytes) -> Node:  # noqa: PLR0911 - one branch per Expr kind
    # cel.expr.Expr: 3 const, 4 ident, 5 select, 6 call, 7 list, 8 struct, 9 comprehension
    f = _fields(buf)
    if v := _get(f, 3):
        return _const(v[0])
    if v := _get(f, 4):
        return Node("ident", name=_get(_fields(v[0]), 1)[0].decode())
    if v := _get(f, 5):  # Select: 1 operand, 2 field, 3 test_only
        s = _fields(v[0])
        return Node("select", name=_get(s, 2)[0].decode(), children=[_expr(_get(s, 1)[0])])
    if v := _get(f, 6):  # Call: 1 target, 2 function, 3 args
        c = _fields(v[0])
        function = _get(c, 2)[0].decode()
        args = [_expr(a) for a in _get(c, 3)]
        target = [_expr(t) for t in _get(c, 1)]
        if function == "_[_]" and not target:
            return Node("index", name=function, children=args)
        return Node("call", name=function, children=target + args)
    if v := _get(f, 7):  # CreateList: 1 elements
        return Node("list", children=[_expr(e) for e in _get(_fields(v[0]), 1)])
    if v := _get(f, 8):  # CreateStruct: 2 entries (Entry: 3 map_key, 4 value)
        kids = []
        for entry in _get(_fields(v[0]), 2):
            ef = _fields(entry)
            kids += [_expr(x) for x in _get(ef, 3) + _get(ef, 4)]
        return Node("map", children=kids)
    if _get(f, 9):
        return Node("comprehension")
    return Node("const")  # pragma: no cover - empty expression


def _tree(serialized: bytes) -> Node:
    any_fields = _fields(serialized)  # google.protobuf.Any: 1 type_url, 2 value
    checked = _fields(_get(any_fields, 2)[0])  # CheckedExpr: 4 expr
    return _expr(_get(checked, 4)[0])


def _levels(node: Node) -> int:
    """Levels of the tree around its innermost operand; an operand alone has none.

    Iterative, so the measure itself does not depend on the parser's limit.
    """
    deepest = 0
    pending = [(node, 0)]
    while pending:
        current, level = pending.pop()
        deepest = max(deepest, level)
        pending.extend((child, level + 1) for child in current.children)
    return deepest


def _subset_violation(node: Node) -> str | None:
    if node.kind == "comprehension":
        return "macros such as all, exists, map and filter are not in the subset"
    if node.kind == "const" and node.name in ("uint", "bytes"):
        return f"{node.name} literals are not in the subset"
    if node.kind == "call" and node.name not in ALLOWED_FUNCTIONS:
        return f"function {node.name!r} is not in the subset"
    for child in node.children:
        if found := _subset_violation(child):
            return found
    return None


def _chain(node: Node) -> str | None:
    if node.kind == "ident":
        return node.name
    if node.kind == "select":
        base = _chain(node.children[0])
        return None if base is None else f"{base}.{node.name}"
    if node.kind == "index":
        base = _chain(node.children[0])
        key = node.children[1]
        if base is None or key.kind != "const" or key.value is None:
            return None
        if isinstance(key.value, str):
            return f"{base}.{key.value}"
        return f"{base}[{key.value}]"
    return None


def _base_chain(node: Node) -> str | None:
    """For an index with a dynamic key: the chain of the indexed operand."""
    if node.kind == "index":
        return _chain(node.children[0]) or _base_chain(node.children[0])
    return None


def read_paths(node: Node) -> set[str]:
    found: set[str] = set()

    def visit(n: Node) -> None:
        path = _chain(n)
        if path is not None:
            if path.split(".")[0].split("[")[0] in ROOTS:
                found.add(path)
            return
        if n.kind == "index" and (base := _base_chain(n)) is not None:
            if base.split(".")[0].split("[")[0] in ROOTS:
                found.add(base)
            visit(n.children[1])
            return
        for child in n.children:
            visit(child)

    visit(node)
    return found


@functools.cache
def _env() -> Any:
    types = {name: cel.Type.DYN for name in ROOTS} | {"now": cel.Type.TIMESTAMP}
    return cel.NewEnv(variables=types, functions=list(functions.declarations()))


def _classify(message: str) -> ExpressionError:
    code = "FLOW-EXPR-INVALID"
    for fragment, mapped in _CODES:
        if fragment in message:
            code = mapped
            break
    match = _POSITION.search(message)
    if match:
        return ExpressionError(
            code, match.group(3).strip(), int(match.group(1)), int(match.group(2))
        )
    return ExpressionError(code, message.strip())


def check(source: str) -> CheckedExpression:
    """Compile and check one expression; raises :class:`ExpressionError`."""
    return _checked(source)[0]


def nesting(source: str) -> int:
    """Levels of nesting of a checked expression (at most :data:`MAX_NESTING`)."""
    return _checked(source)[1]


@functools.lru_cache(maxsize=4096)
def _checked(source: str) -> tuple[CheckedExpression, int]:
    if len(source) > MAX_LENGTH:
        raise ExpressionError(
            "FLOW-EXPR-TOO-LONG",
            f"the expression has {len(source)} characters; at most {MAX_LENGTH} are allowed",
        )
    try:
        compiled = _env().compile(source)
    except RuntimeError as exc:  # the binding reports parser and checker errors this way
        raise _classify(str(exc)) from exc
    tree = _tree(compiled.serialize())
    levels = _levels(tree)
    if levels > MAX_NESTING:
        raise ExpressionError(
            "FLOW-EXPR-TOO-DEEP",
            f"the expression is nested {levels} levels deep; at most {MAX_NESTING} are allowed",
        )
    if violation := _subset_violation(tree):
        raise ExpressionError("FLOW-EXPR-OUTSIDE-SUBSET", violation)
    return CheckedExpression(source=source, reads=frozenset(read_paths(tree))), levels
