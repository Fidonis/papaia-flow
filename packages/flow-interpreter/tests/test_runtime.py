"""Definitions run end to end on the execution layer (WP5 acceptance).

A2 compensation in reverse order, ``wait_signal`` correlation (FA-35), one
runtime test per step and workflow attribute (FA-04), approval output.
Needs ``FLOW_TEST_DSN`` (``make test-db``).
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass

import pytest
from engine_support import Env, dsn, engine, run  # noqa: F401 - fixture
from interpreter_support import definition

from papaia_flow_engine.interface import ConcurrencyLimitError
from papaia_flow_engine.retry import NOT_SENT_MAX, Outcome
from papaia_flow_interpreter.evaluator import Evaluator
from papaia_flow_interpreter.executors import (
    Call,
    Compensator,
    Executors,
    Recorder,
    Result,
    Worker,
    drive,
)
from papaia_flow_interpreter.planner import Interpreter


@pytest.fixture(scope="module")
def evaluator() -> Iterator[Evaluator]:
    ev = Evaluator()
    try:
        yield ev
    finally:
        ev.close()


@dataclass
class Rig:
    env: Env
    interp: Interpreter
    recorder: Recorder
    executors: Executors
    worker: Worker
    compensator: Compensator

    async def start(self, text: str, event: object = None) -> int:
        workflow = self.interp.load(text)
        return await self.env.layer.start(
            self.interp.run_start(workflow, event or {"id": "e-1", "data": {}}, trigger="manual")
        )

    async def drive(self) -> None:
        await drive(self.env.layer, self.worker, self.compensator)

    async def state(self, run_id: int) -> str:
        return (await self.env.layer.run(run_id)).state


@asynccontextmanager
async def rig(dsn: str, evaluator: Evaluator) -> AsyncIterator[Rig]:  # noqa: F811
    interp = Interpreter(evaluator)
    recorder = Recorder()
    executors = Executors(recorder)
    async with engine(dsn, planner=interp) as env:
        yield Rig(
            env,
            interp,
            recorder,
            executors,
            Worker(env.layer, interp, executors),
            Compensator(env.layer, interp, executors),
        )


A2 = definition(
    """
- id: reserve
  type: erp/reserve@1
  connection: erp-main
  input: {order: "${trigger.data.order}"}
  compensate:
    - id: release
      type: erp/release@1
      connection: erp-main
      input: {ref: "${steps.reserve.output.ref}"}
- id: charge
  type: pay/charge@1
  connection: psp
  input: {amount: "${trigger.data.amount}"}
  compensate:
    - id: refund
      type: pay/refund@1
      connection: psp
      input: {charge: "${steps.charge.output.id}"}
- {id: ship, type: erp/ship@1, connection: erp-main}
""",
    name="a2-order",
)


def test_a2_compensates_in_reverse_order_after_a_failure_in_step_3(
    dsn: str,  # noqa: F811
    evaluator: Evaluator,
) -> None:
    # AR-17 / A2.
    async def body() -> None:
        async with rig(dsn, evaluator) as r:
            r.recorder.script("reserve", Result(Outcome.OK, {"ref": "R-1"}))
            r.recorder.script("charge", Result(Outcome.OK, {"id": "C-1"}))
            r.recorder.script("ship", Result(Outcome.PERMANENT, {"message": "no stock"}))
            run_id = await r.start(A2, {"id": "e-1", "data": {"order": 7, "amount": 42}})
            await r.drive()
            view = await r.env.layer.run(run_id)
            assert view.state == "compensated"
            assert view.compensated == ("charge", "reserve")
            calls = [(c.step_id, c.config.get("input"), c.compensation) for c in r.recorder.calls]
            assert calls == [
                ("reserve", {"order": 7}, False),
                ("charge", {"amount": 42}, False),
                ("ship", None, False),
                ("charge/compensate/refund", {"charge": "C-1"}, True),
                ("reserve/compensate/release", {"ref": "R-1"}, True),
            ]
            journal = [j.target for j in await r.env.layer.journal(run_id)]
            assert journal[-3:] == ["failed", "compensating", "compensated"]

    run(body())


def test_failed_compensation_ends_in_compensation_failed(dsn: str, evaluator: Evaluator) -> None:  # noqa: F811
    async def body() -> None:
        async with rig(dsn, evaluator) as r:
            r.recorder.script("charge", Result(Outcome.OK, {"id": "C-1"}))
            r.recorder.script("ship", Result(Outcome.PERMANENT))
            r.recorder.script("refund", Result(Outcome.PERMANENT))
            run_id = await r.start(A2, {"id": "e-1", "data": {"order": 1, "amount": 1}})
            await r.drive()
            assert await r.state(run_id) == "compensation_failed"

    run(body())


def test_unfinished_at_most_once_compensation_is_not_repeated(
    dsn: str,  # noqa: F811
    evaluator: Evaluator,
) -> None:
    # ADR 0033: a marked compensation call whose worker vanished is not called again.
    async def body() -> None:
        async with rig(dsn, evaluator) as r:
            r.recorder.script("charge", Result(Outcome.OK, {"id": "C-1"}))
            r.recorder.script("ship", Result(Outcome.PERMANENT))
            run_id = await r.start(A2, {"id": "e-1", "data": {"order": 1, "amount": 1}})
            while await r.worker.step():
                pass
            assert await r.state(run_id) == "compensating"
            lost = await r.env.layer.claim_compensation("vanished")
            assert lost is not None
            await r.env.layer.mark_compensation(lost)
            await r.env.expire_compensation_lease(run_id)
            await r.env.layer.reap()
            await r.drive()
            assert await r.state(run_id) == "compensation_failed"
            assert "charge/compensate/refund" not in [c.step_id for c in r.recorder.calls]

    run(body())


def test_compensation_that_cannot_be_rendered_fails(dsn: str, evaluator: Evaluator) -> None:  # noqa: F811
    async def body() -> None:
        async with rig(dsn, evaluator) as r:
            r.recorder.script("charge", Result(Outcome.OK, {}))  # no id for the refund
            r.recorder.script("ship", Result(Outcome.PERMANENT))
            run_id = await r.start(A2, {"id": "e-1", "data": {"order": 1, "amount": 1}})
            await r.drive()
            assert await r.state(run_id) == "compensation_failed"
            assert "charge/compensate/refund" not in [c.step_id for c in r.recorder.calls]

    run(body())


def test_wait_signal_wakes_exactly_the_correlated_run(dsn: str, evaluator: Evaluator) -> None:  # noqa: F811
    # FA-35 / A12.
    text = definition(
        """
    - id: answer
      type: wait_signal@1
      signal: reply
      correlation: "${trigger.data.key}"
      timeout: 1h
    - {id: tell, type: notify@1, to: {roles: [ops]}, text: "reply ${steps.answer.output.text}"}
    """,
        name="wait-reply",
    )

    async def body() -> None:
        async with rig(dsn, evaluator) as r:
            one = await r.start(text, {"id": "e-1", "data": {"key": "k-1"}})
            two = await r.start(text, {"id": "e-2", "data": {"key": "k-2"}})
            await r.drive()
            assert {await r.state(one), await r.state(two)} == {"waiting"}
            assert await r.env.layer.deliver_signal("reply", "k-2", {"text": "yes"}) == [two]
            await r.drive()
            assert (await r.state(one), await r.state(two)) == ("waiting", "succeeded")
            assert [c.config["text"] for c in r.recorder.calls] == ["reply yes"]

    run(body())


def test_approval_output_reaches_later_steps(dsn: str, evaluator: Evaluator) -> None:  # noqa: F811
    text = definition(
        """
    - id: ok
      type: approval@1
      assignees: {roles: [lead]}
      outcomes: [approve, reject]
    - id: book
      type: erp/book@1
      connection: erp-main
      when: "${steps.ok.output.outcome == 'approve'}"
    """,
        name="approve",
    )

    async def body() -> None:
        async with rig(dsn, evaluator) as r:
            run_id = await r.start(text)
            await r.drive()
            await r.env.layer.signal(run_id, "approval", {"outcome": "approve"})
            await r.drive()
            assert await r.state(run_id) == "succeeded"
            assert [c.step_id for c in r.recorder.calls] == ["book"]

    run(body())


def test_retry_attribute(dsn: str, evaluator: Evaluator) -> None:  # noqa: F811
    text = definition(
        """
    - id: fetch
      type: erp/read@1
      connection: erp-main
      idempotency_key: "${trigger.id}"
      retry: {max_attempts: 3, backoff: fixed, initial: 10ms}
    """,
        name="retry",
    )

    async def body() -> None:
        async with rig(dsn, evaluator) as r:
            r.recorder.script("fetch", Result(Outcome.RETRYABLE), Result(Outcome.RETRYABLE))
            run_id = await r.start(text)
            for _ in range(20):
                await r.drive()
                if await r.state(run_id) == "succeeded":
                    break
                await asyncio.sleep(0.02)
            view = await r.env.layer.run(run_id)
            assert (view.state, view.steps[0].attempts) == ("succeeded", 3)
            assert [c.attempt for c in r.recorder.calls] == [1, 2, 3]

    run(body())


def test_timeout_attribute_of_a_step(dsn: str, evaluator: Evaluator) -> None:  # noqa: F811
    # A call that runs past its step timeout has an unknown outcome: review.
    class Slow:
        async def execute(self, call: Call) -> Result:
            await asyncio.sleep(1.0)
            return Result(Outcome.OK)

    text = definition(
        "- {id: book, type: erp/book@1, connection: erp-main, timeout: 200ms}", name="slow"
    )

    async def body() -> None:
        async with rig(dsn, evaluator) as r:
            r.executors.register("erp/book", Slow())
            run_id = await r.start(text)
            await r.drive()
            view = await r.env.layer.run(run_id)
            assert (view.state, view.steps[0].status) == ("needs_review", "unclear")

    run(body())


def test_on_error_attribute(dsn: str, evaluator: Evaluator) -> None:  # noqa: F811
    text = definition(
        """
    - {id: move, type: files/move_file@1, connection: share, on_error: continue}
    - {id: tell, type: notify@1, to: {roles: [ops]}, text: "move: ${steps.move.error.class}"}
    """,
        name="on-error",
    )

    async def body() -> None:
        async with rig(dsn, evaluator) as r:
            r.recorder.script("move", Result(Outcome.FORBIDDEN))
            run_id = await r.start(text)
            await r.drive()
            assert await r.state(run_id) == "succeeded"
            assert r.recorder.calls[-1].config["text"] == "move: forbidden"

    run(body())


def test_try_catch_runtime(dsn: str, evaluator: Evaluator) -> None:  # noqa: F811
    text = definition(
        """
    - id: guard
      type: try@1
      steps: [{id: move, type: files/move_file@1, connection: share}]
      catch:
        - id: report
          type: notify@1
          to: {roles: [ops]}
          text: "failed ${steps.move.error.class}"
    """,
        name="guarded",
    )

    async def body() -> None:
        async with rig(dsn, evaluator) as r:
            r.recorder.script("move", Result(Outcome.NOT_FOUND))
            run_id = await r.start(text)
            await r.drive()
            view = await r.env.layer.run(run_id)
            assert view.state == "succeeded"
            assert [(s.id, s.status) for s in view.steps] == [
                ("guard/move", "failed"),
                ("guard/catch/report", "succeeded"),
            ]

    run(body())


@pytest.mark.parametrize("guard", ["try", "on_error"])
def test_a_model_step_without_an_answer_takes_its_error_path(
    dsn: str,  # noqa: F811
    evaluator: Evaluator,
    guard: str,
) -> None:
    # FLO-31-A4: the connection broke off in every attempt; the run goes on
    # instead of waiting for a person.
    ask = "id: ask, type: llm@1, model: m1, prompt: hello, retry: {max_attempts: 2}"
    tell = (
        "id: tell, type: notify@1, to: {roles: [ops]}, text: 'no answer: ${steps.ask.error.class}'"
    )
    text = definition(
        f"- {{id: guard, type: try@1, steps: [{{{ask}}}], catch: [{{{tell}}}]}}"
        if guard == "try"
        else f"- {{{ask}, on_error: continue}}\n- {{{tell}}}",
        name="ask",
    )

    async def body() -> None:
        async with rig(dsn, evaluator) as r:
            r.recorder.script(
                "ask", Result(Outcome.UNKNOWN_OUTCOME), Result(Outcome.UNKNOWN_OUTCOME)
            )
            run_id = await r.start(text)
            await r.drive()
            view = await r.env.layer.run(run_id)
            assert (view.state, view.steps[0].status, view.steps[0].attempts) == (
                "succeeded",
                "failed",
                2,
            )
            assert r.recorder.calls[-1].config["text"] == "no answer: unknown_outcome"

    run(body())


def test_an_unclear_write_with_a_key_is_held_inside_try(dsn: str, evaluator: Evaluator) -> None:  # noqa: F811
    text = definition(
        """
    - id: guard
      type: try@1
      steps:
        - {id: book, type: erp/book@1, connection: erp-main, idempotency_key: "${trigger.id}",
           retry: {max_attempts: 1}}
      catch:
        - {id: tell, type: notify@1, to: {roles: [ops]}, text: "not booked"}
    """,
        name="book",
    )

    async def body() -> None:
        async with rig(dsn, evaluator) as r:
            r.recorder.script("book", Result(Outcome.UNKNOWN_OUTCOME))
            run_id = await r.start(text)
            await r.drive()
            view = await r.env.layer.run(run_id)
            assert (view.state, view.held) == ("paused", True)
            assert [c.step_id for c in r.recorder.calls] == ["guard/book"]

    run(body())


def test_a_target_that_is_away_takes_the_error_path(dsn: str, evaluator: Evaluator) -> None:  # noqa: F811
    text = definition(
        """
    - id: guard
      type: try@1
      steps: [{id: store, type: files/write_file@1, connection: share}]
      catch:
        - {id: tell, type: notify@1, to: {roles: [ops]}, text: "away: ${steps.store.error.class}"}
    """,
        name="away",
    )

    async def body() -> None:
        async with rig(dsn, evaluator) as r:
            r.recorder.script("store", *[Result(Outcome.NOT_SENT)] * NOT_SENT_MAX)
            run_id = await r.start(text)
            for _ in range(NOT_SENT_MAX):
                await r.env.make_due(run_id)
                await r.drive()
            assert await r.state(run_id) == "succeeded"
            assert r.recorder.calls[-1].config["text"] == "away: not_sent"

    run(body())


def test_idempotency_key_attribute(dsn: str, evaluator: Evaluator) -> None:  # noqa: F811
    text = definition(
        """
    - id: each
      type: for@1
      items: "${trigger.data.list}"
      steps:
        - id: send
          type: erp/send@1
          connection: erp-main
          idempotency_key: "${trigger.id}-${item}"
        - {id: note, type: notify@1, to: {roles: [ops]}, text: "${item}"}
    """,
        name="keys",
    )

    async def body() -> None:
        async with rig(dsn, evaluator) as r:
            run_id = await r.start(text, {"id": "e-9", "data": {"list": ["a", "b"]}})
            await r.drive()
            assert await r.state(run_id) == "succeeded"
            keys = [(c.step_id, c.idempotency_key) for c in r.recorder.calls]
            assert keys == [
                ("each[0]/send", "e-9-a"),
                ("each[0]/note", f"{run_id}:each[0]/note:0"),
                ("each[1]/send", "e-9-b"),
                ("each[1]/note", f"{run_id}:each[1]/note:0"),
            ]

    run(body())


def test_workflow_timeout_attribute(dsn: str, evaluator: Evaluator) -> None:  # noqa: F811
    text = definition(
        "- {id: answer, type: wait_signal@1, signal: reply, correlation: x}",
        spec="timeout: 300ms",
        name="short",
    )

    async def body() -> None:
        async with rig(dsn, evaluator) as r:
            run_id = await r.start(text)
            await r.drive()
            assert await r.state(run_id) == "waiting"
            await asyncio.sleep(0.4)
            await r.drive()
            assert await r.state(run_id) == "timed_out"

    run(body())


def test_concurrency_attribute(dsn: str, evaluator: Evaluator) -> None:  # noqa: F811
    text = definition(
        "- {id: answer, type: wait_signal@1, signal: reply, correlation: x}",
        spec='concurrency: {key: "${trigger.data.thread}", max: 1, on_conflict: reject}',
        name="single",
    )

    async def body() -> None:
        async with rig(dsn, evaluator) as r:
            await r.start(text, {"data": {"thread": "t-1"}})
            with pytest.raises(ConcurrencyLimitError):
                await r.start(text, {"data": {"thread": "t-1"}})
            await r.start(text, {"data": {"thread": "t-2"}})

    run(body())


def test_data_class_and_run_as_reach_the_call(dsn: str, evaluator: Evaluator) -> None:  # noqa: F811
    text = definition("- {id: book, type: erp/book@1, connection: erp-main}", name="ident")

    async def body() -> None:
        async with rig(dsn, evaluator) as r:
            await r.start(text)
            await r.drive()
            (call,) = r.recorder.calls
            assert (call.data_class, call.run_as) == (
                "internal",
                {"mode": "service", "identity": "svc-flow-ops"},
            )

    run(body())


def test_an_unanswered_approval_goes_to_catch(dsn: str, evaluator: Evaluator) -> None:  # noqa: F811
    """Spec change 36 (ADR 0107): the due time of an approval fails the step
    with class timeout, so ``try`` can escalate."""
    text = definition(
        """
    - id: guard
      type: try@1
      steps:
        - id: ok
          type: approval@1
          assignees: {roles: [lead]}
          outcomes: [approve, reject]
          due: 1h
      catch:
        - id: escalate
          type: notify@1
          to: {roles: [deputy]}
          text: "no answer: ${steps.ok.error.class}"
    """,
        name="escalated",
    )

    async def body() -> None:
        async with rig(dsn, evaluator) as r:
            run_id = await r.start(text)
            await r.drive()
            assert await r.state(run_id) == "waiting"
            await r.env.make_due(run_id)
            await r.env.layer.wake_due()
            await r.drive()
            view = await r.env.layer.run(run_id)
            assert view.state == "succeeded"
            assert [(s.id, s.status) for s in view.steps] == [
                ("guard/ok", "failed"),
                ("guard/catch/escalate", "succeeded"),
            ]
            assert [c.config["text"] for c in r.recorder.calls] == ["no answer: timeout"]

    run(body())


def test_an_unanswered_approval_compensates_what_ran_before(
    dsn: str,  # noqa: F811
    evaluator: Evaluator,
) -> None:
    text = definition(
        """
    - id: reserve
      type: erp/reserve@1
      connection: erp-main
      compensate:
        - {id: release, type: erp/release@1, connection: erp-main}
    - {id: ok, type: approval@1, assignees: {roles: [lead]}, outcomes: [approve, reject], due: 1h}
    - {id: ship, type: erp/ship@1, connection: erp-main}
    """,
        name="reserved",
    )

    async def body() -> None:
        async with rig(dsn, evaluator) as r:
            run_id = await r.start(text)
            await r.drive()
            assert await r.state(run_id) == "waiting"
            await r.env.make_due(run_id)
            await r.env.layer.wake_due()
            await r.drive()
            assert await r.state(run_id) == "compensated"
            assert [c.step_id for c in r.recorder.calls] == [
                "reserve",
                "reserve/compensate/release",
            ]

    run(body())
