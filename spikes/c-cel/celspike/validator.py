"""Definition validation shared by the CLI and the HTTP endpoint (FA-14, AR-07).

``validate_text(yaml_text)`` returns a JSON-ready dict:
``{"ok": bool, "errors": [{code, path, line, column, offset, message}],
"expressions": [{path, expr, reads}]}``. Both entry points call exactly this
function, so codes and positions are identical by construction; the tests
check that the serialised outputs are byte-identical.

Uses cel-expr-python (compile + type check against declared roots) and the
syntax-tree path reader of ``paths.py``.
"""

from __future__ import annotations

import re
from typing import Any

import yaml

from celspike.candidates import VARIABLES
from celspike.interp import InterpolationError, expressions
from celspike.paths import google_tree, read_paths

_POS = re.compile(r"<input>:(\d+):(\d+): (.*)")

# Message fragments of the C++ checker and parser, mapped to stable codes.
_CODES = [
    ("undeclared reference", "FLOW-EXPR-UNDECLARED"),
    ("found no matching overload", "FLOW-EXPR-TYPE"),
    ("Syntax error", "FLOW-EXPR-SYNTAX"),
    ("mismatched input", "FLOW-EXPR-SYNTAX"),
    ("extraneous input", "FLOW-EXPR-SYNTAX"),
    ("no viable alternative", "FLOW-EXPR-SYNTAX"),
    ("token recognition error", "FLOW-EXPR-SYNTAX"),
]


class _Compiler:
    def __init__(self) -> None:
        from cel_expr_python import cel as g  # noqa: PLC0415

        types = {v: g.Type.DYN for v in VARIABLES} | {"now": g.Type.TIMESTAMP}
        self.env = g.NewEnv(variables=types)

    def compile(self, expr: str) -> Any:
        return self.env.compile(expr)


_COMPILER: _Compiler | None = None


def _compiler() -> _Compiler:
    global _COMPILER  # noqa: PLW0603 - one environment per process
    if _COMPILER is None:
        _COMPILER = _Compiler()
    return _COMPILER


def _classify(message: str) -> tuple[str, int, int, str]:
    """Code, 1-based line and column inside the expression, first message line."""
    match = _POS.search(message)
    line, col, text = (
        (int(match.group(1)), int(match.group(2)), match.group(3)) if match else (1, 1, message)
    )
    text = text.splitlines()[0] if text else message
    for fragment, code in _CODES:
        if fragment in message:
            return code, line, col, text
    return "FLOW-EXPR-INVALID", line, col, text


def _walk(node: yaml.Node, path: str) -> list[tuple[str, yaml.ScalarNode]]:
    out: list[tuple[str, yaml.ScalarNode]] = []
    if isinstance(node, yaml.ScalarNode):
        if isinstance(node.value, str) and "${" in node.value:
            out.append((path, node))
    elif isinstance(node, yaml.MappingNode):
        for key, value in node.value:
            sub = f"{path}.{key.value}" if path else str(key.value)
            out += _walk(value, sub)
    elif isinstance(node, yaml.SequenceNode):
        for i, value in enumerate(node.value):
            out += _walk(value, f"{path}[{i}]")
    return out


def _err(code: str, path: str, node: yaml.Node | None, offset: int, message: str) -> dict[str, Any]:
    return {
        "code": code,
        "path": path,
        "line": node.start_mark.line + 1 if node is not None else None,
        "column": node.start_mark.column + 1 if node is not None else None,
        "offset": offset,
        "message": message,
    }


def validate_text(text: str) -> dict[str, Any]:
    errors: list[dict[str, Any]] = []
    exprs: list[dict[str, Any]] = []
    try:
        # libyaml (C, bundled in the PyYAML wheel) is ~7x faster than the
        # pure-Python composer on a 500-step definition.
        root = yaml.compose(text, Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader))
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        return {
            "ok": False,
            "errors": [
                {
                    "code": "FLOW-YAML-PARSE",
                    "path": "",
                    "line": mark.line + 1 if mark else None,
                    "column": mark.column + 1 if mark else None,
                    "offset": 0,
                    "message": str(getattr(exc, "problem", exc)),
                }
            ],
            "expressions": [],
        }
    if root is None:
        return {"ok": True, "errors": [], "expressions": []}
    comp = _compiler()
    for path, node in _walk(root, ""):
        try:
            segments = expressions(node.value)
        except InterpolationError as exc:
            errors.append(_err(exc.code, path, node, exc.offset, str(exc)))
            continue
        for seg in segments:
            expr = seg.expr or ""
            try:
                compiled = comp.compile(expr)
            except Exception as exc:  # noqa: BLE001 - the library raises a generic error
                code, line, col, msg = _classify(str(exc))
                # Offset of the error within the field value (0-based).
                line_start = sum(len(s) + 1 for s in expr.split("\n")[: line - 1])
                errors.append(_err(code, path, node, seg.offset + line_start + col - 1, msg))
                continue
            reads = sorted(read_paths(google_tree(compiled.serialize())))
            exprs.append({"path": path, "expr": expr, "reads": reads})
    return {"ok": not errors, "errors": errors, "expressions": exprs}
