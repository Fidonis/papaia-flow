"""Subflow runs (AR-11, FA-22, ADR 0064)."""

from __future__ import annotations

from typing import Any

from api_support import HELLO, ApiRig, api_rig, classed
from engine_support import dsn, run  # noqa: F401 - fixture

from papaia_flow_engine.retry import Outcome
from papaia_flow_interpreter.executors import build_call
from papaia_flow_services.subflows import Subflows

CHILD = """\
apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata:
  name: child
  folder: demo
spec:
  data_class: internal
  run_as: {mode: service, identity: svc-flow-demo}
  triggers:
    - id: start
      type: manual@1
  steps:
    - id: done
      type: end@1
      outcome: succeeded
"""


def parent(digest: str) -> str:
    return HELLO.replace("name: hello", "name: parent").replace(
        "  steps:\n",
        f'  steps:\n    - {{id: sub, type: subflow@1, digest: "{digest}", input: {{n: 1}}}}\n',
    )


async def start_step(r: ApiRig, subflows: Subflows) -> tuple[Any, Any]:
    """Claim the parent's start step and execute it as flow-control does."""
    (claim,) = await r.env.layer.claim("w", 1)
    assert claim.plan is not None
    view = await r.env.layer.run(claim.run_id)
    workflow = await r.api.interpreter.workflow(view.deployment_digest)
    call = build_call(workflow, claim.run_id, claim.plan, claim.idempotency_key, claim.attempt)
    await r.env.layer.mark(claim)
    result = await subflows.start(call, workflow)
    await r.env.layer.report(claim, result.outcome, result.output)
    return call, result


def test_parent_waits_for_the_pinned_child_and_continues(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await r.apply(CHILD)
            child = await r.api.deployments.active("child")
            assert child is not None
            await r.apply(parent(child["deployment_digest"]))
            subflows = Subflows(r.env.pool, r.env.layer, r.api.deployments, r.api.interpreter)
            parent_run = await r.start("parent")
            call, result = await start_step(r, subflows)
            assert call.step_id == "sub/start"
            assert result.outcome == Outcome.OK
            child_run = result.output["run_id"]
            # A repeated start returns the same child.
            again = await subflows.start(
                call,
                await r.api.interpreter.workflow(
                    (await r.env.layer.run(parent_run)).deployment_digest
                ),
            )
            assert again.output == {"run_id": child_run}
            child_view = await r.env.layer.run(child_run)
            assert child_view.deployment_digest == child["deployment_digest"]
            assert child_view.input["data"] == {"n": 1}
            assert child_view.finished and child_view.state == "succeeded"
            assert await r.env.layer.claim("w", 1) == []  # enters the wait
            assert (await r.env.layer.run(parent_run)).wait_reason == "signal"
            assert await subflows.deliver() == 1
            assert await subflows.deliver() == 0
            assert await r.env.layer.claim("w", 1) == []
            view = await r.env.layer.run(parent_run)
            assert view.wait_reason == "timer"  # past the subflow, at the pause
            (sub,) = [s for s in view.steps if s.id == "sub"]
            assert sub.output == {"outcome": "succeeded", "output": child_view.output}

    run(body())


def test_child_must_be_active_service_and_of_the_same_class(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            subflows = Subflows(r.env.pool, r.env.layer, r.api.deployments, r.api.interpreter)
            for child_text, refused in (
                (
                    classed(CHILD, "personal"),
                    "subflow_data_class",
                ),
                (
                    CHILD.replace(
                        "run_as: {mode: service, identity: svc-flow-demo}", "run_as: {mode: caller}"
                    ),
                    "subflow_mode",
                ),
                (None, "unapproved"),
            ):
                await r.env.pool.execute("TRUNCATE flow_api.subflows")
                digest = "sha256:" + "0" * 64
                if child_text is not None:
                    await r.apply(child_text)
                    dep = await r.api.deployments.active("child")
                    assert dep is not None
                    digest = dep["deployment_digest"]
                await r.apply(parent(digest))
                parent_run = await r.start("parent")
                _, result = await start_step(r, subflows)
                assert result.outcome == Outcome.PERMANENT
                assert result.output["class"] == refused
                assert (await r.env.layer.run(parent_run)).state == "failed"

    run(body())


LONG_CHILD = CHILD.replace("name: child", "name: slow-child").replace(
    "    - id: done\n",
    "    - {id: pause, type: wait@1, duration: 1h}\n    - id: done\n",
)


def test_cancelled_parent_cancels_its_running_child(dsn: str) -> None:  # noqa: F811
    """A parent that is cancelled while its child runs takes the child
    along; the chain records it, and the end is not delivered twice."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            await r.apply(LONG_CHILD)
            child = await r.api.deployments.active("slow-child")
            assert child is not None
            await r.apply(parent(child["deployment_digest"]))
            subflows = Subflows(r.env.pool, r.env.layer, r.api.deployments, r.api.interpreter)
            parent_run = await r.start("parent")
            _, result = await start_step(r, subflows)
            child_run = result.output["run_id"]
            assert await r.env.layer.claim("w", 1) == []  # child waits, parent waits
            assert not (await r.env.layer.run(child_run)).finished
            assert await subflows.deliver() == 0  # parent still runs: child untouched
            assert not (await r.env.layer.run(child_run)).finished
            await r.env.layer.cancel(parent_run, actor="P-op", reason="stop")
            assert await subflows.deliver() == 0
            child_view = await r.env.layer.run(child_run)
            assert (child_view.finished, child_view.state) == (True, "cancelled")
            assert await subflows.deliver() == 1  # the end is settled once
            assert await subflows.deliver() == 0
            entry = await r.env.pool.fetchval(
                "SELECT body FROM flow_gov.chain WHERE body::jsonb->>'action'"
                " = 'run.subflow_cancelled'"
            )
            assert entry is not None
            assert '"parent_state":"cancelled"' in entry.replace(" ", "")

    run(body())
