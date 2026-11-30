"""Preview of an expression or a template against a sample context (FA-29, ADR 0117)."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from papaia_flow_interpreter import preview
from papaia_flow_interpreter.evaluator import Evaluator

CONTEXT = {
    "steps": {"a": {"output": {"total": 1250.5, "lines": [{"sku": "x"}, {"sku": "y"}]}}},
    "trigger": {"data": {"customer": "Anna"}},
    "now": "2026-11-16T08:00:00Z",
}


@pytest.fixture(scope="module")
def ev() -> Iterator[Evaluator]:
    evaluator = Evaluator()
    try:
        yield evaluator
    finally:
        evaluator.close()


def test_an_expression_returns_its_typed_value(ev: Evaluator) -> None:
    assert preview.evaluate(ev, expression="steps.a.output.total", context=CONTEXT) == {
        "ok": True,
        "value": 1250.5,
        "type": "double",
    }
    assert preview.evaluate(ev, expression="steps.a.output.total > 1000.0", context=CONTEXT) == {
        "ok": True,
        "value": True,
        "type": "bool",
    }
    lines = preview.evaluate(ev, expression="size(steps.a.output.lines)", context=CONTEXT)
    assert (lines["value"], lines["type"]) == (2, "int")
    whole = preview.evaluate(ev, expression="steps.a.output.lines", context=CONTEXT)
    assert (whole["value"], whole["type"]) == ([{"sku": "x"}, {"sku": "y"}], "list")


def test_a_syntax_error_returns_its_position_and_a_code(ev: Evaluator) -> None:
    out = preview.evaluate(ev, expression="steps.a.output.total >", context=CONTEXT)
    assert out["ok"] is False
    assert out["error"]["code"] == "FLOW-EXPR-SYNTAX"
    assert (out["error"]["line"], out["error"]["column"]) == (1, 23)
    assert out["error"]["message"]


def test_a_template_renders_text_and_keeps_the_literal(ev: Evaluator) -> None:
    text = "Dear ${trigger.data.customer}, total ${steps.a.output.total} - write $${name} as is"
    out = preview.evaluate(ev, template=text, context=CONTEXT)
    assert out == {
        "ok": True,
        "value": "Dear Anna, total 1250.5 - write ${name} as is",
        "type": "string",
    }
    # A field that is exactly one expression keeps the type of its value (AR-46).
    typed = preview.evaluate(ev, template="${steps.a.output.lines}", context=CONTEXT)
    assert typed["type"] == "list"


def test_an_error_inside_a_template_is_positioned_in_the_template(ev: Evaluator) -> None:
    out = preview.evaluate(ev, template="first line\ntotal ${steps.a.output.total +}", context={})
    assert out["error"]["code"] == "FLOW-EXPR-SYNTAX"
    assert out["error"]["line"] == 2  # noqa: PLR2004 - the second line of the template
    assert out["error"]["column"] > len("total ${")
    open_ended = preview.evaluate(ev, template="total ${steps.a", context={})
    assert open_ended["error"]["code"] == "FLOW-EXPR-UNTERMINATED"
    assert (open_ended["error"]["line"], open_ended["error"]["column"]) == (1, 7)


def test_the_same_subset_and_limits_apply(ev: Evaluator) -> None:
    macro = preview.evaluate(ev, expression="[1, 2].all(x, x > 0)", context={})
    assert macro["error"]["code"] == "FLOW-EXPR-OUTSIDE-SUBSET"
    unknown = preview.evaluate(ev, expression="secrets.token", context={})
    assert unknown["error"]["code"] == "FLOW-EXPR-UNDECLARED"
    # A value the sample context does not hold fails the evaluation; nothing
    # is looked up anywhere else.
    missing = preview.evaluate(ev, expression="steps.b.output.total", context=CONTEXT)
    assert missing["error"]["code"] == "FLOW-PREVIEW-EVALUATION"
    joined = preview.evaluate(ev, expression="['a', 'b'].join(', ')", context={})
    assert joined["value"] == "a, b"


@pytest.mark.parametrize(
    ("kwargs", "detail"),
    [
        ({"context": {}}, "expression or template"),
        ({"expression": "1", "template": "x", "context": {}}, "expression or template"),
        ({"expression": "1", "context": {"run": {"id": 7}}}, "run"),
        ({"expression": "1", "context": []}, "context"),
        ({"expression": "1", "context": {"now": "yesterday"}}, "now"),
        ({"expression": "x" * (preview.MAX_SOURCE + 1), "context": {}}, "characters"),
    ],
)
def test_a_request_outside_the_contract_is_refused(
    ev: Evaluator, kwargs: dict[str, object], detail: str
) -> None:
    with pytest.raises(preview.PreviewRequestError, match=detail):
        preview.evaluate(ev, **kwargs)  # type: ignore[arg-type]
