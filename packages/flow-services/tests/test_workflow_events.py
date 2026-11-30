"""``emit@1`` and the trigger ``workflow/event@1``: one workflow tells others
through Flow's own event path (ADR 0119).

Needs ``FLOW_TEST_DSN`` (``make test-db``). The step is executed by the
worker protocol of flow-control as in the product; the subscriptions are
bound by the activation over the API.
"""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

from api_support import ApiRig, api_rig, auth, classed, reset_api
from engine_support import dsn, run  # noqa: F401 - fixture
from interpreter_support import definition
from services_support import rig
from test_notifications import DONE, evaluator  # noqa: F401 - fixture

from papaia_flow_access.model import FolderRole, SubjectKind
from papaia_flow_contract.consumer import Consumer
from papaia_flow_contract.ingress import PgIngress
from papaia_flow_engine.retry import Outcome
from papaia_flow_interpreter.evaluator import Evaluator
from papaia_flow_interpreter.executors import Call
from papaia_flow_services import workflow_events
from papaia_flow_services.commands import LocalControl
from papaia_flow_services.control import trigger_filter, trigger_signal
from papaia_flow_services.workflow_events import WorkflowEvents

HEAD = """\
apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata: {name: %s, folder: %s}
spec:
  data_class: internal
  run_as: {mode: service, identity: svc-flow-demo}
"""
ORDERS = (
    HEAD % ("orders", "sales")
    + """\
  triggers:
    - {id: start, type: manual@1}
  steps:
    - id: say
      type: emit@1
      event_type: order.placed
      subject: "${trigger.data.no}"
      data: {no: "${trigger.data.no}", total: 12}
"""
)


def subscriber(
    name: str, folder: str = "sales", extra: str = "", kind: str = "order.placed"
) -> str:
    return (
        HEAD % (name, folder)
        + "  triggers:\n"
        + "    - id: placed\n"
        + "      type: workflow/event@1\n"
        + f"      config: {{workflow: orders, type: {kind}}}\n"
        + extra
        + "  steps:\n"
        + "    - {id: hold, type: wait@1, duration: 1h}\n"
    )


def _events(r: ApiRig) -> WorkflowEvents:
    return WorkflowEvents(r.env.pool, PgIngress(r.env.pool, b"k" * 32))


async def _setup(r: ApiRig) -> None:
    await workflow_events.install(r.registry)
    await r.apply(ORDERS)


async def _emit(r: ApiRig, number: str, run_id: int = 7, position: int = 0) -> Any:
    """The step ``say`` of a run of ``orders`` as flow-control executes it."""
    control = r.api.control
    assert isinstance(control, LocalControl)
    active = await control.deployments.active("orders")
    assert active is not None
    workflow = await control.interpreter.workflow(active["deployment_digest"])
    call = Call(
        run_id=run_id,
        step_id="say",
        type="emit@1",
        config={"event_type": "order.placed", "subject": number, "data": {"no": number}},
        idempotency_key=f"{run_id}:say:0",
        attempt=1,
        data_class="internal",
        run_as={},
    )
    return await _events(r).execute(call, workflow, position=position)


async def _consume(r: ApiRig) -> int:
    control = r.api.control
    assert isinstance(control, LocalControl)
    interp = control.interpreter
    consumer = Consumer(
        r.env.pool,
        r.env.layer,
        admit=trigger_filter(interp),
        signal=trigger_signal(interp),
        identify=interp.subscription_identity,
    )
    return await consumer.run_once()


async def _runs(r: ApiRig, workflow: str) -> list[Any]:
    rows = await r.env.pool.fetch(
        "SELECT e.envelope, e.run_id FROM flow_providers.events e"
        " JOIN flow_providers.subscriptions s ON s.id = e.subscription"
        " WHERE s.workflow = $1 ORDER BY e.seq",
        workflow,
    )
    return [dict(x) for x in rows]


def test_an_emitted_event_starts_every_subscriber_once(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await _setup(r)
            await r.apply(subscriber("billing"))
            await r.apply(
                subscriber("picking", extra="      when: \"${trigger.data.no != 'A-2'}\"\n")
            )
            # Another type of the same workflow is not this subscriber's.
            await r.apply(subscriber("returns", kind="order.returned"))
            result = await _emit(r, "A-1")
            assert result.outcome is Outcome.OK
            assert result.output == {
                "event": result.output["event"],
                "type": "order.placed",
                "subscribers": 2,
                "accepted": 2,
                "duplicates": 0,
                "refused": 0,
            }
            # A repeated attempt of the step is the same event: nothing new.
            again = await _emit(r, "A-1")
            assert (again.output["accepted"], again.output["duplicates"]) == (0, 2)
            assert again.output["event"] == result.output["event"]
            await _emit(r, "A-2", position=1)
            assert await _consume(r) == 4
            (first, second) = await _runs(r, "billing")
            envelope = first["envelope"]
            assert envelope["source"] == "urn:papaia:flow:workflow:orders"
            assert (envelope["type"], envelope["subject"]) == ("order.placed", "A-1")
            assert envelope["data"] == {"no": "A-1"}
            assert (envelope["flowworkflow"], envelope["flowrun"]) == ("orders", "7")
            # Data of another workflow is as little trusted as any event.
            assert envelope["flowtaint"] == "untrusted"
            assert first["run_id"] is not None
            assert second["run_id"] is not None
            # The filter of the trigger decides as for every event.
            picked = await _runs(r, "picking")
            assert [p["run_id"] is not None for p in picked] == [True, False]
            assert await _runs(r, "returns") == []

    run(body())


def test_an_event_wakes_a_run_that_waits_for_its_signal(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await _setup(r)
            waiting = (
                HEAD % ("dunning", "sales")
                + "  triggers:\n"
                + "    - {id: start, type: manual@1}\n"
                + "    - id: placed\n"
                + "      type: workflow/event@1\n"
                + "      config: {workflow: orders}\n"
                + '      signal: {name: placed, correlation: "${trigger.data.no}"}\n'
                + "  steps:\n"
                + "    - id: hold\n"
                + "      type: wait_signal@1\n"
                + "      signal: placed\n"
                + "      correlation: A-9\n"
                + "      timeout: 1h\n"
            )
            await r.apply(waiting)
            run_id = await r.start("dunning")
            # Planning brings the run to its wait.
            assert await r.env.layer.claim("w1", 5) == []
            await _emit(r, "A-9")
            assert await _consume(r) == 1
            audit = await r.env.pool.fetchrow(
                "SELECT action, detail FROM flow_providers.audit WHERE subscription = $1",
                "dunning.placed",
            )
            assert audit["action"] == "signalled"
            assert audit["detail"]["runs"] == [run_id]

    run(body())


def test_a_subscriber_needs_sight_of_the_source_and_its_data_class(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await _setup(r)
            await r.api.access.create_folder("/billing", actor="rig")
            await r.api.access.bind(
                SubjectKind.PERSON, "P-eve", "/billing", FolderRole.OWNER, "dev", "rig"
            )

            async def submit(text: str, role: str = "flow-admin", **who: Any) -> tuple[int, str]:
                answer = await r.http.post(
                    "/api/v1/releases",
                    json={"definition": text},
                    headers=auth(role, key=str(uuid.uuid4()), **who),
                )
                return answer.status_code, answer.json().get("code", "")

            eve: dict[str, Any] = {"sub": "eve", "groups": ()}
            # Eve may write in her folder; she does not see the folder of orders.
            assert await submit(subscriber("peek", "billing"), **eve) == (
                403,
                "FLOW-EVENT-SOURCE-NOT-VISIBLE",
            )
            # A source that does not exist answers the same.
            ghost = subscriber("peek", "billing").replace("workflow: orders", "workflow: ghost")
            assert await submit(ghost, **eve) == (403, "FLOW-EVENT-SOURCE-NOT-VISIBLE")
            assert (await submit(subscriber("peek", "billing"), sub="adm"))[0] == 201

            # The event has the data class of the workflow that emits it.
            await r.apply(classed(ORDERS, "personal"))
            assert await submit(subscriber("low"), sub="adm") == (
                422,
                "FLOW-EVENT-CLASS-TOO-LOW",
            )
            assert (await submit(classed(subscriber("high"), "personal"), sub="adm"))[0] == 201
            # Bound before the class of the source rose: the event is kept from it.
            await r.registry.bind(
                workflow_events.binding("old", "placed", "sales", await _digest(r), "orders")
            )
            result = await _emit_classed(r)
            assert (result.output["accepted"], result.output["refused"]) == (0, 1)
            audit = await r.env.pool.fetchval(
                "SELECT action FROM flow_providers.audit WHERE subscription = 'old.placed'"
            )
            assert audit == "refused_data_class"

    run(body())


async def _digest(r: ApiRig) -> str:
    """A deployment of class ``internal`` to bind a subscription to."""
    dep = await r.apply(
        HEAD % ("old", "sales")
        + "  triggers:\n    - {id: start, type: manual@1}\n"
        + "  steps:\n    - {id: hold, type: wait@1, duration: 1h}\n"
    )
    digest: str = dep["deployment_digest"]
    return digest


async def _emit_classed(r: ApiRig) -> Any:
    control = r.api.control
    assert isinstance(control, LocalControl)
    active = await control.deployments.active("orders")
    assert active is not None
    workflow = await control.interpreter.workflow(active["deployment_digest"])
    call = Call(
        run_id=9,
        step_id="say",
        type="emit@1",
        config={"event_type": "order.placed", "data": {"no": "A-3"}},
        idempotency_key="9/say/0",
        attempt=1,
        data_class="personal",
        run_as={},
    )
    return await _events(r).execute(call, workflow, position=0)


def test_flow_control_executes_the_step_of_a_run_itself(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,  # noqa: F811
) -> None:
    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator) as r:
            await reset_api(r.env.dsn)
            assert r.protocol.ingress is not None
            r.protocol.events = WorkflowEvents(r.env.pool, r.protocol.ingress)
            await workflow_events.install(r.registry)
            text = definition(
                "- {id: say, type: emit@1, event_type: stock.low,"
                ' subject: "${trigger.data.item}", data: {item: "${trigger.data.item}"}}'
            )
            digest = r.interp.load(text).digest
            await r.registry.bind(workflow_events.binding("reorder", "low", "ops", digest, "probe"))
            run_id = await r.start(text, {"id": "e-1", "data": {"item": "bolt"}})
            worker = await r.worker()
            assert await r.until(worker, run_id, DONE) == "succeeded"
            out = (await r.env.layer.run(run_id)).steps[0].output
            assert (out["type"], out["subscribers"], out["accepted"]) == ("stock.low", 1, 1)
            envelope = await r.env.pool.fetchval(
                "SELECT envelope FROM flow_providers.events WHERE subscription = 'reorder.low'"
            )
            assert (envelope["subject"], envelope["data"]) == ("bolt", {"item": "bolt"})
            assert envelope["id"] == f"{out['event']}/reorder.low"

    run(body())
