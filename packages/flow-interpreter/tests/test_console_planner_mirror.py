"""The console's focus view mirrors what the planner does (ADR 0213).

"Wenn etwas schiefgeht" offers a time limit, attempts and a key only where
the planner gives them an effect. The console keeps copies of the kinds in
``apps/console/src/editor/inspector/rules.ts``; these tests keep them alike
with ``planner.py``: the safe kinds, the kinds whose run bypasses the step
plan, and the kinds that always run with one attempt.
"""

from __future__ import annotations

import inspect
import re
from pathlib import Path

from papaia_flow_interpreter import planner
from papaia_flow_interpreter.planner import SAFE

REPO = Path(__file__).resolve().parents[3]
RULES = REPO / "apps" / "console" / "src" / "editor" / "inspector" / "rules.ts"


def _mirrored(name: str) -> set[str]:
    source = RULES.read_text("utf-8")
    found = re.search(rf"{name}: ReadonlySet<string> = new Set\(\[([^\]]*)\]\)", source)
    assert found is not None, f"{name} not found in rules.ts"
    return set(re.findall(r'"([^"]+)"', found.group(1)))


def _source(function: object) -> str:
    return inspect.getsource(function)  # type: ignore[arg-type]


def test_the_console_repeats_without_a_key_what_the_planner_repeats() -> None:
    assert _mirrored("PLANNER_SAFE") == set(SAFE)


def test_every_kind_the_planner_handles_itself_is_known_to_the_console() -> None:
    # The kinds `_step_body` handles before it falls back to `_effect` (and
    # so to `plan_step`) get neither attempts nor a key of their own.
    handled = set(re.findall(r'kind == "([a-z_.]+)"', _source(planner.Interpreter._step_body)))
    assert handled, "no kinds found in Planner._step_body"
    # A model with tools plans each call through plan_step itself.
    handled.discard("llm.tools")
    assert handled <= _mirrored("NOT_PLANNED") | _mirrored("ONE_ATTEMPT")


def test_every_kind_the_planner_runs_once_is_one_attempt_in_the_console() -> None:
    once = _mirrored("ONE_ATTEMPT")
    # Waits are planned as safe signals or timers, never retried.
    plan_step = _source(planner.Interpreter.plan_step)
    waits = set(re.findall(r'kind == "([a-z_]+)"', plan_step))
    grouped = re.search(r"kind in \(([^)]*)\)", plan_step)
    assert grouped is not None, "no group of waits found in Planner.plan_step"
    waits |= set(re.findall(r'"([a-z_]+)"', grouped.group(1)))
    assert waits
    assert waits <= once
    # A subflow's start and a batch's start are forced to at_most_once.
    forced = (("subflow", planner.Interpreter._subflow), ("batch", planner.Interpreter._batch))
    for kind, function in forced:
        assert 'repeatability="at_most_once"' in _source(function)
        assert kind in once
