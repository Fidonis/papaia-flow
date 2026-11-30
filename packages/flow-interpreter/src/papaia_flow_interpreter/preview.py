"""Preview of an expression or a template against a sample context (FA-29, ADR 0117).

An author sees what an expression of the definition language yields before a
run exists. The preview takes the expression (or an interpolated template)
and a sample context with the roots of the language. It checks the same
subset, evaluates in the same helper process with the same time limit and
the same bounded functions as a run (AR-07, AR-09, P-42), and answers the
value with its type or the error with its position.

The context is the caller's sample and nothing else: the preview has no
access to runs, deployments or the environment of the process, and it has no
side effect.
"""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Mapping
from typing import Any

from papaia_flow_definition.expressions import ROOTS, ExpressionError, check
from papaia_flow_definition.interpolation import (
    InterpolationError,
    is_typed,
    parse,
    render_text,
)
from papaia_flow_interpreter.evaluator import (
    Evaluator,
    ExpressionFailedError,
    ExpressionTimeoutError,
)

# Characters of one expression or template; a field of a definition is far
# shorter, and the body limit of the API is the outer bound.
MAX_SOURCE = 16 * 1024
# Expressions of one template: each may take the time limit of an expression.
MAX_EXPRESSIONS = 32
# Bytes of the sample context as JSON.
MAX_CONTEXT_BYTES = 256 * 1024
# Roots that are mappings when the sample leaves them out.
_MAPPINGS = ("trigger", "steps", "env", "previous", "settings")


class PreviewRequestError(ValueError):
    """The request is outside the contract of the preview."""


class _PreviewError(Exception):
    def __init__(self, code: str, message: str, offset: int = 0) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.offset = offset  # 0-based offset in the source


def type_name(value: Any) -> str:  # noqa: PLR0911 - one name per type
    """The type of a value in the terms of the expression language."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, int):
        return "int"
    if isinstance(value, float):
        return "double"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "list"
    return "map"


def sample_data(context: Any) -> dict[str, Any]:
    """The roots of the language from a sample context; a root the sample
    leaves out is empty, ``now`` is the current time."""
    if not isinstance(context, Mapping):
        raise PreviewRequestError("context must be an object with the roots of the language")
    unknown = sorted(set(context) - set(ROOTS))
    if unknown:
        raise PreviewRequestError(
            f"unknown root {unknown[0]!r} in context; the roots are {', '.join(ROOTS)}"
        )
    try:
        size = len(json.dumps(context, allow_nan=False))
    except (TypeError, ValueError) as exc:
        raise PreviewRequestError("context must be plain JSON") from exc
    if size > MAX_CONTEXT_BYTES:
        raise PreviewRequestError(f"context has more than {MAX_CONTEXT_BYTES} bytes")
    data: dict[str, Any] = {root: context.get(root) for root in ROOTS}
    for root in _MAPPINGS:
        if root in data and data[root] is None:
            data[root] = {}
    data["now"] = _now(context.get("now"))
    return data


def _now(value: Any) -> dt.datetime:
    if value is None:
        return dt.datetime.now(dt.UTC)
    try:
        at = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError as exc:
        raise PreviewRequestError("now must be a timestamp such as 2026-11-16T08:00:00Z") from exc
    if at.tzinfo is None:
        raise PreviewRequestError("now needs a time zone")
    return at


def _position(source: str, offset: int) -> tuple[int, int]:
    """1-based line and column of ``offset`` in ``source``."""
    before = source[: max(offset, 0)]
    line = before.count("\n") + 1
    return line, len(before) - (before.rfind("\n") + 1) + 1


def _offset(source: str, line: int, column: int) -> int:
    """0-based offset of a 1-based line and column in ``source``."""
    lines = source.split("\n")
    return sum(len(text) + 1 for text in lines[: line - 1]) + column - 1


def _value(evaluator: Evaluator, expr: str, data: dict[str, Any], base: int) -> Any:
    try:
        check(expr)
    except ExpressionError as exc:
        raise _PreviewError(
            exc.code, exc.message, base + _offset(expr, exc.line, exc.column)
        ) from exc
    try:
        return evaluator.evaluate(expr, data)
    except ExpressionTimeoutError as exc:
        raise _PreviewError("FLOW-PREVIEW-TIMEOUT", str(exc), base) from exc
    except ExpressionFailedError as exc:
        raise _PreviewError("FLOW-PREVIEW-EVALUATION", str(exc), base) from exc


def _template(evaluator: Evaluator, text: str, data: dict[str, Any]) -> Any:
    try:
        segments = parse(text)
    except InterpolationError as exc:
        raise _PreviewError(exc.code, exc.message, exc.offset) from exc
    if not segments:
        return ""
    if sum(1 for s in segments if s.expr is not None) > MAX_EXPRESSIONS:
        raise PreviewRequestError(f"at most {MAX_EXPRESSIONS} expressions in one template")
    if is_typed(segments):
        return _value(evaluator, segments[0].expr or "", data, segments[0].offset)
    parts = []
    for segment in segments:
        if segment.text is not None:
            parts.append(segment.text)
            continue
        value = _value(evaluator, segment.expr or "", data, segment.offset)
        try:
            parts.append(render_text(value))
        except InterpolationError as exc:
            raise _PreviewError(exc.code, exc.message, segment.offset) from exc
    return "".join(parts)


def evaluate(
    evaluator: Evaluator,
    *,
    expression: str | None = None,
    template: str | None = None,
    context: Any = None,
) -> dict[str, Any]:
    """Value and type of ``expression`` (bare CEL) or of ``template`` (text
    with ``${...}``) over ``context``; or the error with code, message, line
    and column in the source that was given."""
    if (expression is None) == (template is None):
        raise PreviewRequestError("give either expression or template")
    source = expression if expression is not None else template
    if not isinstance(source, str):
        raise PreviewRequestError("expression or template must be a string")
    if len(source) > MAX_SOURCE:
        raise PreviewRequestError(f"at most {MAX_SOURCE} characters")
    data = sample_data({} if context is None else context)
    try:
        if expression is not None:
            value = _value(evaluator, source, data, 0)
        else:
            value = _template(evaluator, source, data)
    except _PreviewError as failure:
        line, column = _position(source, failure.offset)
        return {
            "ok": False,
            "error": {
                "code": failure.code,
                "message": failure.message,
                "line": line,
                "column": column,
            },
        }
    return {"ok": True, "value": value, "type": type_name(value)}
