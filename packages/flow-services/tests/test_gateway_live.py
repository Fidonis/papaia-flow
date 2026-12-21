"""A model step with tools and a model judge against a real model gateway
(ADR 0192, ADR 0191), with the wiring of the worker.

Runs only when an operator names a gateway; it calls a real model and costs
its tokens:

* ``FLOW_LIVE_GATEWAY_URL``: base URL with its version (``https://…/v1``);
* ``FLOW_LIVE_GATEWAY_KEY_FILE``: file with the key, never the key itself;
* ``FLOW_LIVE_MODEL``: a route alias that can call tools and answer JSON;
* optional ``FLOW_LIVE_GATEWAY_CA_FILE`` for a gateway behind an own CA.

Needs ``FLOW_TEST_DSN`` too.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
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
from papaia_flow_services import wiring
from papaia_flow_services.language_model import run_cases
from papaia_flow_services.llm_control import LlmControl, judge_cases
from papaia_flow_services.worker import StepResult

URL = os.environ.get("FLOW_LIVE_GATEWAY_URL", "")
KEY_FILE = os.environ.get("FLOW_LIVE_GATEWAY_KEY_FILE", "")
MODEL = os.environ.get("FLOW_LIVE_MODEL", "")
CA_FILE = os.environ.get("FLOW_LIVE_GATEWAY_CA_FILE", "")

pytestmark = pytest.mark.skipif(
    not (URL and KEY_FILE and MODEL), reason="no live gateway named (FLOW_LIVE_GATEWAY_*)"
)


def gateway_env() -> dict[str, str]:
    env = {"FLOW_LLM_GATEWAY_URL": URL, "FLOW_LLM_GATEWAY_KEY_FILE": KEY_FILE}
    if CA_FILE:
        env[wiring.GATEWAY_CA] = CA_FILE
    return env


FLOW = definition(
    f"""
- id: research
  type: llm.tools@1
  model: {MODEL}
  system: "Use the function find to look the customer up. Then answer with its number."
  prompt: "Which number has the customer ${{trigger.data.name}}?"
  max_rounds: 3
  max_total_tokens: 4000
  tools:
    - name: find
      description: "Finds a customer by name and returns its number."
      type: crm/find@1
      effect: read
      with: {{connection: crm}}
      input_schema: {{type: object, required: [name], properties: {{name: {{type: string}}}}}}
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


def test_a_model_with_tools_calls_the_function_through_the_gateway(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        await reset_api(dsn)
        routes = policy_from(
            {"models": [{"alias": MODEL, "location": "local", "max_class": "confidential"}]}
        )
        async with wiring.gateway_client(gateway_env()) as http, rig(dsn, tmp_path, evaluator) as r:
            r.protocol.llm = LlmControl(r.env.pool, routes, environment="dev")
            await r.env.pool.execute("TRUNCATE flow_api.llm_usage, flow_api.llm_evaluations")
            local, _complete = wiring.language_model(gateway_env(), http)
            found: list[dict[str, Any]] = []

            async def find(call: dict[str, Any]) -> StepResult:
                found.append(call)
                return StepResult(Outcome.OK, {"customer": 4711})

            worker = await r.worker(local={"llm.tools": local["llm.tools"], "crm/find": find})
            run_id = await r.start(FLOW, {"id": "e-1", "data": {"name": "Muster"}})
            assert await r.until(worker, run_id, {"succeeded", "failed"}) == "succeeded"
            assert found, "the model called no function"
            assert found[0]["config"]["connection"] == "crm"
            steps = [s.id for s in (await r.env.layer.run(run_id)).steps]
            assert steps[:2] == ["research[0]/model", "research[0]/call[0]"]
            tokens = await r.env.pool.fetchval("SELECT sum(tokens) FROM flow_api.llm_usage")
            assert tokens > 0

    run(body())


def test_a_model_judges_a_value_against_a_criterion_through_the_gateway() -> None:
    async def body() -> None:
        async with wiring.gateway_client(gateway_env()) as http:
            _local, complete = wiring.language_model(gateway_env(), http)
            assert complete is not None
            items = [
                {
                    "key": "met",
                    "model": MODEL,
                    "criterion": "names the sum 120",
                    "value": "Summe 120",
                },
                {
                    "key": "not",
                    "model": MODEL,
                    "criterion": "is written in French",
                    "value": "Summe 120",
                },
            ]
            results, standin = await run_cases(complete, judge_cases(items, "internal"))
            assert not standin
            assert [r["failed"] for r in results] == ["", "fields"], results
            assert all(r["tokens"] > 0 for r in results)

    run(body())
