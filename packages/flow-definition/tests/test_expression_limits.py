"""FLO-54: length and nesting of an expression are bounded at the check."""

from __future__ import annotations

from pathlib import Path

import pytest

from definition_cases import with_steps
from papaia_flow_definition import expressions
from papaia_flow_definition.expressions import ExpressionError, check
from papaia_flow_definition.validator import validate_text


def test_limits_are_the_spec_values() -> None:
    assert (expressions.MAX_LENGTH, expressions.MAX_NESTING) == (4096, 32)


def _code(source: str) -> str:
    with pytest.raises(ExpressionError) as info:
        check(source)
    return info.value.code


def test_an_expression_at_the_length_limit_is_checked() -> None:
    source = "'" + "a" * (expressions.MAX_LENGTH - 2) + "'"
    assert len(source) == expressions.MAX_LENGTH
    assert check(source).reads == frozenset()


def test_an_expression_beyond_the_length_limit_is_refused_unparsed() -> None:
    # Not even valid syntax: the length is refused before the parser sees it.
    assert _code("(" * (expressions.MAX_LENGTH + 1)) == "FLOW-EXPR-TOO-LONG"
    assert _code("'" + "a" * expressions.MAX_LENGTH + "'") == "FLOW-EXPR-TOO-LONG"


def test_the_length_counts_characters_not_bytes() -> None:
    assert check("'" + "ü" * (expressions.MAX_LENGTH - 2) + "'").reads == frozenset()


@pytest.mark.parametrize(
    ("opening", "core", "closing"),
    [
        ("(", "1", ")"),
        ("[", "1", "]"),
        ("{'a': ", "1", "}"),
        ("string(", "1", ")"),
        ("size([", "1", "])"),
        ("true ? 1 : ", "1", ""),
    ],
)
def test_nesting_beyond_the_limit_is_refused(opening: str, core: str, closing: str) -> None:
    depth = expressions.MAX_NESTING + 8
    assert _code(opening * depth + core + closing * depth) == "FLOW-EXPR-TOO-DEEP"


@pytest.mark.parametrize(
    "source",
    [
        "[" * 16 + "1" + "]" * 16,
        "steps.locate.output.sources[0].access[0].target",
        " + ".join(["trigger.data.a"] * 24),
        " && ".join(["trigger.data.ok"] * 200),
        # The parser folds repeated negation; it adds no level.
        "!" * 200 + "trigger.data.ok",
    ],
)
def test_ordinary_nesting_stays_allowed(source: str) -> None:
    assert check(source).source == source


def test_nesting_of_a_checked_tree_is_measured() -> None:
    assert expressions.nesting("trigger.data.a") <= 3
    assert expressions.nesting("[[1]]") == 2
    assert expressions.nesting("size([1]) > 0 ? 'a' : 'b'") == 4


def test_the_validator_reports_the_limit_at_the_field() -> None:
    long = "'" + "a" * expressions.MAX_LENGTH + "'"
    deep = "[" * 40 + "1" + "]" * 40
    report = validate_text(
        with_steps(
            f'    - {{id: a, type: set@1, values: {{x: "${{{long}}}"}}}}\n'
            f'    - {{id: b, type: set@1, values: {{x: "${{{deep}}}"}}}}\n'
        )
    )
    assert [(i.code, i.path) for i in report.issues] == [
        ("FLOW-EXPR-TOO-LONG", "/spec/steps/0/values/x"),
        ("FLOW-EXPR-TOO-DEEP", "/spec/steps/1/values/x"),
    ]


def test_the_page_about_the_subset_names_what_the_code_allows() -> None:
    page = (Path(__file__).resolve().parents[3] / "docs" / "cel-subset.md").read_text("utf-8")
    words = {
        "_==_": "`==`",
        "_!=_": "`!=`",
        "_<_": "`<`",
        "_<=_": "`<=`",
        "_>_": "`>`",
        "_>=_": "`>=`",
        "_&&_": "`&&`",
        "_||_": "`\\|\\|`",
        "!_": "`!`",
        "_?_:_": "`? :`",
        "_+_": "`+`",
        "_-_": "`-`",
        "_*_": "`*`",
        "_/_": "`/`",
        "_%_": "`%`",
        "-_": "`-`",
        "@in": "`in`",
        "_in_": "`in`",
        "_[_]": "`[index]`",
    }
    for name in expressions.ALLOWED_FUNCTIONS:
        assert words.get(name, f"`{name}`") in page, name
    for root in expressions.ROOTS:
        assert f"`{root}`" in page, root
    assert f"{expressions.MAX_LENGTH} characters" in page
    assert f"{expressions.MAX_NESTING} levels" in page
    for code in ("FLOW-EXPR-TOO-LONG", "FLOW-EXPR-TOO-DEEP", "FLOW-EXPR-MEMORY"):
        assert code in page
