"""AR-07 (syntax tree, referenced paths) and AR-08 (subset)."""

from __future__ import annotations

import pytest

from papaia_flow_definition.expressions import ROOTS, ExpressionError, check


@pytest.mark.parametrize(
    ("source", "reads"),
    [
        ("steps.classify.output.intent == 'spam'", {"steps.classify.output.intent"}),
        ("size(steps.locate.output.sources) > 0", {"steps.locate.output.sources"}),
        (
            "steps.locate.output.sources[0].access[0].target",
            {"steps.locate.output.sources[0].access[0].target"},
        ),
        ("trigger.data['subject']", {"trigger.data.subject"}),
        ("has(steps.lookup.output)", {"steps.lookup.output"}),
        ("!trigger.data.auto_submitted", {"trigger.data.auto_submitted"}),
        (
            "steps.ticket.output.rowcount > 0 ? 'created' : 'exists'",
            {"steps.ticket.output.rowcount"},
        ),
        ("timestamp(input.raised_at) > now - duration('1h')", {"input.raised_at", "now"}),
        ("env.default_model", {"env.default_model"}),
        ("steps.a.output.rows[steps.b.output.i]", {"steps.a.output.rows", "steps.b.output.i"}),
        ("'a' + string(1) in ['a1']", set()),
        ("trigger.subject.matches('^x$') && trigger.subject.startsWith('x')", {"trigger.subject"}),
        ("item.name", {"item.name"}),
        (
            "'ask' in previous ? previous.ask.output.text : ''",
            {"previous", "previous.ask.output.text"},
        ),
    ],
)
def test_reads(source: str, reads: set[str]) -> None:
    assert check(source).reads == frozenset(reads)


def test_roots_are_closed() -> None:
    assert set(ROOTS) == {
        "trigger",
        "steps",
        "env",
        "input",
        "now",
        "item",
        "previous",
        "settings",
    }


@pytest.mark.parametrize(
    ("source", "code"),
    [
        ("steps.a +", "FLOW-EXPR-SYNTAX"),
        ("secret.value", "FLOW-EXPR-UNDECLARED"),
        ("[1, 2].all(x, x > 0)", "FLOW-EXPR-OUTSIDE-SUBSET"),
        ("[1, 2].map(x, x * 2)", "FLOW-EXPR-OUTSIDE-SUBSET"),
        ("1u + 2u", "FLOW-EXPR-OUTSIDE-SUBSET"),
        ("b'ab'", "FLOW-EXPR-OUTSIDE-SUBSET"),
        ("uint(1)", "FLOW-EXPR-OUTSIDE-SUBSET"),
        ("steps.a.output.x.exists(y, y)", "FLOW-EXPR-OUTSIDE-SUBSET"),
        ("1 + 'a'", "FLOW-EXPR-TYPE"),
    ],
)
def test_rejected(source: str, code: str) -> None:
    with pytest.raises(ExpressionError) as info:
        check(source)
    assert info.value.code == code


def test_error_position_inside_expression() -> None:
    with pytest.raises(ExpressionError) as info:
        check("trigger.a &&\n secret")
    assert (info.value.line, info.value.column) == (2, 2)


def test_checked_expression_is_cached() -> None:
    assert check("steps.a.output") is check("steps.a.output")


def test_a_map_literal_hides_neither_reads_nor_what_is_outside_the_subset() -> None:
    # The entries of a map are checked like every other operand.
    assert check("{'a': trigger.data.x, 'b': [steps.q.output.n]}").reads == frozenset(
        {"trigger.data.x", "steps.q.output.n"}
    )
    with pytest.raises(ExpressionError) as info:
        check("{'a': [1, 2].map(x, x * 2)}")
    assert info.value.code == "FLOW-EXPR-OUTSIDE-SUBSET"
