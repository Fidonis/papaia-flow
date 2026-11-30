"""Derive the data paths an expression reads, from each candidate's syntax tree.

* cel-expr-python: ``Expression.serialize()`` returns a serialized
  ``cel.expr.CheckedExpr`` wrapped in ``google.protobuf.Any``. It is decoded
  here with a minimal protobuf wire-format reader using the field numbers of
  the published CEL ``syntax.proto`` / ``checked.proto`` (no protobuf runtime).
* cel-python: the lark parse tree returned by ``Environment.compile``.
* common-expression-language: exposes no syntax tree; ``Program.references()``
  lists only the root variable names (``trigger``, ``steps``), not the paths.

Both trees are converted into the small node types below; ``read_paths``
works on those.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

ROOTS = ("trigger", "steps")


# ---------------------------------------------------------------------------
# Neutral tree
# ---------------------------------------------------------------------------
@dataclass
class Node:
    kind: str  # ident, select, index, call, const, other
    name: str = ""  # ident name, select field, call function
    value: Any = None  # const value
    children: list[Node] = field(default_factory=list)  # select/index: [operand(, key)]


def _chain(node: Node) -> str | None:
    """Path text of a select/index chain rooted at an identifier, else None."""
    if node.kind == "ident":
        return node.name
    if node.kind == "select":
        base = _chain(node.children[0])
        return None if base is None else f"{base}.{node.name}"
    if node.kind == "index":
        base = _chain(node.children[0])
        key = node.children[1]
        if base is None or key.kind != "const":
            return None
        if isinstance(key.value, str):
            return f"{base}.{key.value}"
        return f"{base}[{key.value}]"
    return None


def read_paths(node: Node, roots: tuple[str, ...] = ROOTS) -> set[str]:
    found: set[str] = set()

    def visit(n: Node) -> None:
        path = _chain(n)
        if path is not None:
            if path.split(".")[0].split("[")[0] in roots and "." in path or path in roots:
                found.add(path)
            if n.kind == "index":
                visit(n.children[1])
            return
        for child in n.children:
            visit(child)

    visit(node)
    # A chain that is only the prefix of a dynamic index keeps its prefix;
    # remove paths that are strict prefixes of other found paths only when
    # they came from the same chain is not needed: chains are maximal.
    return found


# ---------------------------------------------------------------------------
# Protobuf wire format (cel-expr-python)
# ---------------------------------------------------------------------------
def _varint(buf: bytes, pos: int) -> tuple[int, int]:
    result = shift = 0
    while True:
        byte = buf[pos]
        pos += 1
        result |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return result, pos
        shift += 7


def _fields(buf: bytes) -> list[tuple[int, int, Any]]:
    out = []
    pos = 0
    while pos < len(buf):
        key, pos = _varint(buf, pos)
        num, wire = key >> 3, key & 7
        if wire == 0:
            val, pos = _varint(buf, pos)
        elif wire == 1:
            val, pos = buf[pos : pos + 8], pos + 8
        elif wire == 2:  # noqa: PLR2004 - wire type
            length, pos = _varint(buf, pos)
            val, pos = buf[pos : pos + length], pos + length
        elif wire == 5:  # noqa: PLR2004 - wire type
            val, pos = buf[pos : pos + 4], pos + 4
        else:
            raise ValueError(f"unsupported wire type {wire}")
        out.append((num, wire, val))
    return out


def _get(fields: list[tuple[int, int, Any]], num: int) -> list[Any]:
    return [v for n, _, v in fields if n == num]


# cel.expr.Constant: 1 null, 2 bool, 3 int64, 4 uint64, 5 double, 6 string, 7 bytes
def _const(buf: bytes) -> Any:
    for num, _, val in _fields(buf):
        if num == 6:  # noqa: PLR2004
            return val.decode("utf-8")
        if num in (3, 4):
            return val if val < 1 << 63 else val - (1 << 64)
        if num == 2:  # noqa: PLR2004
            return bool(val)
    return None


def _expr(buf: bytes) -> Node:  # noqa: PLR0911
    # cel.expr.Expr: 2 id, 3 const_expr, 4 ident_expr, 5 select_expr, 6 call_expr,
    # 7 list_expr, 8 struct_expr, 9 comprehension_expr
    f = _fields(buf)
    if v := _get(f, 3):
        return Node("const", value=_const(v[0]))
    if v := _get(f, 4):
        return Node("ident", name=_get(_fields(v[0]), 1)[0].decode())
    if v := _get(f, 5):  # Select: 1 operand, 2 field, 3 test_only
        s = _fields(v[0])
        return Node("select", name=_get(s, 2)[0].decode(), children=[_expr(_get(s, 1)[0])])
    if v := _get(f, 6):  # Call: 1 target, 2 function, 3 args
        c = _fields(v[0])
        fn = _get(c, 2)[0].decode()
        args = [_expr(a) for a in _get(c, 3)]
        target = [_expr(t) for t in _get(c, 1)]
        if fn == "_[_]" and len(args) == 2:  # noqa: PLR2004
            return Node("index", children=args)
        return Node("call", name=fn, children=target + args)
    if v := _get(f, 7):  # CreateList: 1 elements
        return Node("other", children=[_expr(e) for e in _get(_fields(v[0]), 1)])
    if v := _get(f, 8):  # CreateStruct: 3 entries (Entry: 2 field_key, 3 map_key, 4 value)
        kids = []
        for entry in _get(_fields(v[0]), 3):
            ef = _fields(entry)
            kids += [_expr(x) for x in _get(ef, 3) + _get(ef, 4)]
        return Node("other", children=kids)
    if v := _get(f, 9):  # Comprehension: 2 iter_range, 4 accu_init, 5 cond, 6 step, 7 result
        cf = _fields(v[0])
        kids = [_expr(x) for n in (2, 4, 5, 6, 7) for x in _get(cf, n)]
        return Node("other", children=kids)
    return Node("other")


def google_tree(serialized: bytes) -> Node:
    any_fields = _fields(serialized)  # google.protobuf.Any: 1 type_url, 2 value
    checked = _fields(_get(any_fields, 2)[0])  # CheckedExpr: 4 expr
    return _expr(_get(checked, 4)[0])


# ---------------------------------------------------------------------------
# lark tree (cel-python)
# ---------------------------------------------------------------------------
def celpy_tree(tree: Any) -> Node:  # noqa: PLR0911, PLR0912 - one branch per grammar rule
    from lark import Token, Tree  # noqa: PLC0415

    if isinstance(tree, Token):
        if tree.type == "IDENT":
            return Node("ident", name=str(tree))
        if tree.type in ("STRING_LIT", "MLSTRING_LIT"):
            return Node("const", value=str(tree)[1:-1])
        if tree.type == "INT_LIT":
            return Node("const", value=int(str(tree), 0))
        return Node("const", value=str(tree))
    assert isinstance(tree, Tree)  # noqa: S101
    data = tree.data
    kids = tree.children
    if data == "ident":
        return Node("ident", name=str(kids[0]))
    if data == "member_dot":
        return Node("select", name=str(kids[1]), children=[celpy_tree(kids[0])])
    if data == "member_index":
        return Node("index", children=[celpy_tree(kids[0]), celpy_tree(kids[1])])
    if data == "literal":
        return celpy_tree(kids[0])
    if data == "ident_arg":
        fn = str(kids[0])
        args = [celpy_tree(k) for k in kids[1:]]
        flat = [c for a in args for c in (a.children if a.kind == "other" else [a])]
        return Node("call", name=fn, children=flat)
    if data == "member_dot_arg":
        return Node(
            "call",
            name=str(kids[1]),
            children=[celpy_tree(kids[0]), *[celpy_tree(k) for k in kids[2:]]],
        )
    if len(kids) == 1 and isinstance(kids[0], Tree):
        return celpy_tree(kids[0])
    return Node("other", children=[celpy_tree(k) for k in kids])
