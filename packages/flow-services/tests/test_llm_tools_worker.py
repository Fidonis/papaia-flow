"""``llm.tools@1`` over the worker protocol (ADR 0192): each round is a
model call admitted at the claim, each call the model asks for is a step of
its own run by the worker, and the next round reads what it returned.

Needs ``FLOW_TEST_DSN``.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

import pytest
from api_support import reset_api
from engine_support import dsn, require_dsn, run  # noqa: F401 - fixture
from interpreter_support import definition
from services_support import rig

from papaia_flow_engine.retry import Outcome
from papaia_flow_interpreter.evaluator import Evaluator
from papaia_flow_release.routes import policy_from
from papaia_flow_services.language_model import Answer
from papaia_flow_services.llm_control import LlmControl
from papaia_flow_services.worker import StepResult, llm_executor

ROUTES = policy_from(
    {
        "preset": "midsize",
        "models": [{"alias": "local-small", "location": "local", "max_class": "confidential"}],
    }
)
FLOW = definition(
    """
- id: research
  type: llm.tools@1
  model: local-small
  prompt: "Find the customer ${trigger.data.name}."
  max_rounds: 3
  max_total_tokens: 500
  tools:
    - name: find
      type: crm/find@1
      effect: read
      with: {connection: crm}
      input_schema: {type: object, required: [name], properties: {name: {type: string}}}
""",
    "compliance: {ai_act: minimal}",
)


@pytest.fixture(scope="module")
def evaluator() -> Iterator[Evaluator]:
    require_dsn()
    ev = Evaluator()
    try:
        yield ev
    finally:
        ev.close()


class Model:
    """First round: one call of ``find`` (and one of a tool not on the list);
    second round: the answer."""

    def __init__(self) -> None:
        self.rounds: list[dict[str, Any]] = []

    async def __call__(
        self, config: Mapping[str, Any], cap: int | None, data_class: object
    ) -> Answer:
        self.rounds.append({"config": dict(config), "cap": cap})
        usage = {"total_tokens": 120}
        if len(self.rounds) == 1:
            calls = [
                {"id": "c1", "name": "find", "arguments": {"name": "Muster"}},
                {"id": "c2", "name": "delete_all", "arguments": {}},
            ]
            return Answer(Outcome.OK, {"text": "", "tool_calls": calls, "usage": usage})
        return Answer(Outcome.OK, {"text": "Kunde 7", "tool_calls": [], "usage": usage})


def test_a_model_with_tools_runs_its_rounds_through_the_worker(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        # The usage of model calls is kept in the schema of flow-api.
        await reset_api(dsn)
        async with rig(dsn, tmp_path, evaluator) as r:
            r.protocol.llm = LlmControl(r.env.pool, ROUTES, environment="dev")
            await r.env.pool.execute("TRUNCATE flow_api.llm_usage, flow_api.llm_evaluations")
            model = Model()
            found: list[dict[str, Any]] = []

            async def find(call: dict[str, Any]) -> StepResult:
                found.append(call)
                return StepResult(Outcome.OK, {"customer": 7})

            worker = await r.worker(local={"llm.tools": llm_executor(model), "crm/find": find})
            run_id = await r.start(FLOW, {"id": "e-1", "data": {"name": "Muster"}})
            assert await r.until(worker, run_id, {"succeeded", "failed"}) == "succeeded"

            # Only the tool on the list was called, with the fixed connection
            # and the arguments of the model as data.
            (call,) = found
            assert call["config"]["input"] == {"name": "Muster"}
            assert call["config"]["connection"] == "crm"
            # Round two read what the call returned and why the other was refused.
            assert len(model.rounds) == 2  # noqa: PLR2004
            (turn,) = model.rounds[1]["config"]["transcript"]
            assert turn["calls"][0]["result"] == {"customer": 7}
            assert turn["calls"][1]["refused"] == "no such tool"
            # Each round answers with no more than is left of the budget.
            assert [rd["cap"] for rd in model.rounds] == [500, 380]
            steps = [s.id for s in (await r.env.layer.run(run_id)).steps]
            assert steps == ["research[0]/model", "research[0]/call[0]", "research[1]/model"]
            usage = await r.env.pool.fetch(
                "SELECT step, tokens FROM flow_api.llm_usage ORDER BY step"
            )
            assert [tuple(u) for u in usage] == [
                ("research[0]/model", 120),
                ("research[1]/model", 120),
            ]

    run(body())
