"""Building and testing without risk over the API (FA-29, FA-15; ADR 0117).

Expression preview, dry run with a regression file or samples, test of one
step and the capture of samples from a finished run. None of them starts a
run or calls a provider.
"""

from __future__ import annotations

import asyncio
import threading
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from api_support import ApiRig, api_rig, auth, classed
from engine_support import dsn, run  # noqa: F401 - fixture

from papaia_flow_definition import templates
from papaia_flow_engine.retry import Outcome
from papaia_flow_interpreter import preview, regression
from papaia_flow_interpreter.evaluator import Evaluator
from papaia_flow_interpreter.planner import Interpreter
from papaia_flow_release.environment import Environment
from papaia_flow_services import authoring
from papaia_flow_services.api import PREFIX

ORDERS = """\
apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata: {name: orders, folder: demo}
spec:
  data_class: internal
  run_as: {mode: service, identity: svc-flow-demo}
  triggers:
    - {id: start, type: manual@1}
  steps:
    - id: sum
      type: transform@1
      output: {total: "${trigger.data.a + trigger.data.b}"}
    - id: route
      type: switch@1
      cases:
        - when: "${steps.sum.output.total > 100}"
          steps:
            - id: tell
              type: notify@1
              to: {groups: [sales]}
              text: "Total ${steps.sum.output.total} for ${trigger.data.customer}"
    - {id: done, type: end@1, outcome: succeeded}
"""
EVENT = {"id": "e-1", "data": {"a": 100, "b": 50, "customer": "Anna"}}
CASE: dict[str, Any] = {
    "name": "a large order is announced",
    "event": EVENT,
    "results": {"tell": {"output": {"delivered": True}}},
    "expect": {"steps": ["route[0]/tell"], "outcome": "succeeded"},
}
FILE: dict[str, Any] = {"format": regression.FORMAT, "cases": [CASE]}
AUTHOR = ("flow-author",)


async def _post(http: httpx.AsyncClient, path: str, body: Any, *roles: str, **who: Any) -> Any:
    return await http.post(PREFIX + path, json=body, headers=auth(*(roles or AUTHOR), **who))


async def _untouched(r: ApiRig) -> None:
    """No run was started and no provider action was asked for."""
    assert await r.env.layer.runs() == []
    assert await r.env.val("SELECT count(*) FROM flow_providers.action_jobs") == 0
    assert await r.env.val("SELECT count(*) FROM flow_providers.executions") == 0


def test_an_expression_is_previewed_against_a_sample_context(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            context = {"steps": {"a": {"output": {"total": 1250.5}}}}
            typed = await _post(
                r.http,
                "/expressions/evaluate",
                {"expression": "steps.a.output.total", "context": context},
            )
            assert (typed.status_code, typed.json()) == (
                200,
                {"ok": True, "value": 1250.5, "type": "double"},
            )
            broken = await _post(
                r.http,
                "/expressions/evaluate",
                {"expression": "steps.a.output.total >", "context": context},
            )
            error = broken.json()["error"]
            assert broken.status_code == 200 and broken.json()["ok"] is False
            assert (error["code"], error["line"], error["column"]) == ("FLOW-EXPR-SYNTAX", 1, 23)
            literal = await _post(
                r.http,
                "/expressions/evaluate",
                {
                    "template": "Total ${steps.a.output.total}, write $${x} as is",
                    "context": context,
                },
            )
            assert literal.json()["value"] == "Total 1250.5, write ${x} as is"
            # The call cannot read a real run: it knows the sample and nothing else.
            await r.apply()
            run_id = await r.start()
            for body_ in (
                {"expression": "run.input", "context": {"run": {"id": run_id}}},
                {"expression": "1", "context": {"run_id": run_id}},
                {"expression": "1", "template": "x"},
            ):
                refused = await _post(r.http, "/expressions/evaluate", body_)
                assert (refused.status_code, refused.json()["code"]) == (
                    400,
                    "FLOW-API-INVALID-REQUEST",
                )
            absent = await _post(
                r.http, "/expressions/evaluate", {"expression": "steps.pause.output"}
            )
            assert absent.json()["error"]["code"] == "FLOW-PREVIEW-EVALUATION"
            # Authors only, as for validation; no idempotency key is needed.
            user = await _post(r.http, "/expressions/evaluate", {"expression": "1"}, "flow-user")
            assert user.status_code == 403
            tool = await r.http.post(
                "/mcp/build",
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {
                        "name": "evaluate_expression",
                        "arguments": {"expression": "steps.a.output.total", "context": context},
                    },
                },
                headers=auth(*AUTHOR),
            )
            assert tool.json()["result"]["structuredContent"]["type"] == "double"

    run(body())


def test_a_dry_run_returns_the_verdict_of_the_replay_and_calls_nothing(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            # The path of ``flow workflow test --regression``.
            (local,) = regression.check(Interpreter(r.api.interpreter.evaluator), ORDERS, FILE)
            green = await _post(
                r.http, "/workflows/test", {"definition": ORDERS, "regression": FILE}
            )
            assert green.status_code == 200, green.text
            (case,) = green.json()["cases"]
            assert green.json()["ok"] is local.ok is True
            assert (case["steps"], case["outcome"], case["problems"]) == (
                local.steps,
                local.outcome,
                local.problems,
            )
            (told,) = case["trace"]
            assert told["config"]["text"] == "Total 150 for Anna"
            assert told["result"] == {"status": "succeeded", "output": {"delivered": True}}
            assert {"step": "route", "field": "when[0]", "value": True} in case["decisions"]
            assert case["values"] == [{"step": "sum", "field": "output", "value": {"total": 150}}]
            # A difference to the regression file is the same finding on both paths.
            wrong = {**FILE, "cases": [{**CASE, "expect": {"outcome": "failed"}}]}
            (local_wrong,) = regression.check(
                Interpreter(r.api.interpreter.evaluator), ORDERS, wrong
            )
            red = await _post(
                r.http, "/workflows/test", {"definition": ORDERS, "regression": wrong}
            )
            assert red.json()["ok"] is False
            assert red.json()["cases"][0]["problems"] == local_wrong.problems != []
            # A stored definition is tested by its name; samples are a case
            # without expectation.
            await r.apply(ORDERS, state="draft")
            stored = await _post(r.http, "/workflows/orders/test", {"regression": FILE})
            assert stored.json()["ok"] is True
            samples = {k: v for k, v in CASE.items() if k in ("event", "results")}
            sampled = await _post(r.http, "/workflows/orders/test", {"samples": samples})
            assert sampled.json()["cases"][0]["steps"] == ["route[0]/tell"]
            for path, body_, status, code in (
                ("/workflows/test", {"definition": ORDERS}, 400, "FLOW-API-INVALID-REQUEST"),
                (
                    "/workflows/test",
                    {"definition": ORDERS, "regression": {"format": "x"}},
                    400,
                    "FLOW-API-INVALID-REQUEST",
                ),
                (
                    "/workflows/test",
                    {"definition": ORDERS.replace("notify@1", "notify"), "regression": FILE},
                    422,
                    "FLOW-API-NOT-RUNNABLE",
                ),
                ("/workflows/nope/test", {"regression": FILE}, 404, "FLOW-API-NOT-FOUND"),
            ):
                refused = await _post(r.http, path, body_)
                assert (refused.status_code, refused.json()["code"]) == (status, code), path
            user = await _post(r.http, "/workflows/orders/test", {"regression": FILE}, "flow-user")
            assert user.status_code == 403
            await _untouched(r)

    run(body())


def test_one_step_is_tested_from_samples(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await r.apply(ORDERS, state="draft")
            computed = await _post(
                r.http, "/workflows/orders/steps/sum/test", {"samples": {"event": EVENT}}
            )
            assert (computed.status_code, computed.json()) == (
                200,
                {
                    "step": "sum",
                    "type": "transform@1",
                    "effect": False,
                    "ok": True,
                    "output": {"total": 150},
                },
            )
            samples = {
                "event": EVENT,
                "results": {
                    "sum": {"output": {"total": 7}},
                    "tell": {"output": {"delivered": True}},
                },
            }
            rendered = await _post(
                r.http, "/workflows/orders/steps/tell/test", {"samples": samples}
            )
            answer = rendered.json()
            assert answer["effect"] is True
            assert answer["call"]["config"]["text"] == "Total 7 for Anna"
            assert answer["sample"] == {"status": "succeeded", "output": {"delivered": True}}
            for step, status in (("nope", 404), ("done", 400)):
                refused = await _post(
                    r.http, f"/workflows/orders/steps/{step}/test", {"samples": samples}
                )
                assert refused.status_code == status, refused.text
            bad = await _post(r.http, "/workflows/orders/steps/sum/test", {"samples": []})
            assert bad.status_code == 400
            await _untouched(r)

    run(body())


async def _finished_run(r: ApiRig) -> int:
    answer = await r.http.post(
        PREFIX + "/runs",
        json={"workflow": "orders", "input": EVENT["data"]},
        headers=auth("flow-user", key="start-1"),
    )
    assert answer.status_code == 201, answer.text
    run_id: int = answer.json()["run_id"]
    (claim,) = await r.env.layer.claim("w", 1)
    await r.env.layer.mark(claim)
    await r.env.layer.report(claim, Outcome.OK, {"delivered": True, "to": "anna@example.org"})
    assert (await r.env.layer.run(run_id)).finished
    return run_id


def test_samples_are_captured_from_a_finished_run(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await r.apply(ORDERS)
            run_id = await _finished_run(r)
            path = f"/runs/{run_id}/samples"
            # Only who may read the payload of the run: its starter, not an
            # auditor (metadata only) and not another person.
            for roles, who, status in (
                (("flow-auditor",), {}, 403),
                (("flow-user",), {"sub": "u-2"}, 404),
            ):
                refused = await _post(r.http, path, {}, *roles, **who)
                assert refused.status_code == status, refused.text
            taken = await _post(r.http, path, {}, "flow-user")
            assert taken.status_code == 200, taken.text
            doc = taken.json()
            assert (doc["format"], doc["masked"]) == (regression.FORMAT, False)
            (case,) = doc["cases"]
            assert case["event"]["data"] == EVENT["data"]
            assert case["results"] == {
                "route[0]/tell": {"output": {"delivered": True, "to": "anna@example.org"}}
            }
            assert "expect" not in case
            # The captured set is a regression file: it replays as it is.
            again = await _post(r.http, "/workflows/orders/test", {"regression": doc}, "flow-admin")
            assert again.json()["cases"][0]["outcome"] == "succeeded"
            assert again.json()["cases"][0]["trace"][0]["config"]["text"] == "Total 150 for Anna"

    run(body())


def test_captured_samples_above_internal_are_typed_placeholders(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await r.apply(classed(ORDERS, "personal"))
            run_id = await _finished_run(r)
            taken = await _post(r.http, f"/runs/{run_id}/samples", {}, "flow-user")
            assert taken.status_code == 200, taken.text
            doc = taken.json()
            assert (doc["masked"], doc["data_class"]) == (True, "personal")
            (case,) = doc["cases"]
            assert case["event"]["data"] == {"a": 0, "b": 0, "customer": "<string>"}
            assert case["results"] == {
                "route[0]/tell": {"output": {"delivered": False, "to": "<string>"}}
            }
            assert "anna" not in taken.text.lower()
            open_ = await _post(r.http, "/runs/999/samples", {}, "flow-user")
            assert open_.status_code == 404

    run(body())


def test_samples_need_a_finished_run(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await r.apply()
            run_id = await r.start()
            waiting = await _post(r.http, f"/runs/{run_id}/samples", {}, "flow-user")
            assert (waiting.status_code, waiting.json()["code"]) == (409, "FLOW-API-CONFLICT")

    run(body())


REGION = "eu-north-vault-7"
ENV_FLOW = """\
apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata: {name: region, folder: demo}
spec:
  data_class: internal
  run_as: {mode: service, identity: svc-flow-demo}
  triggers:
    - {id: start, type: manual@1}
  steps:
    - id: tell
      type: notify@1
      to: {groups: [sales]}
      text: "Region ${env.region}, not ${env.other}"
"""
ENV_SAMPLES = {"event": EVENT, "results": {"tell": {"output": {"delivered": True}}}}


def test_a_test_of_an_unsaved_definition_reads_no_value_of_the_installation(
    dsn: str,  # noqa: F811
) -> None:
    """Review finding 7: the role of an author is no right to read the
    values of the installation; a stored definition is tested with the
    values pinned for it, by who may see it."""

    async def body() -> None:
        environment = Environment("dev", values={"region": REGION, "other": "second-" + REGION})
        async with api_rig(dsn, environment) as r:
            unsaved = await _post(
                r.http, "/workflows/test", {"definition": ENV_FLOW, "samples": ENV_SAMPLES}
            )
            assert unsaved.status_code == 200, unsaved.text
            assert REGION not in unsaved.text
            (case,) = unsaved.json()["cases"]
            assert (case["outcome"], case["output"]["error"]["class"]) == ("failed", "expression")
            # Stored, the definition is tested with the values of its lock file.
            pinned = ENV_FLOW.replace(", not ${env.other}", "")
            await r.apply(pinned, state="draft")
            stored = await _post(r.http, "/workflows/region/test", {"samples": ENV_SAMPLES})
            assert stored.status_code == 200, stored.text
            (told,) = stored.json()["cases"][0]["trace"]
            assert told["config"]["text"] == f"Region {REGION}"
            step = await _post(
                r.http, "/workflows/region/steps/tell/test", {"samples": ENV_SAMPLES}
            )
            assert step.json()["call"]["config"]["text"] == f"Region {REGION}"
            assert "second-" not in stored.text + step.text
            # Without sight of the workflow there is nothing to test.
            for path in ("/workflows/region/test", "/workflows/region/steps/tell/test"):
                blind = await _post(r.http, path, {"samples": ENV_SAMPLES}, sub="eve", groups=())
                assert blind.status_code == 404, blind.text
                assert REGION not in blind.text

    run(body())


def test_tests_of_authors_are_bounded_and_run_beside_the_event_loop(
    dsn: str,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Review finding 7: a preview and a dry run evaluate what the caller
    wrote; they have a ceiling of evaluations, a deadline, and never hold
    the event loop of flow-api."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            many = " ".join("${1}" for _ in range(preview.MAX_EXPRESSIONS + 1))
            wide = await _post(r.http, "/expressions/evaluate", {"template": many})
            assert (wide.status_code, wide.json()["code"]) == (400, "FLOW-API-INVALID-REQUEST")
            fits = await _post(
                r.http,
                "/expressions/evaluate",
                {"template": " ".join("${1}" for _ in range(preview.MAX_EXPRESSIONS))},
            )
            assert fits.json()["ok"] is True
            # A dry run that evaluates more than the ceiling ends with a code.
            monkeypatch.setattr(authoring, "MAX_EVALUATIONS", 3)
            cases = {"format": regression.FORMAT, "cases": [CASE, CASE]}
            over = await _post(
                r.http, "/workflows/test", {"definition": ORDERS, "regression": cases}
            )
            assert (over.status_code, over.json()["code"]) == (422, "FLOW-AUTHORING-LIMIT")
            await r.apply(ORDERS, state="draft")
            step = await _post(
                r.http,
                "/workflows/orders/steps/tell/test",
                {"samples": {"event": EVENT, "results": {"sum": {"output": {"total": 7}}}}},
            )
            assert step.status_code == 200, step.text
            monkeypatch.setattr(authoring, "MAX_EVALUATIONS", 1)
            step = await _post(
                r.http,
                "/workflows/orders/steps/tell/test",
                {"samples": {"event": EVENT, "results": {"sum": {"output": {"total": 7}}}}},
            )
            assert (step.status_code, step.json()["code"]) == (422, "FLOW-AUTHORING-LIMIT")
            monkeypatch.setattr(authoring, "MAX_EVALUATIONS", 2000)

            # The work runs in a thread: the loop goes on while it lasts.
            loop_thread = threading.get_ident()
            seen: list[int] = []
            real = preview.evaluate

            def slow(*args: Any, **kw: Any) -> Any:
                seen.append(threading.get_ident())
                time.sleep(0.3)
                return real(*args, **kw)

            monkeypatch.setattr(preview, "evaluate", slow)
            ticks = 0

            async def tick() -> None:
                nonlocal ticks
                while True:
                    await asyncio.sleep(0.01)
                    ticks += 1

            ticker = asyncio.ensure_future(tick())
            answer = await _post(r.http, "/expressions/evaluate", {"expression": "1 + 1"})
            ticker.cancel()
            assert answer.json() == {"ok": True, "value": 2, "type": "int"}
            assert seen and seen[0] != loop_thread
            assert ticks >= 10  # noqa: PLR2004 - the loop was free for the 0.3 s

            # Past the deadline the call is answered; the work is given up.
            monkeypatch.setattr(authoring, "DEADLINE_S", 0.1)
            started = time.monotonic()
            late = await _post(r.http, "/expressions/evaluate", {"expression": "1 + 1"})
            assert (late.status_code, late.json()["code"]) == (422, "FLOW-AUTHORING-LIMIT")
            assert time.monotonic() - started < 0.25  # noqa: PLR2004
            await asyncio.sleep(0.3)  # the abandoned thread ends before the rig closes

    run(body())


def test_the_ceiling_leaves_room_for_every_shipped_template() -> None:
    """The regression file of each shipped template, replayed behind the
    meter of a call: none comes near the ceiling of evaluations."""
    root = Path(templates.__file__).parent
    evaluator = Evaluator()
    try:
        used = {}
        for directory in sorted(p for p in root.iterdir() if (p / "regression.yaml").is_file()):
            meter = authoring._Meter(evaluator, authoring.MAX_EVALUATIONS, time.monotonic() + 60)  # noqa: SLF001
            doc = yaml.safe_load((directory / "regression.yaml").read_text(encoding="utf-8"))
            text = (directory / "workflow.yaml").read_text(encoding="utf-8")
            regression.check(Interpreter(meter), text, doc)
            used[directory.name] = authoring.MAX_EVALUATIONS - meter._left  # noqa: SLF001
    finally:
        evaluator.close()
    assert len(used) >= 20  # noqa: PLR2004 - the shipped templates
    assert max(used.values()) < authoring.MAX_EVALUATIONS / 10, used


def test_the_evaluation_of_a_version_reads_its_pinned_values(dsn: str) -> None:  # noqa: F811
    """ADR 0191: a version is evaluated with the env.* values of its lock
    file, as its runs read them; the values themselves stay out of the answer
    unless a check names them."""

    async def body() -> None:
        environment = Environment("dev", values={"region": REGION})
        async with api_rig(dsn, environment) as r:
            pinned = ENV_FLOW.replace(", not ${env.other}", "").replace(
                "spec:\n",
                "spec:\n  ui:\n    evaluations:\n"
                "      - name: region\n"
                "        input: {}\n"
                "        results: {tell: {output: {delivered: true}}}\n"
                "        checks:\n"
                "          - {kind: exact, target: steps.tell, value: {delivered: true}}\n",
                1,
            )
            await r.apply(pinned)
            versions = await r.http.get(
                "/api/v1/workflows/region/versions", headers=auth("flow-admin", sub="adm")
            )
            assert versions.status_code == 200, versions.text
            first = versions.json()["versions"][0]["version"]
            answer = await r.http.get(
                f"/api/v1/workflows/region/versions/{first}/evaluation",
                headers=auth("flow-admin", sub="adm"),
            )
            assert answer.status_code == 200, answer.text
            # Without the pinned value the notify text could not be rendered
            # and the case would fail with an expression error.
            assert answer.json()["passed"] == 1, answer.text

    run(body())
