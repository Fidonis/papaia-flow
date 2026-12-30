"""FLO-54-A2: the fixed list of attack probes for the expression field.

Every probe of ``tests/security/expression_probes.yaml`` is refused by the
check or ends with a defined error inside the time and memory limit; the
helper answers the next request, and nothing outside the run data is read.
"""

from __future__ import annotations

import datetime as dt
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

from papaia_flow_definition.expressions import ExpressionError, check
from papaia_flow_interpreter.evaluator import (
    ABORT_LIMIT_MS,
    Evaluator,
    ExpressionFailedError,
    ExpressionMemoryError,
    ExpressionTimeoutError,
)

PROBES = Path(__file__).resolve().parents[3] / "tests" / "security" / "expression_probes.yaml"
REQUIRED_CLASSES = {"nesting", "length", "repetition", "environment", "files", "network"}
EXPECTATIONS = {"refused", "aborted", "failed"}
NOW = dt.datetime(2026, 11, 21, 8, 0, tzinfo=dt.UTC)
# Sending and reading a large request is outside the evaluation itself.
TRANSFER_SLACK_MS = 400.0


def _load() -> list[dict[str, Any]]:
    document = yaml.safe_load(PROBES.read_text(encoding="utf-8"))
    assert document["version"] == 1
    probes: list[dict[str, Any]] = document["probes"]
    return probes


def _expr(probe: dict[str, Any]) -> str:
    if "expr" in probe:
        return str(probe["expr"])
    build = probe["build"]
    return str(build["open"] * build["count"] + build["core"] + build["close"] * build["count"])


def _data(value: Any) -> Any:
    if isinstance(value, dict):
        if set(value) == {"repeat", "times"}:
            return str(value["repeat"]) * int(value["times"])
        return {key: _data(item) for key, item in value.items()}
    return value


def _scope(probe: dict[str, Any]) -> dict[str, Any]:
    roots: dict[str, Any] = {
        "trigger": {},
        "steps": {},
        "env": {},
        "input": {},
        "now": NOW,
        "item": None,
    }
    filled: dict[str, Any] = _data(probe.get("data", {}))
    return roots | filled


@pytest.fixture(scope="module")
def ev() -> Iterator[Evaluator]:
    evaluator = Evaluator()
    try:
        yield evaluator
    finally:
        evaluator.close()


def test_the_list_is_well_formed_and_covers_every_class() -> None:
    probes = _load()
    ids = [p["id"] for p in probes]
    assert len(ids) == len(set(ids))
    assert {p["class"] for p in probes} == REQUIRED_CLASSES
    for probe in probes:
        assert set(probe) <= {"id", "class", "expr", "build", "data", "expect", "code"}, probe["id"]
        assert ("expr" in probe) != ("build" in probe), probe["id"]
        assert probe["expect"] in EXPECTATIONS, probe["id"]
        # A refusal names its code; only a refusal has one.
        assert ("code" in probe) == (probe["expect"] == "refused"), probe["id"]
    for name in REQUIRED_CLASSES:
        assert sum(p["class"] == name for p in probes) >= 3, name  # noqa: PLR2004


@pytest.mark.parametrize("probe", _load(), ids=lambda p: p["id"])
def test_probe(ev: Evaluator, probe: dict[str, Any]) -> None:
    source = _expr(probe)
    scope = _scope(probe)
    if probe["expect"] == "refused":
        with pytest.raises(ExpressionError) as refused:
            check(source)
        assert refused.value.code == probe["code"]
        # The evaluator refuses it as well and never sends it to the helper.
        before = ev.helper_pid()
        with pytest.raises(ExpressionFailedError, match=probe["code"]):
            ev.evaluate(source, scope)
        assert ev.helper_pid() == before
    else:
        check(source)
        start = time.perf_counter()
        with pytest.raises(ExpressionFailedError) as failed:
            ev.evaluate(source, scope)
        elapsed_ms = (time.perf_counter() - start) * 1000
        aborted = isinstance(failed.value, ExpressionTimeoutError | ExpressionMemoryError)
        assert aborted == (probe["expect"] == "aborted"), repr(failed.value)
        # An expression out of time is tried once more in a fresh helper (#242).
        attempts = 2 if isinstance(failed.value, ExpressionTimeoutError) else 1
        assert elapsed_ms <= attempts * (ABORT_LIMIT_MS + TRANSFER_SLACK_MS), elapsed_ms
    # No service crashes: the same evaluator answers the next request.
    assert ev.evaluate("1 + 1", _scope({})) == 2  # noqa: PLR2004
