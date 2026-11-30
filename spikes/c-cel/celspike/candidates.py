"""Uniform adapter over the three CEL candidates (spike M0 (c), throw-away).

Each adapter offers ``compile(text)`` -> handle (raises CompileError) and
``evaluate(handle, data)`` -> plain Python value (raises EvalError). Values are
normalised so that test expectations can be compared across candidates:
CEL int/uint/double -> int/float, bytes -> bytes, timestamp/duration -> str
in RFC 3339 / seconds form, lists and maps -> list and dict.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

VARIABLES = ("trigger", "steps", "env", "input", "now")


class CompileError(Exception):
    """Syntax or type error found before evaluation."""


class EvalError(Exception):
    """Error raised while evaluating (no such key, bad types, division by zero...)."""


@dataclass
class Candidate:
    name: str
    package: str
    compile: Callable[[str], Any]
    evaluate: Callable[[Any, Mapping[str, Any]], Any]


def _plain(value: Any) -> Any:  # noqa: PLR0911
    """Normalise library values into plain Python values."""
    if isinstance(value, bool) or value is None:
        return value
    # cel-python's BoolType subclasses int.
    if type(value).__name__ == "BoolType":
        return bool(value)
    if isinstance(value, int):
        return int(value)
    if isinstance(value, float):
        return float(value)
    if isinstance(value, str):
        return str(value)
    if isinstance(value, bytes | bytearray):
        return bytes(value)
    if isinstance(value, dt.datetime):
        return value.astimezone(dt.UTC).isoformat().replace("+00:00", "Z")
    if isinstance(value, dt.timedelta):
        return f"{value.total_seconds():g}s"
    if isinstance(value, Mapping):
        return {_plain(k): _plain(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_plain(v) for v in value]
    return value


# ---------------------------------------------------------------------------
# cel-expr-python (wrapper around the C++ implementation)
# ---------------------------------------------------------------------------
def _google() -> Candidate:
    from cel_expr_python import cel as g  # noqa: PLC0415

    # `now` must be declared as TIMESTAMP: the wrapper (0.1.4) accepts a
    # datetime only for a variable of that declared type, not inside DYN data.
    types = {v: g.Type.DYN for v in VARIABLES} | {"now": g.Type.TIMESTAMP}
    env = g.NewEnv(variables=types)

    def compile_(text: str) -> Any:
        try:
            return env.compile(text)
        except Exception as exc:
            raise CompileError(str(exc)) from exc

    def evaluate(handle: Any, data: Mapping[str, Any]) -> Any:
        try:
            result = handle.eval(data=dict(data))
        except Exception as exc:
            raise EvalError(str(exc)) from exc
        if result.type() == g.Type.ERROR:
            raise EvalError(str(result.value()))
        return _plain(result.plain_value())

    return Candidate("cel-expr-python", "cel-expr-python", compile_, evaluate)


# ---------------------------------------------------------------------------
# common-expression-language (binding of the Rust crate `cel`)
# ---------------------------------------------------------------------------
def _rust() -> Candidate:
    import cel  # noqa: PLC0415

    def compile_(text: str) -> Any:
        try:
            return cel.compile(text)
        except Exception as exc:
            raise CompileError(str(exc)) from exc

    def evaluate(handle: Any, data: Mapping[str, Any]) -> Any:
        try:
            return _plain(handle.execute(dict(data)))
        except Exception as exc:
            raise EvalError(str(exc)) from exc

    return Candidate("common-expression-language", "common-expression-language", compile_, evaluate)


# ---------------------------------------------------------------------------
# cel-python (pure Python, cloud-custodian)
# ---------------------------------------------------------------------------
def _celpy() -> Candidate:
    import celpy  # noqa: PLC0415

    env = celpy.Environment()

    def compile_(text: str) -> Any:
        try:
            ast = env.compile(text)
            return env.program(ast)
        except Exception as exc:
            raise CompileError(str(exc)) from exc

    def evaluate(handle: Any, data: Mapping[str, Any]) -> Any:
        try:
            activation = {k: celpy.json_to_cel(v) for k, v in data.items()}
            result = handle.evaluate(activation)
        except Exception as exc:
            raise EvalError(str(exc)) from exc
        if isinstance(result, celpy.CELEvalError):
            raise EvalError(str(result))
        return _plain(result)

    return Candidate("cel-python", "cel-python", compile_, evaluate)


_FACTORIES = {"cel-expr-python": _google, "common-expression-language": _rust, "cel-python": _celpy}
NAMES = tuple(_FACTORIES)


def load(name: str) -> Candidate:
    return _FACTORIES[name]()


def available() -> list[str]:
    names = []
    for name in NAMES:
        try:
            load(name)
        except ImportError:
            continue
        names.append(name)
    return names
