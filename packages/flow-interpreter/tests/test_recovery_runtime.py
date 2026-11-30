"""Retry from the failed step with the interpreter as planner (AR-30, ADR 0116).

The stand-in of :mod:`papaia_flow_interpreter.executors` records every call;
the property under test: no step that succeeded is called a second time, and
the step that failed is sent again with the idempotency key it had.
Checked against the stand-in, not against a live provider.
"""

from __future__ import annotations

from collections import Counter

import pytest
from engine_support import dsn, run  # noqa: F401 - fixture
from interpreter_support import definition
from test_runtime import evaluator, rig  # noqa: F401 - fixture

from papaia_flow_engine.interface import ResumeRefusedError
from papaia_flow_engine.retry import Outcome
from papaia_flow_interpreter.evaluator import Evaluator
from papaia_flow_interpreter.executors import Result

THREE = definition(
    """
- {id: reserve, type: erp/reserve@1, connection: erp-main}
- id: charge
  type: pay/charge@1
  connection: psp
  input: {ref: "${steps.reserve.output.ref}"}
- id: ship
  type: erp/ship@1
  connection: erp-main
  input: {charge: "${steps.charge.output.id}"}
""",
    name="three",
)


def test_retry_from_the_failed_step_calls_only_that_step_again(
    dsn: str,  # noqa: F811
    evaluator: Evaluator,  # noqa: F811
) -> None:
    async def body() -> None:
        async with rig(dsn, evaluator) as r:
            r.recorder.script("reserve", Result(Outcome.OK, {"ref": "R-1"}))
            r.recorder.script("charge", Result(Outcome.OK, {"id": "C-1"}))
            r.recorder.script("ship", Result(Outcome.PERMANENT, {"message": "no stock"}))
            first = await r.start(THREE)
            await r.drive()
            assert await r.state(first) == "failed"
            second = await r.env.layer.resume(first)
            assert await r.env.layer.resume(first) == second
            await r.drive()
            view = await r.env.layer.run(second)
            assert view.state == "succeeded"
            calls = Counter(c.step_id for c in r.recorder.calls)
            assert calls == {"reserve": 1, "charge": 1, "ship": 2}
            ships = [c for c in r.recorder.calls if c.step_id == "ship"]
            assert ships[0].idempotency_key == ships[1].idempotency_key == f"{first}:ship:0"
            # The step that runs again reads the outputs of the first attempt.
            assert ships[1].config["input"] == {"charge": "C-1"}
            before = {s.id: s.output for s in (await r.env.layer.run(first)).steps}
            after = {s.id: s.output for s in view.steps}
            assert after["reserve"] == before["reserve"] == {"ref": "R-1"}
            assert after["charge"] == before["charge"] == {"id": "C-1"}
            assert await r.env.marks(second) == 1

    run(body())


EACH = definition(
    """
- id: each
  type: for@1
  items: "${trigger.data.list}"
  steps:
    - id: guard
      type: try@1
      steps:
        - id: send
          type: erp/send@1
          connection: erp-main
          input: {item: "${item}"}
      catch:
        - {id: note, type: erp/note@1, connection: erp-main}
- {id: close, type: erp/close@1, connection: erp-main}
""",
    name="each",
)


def test_only_the_failed_items_of_a_loop_run_again(
    dsn: str,  # noqa: F811
    evaluator: Evaluator,  # noqa: F811
) -> None:
    async def body() -> None:
        async with rig(dsn, evaluator) as r:
            for index in (1, 3):
                r.recorder.script(f"each[{index}]/guard/send", Result(Outcome.PERMANENT, None))
            r.recorder.script("close", Result(Outcome.PERMANENT, None))
            event = {"id": "e-1", "data": {"list": ["a", "b", "c", "d", "e"]}}
            first = await r.start(EACH, event)
            await r.drive()
            assert await r.state(first) == "failed"
            assert len(r.recorder.calls) == 5 + 2 + 1
            r.recorder.calls.clear()
            second = await r.env.layer.resume(first)
            await r.drive()
            assert await r.state(second) == "succeeded"
            assert [c.step_id for c in r.recorder.calls] == [
                "each[1]/guard/send",
                "each[3]/guard/send",
                "close",
            ]
            assert [c.config["input"] for c in r.recorder.calls[:2]] == [
                {"item": "b"},
                {"item": "d"},
            ]

    run(body())


ENDS = definition(
    """
- {id: reserve, type: erp/reserve@1, connection: erp-main}
- {id: stop, type: end@1, outcome: failed}
""",
    name="ends",
)


def test_a_run_the_definition_ends_failed_has_nothing_to_run_again(
    dsn: str,  # noqa: F811
    evaluator: Evaluator,  # noqa: F811
) -> None:
    async def body() -> None:
        async with rig(dsn, evaluator) as r:
            first = await r.start(ENDS)
            await r.drive()
            view = await r.env.layer.run(first)
            assert (view.state, view.error_class, view.failed_step) == (
                "failed",
                "ended_failed",
                "stop",
            )
            with pytest.raises(ResumeRefusedError) as caught:
                await r.env.layer.resume(first)
            assert caught.value.reason == "nothing_to_run"
            assert len(r.recorder.calls) == 1

    run(body())


CHOICE = definition(
    """
- id: guard
  type: try@1
  steps:
    - id: answer
      type: wait_signal@1
      signals: [paid, cancelled]
      correlation: "${trigger.data.key}"
      timeout: 1h
    - id: tell
      type: erp/tell@1
      connection: erp-main
      input: {won: "${steps.answer.output.signal}", n: "${steps.answer.output.payload.n}"}
  catch:
    - id: late
      type: erp/late@1
      connection: erp-main
      input: {why: "${steps.answer.error.class}"}
""",
    name="choice",
)


def test_the_first_of_two_signals_wins_and_the_timeout_fails_the_step(
    dsn: str,  # noqa: F811
    evaluator: Evaluator,  # noqa: F811
) -> None:
    async def body() -> None:
        async with rig(dsn, evaluator) as r:
            won = await r.start(CHOICE, {"id": "e-1", "data": {"key": "k-1"}})
            late = await r.start(CHOICE, {"id": "e-2", "data": {"key": "k-2"}})
            await r.drive()
            assert await r.env.layer.deliver_signal("cancelled", "k-1", {"n": 7}) == [won]
            # The other signal of the choice is no longer awaited.
            assert await r.env.layer.deliver_signal("paid", "k-1", {"n": 8}) == []
            await r.env.make_due(late)  # no signal before the timeout (ADR 0107)
            await r.drive()
            assert (await r.state(won), await r.state(late)) == ("succeeded", "succeeded")
            calls = {c.step_id: c.config["input"] for c in r.recorder.calls}
            assert calls == {
                "guard/tell": {"won": "cancelled", "n": 7},
                "guard/catch/late": {"why": "timeout"},
            }

    run(body())
