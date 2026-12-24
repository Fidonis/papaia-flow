"""``llm@1`` over the worker protocol: route and budget at the claim, usage
at the report, test-set runs claimed and reported by the worker (FA-06,
SE-45; ADR 0083, ADR 0084).

Needs ``FLOW_TEST_DSN``.
"""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

import pytest
from engine_support import dsn, require_dsn, run  # noqa: F401 - fixture
from interpreter_support import definition
from services_support import rig

from papaia_flow_engine.retry import Outcome
from papaia_flow_interpreter.evaluator import Evaluator
from papaia_flow_release.routes import policy_from
from papaia_flow_services.language_model import Answer
from papaia_flow_services.llm_control import LlmControl
from papaia_flow_services.worker import llm_executor

ROUTES = policy_from(
    {
        "preset": "midsize",
        "models": [
            {"alias": "local-small", "location": "local", "max_class": "professional_secret"},
            {"alias": "eu-large", "location": "eu", "max_class": "confidential"},
        ],
    }
)
COMPLIANCE = "compliance: {ai_act: minimal}"


def ask(model: str, data_class: str = "internal") -> str:
    text = definition(
        f"""
- id: ask
  type: llm@1
  model: {model}
  system: "Say yes."
  input: {{text: "${{trigger.data.text}}"}}
  max_tokens: 64
""",
        COMPLIANCE,
    )
    return text.replace("data_class: internal", f"data_class: {data_class}")


@pytest.fixture(scope="module")
def evaluator() -> Iterator[Evaluator]:
    require_dsn()
    ev = Evaluator()
    try:
        yield ev
    finally:
        ev.close()


class Model:
    """A model behind the gateway: records the cap and the configuration."""

    def __init__(self) -> None:
        self.calls: list[tuple[dict[str, Any], int | None]] = []
        self.classes: list[object] = []

    async def __call__(
        self, config: Mapping[str, Any], cap: int | None, data_class: object
    ) -> Answer:
        self.calls.append((dict(config), cap))
        self.classes.append(data_class)
        return Answer(
            Outcome.OK,
            {"text": "yes", "data": None, "model": config["model"], "usage": {"total_tokens": 9}},
        )


def test_llm_step_runs_with_the_cap_and_its_usage_counts(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator) as r:
            r.protocol.llm = LlmControl(r.env.pool, ROUTES, environment="dev")
            await r.env.pool.execute("TRUNCATE flow_api.llm_usage, flow_api.llm_evaluations")
            model = Model()
            worker = await r.worker(local={"llm": llm_executor(model)}, evaluate=model)
            run_id = await r.start(ask("local-small"), {"id": "e-1", "data": {"text": "hi"}})
            assert await r.until(worker, run_id, {"succeeded", "failed"}) == "succeeded"
            config, cap = model.calls[0]
            assert (config["model"], config["input"], cap) == ("local-small", {"text": "hi"}, 64)
            # The class of the run (``spec.data_class``) goes to the gateway (ISB-T61).
            assert model.classes == ["internal"]
            usage = await r.env.pool.fetch("SELECT run_id, step, tokens FROM flow_api.llm_usage")
            assert [tuple(u) for u in usage] == [(run_id, "ask", 9)]

    run(body())


def test_the_setting_for_the_company_memory_reaches_the_call_of_the_run(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    """ADR 0217: from the definition over the claim to the request of the worker."""

    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator) as r:
            r.protocol.llm = LlmControl(r.env.pool, ROUTES, environment="dev")
            await r.env.pool.execute("TRUNCATE flow_api.llm_usage, flow_api.llm_evaluations")
            model = Model()
            worker = await r.worker(local={"llm": llm_executor(model)}, evaluate=model)
            on = ask("local-small").replace(
                "type: llm@1", "type: llm@1\n      company_memory: true"
            )
            for text in (on, ask("local-small")):
                run_id = await r.start(text, {"id": "e-1", "data": {"text": "hi"}})
                assert await r.until(worker, run_id, {"succeeded", "failed"}) == "succeeded"
            assert [c.get("company_memory") for c, _ in model.calls] == [True, None]

    run(body())


def test_a_forbidden_or_unknown_route_fails_before_the_call(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator) as r:
            r.protocol.llm = LlmControl(r.env.pool, ROUTES, environment="dev")
            await r.env.pool.execute("TRUNCATE flow_api.llm_usage, flow_api.llm_evaluations")
            model = Model()
            worker = await r.worker(local={"llm": llm_executor(model)})
            for text in (ask("eu-large", "special"), ask("gone")):
                run_id = await r.start(text, {"id": "e-1", "data": {"text": "x"}})
                assert await r.until(worker, run_id, {"succeeded", "failed"}) == "failed"
                error = json.dumps((await r.env.layer.run(run_id)).steps[0].error)
                assert "FLOW-LLM-ROUTE-REFUSED" in error
            assert model.calls == []

    run(body())


def test_worker_takes_and_answers_a_test_set_run(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator) as r:
            r.protocol.llm = LlmControl(r.env.pool, ROUTES, environment="dev")
            await r.env.pool.execute("TRUNCATE flow_api.llm_usage, flow_api.llm_evaluations")
            case = {
                "step": "/spec/steps/0",
                "case": 0,
                "name": "yes",
                "request": {"model": "local-small", "input": {"text": "x"}},
                "expect": {"contains": ["YES"]},
                "data_class": "internal",
            }
            pins = {"/spec/steps/0": {"min_pass": 1.0, "cases": 1}}
            evaluation = await r.env.pool.fetchval(
                "INSERT INTO flow_api.llm_evaluations (evaluation_key, environment, workflow,"
                " deployment_digest, pins, cases, requested_by)"
                " VALUES ($1, 'dev', 'probe', $1, $2, $3, 't') RETURNING id",
                "sha256:" + "a" * 64,
                pins,
                [case],
            )
            model = Model()
            worker = await r.worker(local={"llm": llm_executor(model)}, evaluate=model)
            for _ in range(50):
                await worker.round()
                await worker.idle()
                state = await r.env.pool.fetchval(
                    "SELECT state FROM flow_api.llm_evaluations WHERE id = $1", evaluation
                )
                if state in {"passed", "failed"}:
                    break
            row = await r.env.pool.fetchrow(
                "SELECT state, results, tokens, standin FROM flow_api.llm_evaluations"
                " WHERE id = $1",
                evaluation,
            )
            assert (row["state"], row["tokens"], row["standin"]) == ("passed", 9, False)
            # Only the name of the failed check comes back, never the answer.
            assert row["results"] == [{"step": "/spec/steps/0", "case": 0, "failed": ""}]
            assert model.calls[0][0]["model"] == "local-small"

    run(body())
