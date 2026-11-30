"""Thresholds of spike (c) for the recommended candidate, as regression tests."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from celspike import candidates
from celspike.expressions import R1, X1
from celspike.fixtures import NOW, default_activation
from celspike.paths import google_tree, read_paths
from celspike.sandbox import Evaluator
from run_subset import run_case

HERE = Path(__file__).resolve().parents[1]
CASES = yaml.safe_load((HERE / "cases/subset.yaml").read_text())
GOOGLE = candidates.load("cel-expr-python")


@pytest.mark.parametrize("case", CASES, ids=lambda c: c["id"])
def test_subset(case: dict[str, Any]) -> None:
    assert run_case(GOOGLE, case)["passed"]


@pytest.mark.parametrize(("where", "expr", "want"), R1 + X1, ids=lambda x: str(x)[:40])
def test_paths(where: str, expr: str, want: set[str]) -> None:
    from cel_expr_python import cel as g  # noqa: PLC0415

    types = {v: g.Type.DYN for v in candidates.VARIABLES} | {"now": g.Type.TIMESTAMP}
    env = g.NewEnv(variables=types)
    assert read_paths(google_tree(env.compile(expr).serialize())) == want


@pytest.fixture(scope="module")
def evaluator() -> Iterator[Evaluator]:
    ev = Evaluator("cel-expr-python", 50.0)
    yield ev
    ev.close()


def _data(extra: dict[str, Any]) -> dict[str, Any]:
    data = default_activation()
    data["now"] = NOW.isoformat()
    data["input"] = extra
    return data


def test_regex_bomb_finishes_within_limit(evaluator: Evaluator) -> None:
    out = evaluator.evaluate("input.s.matches('(a+)+$')", _data({"s": "a" * 100_000 + "!"}))
    assert out.status == "ok"
    assert out.value is False
    assert out.elapsed_ms < 50


def test_long_evaluation_is_killed_within_100_ms(evaluator: Evaluator) -> None:
    out = evaluator.evaluate(
        "input.l.all(a, !input.s.contains('zz'))",
        _data({"l": list(range(5000)), "s": "a" * 4_000_000}),
    )
    assert out.status == "timeout"
    assert out.elapsed_ms <= 100
    assert evaluator.evaluate("1 + 1", _data({})).value == 2


def test_helper_has_no_secrets_in_environment() -> None:
    os.environ["FLOW_TEST_TOKEN"] = "x"
    try:
        ev = Evaluator("cel-expr-python", 50.0)
        assert ev.proc is not None
        environ = Path(f"/proc/{ev.proc.pid}/environ")
        if environ.exists():  # Linux only
            assert b"FLOW_TEST_TOKEN" not in environ.read_bytes()
        ev.close()
    finally:
        del os.environ["FLOW_TEST_TOKEN"]
