"""Release gate, route check and budgets of language-model steps in
flow-control (roadmap item 15, FA-06, SE-70; ADR 0083, ADR 0084).

Needs ``FLOW_TEST_DSN``.
"""

from __future__ import annotations

import datetime as dt
import json
import uuid
from typing import Any

from api_support import ApiRig, api_rig, auth
from engine_support import dsn, run  # noqa: F401 - fixture

from papaia_flow_release.environment import Environment
from papaia_flow_release.routes import RoutePolicy, policy_from
from papaia_flow_services.api import PREFIX
from papaia_flow_services.commands import LocalControl
from papaia_flow_services.llm_control import BUDGET, LlmControl, record_policy

ROUTES = {
    "preset": "midsize",
    "models": [
        {"alias": "local-small", "location": "local", "max_class": "professional_secret"},
        {"alias": "eu-large", "location": "eu", "max_class": "confidential"},
    ],
}
LLM = """\
apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata: {name: classify, folder: demo}
spec:
  data_class: internal
  compliance: {ai_act: minimal}
  run_as: {mode: service, identity: svc-flow-demo}
  llm_budget: {run_tokens: 500, period_tokens: 1000, period: day}
  triggers:
    - {id: start, type: manual@1}
  steps:
    - id: classify
      type: llm@1
      model: MODEL
      system: "Answer offer or question."
      input: {text: "${trigger.data.text}"}
      max_tokens: 50
      tests:
        min_pass: 0.5
        cases:
          - {input: {text: "Offer for chairs"}, expect: {contains: [offer]}}
          - {input: {text: "When do you open?"}, expect: {contains: [question]}}
"""


def llm(model: str = "local-small") -> str:
    return LLM.replace("MODEL", model)


def environment(routes: dict[str, Any] | None = ROUTES) -> Environment:
    return Environment("dev", model_routes=policy_from(routes))


def control(r: ApiRig) -> LocalControl:
    assert isinstance(r.api.control, LocalControl)
    return r.api.control


async def post(r: ApiRig, path: str, body: Any, *roles: str, sub: str) -> Any:
    return await r.http.post(
        PREFIX + path, json=body, headers=auth(*roles, sub=sub, key=str(uuid.uuid4()))
    )


async def submitted(r: ApiRig, text: str) -> dict[str, Any]:
    answer = await post(r, "/releases", {"definition": text}, "flow-author", sub="anna")
    assert answer.status_code == 201, answer.text
    release: dict[str, Any] = answer.json()
    return release


async def approve(r: ApiRig, release_id: int, slot: str, sub: str) -> Any:
    body = {"slot": slot, "decision": "approve"}
    roles = ("flow-reviewer",)
    return await post(r, f"/releases/{release_id}/decision", body, *roles, sub=sub)


async def evaluate(
    r: ApiRig, release_id: int, failed: tuple[str, ...] = ("", ""), *, standin: bool = False
) -> dict[str, Any]:
    """Request the test-set run and answer it as worker ``w1``."""
    answer = await post(r, f"/releases/{release_id}/evaluation", {}, "flow-author", sub="anna")
    assert answer.status_code == 201, answer.text
    assert answer.json()["state"] == "queued"
    job = await control(r).llm.claim("w1")
    assert job is not None
    results = [
        {"step": c["step"], "case": c["case"], "failed": f, "tokens": 7}
        for c, f in zip(job["cases"], failed, strict=True)
    ]
    return await control(r).llm.report("w1", job["id"], job["token"], results, standin=standin)


async def review_page(r: ApiRig, release_id: int, *roles: str, sub: str) -> dict[str, Any]:
    """The test-set run as ``GET /releases/{id}`` shows it to the page."""
    seen = await r.http.get(PREFIX + f"/releases/{release_id}", headers=auth(*roles, sub=sub))
    assert seen.status_code == 200, seen.text
    shown: dict[str, Any] = seen.json()["evaluation"]
    return shown


def test_no_approval_without_a_passed_test_set_run(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn, environment()) as r:
            release = await submitted(r, llm())
            assert release["risk_level"] == "H"
            assert "llm_step" in release["risk_reasons"]
            refused = await approve(r, release["id"], "reviewer", "rita")
            assert refused.json()["code"] == "FLOW-RELEASE-LLM-EVALUATION-REQUIRED"
            # The review page says so before the click, and who may start it (#262).
            before = await review_page(r, release["id"], "flow-author", sub="anna")
            assert (before["state"], before["open"], before["cases"]) == ("missing", False, 2)
            assert before["may_start"] is True
            reader = await review_page(r, release["id"], "flow-user", sub="ulf")
            assert reader["may_start"] is False
            # Both cases fail: min_pass 0.5 is not reached.
            failed = await evaluate(r, release["id"], ("contains", "contains"))
            assert (failed["state"], failed["cases"], failed["tokens"]) == ("failed", 2, 14)
            assert [x["failed"] for x in failed["results"]] == ["contains", "contains"]
            after = await review_page(r, release["id"], "flow-author", sub="anna")
            assert (after["state"], after["open"]) == ("failed", False)
            assert after["failed"][0] == {
                "step": "classify", "case": 1, "name": "", "check": "contains"
            }  # fmt: skip
            refused = await approve(r, release["id"], "reviewer", "rita")
            assert refused.json()["code"] == "FLOW-RELEASE-LLM-EVALUATION-REQUIRED"
            # One of two passes: enough for min_pass 0.5.
            ok = await evaluate(r, release["id"], ("", "contains"))
            assert ok["state"] == "passed"
            done = await review_page(r, release["id"], "flow-author", sub="anna")
            assert (done["state"], done["open"], done["code"]) == ("passed", True, None)
            shown = await r.http.get(
                PREFIX + f"/releases/{release['id']}/evaluation", headers=auth("flow-user")
            )
            assert shown.json()["state"] == "passed"
            assert "answer" not in json.dumps(shown.json())
            assert (await approve(r, release["id"], "reviewer", "rita")).status_code == 200
            await approve(r, release["id"], "data_owner", "dob")
            done = await approve(r, release["id"], "service_account", "sao")
            assert done.json()["state"] == "approved", done.text
            activated = await post(
                r, f"/releases/{release['id']}/activate", None, "flow-operator", sub="otto"
            )
            assert activated.status_code == 201, activated.text
            chain = await r.env.pool.fetch(
                "SELECT body FROM flow_gov.chain WHERE body::jsonb ->> 'action' LIKE 'llm.%'"
            )
            actions = [json.loads(row["body"])["action"] for row in chain]
            assert actions.count("llm.evaluated") == 2
            assert actions.count("llm.evaluation_requested") == 2

    run(body())


def test_a_later_failed_run_withdraws_the_pass(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn, environment()) as r:
            release = await submitted(r, llm())
            await evaluate(r, release["id"])
            await evaluate(r, release["id"], ("schema", "schema"))
            refused = await approve(r, release["id"], "reviewer", "rita")
            assert refused.json()["code"] == "FLOW-RELEASE-LLM-EVALUATION-REQUIRED"

    run(body())


def test_a_standin_run_does_not_count(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn, environment()) as r:
            release = await submitted(r, llm())
            await evaluate(r, release["id"], standin=True)
            refused = await approve(r, release["id"], "reviewer", "rita")
            assert refused.json()["code"] == "FLOW-RELEASE-LLM-EVALUATION-STANDIN"
            control(r).llm.accept_standin = True  # the dev stack (FLOW_LLM_ACCEPT_STANDIN)
            assert (await approve(r, release["id"], "reviewer", "rita")).status_code == 200

    run(body())


def test_unknown_route_and_missing_test_set_are_refused_before_a_run(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn, environment()) as r:
            release = await submitted(r, llm("unlisted"))
            answer = await post(
                r, f"/releases/{release['id']}/evaluation", {}, "flow-author", sub="anna"
            )
            assert answer.json()["code"] == "FLOW-RELEASE-LLM-ROUTE-UNKNOWN"
            untested = llm().split("      tests:\n")[0]
            release = await submitted(r, untested)
            answer = await post(
                r, f"/releases/{release['id']}/evaluation", {}, "flow-author", sub="anna"
            )
            assert answer.json()["code"] == "FLOW-RELEASE-LLM-TESTSET-MISSING"
            assert await control(r).llm.claim("w1") is None

    run(body())


def test_forbidden_route_is_refused_at_submission(dsn: str) -> None:  # noqa: F811
    """FA-06: a class `special` workflow cannot be released with an EU model."""

    async def body() -> None:
        async with api_rig(dsn, environment()) as r:
            text = llm("eu-large").replace("data_class: internal", "data_class: special")
            answer = await post(r, "/releases", {"definition": text}, "flow-author", sub="anna")
            codes = [i["code"] for i in answer.json().get("issues", [])]
            assert "FLOW-REL-MODEL-ROUTE-FORBIDDEN" in codes, answer.text

    run(body())


def test_reports_only_by_the_holder_once_and_complete(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn, environment()) as r:
            release = await submitted(r, llm())
            await post(r, f"/releases/{release['id']}/evaluation", {}, "flow-author", sub="anna")
            again = await post(
                r, f"/releases/{release['id']}/evaluation", {}, "flow-author", sub="anna"
            )
            gate = control(r).llm
            job = await gate.claim("w1")
            assert job is not None
            assert again.json()["id"] == job["id"]  # one open run per key
            assert await gate.claim("w2") is None
            full = [{"step": c["step"], "case": c["case"], "failed": ""} for c in job["cases"]]
            for worker, token, results in (
                ("w2", job["token"], full),
                ("w1", "forged", full),
                ("w1", job["token"], full[:1]),
            ):
                try:
                    await gate.report(worker, job["id"], token, results, standin=False)
                except Exception as exc:  # noqa: BLE001 - the code is checked
                    assert getattr(exc, "code", "") in {
                        "FLOW-API-CONFLICT",
                        "FLOW-API-INVALID-REQUEST",
                    }
                else:
                    raise AssertionError((worker, token, len(results)))
            assert (await gate.report("w1", job["id"], job["token"], full, standin=False))[
                "state"
            ] == "passed"
            try:
                await gate.report("w1", job["id"], job["token"], full, standin=False)
            except Exception as exc:  # noqa: BLE001
                assert getattr(exc, "code", "") == "FLOW-API-CONFLICT"
            else:
                raise AssertionError("second report")

    run(body())


def test_cases_carry_the_fixed_prompt_and_the_case_input(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn, environment()) as r:
            release = await submitted(r, llm())
            await post(r, f"/releases/{release['id']}/evaluation", {}, "flow-author", sub="anna")
            job = await control(r).llm.claim("w1")
            assert job is not None
            first = job["cases"][0]
            assert first["request"] == {
                "model": "local-small",
                "system": "Answer offer or question.",
                "input": {"text": "Offer for chairs"},
                "max_tokens": 50,
            }
            assert first["expect"] == {"contains": ["offer"]}

    run(body())


async def _deployment(r: ApiRig, digest: str, budget: dict[str, Any]) -> None:
    await r.env.pool.execute(
        "INSERT INTO flow_api.deployments (workflow, folder, state, definition,"
        " definition_digest, deployment_digest, lock, created_by)"
        " VALUES ('classify', 'demo', 'superseded', 'x', $1, $1, $2, 't')",
        digest,
        {"llm": {"steps": {}, "budget": budget}},
    )


def test_route_and_budget_at_the_claim(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn, environment()) as r:
            gate = LlmControl(r.env.pool, environment().model_routes, environment="dev")
            digest = "sha256:" + "d" * 64
            await _deployment(r, digest, {"run_tokens": 100, "period_tokens": 150, "period": "day"})
            facts: dict[str, Any] = {
                "run_id": 1,
                "workflow": "classify",
                "environment": "dev",
                "deployment_digest": digest,
                "model": "local-small",
                "data_class": "internal",
                "max_tokens": 80,
            }
            assert await gate.admit(**facts) == ("", 80)
            # FA-06, T-54: the route in force decides, before anything is sent.
            assert await gate.admit(**{**facts, "model": "eu-large", "data_class": "special"}) == (
                "model_route_forbidden",
                None,
            )
            assert (await gate.admit(**{**facts, "model": "gone"}))[0] == "model_route_unknown"
            await gate.record(
                run_id=1,
                workflow="classify",
                environment="dev",
                step="classify",
                output={"text": "x", "usage": {"total_tokens": 60, "cost": "0.01"}},
            )
            assert await gate.admit(**facts) == ("", 40)  # what is left of the run
            assert await gate.admit(**{**facts, "run_id": 2}) == ("", 80)
            await gate.record(
                run_id=1,
                workflow="classify",
                environment="dev",
                step="classify",
                output={"usage": {"total_tokens": 40}},
            )
            assert await gate.admit(**facts) == (BUDGET, None)
            assert await gate.admit(**{**facts, "run_id": 2}) == ("", 50)  # period left
            await gate.record(
                run_id=2,
                workflow="classify",
                environment="dev",
                step="classify",
                output={"usage": {"total_tokens": 50}},
            )
            assert await gate.admit(**{**facts, "run_id": 3}) == (BUDGET, None)
            tomorrow = dt.datetime.now(dt.UTC) + dt.timedelta(days=1)
            assert await gate.admit(**{**facts, "run_id": 3}, now=tomorrow) == ("", 80)
            # No usage, no row; no prompt or answer is stored.
            await gate.record(
                run_id=4, workflow="classify", environment="dev", step="s", output={"text": "x"}
            )
            columns = await r.env.pool.fetch(
                "SELECT column_name FROM information_schema.columns"
                " WHERE table_schema = 'flow_api' AND table_name = 'llm_usage'"
            )
            assert {c["column_name"] for c in columns} == {
                "run_id",
                "workflow",
                "environment",
                "step",
                "tokens",
                "cost",
                "at",
            }
            assert await r.env.pool.fetchval("SELECT count(*) FROM flow_api.llm_usage") == 3

    run(body())


def test_cost_budget_and_unbudgeted_deployments(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn, environment()) as r:
            gate = LlmControl(r.env.pool, environment().model_routes, environment="dev")
            digest = "sha256:" + "e" * 64
            await _deployment(r, digest, {"run_cost": 0.05, "period": "month"})
            facts: dict[str, Any] = {
                "run_id": 9,
                "workflow": "classify",
                "environment": "dev",
                "deployment_digest": digest,
                "model": "local-small",
                "data_class": "internal",
                "max_tokens": None,
            }
            assert await gate.admit(**facts) == ("", None)
            await gate.record(
                run_id=9,
                workflow="classify",
                environment="dev",
                step="s",
                output={"usage": {"total_tokens": 1, "cost": 0.05}},
            )
            assert await gate.admit(**facts) == (BUDGET, None)
            other = {**facts, "deployment_digest": "sha256:" + "f" * 64}
            assert await gate.admit(**other) == ("", None)  # no lock, no budget

    run(body())


def test_route_policy_changes_are_chained(dsn: str) -> None:  # noqa: F811
    """SE-70, T-63: a relaxation is a logged policy change."""

    async def body() -> None:
        async with api_rig(dsn, environment()) as r:
            assert not await record_policy(r.env.pool, RoutePolicy(), actor="t")
            assert await record_policy(r.env.pool, environment().model_routes, actor="t")
            assert not await record_policy(r.env.pool, environment().model_routes, actor="t")
            body = await r.env.pool.fetchval(
                "SELECT body FROM flow_gov.chain WHERE body::jsonb ->> 'action'"
                " = 'llm.route_policy'"
            )
            detail = json.loads(body)["detail"]
            assert (detail["preset"], detail["relaxed"]) == ("midsize", True)

    run(body())
