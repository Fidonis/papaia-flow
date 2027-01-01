"""A signal for one run of the caller, and what a client may send on the
signals route (ADR 0238). Needs ``FLOW_TEST_DSN`` (``make test-db``).

The provider ``desk`` is a stand-in: the tests take its steps as a worker does
and report its results.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from dataclasses import dataclass, field
from typing import Any

import pytest
from api_support import ApiRig, api_rig, auth
from engine_support import dsn, run  # noqa: F401 - fixture
from test_person_webhooks import _delegation

from papaia_flow_engine.retry import Outcome
from papaia_flow_release.environment import Environment
from papaia_flow_services import relay_routes, run_context
from papaia_flow_services.api import PREFIX

WAITS = Environment("dev", delegated_person_runs=True)
NOT_YET = "FLOW-SIGNAL-NOT-WAITING-YET"
REFUSED = "FLOW-SIGNAL-CLIENT-REFUSED"
SIGNAL = "messenger_answer"
MESSENGER = relay_routes.MESSENGER

# Asks at most three times; the signal only wakes, a step fetches the answer.
ASKING = """\
apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata: {name: NAME, folder: demo}
spec:
  data_class: internal
  run_as: {mode: caller}
  triggers:
    - id: start
      type: manual@1
  steps:
    - id: rounds
      type: repeat@1
      max: 3
      until: "${steps.answer.output.text == 'M-02'}"
      steps:
        - id: ask
          type: desk/ask@1
          timeout: 30s
          input: {text: Name the machine.}
        - id: reply
          type: wait_signal@1
          signal: messenger_answer
          correlation: "${steps.ask.output.question}"
          timeout: 20h
        - id: answer
          type: desk/get@1
          timeout: 30s
          input: {question: "${steps.ask.output.question}"}
    - id: done
      type: end@1
      outcome: succeeded
"""


def _manifest() -> dict[str, Any]:
    actions = [
        {
            "name": name,
            "version": 1,
            "title": {"en": name},
            "effect": "read",
            "retry": "safe",
            "input_schema": {"type": "object"},
            "output_schema": {"type": "object"},
            "errors": ["retryable"],
        }
        for name in ("ask", "get")
    ]
    return {
        "apiVersion": "provider.flow.papaia/v1alpha",
        "kind": "Provider",
        "metadata": {
            "name": "desk",
            "vendor": "fidonis",
            "version": "1.0.0",
            "license": "MIT",
            "contract": "v1alpha",
        },
        "spec": {"endpoint": {"base_path": "/v1"}, "actions": actions},
    }


@dataclass
class Desk:
    """The stand-in: a question per idempotency key, as a provider that
    honours the key keeps it, and the answers the test gives."""

    r: ApiRig
    questions: dict[str, str] = field(default_factory=dict)
    answers: dict[str, str] = field(default_factory=dict)
    first_runs: list[int] = field(default_factory=list)

    async def work(self, *, enter_wait: bool = True) -> None:
        layer = self.r.env.layer
        while claims := await layer.claim("w", 5):
            for claim in claims:
                await layer.mark(claim)
                view = await layer.run(claim.run_id)
                block = await run_context.of_run(view, {"mode": "caller"}, layer, self.r.registry)
                self.first_runs.append(block["first_run"])
                assert claim.plan is not None
                if claim.plan.type == "desk/ask@1":
                    made = f"q-{len(self.questions) + 1}"
                    result = {"question": self.questions.setdefault(claim.idempotency_key, made)}
                else:
                    result = {"text": self.answers.get(claim.plan.config["input"]["question"], "")}
                await layer.report(claim, Outcome.OK, result)
            if not enter_wait:
                return

    @property
    def last(self) -> str:
        return list(self.questions.values())[-1]


async def _ready(r: ApiRig, *names: str) -> Desk:
    await r.registry.register(_manifest(), endpoint="https://127.0.0.1:9")
    for name in names or ("asking",):
        await r.apply(ASKING.replace("NAME", name))
    await _delegation(r)
    return Desk(r)


async def _send(
    r: ApiRig,
    run_id: Any,
    correlation: str,
    *,
    name: str = "asking",
    key: str | None = None,
    sub: str = "u-1",
    azp: str | None = MESSENGER,
    **body: Any,
) -> tuple[int, dict[str, Any]]:
    sent = {"signal": SIGNAL, "correlation": correlation, "run_id": run_id} | body
    answer = await r.http.post(
        f"{PREFIX}/workflows/{name}/signals",
        json={k: v for k, v in sent.items() if v is not None},
        headers=auth("flow-user", sub=sub, azp=azp, key=key or str(uuid.uuid4())),
    )
    return answer.status_code, answer.json()


def _gone(name: str = "asking") -> tuple[int, dict[str, Any]]:
    return 200, {"workflow": name, "signal": SIGNAL, "woken": [], "result": "gone"}


async def _signalled(r: ApiRig) -> int:
    count: int = await r.env.pool.fetchval(
        "SELECT count(*) FROM flow_gov.chain WHERE body::jsonb ->> 'action' = 'run.signalled'"
    )
    return count


def test_an_early_signal_is_told_and_the_same_key_delivers_it_later(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn, WAITS) as r:
            desk = await _ready(r)
            run_id = await r.start("asking")
            await desk.work(enter_wait=False)
            key = str(uuid.uuid4())
            for _ in range(2):
                status, early = await _send(r, run_id, desk.last, key=key)
                assert (status, early["code"], early["result"]) == (409, NOT_YET, "not_waiting_yet")
            # Nothing happened, so nothing stands in the governance chain.
            assert await _signalled(r) == 0
            await desk.work()
            desk.answers[desk.last] = "M-02"
            delivered = await _send(r, run_id, desk.last, key=key)
            assert delivered == (
                200,
                {"workflow": "asking", "signal": SIGNAL, "woken": [run_id], "result": "delivered"},
            )
            assert await _send(r, run_id, desk.last, key=key) == delivered
            assert await _signalled(r) == 2  # noqa: PLR2004 - requested and done
            # Answered: the wait is over although the run goes on.
            assert await _send(r, run_id, desk.last) == _gone()
            await desk.work()
            assert (await r.env.layer.run(run_id)).state == "succeeded"
            assert await _send(r, run_id, desk.last) == _gone()
            assert await _signalled(r) == 2  # noqa: PLR2004

    run(body())


def test_a_run_of_others_an_unknown_and_an_ended_one_answer_alike(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn, WAITS) as r:
            desk = await _ready(r, "asking", "other")
            waiting = await r.start("asking")
            await desk.work()
            question = desk.last
            ended = await r.start("asking")
            await r.env.layer.cancel(ended)
            for azp in (MESSENGER, None):
                alike = [
                    await _send(r, waiting, question, sub="u-2", azp=azp),
                    await _send(r, 10**15, question, azp=azp),
                    await _send(r, ended, question, azp=azp),
                ]
                assert alike == [_gone()] * 3
                # Nor does the answer tell of a workflow.
                for name in ("other", "no-such"):
                    assert await _send(r, waiting, question, name=name, azp=azp) == _gone(name)
            assert (await r.env.layer.run(waiting)).state == "waiting"
            assert await _signalled(r) == 0
            # A run of hers that waits for another question is not answered.
            assert (await _send(r, waiting, "q-other"))[1]["code"] == NOT_YET
            # Who may no longer start the workflow wakes nothing.
            refused = await r.http.post(
                f"{PREFIX}/workflows/asking/signals",
                json={"signal": SIGNAL, "correlation": question, "run_id": waiting},
                headers=auth("flow-auditor", azp=MESSENGER, key=str(uuid.uuid4())),
            )
            assert refused.status_code == 403  # noqa: PLR2004

    run(body())


@pytest.mark.parametrize(
    "change",
    [
        {"run_id": None},
        {"signal": "other"},
        {"payload": {"text": "M-02"}},
    ],
)
def test_the_client_rule_holds_at_flow_api(dsn: str, change: dict[str, Any]) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn, WAITS) as r:
            desk = await _ready(r)
            run_id = await r.start("asking")
            await desk.work()
            sent: dict[str, Any] = {"run_id": run_id} | change
            status, answer = await _send(r, sent.pop("run_id"), desk.last, **sent)
            assert (status, answer["code"]) == (403, REFUSED), answer
            assert "M-02" not in json.dumps(answer)
            assert (await r.env.layer.run(run_id)).state == "waiting"
            # The same call with an empty payload passes.
            status, answer = await _send(r, run_id, desk.last, payload={})
            assert (status, answer["result"]) == (200, "delivered")

    run(body())


@pytest.mark.parametrize("payload", [None, False, 0, "", [], {"a": 1}])
def test_a_client_without_payload_sends_none_or_an_empty_object(payload: Any) -> None:
    rule = relay_routes.signal_rule(MESSENGER)
    assert rule.refusal(SIGNAL, {"run_id": 1, "payload": payload}) is not None
    assert rule.refusal(SIGNAL, {"run_id": 1, "payload": {}}) is None
    assert rule.refusal(SIGNAL, {"run_id": 1}) is None
    assert relay_routes.signal_rule("another").refusal("any", {"payload": payload}) is None


def test_fields_of_another_type_are_an_invalid_request(dsn: str) -> None:  # noqa: F811
    wrong: tuple[Any, ...] = ("abc", "1", [], {}, None, True, False, 12.9, 1.0, 0, -1, 2**63, 1e30)

    async def body() -> None:
        async with api_rig(dsn, WAITS) as r:
            desk = await _ready(r)
            run_id = await r.start("asking")
            await desk.work()
            assert run_id == 1  # true and 1.0 would mean this run
            url = f"{PREFIX}/workflows/asking/signals"
            good = {"signal": SIGNAL, "correlation": desk.last, "run_id": run_id}
            bad = [good | {"run_id": value} for value in wrong]
            signals: tuple[Any, ...] = ([SIGNAL], {}, 1, None, "")
            bad += [good | {"signal": value} for value in signals]
            bad += [good | {"correlation": value} for value in ([desk.last], 1, None, "")]
            for azp in (MESSENGER, relay_routes.STUDIO):
                for sent in bad:
                    headers = auth("flow-user", azp=azp, key=str(uuid.uuid4()))
                    answer = await r.http.post(url, json=sent, headers=headers)
                    found = (answer.status_code, answer.json()["code"])
                    assert found == (400, "FLOW-API-INVALID-REQUEST"), sent
            empties: tuple[Any, ...] = (None, False, 0, "", [])
            for payload in empties:
                headers = auth("flow-user", azp=MESSENGER, key=str(uuid.uuid4()))
                answer = await r.http.post(url, json=good | {"payload": payload}, headers=headers)
                assert (answer.status_code, answer.json()["code"]) == (403, REFUSED), payload
            assert (await r.env.layer.run(run_id)).state == "waiting"
            assert await _signalled(r) == 0

    run(body())


def test_two_signals_at_once_wake_the_run_once(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn, WAITS) as r:
            desk = await _ready(r)
            run_id = await r.start("asking")
            for _ in range(3):
                await desk.work()
                answers = await asyncio.gather(*(_send(r, run_id, desk.last) for _ in range(2)))
                results = sorted(answer["result"] for _, answer in answers)
                assert results[0] == "delivered", results
                assert results[1] in {"gone", "not_waiting_yet"}, results
                assert sum(len(answer.get("woken", [])) for _, answer in answers) == 1

    run(body())


def test_other_clients_signal_as_before(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn, WAITS) as r:
            desk = await _ready(r)
            run_id = await r.start("asking")
            await desk.work()
            none = await _send(r, None, "q-other", azp=relay_routes.STUDIO)
            assert none == (200, {"workflow": "asking", "signal": SIGNAL, "woken": []})
            sent = await _send(
                r, None, desk.last, azp=relay_routes.STUDIO, payload={"a": 1}, sub="u-2"
            )
            assert sent == (200, {"workflow": "asking", "signal": SIGNAL, "woken": [run_id]})

    run(body())


def test_a_paused_run_waits_again_and_a_switched_off_workflow_ends_its_runs(
    dsn: str,  # noqa: F811
) -> None:
    async def body() -> None:
        async with api_rig(dsn, WAITS) as r:
            desk = await _ready(r)
            run_id = await r.start("asking")
            await desk.work()
            layer = r.env.layer

            async def not_yet_then_waiting() -> None:
                assert (await layer.run(run_id)).state == "paused"
                assert (await _send(r, run_id, desk.last))[1]["code"] == NOT_YET

            await layer.restrict_run(run_id, True, actor="t", reason="t")
            await not_yet_then_waiting()
            await layer.restrict_run(run_id, False, actor="t", reason="t")
            await desk.work()
            await layer.set_kill_switch("global", True, "t", "t")
            await not_yet_then_waiting()
            await layer.set_kill_switch("global", False, "t", "t")
            await desk.work()

            await r.env.sql("UPDATE flow_api.deployments SET state = 'superseded'")
            assert await r.api.deployments.active("asking") is None
            assert await _send(r, run_id, desk.last, sub="u-2") == _gone()
            assert await _send(r, 10**15, desk.last) == _gone()
            desk.answers[desk.last] = "M-02"
            assert (await _send(r, run_id, desk.last))[1]["result"] == "delivered"
            await desk.work()
            assert (await layer.run(run_id)).state == "succeeded"

    run(body())


def test_a_404_is_not_kept_under_the_key(dsn: str) -> None:  # noqa: F811
    """A workflow that is switched off or that the person cannot see for a
    moment: the same key delivers once it is back."""

    async def body() -> None:
        async with api_rig(dsn, WAITS) as r:
            desk = await _ready(r)
            run_id = await r.start("asking")
            await desk.work()
            url = f"{PREFIX}/workflows/asking/signals"
            sent = {"signal": SIGNAL, "correlation": desk.last, "run_id": run_id}
            key = str(uuid.uuid4())
            hidden = auth("flow-user", groups=(), azp=MESSENGER, key=key)
            for _ in range(2):
                answer = await r.http.post(url, json=sent, headers=hidden)
                assert (answer.status_code, answer.json()["code"]) == (404, "FLOW-API-NOT-FOUND")
            status, delivered = await _send(r, run_id, desk.last, key=key)
            assert (status, delivered["result"]) == (200, "delivered")

            # Without run_id a switched-off workflow answers 404, as before.
            await desk.work()
            key = str(uuid.uuid4())
            switch = "UPDATE flow_api.deployments SET state = $1 WHERE workflow = 'asking'"
            await r.env.pool.execute(switch, "superseded")
            for _ in range(2):
                status, off = await _send(r, None, desk.last, key=key, azp=None)
                assert (status, off["code"]) == (404, "FLOW-API-NOT-FOUND")
            await r.env.pool.execute(switch, "active")
            status, back = await _send(r, None, desk.last, key=key, azp=None)
            assert (status, back["woken"]) == (200, [run_id])

    run(body())


def test_a_revoked_person_has_no_run_left_to_wake(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn, WAITS) as r:
            desk = await _ready(r)
            run_id = await r.start("asking")
            await desk.work()
            await r.env.layer.revoke_identity("P-u-1")
            assert await _send(r, run_id, desk.last) == _gone()

    run(body())


def test_the_old_id_reaches_the_run_that_continues_it(dsn: str) -> None:  # noqa: F811
    """The wait of the second round lapses, the person continues the run: the
    question stays, each round has a key of its own and the provider sees the
    first run of the chain."""

    async def body() -> None:
        async with api_rig(dsn, WAITS) as r:
            desk = await _ready(r)
            first = await r.start("asking")
            await desk.work()
            assert (await _send(r, first, desk.last))[1]["result"] == "delivered"
            await desk.work()
            lapsed = desk.last
            runs = [first]
            for _ in range(2):
                await r.env.make_due(runs[-1])
                await r.env.layer.wake_due()
                assert (await r.env.layer.run(runs[-1])).state == "failed"
                assert await _send(r, first, lapsed) == _gone()
                again = await r.http.post(
                    f"{PREFIX}/runs/{runs[-1]}/retry",
                    json={"from": "failed_step"},
                    headers=auth("flow-user", key=str(uuid.uuid4())),
                )
                assert again.status_code == 201, again.text  # noqa: PLR2004
                runs.append(again.json()["run_id"])
                await desk.work()
            assert desk.last == lapsed  # not asked again
            assert await _send(r, first, lapsed, sub="u-2") == _gone()
            # Waking without an answer: the next round asks anew.
            status, answer = await _send(r, first, lapsed)
            assert (status, answer["woken"]) == (200, [runs[-1]])
            await desk.work()
            assert list(desk.questions) == [f"{first}:rounds[{n}]/ask:0" for n in range(3)]
            assert set(desk.first_runs) == {first}
            desk.answers[desk.last] = "M-02"
            assert (await _send(r, runs[1], desk.last))[1]["woken"] == [runs[-1]]
            await desk.work()
            assert (await r.env.layer.run(runs[-1])).state == "succeeded"

    run(body())
