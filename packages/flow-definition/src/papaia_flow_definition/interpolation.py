"""Interpolation as its own grammar rule (AR-46).

* ``$${`` is a literal ``${``; there are no other escapes.
* ``${ expr }`` ends at the first ``}`` outside a CEL string literal and outside
  nested braces (map literals). String literals use ``'`` or ``"`` with
  backslash escapes.
* A field that is exactly one ``${expr}`` keeps the value's type.
* Otherwise the field is text; each value is rendered by fixed rules: string as
  is, int decimal, double in shortest round-trip form, bool ``true``/``false``,
  null empty, list and map as canonical JSON (sorted keys, no spaces), bytes are
  an error.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any


class InterpolationError(Exception):
    def __init__(self, code: str, offset: int, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.offset = offset
        self.message = message


@dataclass(frozen=True)
class Segment:
    text: str | None = None
    expr: str | None = None
    offset: int = 0  # offset of the expression source within the field


def _scan(field: str, start: int) -> int:
    depth = 0
    quote: str | None = None
    i = start
    while i < len(field):
        ch = field[i]
        if quote:
            if ch == "\\":
                i += 2
                continue
            if ch == quote:
                quote = None
        elif ch in "'\"":
            quote = ch
        elif ch == "{":
            depth += 1
        elif ch == "}":
            if depth == 0:
                return i
            depth -= 1
        i += 1
    raise InterpolationError("FLOW-EXPR-UNTERMINATED", start - 2, "missing closing '}'")


def parse(field: str) -> list[Segment]:
    segments: list[Segment] = []
    buf: list[str] = []
    i = 0
    while i < len(field):
        if field.startswith("$${", i):
            buf.append("${")
            i += 3
            continue
        if field.startswith("${", i):
            if buf:
                segments.append(Segment(text="".join(buf)))
                buf = []
            start = i + 2
            end = _scan(field, start)
            expr = field[start:end]
            if not expr.strip():
                raise InterpolationError("FLOW-EXPR-EMPTY", i, "empty expression")
            segments.append(Segment(expr=expr, offset=start))
            i = end + 1
            continue
        buf.append(field[i])
        i += 1
    if buf:
        segments.append(Segment(text="".join(buf)))
    return segments


def is_typed(segments: list[Segment]) -> bool:
    return len(segments) == 1 and segments[0].expr is not None


def render_text(value: Any) -> str:  # noqa: PLR0911 - one rule per type
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return repr(value)
    if isinstance(value, str):
        return value
    if isinstance(value, bytes | bytearray):
        raise InterpolationError("FLOW-EXPR-TEXT-BYTES", 0, "bytes cannot become text")
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def interpolate(field: str, evaluate: Callable[[str], Any]) -> Any:
    segments = parse(field)
    if not segments:
        return ""
    if is_typed(segments):
        return evaluate(segments[0].expr or "")
    return "".join(
        s.text if s.text is not None else render_text(evaluate(s.expr or "")) for s in segments
    )


def expressions(field: str) -> list[Segment]:
    return [s for s in parse(field) if s.expr is not None]
