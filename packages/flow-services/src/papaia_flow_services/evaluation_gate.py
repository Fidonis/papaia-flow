"""The release gate on evaluation cases (ADR 0191 decision 4): with
``FLOW_EVALUATION_GATE`` on, a release is refused when a case of the new
version fails that passed on the active one. Both versions are replayed with
the ``env.*`` values pinned for them; no system is called. A judged check
counts with the verdict the worker gave before; without one it is not run
and counts neither way."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import Any

from papaia_flow_definition.strict_yaml import load
from papaia_flow_interpreter import evaluation, regression
from papaia_flow_interpreter.planner import DefinitionNotRunnableError, Interpreter

ENV = "FLOW_EVALUATION_GATE"


def _replayed(
    planner: Interpreter,
    env: Mapping[str, Any],
    text: str,
    cases: list[Any],
    verdicts: Mapping[str, bool],
) -> Any:
    own = Interpreter(planner.evaluator, env=env, validation=planner.validation)
    return evaluation.run(own, text, cases, verdicts)


async def worse(
    planner: Interpreter,
    active: tuple[str, Mapping[str, Any]],
    proposed: tuple[str, Mapping[str, Any]],
    verdicts: Mapping[str, bool] | None = None,
) -> list[str]:
    """Names of the cases of ``proposed`` that passed on ``active`` and fail
    now. A case that cannot be read refuses, as a failing case does."""
    try:
        cases = evaluation.cases_of(load(proposed[0]).data)
    except evaluation.EvaluationFormatError as exc:
        return [f"cases: {exc}"]
    if not cases:
        return []

    def work() -> list[str]:
        after = _replayed(planner, proposed[1], proposed[0], cases, verdicts or {})
        try:
            before = _replayed(planner, active[1], active[0], cases, verdicts or {})
        except (DefinitionNotRunnableError, regression.RegressionFormatError):
            # The active version cannot be replayed today: nothing to be worse than.
            return []
        return [r["name"] for r in evaluation.compare(before, after) if r["change"] == "worse"]

    return await asyncio.to_thread(work)
