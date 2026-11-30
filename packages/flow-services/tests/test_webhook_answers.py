"""The answer of a run to the caller of its webhook (ADR 0121), end to end
on the Flow side: activation binds the declaration, the receiver's event
starts a run, flow-control executes ``answer@1``, flow-ingress hands the
answer out; a run without an answer ends the wait with the fallback.

Needs ``FLOW_TEST_DSN`` (``make test-db``). The receiver of the webhook is
the in-tree provider; here the test plays its part through the contract
calls it makes (deliver, then wait).
"""

from __future__ import annotations

import uuid
from typing import Any

from api_support import ApiRig, api_rig, auth
from engine_support import dsn, run  # noqa: F401 - fixture
from test_mcp import _tool
from test_notifications import evaluator  # noqa: F401 - fixture

from papaia_flow_contract import answer as rules
from papaia_flow_contract.admin import Catalog
from papaia_flow_contract.answers import AnswerWaits
from papaia_flow_contract.consumer import Consumer
from papaia_flow_contract.ingress import Instance, PgIngress
from papaia_flow_definition.schema import (
    ANSWER_BODY_MAX_BYTES,
    ANSWER_CLASSES,
    ANSWER_HEADERS,
    ANSWER_MEDIA_TYPES,
    ANSWER_STATUSES,
    ANSWER_TIMEOUT_MAX_S,
)
from papaia_flow_engine.retry import Outcome
from papaia_flow_interpreter.executors import Call
from papaia_flow_services import security_profile, webhook_answers
from papaia_flow_services.commands import LocalControl
from papaia_flow_services.control import trigger_filter, trigger_signal
from papaia_flow_services.webhook_answers import WebhookAnswers, binding_config, computed_enabled

FORM = """\
apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata: {name: contact, folder: forms}
spec:
  data_class: internal
  run_as: {mode: service, identity: svc-flow-forms}
  triggers:
    - id: form
      type: webhook/receive@1
      config: {path: contact-form-0001, answer: {mode: ack}}
      when: "${trigger.data.body.kind == 'contact'}"
      answer:
        mode: step
        timeout_s: 5
        data_class: internal
        fallback: {status: 202, body: {status: received}}
  steps:
    - id: reply
      type: answer@1
      status: 201
      body: {ticket: "T-${trigger.data.body.no}"}
"""


def test_the_rules_of_definition_and_contract_agree() -> None:
    assert ANSWER_STATUSES == rules.STATUSES
    assert ANSWER_MEDIA_TYPES == rules.MEDIA_TYPES
    assert ANSWER_HEADERS == rules.HEADERS
    assert ANSWER_CLASSES == rules.CLASSES
    assert ANSWER_TIMEOUT_MAX_S == rules.TIMEOUT_MAX_S
    assert ANSWER_BODY_MAX_BYTES == rules.BODY_MAX_BYTES


def test_the_declaration_goes_into_the_subscription_and_nothing_else() -> None:
    trigger = {"config": {"path": "p", "answer": {"mode": "ack"}}, "answer": {"mode": "step"}}
    assert binding_config(trigger) == {"path": "p", "answer": {"mode": "step"}}
    # An answer the author put into config never reaches the receiver.
    assert binding_config({"config": {"path": "p", "answer": {"mode": "ack"}}}) == {"path": "p"}


def test_computed_answers_are_on_by_default_under_standard_and_never_under_kritis() -> None:
    # Owner's decision of 20.11.2026 (ADR 0121, amended): empty means on
    # under standard, off under kritis; an explicit off stays off.
    assert computed_enabled({})
    assert computed_enabled({"FLOW_SECURITY_PROFILE": "standard"})
    assert computed_enabled({"FLOW_ANSWER_COMPUTED": "on"})
    assert not computed_enabled({"FLOW_ANSWER_COMPUTED": "off"})
    assert not computed_enabled({"FLOW_ANSWER_COMPUTED": "0"})
    assert not computed_enabled({"FLOW_SECURITY_PROFILE": "kritis"})
    assert not computed_enabled({"FLOW_SECURITY_PROFILE": "kritis", "FLOW_ANSWER_COMPUTED": ""})
    assert security_profile.findings({"FLOW_SECURITY_PROFILE": "kritis"}) == []
    found = security_profile.findings(
        {"FLOW_SECURITY_PROFILE": "kritis", "FLOW_ANSWER_COMPUTED": "on"}
    )
    assert any(f.variable == "FLOW_ANSWER_COMPUTED" for f in found)
    raised = security_profile.findings({"FLOW_ANSWER_TIMEOUT_MAX_S": "30"})
    assert any(f.variable == "FLOW_ANSWER_TIMEOUT_MAX_S" for f in raised)
    assert security_profile.findings({"FLOW_ANSWER_TIMEOUT_MAX_S": "10"}) == []


async def _receiver(r: ApiRig) -> tuple[PgIngress, Instance, int]:
    ingress = PgIngress(r.env.pool, b"k" * 32)
    digest = (await Catalog(r.env.pool).provider("webhook"))["manifest_digest"]
    session = await ingress.open_session("webhook", "w1", digest, ["v1alpha"])
    inst = await ingress.authenticate(session.token)
    await ingress.subscriptions(inst)
    await r.registry.assign_leases()
    (sub,) = (await ingress.subscriptions(inst)).subscriptions
    return ingress, inst, sub.epoch


async def _deliver(
    ingress: PgIngress, inst: Instance, epoch: int, event_id: str, body: dict[str, Any]
) -> None:
    event = {
        "specversion": "1.0",
        "id": event_id,
        "source": "urn:papaia:flow:contact:form",
        "type": "papaia.flow.webhook.received.v1",
        "data": {"content_type": "application/json", "body": body},
    }
    result = await ingress.deliver(inst, "contact.form", epoch, [event])
    assert result.results[0].status in ("accepted", "duplicate")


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


def _call(run_id: int, config: dict[str, Any], data_class: str = "internal") -> Call:
    return Call(
        run_id=run_id,
        step_id="reply",
        type="answer@1",
        config=config,
        idempotency_key=f"{run_id}:reply:0",
        attempt=1,
        data_class=data_class,
        run_as={},
    )


async def _run_of(r: ApiRig, event_id: str) -> int | None:
    found: int | None = await r.env.pool.fetchval(
        "SELECT run_id FROM flow_providers.events WHERE event_id = $1", event_id
    )
    return found


def test_a_form_gets_the_ticket_number_its_run_computed(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn, shipped=("webhook",)) as r:
            await r.apply(FORM)
            config = await r.env.pool.fetchval(
                "SELECT config FROM flow_providers.subscriptions WHERE id = 'contact.form'"
            )
            assert config["answer"]["mode"] == "step"
            ingress, inst, epoch = await _receiver(r)
            await _deliver(ingress, inst, epoch, "f-1", {"kind": "contact", "no": 7})
            assert await _consume(r) == 1
            run_id = await _run_of(r, "f-1")
            assert run_id is not None
            answers = WebhookAnswers(r.env.pool, r.env.layer, computed=True)
            spec = {"status": 201, "body": {"ticket": "T-7"}}
            result = await answers.execute(_call(run_id, spec))
            assert result.outcome is Outcome.OK
            assert result.output["answered"] is True
            # The step output and the trail keep the digest, not the ticket.
            assert "T-7" not in str(result.output)
            waits = AnswerWaits(r.env.pool, step_s=0.05)
            got = await waits.wait(inst, "contact.form", "f-1", 1.0)
            assert got["state"] == "answered"
            sent = rules.from_wire(got["answer"])
            assert (sent.status, sent.body) == (201, b'{"ticket":"T-7"}')
            # The sender repeats the delivery: the same answer.
            await _deliver(ingress, inst, epoch, "f-1", {"kind": "contact", "no": 7})
            assert await waits.wait(inst, "contact.form", "f-1", 0.0) == got
            # A second answer step of the run is ignored.
            other = _call(run_id, {"status": 200, "body": {"ticket": "T-8"}})
            other = Call(**{**other.__dict__, "step_id": "again"})
            ignored = await answers.execute(other)
            assert ignored.output == {"answered": False, "reason": "already_answered"}
            trail = [
                t["body"]
                for t in await r.env.pool.fetch("SELECT body FROM flow_gov.chain ORDER BY seq")
                if "webhook.answered" in t["body"]
            ]
            assert len(trail) == 1
            assert sent.digest in trail[0]
            assert "T-7" not in trail[0]

    run(body())


def test_a_run_of_a_higher_class_never_answers(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn, shipped=("webhook",)) as r:
            await r.apply(FORM)
            ingress, inst, epoch = await _receiver(r)
            await _deliver(ingress, inst, epoch, "f-2", {"kind": "contact", "no": 2})
            await _consume(r)
            run_id = await _run_of(r, "f-2")
            assert run_id is not None
            answers = WebhookAnswers(r.env.pool, r.env.layer, computed=True, governance=False)
            # Raised after release, e.g. by a later class of the workflow.
            refused = await answers.execute(_call(run_id, {"body": {}}, "personal"))
            assert refused.outcome is Outcome.PERMANENT
            assert refused.output["class"] == "answer_class_too_high"
            bad = await answers.execute(_call(run_id, {"status": 302, "body": {}}))
            assert (bad.outcome, bad.output["class"]) == (Outcome.PERMANENT, "answer_invalid")
            off = await WebhookAnswers(r.env.pool, r.env.layer).execute(_call(run_id, {}))
            assert (off.outcome, off.output["class"]) == (Outcome.PERMANENT, "answer_off")
            assert await r.env.pool.fetchval("SELECT count(*) FROM flow_providers.answers") == 0

    run(body())


def test_without_an_answer_the_caller_gets_the_fallback_at_once(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn, shipped=("webhook",)) as r:
            await r.apply(FORM)
            ingress, inst, epoch = await _receiver(r)
            # Filtered out: no run starts.
            await _deliver(ingress, inst, epoch, "f-3", {"kind": "spam"})
            await _deliver(ingress, inst, epoch, "f-4", {"kind": "contact", "no": 4})
            assert await _consume(r) == 2  # noqa: PLR2004 - both consumed, one run
            assert await _run_of(r, "f-3") is None
            answers = WebhookAnswers(r.env.pool, r.env.layer, computed=True)
            run_id = await _run_of(r, "f-4")
            assert run_id is not None
            # Still running: nothing to mark yet for f-4.
            assert await answers.settle() == 1
            cancelled = await r.http.post(
                f"/api/v1/runs/{run_id}/cancel",
                json={"reason": "test"},
                headers=auth("flow-admin", sub="adm", key=str(uuid.uuid4())),
            )
            assert cancelled.status_code in (200, 202), cancelled.text
            assert await answers.settle() == 1
            waits = AnswerWaits(r.env.pool, step_s=0.05)
            for event_id in ("f-3", "f-4"):
                assert (await waits.wait(inst, "contact.form", event_id, 2.0)) == {"state": "ended"}
            assert await answers.settle() == 0
            reasons = await r.env.pool.fetch(
                "SELECT event_id, reason FROM flow_providers.answers ORDER BY event_id"
            )
            assert [(x["event_id"], x["reason"]) for x in reasons] == [
                ("f-3", "no_run"),
                ("f-4", "cancelled"),
            ]

    run(body())


def test_the_catalogue_lists_the_answer_step(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            answer = await _tool(
                r.http, "build", "list_catalogue", ("flow-author",), type="answer@1"
            )
            (entry,) = answer["structuredContent"]["entries"]
            assert (entry["kind"], entry["origin"]) == ("action", "builtin")
            assert entry["title"] == {"de": "Dem Absender antworten", "en": "Answer the caller"}

    run(body())


def test_the_step_test_shows_the_answer_the_caller_would_get(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn, shipped=("webhook",)) as r:
            await r.apply(FORM, state="draft")
            samples = {"event": {"id": "f-1", "data": {"body": {"kind": "contact", "no": 9}}}}
            tested = await r.http.post(
                "/api/v1/workflows/contact/steps/reply/test",
                json={"samples": samples},
                headers=auth("flow-author", key=str(uuid.uuid4())),
            )
            assert tested.status_code == 200, tested.text
            got = tested.json()
            assert got["effect"] is True
            assert got["answer"] == {
                "status": 201,
                "media_type": "application/json",
                "headers": {},
                "size": len(b'{"ticket":"T-9"}'),
                "body": '{"ticket":"T-9"}',
            }
            # Nothing was sent or kept.
            assert await r.env.pool.fetchval("SELECT count(*) FROM flow_providers.answers") == 0

    run(body())


def test_the_step_test_names_an_answer_outside_the_bounds() -> None:
    result = {"type": "answer@1", "ok": True, "call": {"config": {"status": 302}}}
    shown = webhook_answers.preview(result)
    assert shown["ok"] is False
    assert shown["answer"] == {"code": "FLOW-ANSWER-INVALID", "detail": "status"}
    other = {"type": "notify@1", "ok": True, "call": {"config": {}}}
    assert webhook_answers.preview(other) == other
