"""AR-46: interpolation as its own grammar rule."""

from __future__ import annotations

from typing import Any

import pytest

from papaia_flow_definition.interpolation import (
    InterpolationError,
    expressions,
    interpolate,
    is_typed,
    parse,
    render_text,
)

VALUES: dict[str, Any] = {
    "n": 3,
    "f": 0.1,
    "b": True,
    "s": "x",
    "none": None,
    "list": [2, 1],
    "map": {"b": 1, "a": "ä"},
    "bytes": b"ab",
}


def _eval(expr: str) -> Any:
    return VALUES[expr.strip()]


@pytest.mark.parametrize("key", ["n", "f", "b", "s", "none", "list", "map"])
def test_single_expression_keeps_type(key: str) -> None:
    assert interpolate("${" + key + "}", _eval) == VALUES[key]


def test_whitespace_around_single_expression_is_text() -> None:
    assert interpolate(" ${n}", _eval) == " 3"


@pytest.mark.parametrize(
    ("field", "text"),
    [
        ("n=${n}", "n=3"),
        ("f=${f}", "f=0.1"),
        ("b=${b}", "b=true"),
        ("none=${none}.", "none=."),
        ("l=${list}", "l=[2,1]"),
        ("m=${map}", 'm={"a":"ä","b":1}'),
        ("${s}${s}", "xx"),
        ("plain", "plain"),
        ("", ""),
    ],
)
def test_text_rules(field: str, text: str) -> None:
    assert interpolate(field, _eval) == text


def test_bytes_cannot_become_text() -> None:
    with pytest.raises(InterpolationError) as info:
        interpolate("v=${bytes}", _eval)
    assert info.value.code == "FLOW-EXPR-TEXT-BYTES"


def test_escape() -> None:
    assert interpolate("cost $${n} and ${n}", _eval) == "cost ${n} and 3"
    assert parse("$${x}")[0].text == "${x}"
    assert not is_typed(parse("$${n}"))


def test_nested_braces_and_strings() -> None:
    segs = expressions("a ${ {'k': '}'}['k'] } b ${\"x}\\\"\"} c")
    assert [s.expr for s in segs] == [" {'k': '}'}['k'] ", '"x}\\""']
    assert segs[0].offset == 4


@pytest.mark.parametrize(
    ("field", "code"),
    [
        ("${}", "FLOW-EXPR-EMPTY"),
        ("${ x", "FLOW-EXPR-UNTERMINATED"),
        ("a ${'}", "FLOW-EXPR-UNTERMINATED"),
    ],
)
def test_errors(field: str, code: str) -> None:
    with pytest.raises(InterpolationError) as info:
        parse(field)
    assert info.value.code == code


def test_render_text_other_types() -> None:
    assert render_text(False) == "false"
    assert render_text(1e21) == "1e+21"
