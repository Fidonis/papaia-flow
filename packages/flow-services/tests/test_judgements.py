"""The model judge of evaluation cases (ADR 0191): flow-api finds the judged
checks without a verdict, flow-control queues them, a worker judges them
with the route each check names and reports met or not met only.

Needs ``FLOW_TEST_DSN``.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Mapping
from typing import Any

import pytest
from api_support import ApiRig, api_rig, auth
from engine_support import dsn, run  # noqa: F401 - fixture

from papaia_flow_engine.retry import Outcome
from papaia_flow_release.environment import Environment
from papaia_flow_release.routes import policy_from
from papaia_flow_services.api import PREFIX
from papaia_flow_services.commands import LocalControl
from papaia_flow_services.language_model import Answer, run_cases
from papaia_flow_services.llm_control import (
    JUDGE_SCHEMA,
    JUDGE_SYSTEM,
    EvaluationError,
    verdicts,
)

ROUTES = {
    "preset": "local",
    "models": [{"alias": "local-small", "location": "local", "max_class": "confidential"}],
}
FLOW = """\
apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata: {name: answer, folder: demo}
spec:
  data_class: internal
  run_as: {mode: service, identity: svc-flow-demo}
  ui:
    evaluations:
      - name: names the sum
        input: {sum: 120}
        checks:
          - {kind: judged, target: steps.reply, criterion: "names the sum", model: local-small}
  triggers:
    - {id: start, type: manual@1}
  steps:
    - {id: reply, type: set@1, values: {text: "Summe ${trigger.data.sum}"}}
    - {id: done, type: end@1, outcome: succeeded}
"""


def control(r: ApiRig) -> LocalControl:
    assert isinstance(r.api.control, LocalControl)
    return r.api.control


async def version(r: ApiRig) -> str:
    answer = await r.http.get(
        "/api/v1/workflows/answer/versions", headers=auth("flow-admin", sub="adm")
    )
    assert answer.status_code == 200, answer.text
    return str(answer.json()["versions"][0]["version"])


async def evaluated(r: ApiRig, number: str) -> dict[str, Any]:
    answer = await r.http.get(
        f"/api/v1/workflows/answer/versions/{number}/evaluation",
        headers=auth("flow-admin", sub="adm"),
    )
    assert answer.status_code == 200, answer.text
    out: dict[str, Any] = answer.json()
    return out


async def request(r: ApiRig, number: str, *roles: str, sub: str = "anna") -> Any:
    return await r.http.post(
        f"{PREFIX}/workflows/answer/versions/{number}/judgements",
        json={},
        headers=auth(*roles, sub=sub, key=str(uuid.uuid4())),
    )


def model(text: str) -> Any:
    async def complete(
        config: Mapping[str, Any], max_tokens: int | None, data_class: object
    ) -> Answer:
        del max_tokens, data_class
        # As the gateway client gives it: with a schema, the parsed data.
        output = {"text": text, "data": json.loads(text), "model": config["model"]}
        return Answer(Outcome.OK, {**output, "usage": {"total_tokens": 9}})

    return complete


def test_a_judged_check_is_queued_judged_in_the_worker_and_then_counts(
    dsn: str,  # noqa: F811
) -> None:
    async def body() -> None:
        environment = Environment("dev", model_routes=policy_from(ROUTES))
        async with api_rig(dsn, environment) as r:
            control(r).llm.routes = environment.model_routes
            await r.apply(FLOW)
            number = await version(r)
            first = await evaluated(r, number)
            assert first["pending"] == 1
            (case,) = first["cases"]
            assert case["after"]["checks"][0]["pending"] is True
            # The value to judge stays out of the answer.
            assert "Summe" not in json.dumps(first)

            refused = await request(r, number, "flow-viewer", sub="vera")
            assert refused.status_code == 403, refused.text
            queued = await request(r, number, "flow-author")
            assert queued.status_code == 201, queued.text
            judging = queued.json()["judging"]
            assert judging["state"] == "queued"
            # The same open checks are queued once.
            again = await request(r, number, "flow-author")
            assert again.json()["judging"]["id"] == judging["id"]

            job = await control(r).llm.claim("w1")
            assert job is not None
            (call,) = job["cases"]
            assert call["request"]["model"] == "local-small"
            assert call["request"]["system"] == JUDGE_SYSTEM
            assert call["request"]["output_schema"] == JUDGE_SCHEMA
            assert call["request"]["input"] == {
                "criterion": "names the sum",
                "value": {"text": "Summe 120"},
            }
            assert call["data_class"] == "internal"
            results, standin = await run_cases(
                model('{"met": false, "reason": "no"}'), job["cases"]
            )
            # Only the name of the failed check goes back, never the reason.
            assert results == [{"step": "judge", "case": 0, "failed": "fields", "tokens": 9}]
            await control(r).llm.report("w1", job["id"], job["token"], results, standin=standin)

            after = await evaluated(r, number)
            assert after["pending"] == 0
            check = after["cases"][0]["after"]["checks"][0]
            assert (check["passed"], check["reason"]) == (False, "judged as not met")
            assert after["passed"] == 0
            nothing = await request(r, number, "flow-author")
            assert nothing.status_code == 201, nothing.text
            assert nothing.json()["judging"] is None

            rows = await r.env.pool.fetch("SELECT body FROM flow_gov.chain ORDER BY seq")
            actions = [json.loads(row["body"])["action"] for row in rows]
            assert actions.count("llm.judging_requested") == 1
            assert actions.count("llm.evaluated") == 1

    run(body())


def test_a_route_the_class_may_not_use_and_a_standin_judge_count_for_nothing(
    dsn: str,  # noqa: F811
) -> None:
    async def body() -> None:
        environment = Environment("dev", model_routes=policy_from(ROUTES))
        async with api_rig(dsn, environment) as r:
            control(r).llm.routes = environment.model_routes
            await r.apply(FLOW)
            digest = await r.env.pool.fetchval(
                "SELECT deployment_digest FROM flow_api.deployments"
                " WHERE workflow = 'answer' AND deployment_digest IS NOT NULL LIMIT 1"
            )
            item = {"key": "sha256:" + "a" * 64, "model": "gone", "criterion": "c", "value": 1}
            facts: dict[str, Any] = {
                "environment": "dev",
                "workflow": "answer",
                "deployment_digest": digest,
                "data_class": "internal",
                "actor": "anna",
            }
            with pytest.raises(EvaluationError) as refused:
                await control(r).llm.judge(**facts, items=[item])
            assert refused.value.code == "FLOW-API-JUDGE-REFUSED"
            assert "model_route_unknown" in refused.value.detail

            await control(r).llm.judge(**facts, items=[{**item, "model": "local-small"}])
            job = await control(r).llm.claim("w1")
            assert job is not None
            results = [{"step": "judge", "case": 0, "failed": "", "tokens": 3}]
            await control(r).llm.report("w1", job["id"], job["token"], results, standin=True)
            # The stand-in answers a fixed text: no judgement.
            assert await verdicts(r.env.pool, "answer") == {}

    run(body())
