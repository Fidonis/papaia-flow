"""AR-46: type preservation, text per type, escaping, nesting."""

from __future__ import annotations

from typing import Any

import pytest
from celspike import candidates
from celspike.fixtures import default_activation
from celspike.interp import InterpolationError, interpolate, parse

CAND = candidates.load("cel-expr-python")
DATA = default_activation()


def ev(expr: str) -> Any:
    return CAND.evaluate(CAND.compile(expr), DATA)


@pytest.mark.parametrize(
    ("field", "expected"),
    [
        ("${1 + 2}", 3),
        ("${steps.machine.output.rows[0].id}", 17),
        ("${trigger.data.value}", True),
        ("${[1, 2]}", [1, 2]),
        ("${trigger.data.ref == null}", False),
        ("${{'a': 1}}", {"a": 1}),
    ],
)
def test_single_expression_keeps_type(field: str, expected: Any) -> None:
    got = interpolate(field, ev)
    assert got == expected
    assert type(got) is type(expected)


@pytest.mark.parametrize(
    ("field", "expected"),
    [
        ("Re: ${trigger.data.subject}", "Re: Quote request"),
        ("n=${1 + 2}", "n=3"),
        ("x=${1.5}", "x=1.5"),
        ("b=${true}", "b=true"),
        ("z=${null}", "z="),
        ("l=${[1, 'a']}", 'l=[1,"a"]'),
        ("m=${{'b': 1, 'a': 2}}", 'm={"a":2,"b":1}'),
        (" ${1}", " 1"),
        ("${1}${2}", "12"),
        (
            "Meldung ${steps.ticket.output.rowcount > 0 ? 'angelegt' : 'vorhanden'}",
            "Meldung angelegt",
        ),
    ],
)
def test_text_rendering(field: str, expected: str) -> None:
    assert interpolate(field, ev) == expected


def test_escape() -> None:
    assert interpolate("cost $${x} and ${1}", ev) == "cost ${x} and 1"
    assert interpolate("$${only}", ev) == "${only}"


def test_braces_and_quotes_inside_expression() -> None:
    assert interpolate("${'}'}", ev) == "}"
    assert interpolate("v=${'a\\'}b'}", ev) == "v=a'}b"
    assert interpolate("${size({'k': {'n': 1}})}", ev) == 1


def test_no_expression_is_plain_text() -> None:
    assert interpolate("plain $ { text", ev) == "plain $ { text"
    assert parse("") == []


@pytest.mark.parametrize(
    ("field", "code"), [("x ${1 + ", "FLOW-EXPR-UNTERMINATED"), ("${ }", "FLOW-EXPR-EMPTY")]
)
def test_errors(field: str, code: str) -> None:
    with pytest.raises(InterpolationError) as err:
        interpolate(field, ev)
    assert err.value.code == code


def test_bytes_cannot_become_text() -> None:
    with pytest.raises(InterpolationError):
        interpolate("x ${b'ab'}", ev)
