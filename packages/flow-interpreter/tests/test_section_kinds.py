"""The validator counts in a person's section only what the planner plans.

``validator.UNPLANNED_KINDS`` are the kinds the planner works out itself in
``Interpreter._step_body`` without a step plan of their own; this test keeps
the two alike.
"""

from __future__ import annotations

import inspect
import re

from papaia_flow_definition.validator import UNPLANNED_KINDS
from papaia_flow_interpreter.planner import Interpreter

# Kinds `_step_body` hands to handlers that plan steps of their own: a model
# with tools plans each call, a review waits, a subflow and a batch start a run.
_PLANNED_BY_THEIR_HANDLER = {"llm.tools", "validate", "subflow", "batch"}


def test_the_validator_counts_the_kinds_the_planner_plans() -> None:
    handled = set(re.findall(r'kind == "([a-z_.]+)"', inspect.getsource(Interpreter._step_body)))
    assert handled, "no kinds found in Interpreter._step_body"
    assert set(UNPLANNED_KINDS) == handled - _PLANNED_BY_THEIR_HANDLER
