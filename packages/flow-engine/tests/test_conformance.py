"""Conformance of the execution layer to the executable model (AR-26, WP3).

Sequences drawn by the model are replayed against PostgreSQL. After every
event the run state, the step position, every step status and attempt count,
the journal, the lease and the pending compensations must equal the model.
Where the model refuses an event that the worker or an operator could still
send (claim, attempt mark, report), the database must refuse it as well.

``FLOW_ENGINE_CONFORMANCE_SEQUENCES`` (default 150) and
``FLOW_ENGINE_CONFORMANCE_SEED`` (default: random, always printed) control the
run; the fixed cases of ``papaia-flow-model/tests/regressions.json`` run first.
"""

from __future__ import annotations

import json
import os
import random
from pathlib import Path
from typing import Any

import pytest
from engine_support import DIGEST, Env, dsn, engine, run  # noqa: F401 - fixture

from papaia_flow_engine.interface import (
    Claim,
    ExecutionError,
    FencedError,
    ReviewDecision,
    RunPlan,
    StepPlan,
)
from papaia_flow_engine.retry import Outcome
from papaia_flow_model.explore import DRIVER, generate
from papaia_flow_model.model import Model, StepSpec, Worker

_OPERATOR = ("operator", "decided by test")
REGRESSIONS = Path(__file__).parents[2] / "flow-model" / "tests" / "regressions.json"

_CALLS = {
    "call_ok": Outcome.OK,
    "call_refused": Outcome.NOT_SENT,
    "call_error_retryable": Outcome.RETRYABLE,
    "call_error_permanent": Outcome.PERMANENT,
    "call_ambiguous": Outcome.UNKNOWN_OUTCOME,
    "call_lost": Outcome.UNKNOWN_OUTCOME,
}


def _plan(specs: list[StepSpec]) -> RunPlan:
    return RunPlan(
        workflow="conformance",
        folder="f",
        deployment_digest=DIGEST,
        steps=tuple(
            StepPlan(
                id=s.id,
                repeatability=s.repeatability,
                wait=s.wait,
                wait_seconds=3600.0 if s.wait == "timer" else None,
                compensation=s.compensation,
                max_attempts=s.max_attempts,
            )
            for s in specs
        ),
    )


class Driver:
    """Plays the worker, the operator and the clock against the database."""

    def __init__(self, env: Env, specs: list[StepSpec]) -> None:
        self.env = env
        self.layer = env.layer
        self.model = Model(specs)
        self.specs = specs
        self.run_id = 0
        self.claim: Claim | None = None
        self.outcome: Outcome | None = None
        self.zombie: tuple[Claim, Outcome] | None = None
        self.trace: list[str] = []

    async def start(self) -> None:
        await self.env.sql(
            "TRUNCATE flow_exec.queue, flow_exec.runs, flow_exec.step_states,"
            " flow_exec.attempt_marks, flow_exec.kill_switches, flow_exec.journal,"
            " flow_exec.audit"
        )
        self.run_id = await self.layer.enqueue(_plan(self.specs))
        await self.compare()

    async def event(self, kind: str) -> None:
        self.trace.append(kind)
        model = self.model
        worker_before: Worker = model.worker
        fenced_before = model.fenced_reports
        control_up = model.control_up
        applied = model.apply(kind)
        if not applied:
            if model.fenced_reports > fenced_before:
                await self._zombie_report()
            elif control_up:
                await self._refused(kind)
            return
        old_claim, old_outcome = self.claim, self.outcome
        await self._apply(kind)
        if model.worker is not worker_before and old_claim is not None:
            # The model dropped the worker (report, lease expiry, end of the run).
            if model.zombie is worker_before and old_outcome is not None:
                self.zombie = (old_claim, old_outcome)
            if self.claim is old_claim:
                self.claim, self.outcome = None, None
        await self.compare()

    async def _zombie_report(self) -> None:
        assert self.zombie is not None, self.trace
        claim, outcome = self.zombie
        self.zombie = None
        with pytest.raises(FencedError):
            await self.layer.report(claim, outcome)

    async def _refused(self, kind: str) -> None:
        """The model refuses; a request the outside world could send must fail too."""
        if kind == "claim":
            assert await self.layer.claim("w", 1) == [], self.trace
        elif (
            kind == "mark"
            and self.claim is not None
            and self.model.worker.alive
            and self.model.worker.phase == "claimed"
        ):
            with pytest.raises(ExecutionError):
                await self.layer.mark(self.claim)
        elif (
            kind == "report"
            and self.claim is not None
            and self.outcome is not None
            and self.model.worker.alive
        ):
            with pytest.raises(ExecutionError):
                await self.layer.report(self.claim, self.outcome)

    async def _apply(self, kind: str) -> None:  # noqa: PLR0912 - one branch per event
        layer, run_id = self.layer, self.run_id
        if kind == "claim":
            # The model has no clock: the pause after a refused connection is over.
            await self.env.make_due(run_id)
            claims = await layer.claim("w", 1)
            if self.model.worker.phase == "claimed":
                assert len(claims) == 1, self.trace
                self.claim = claims[0]
            else:
                assert claims == [], self.trace
        elif kind == "mark":
            assert self.claim is not None
            await layer.mark(self.claim)
        elif kind in _CALLS:
            self.outcome = _CALLS[kind]
        elif kind == "report":
            assert self.claim is not None and self.outcome is not None
            await layer.report(self.claim, self.outcome)
        elif kind == "lease_expiry":
            await self.env.expire_lease(run_id)
            assert await layer.reap() == 1, self.trace
        elif kind == "approve":
            await layer.signal(run_id, "approval")
        elif kind == "signal":
            await layer.signal(run_id, "signal")
        elif kind in ("timer", "wait_timeout"):
            # A due timer wakes the run; a due approval or signal fails the step (ADR 0107).
            await self.env.make_due(run_id)
            assert await layer.wake_due() == 1, self.trace
        elif kind == "cancel":
            await layer.cancel(run_id)
        elif kind in ("kill_on", "kill_off"):
            await layer.set_kill_switch("global", kind == "kill_on")
        elif kind == "token_expired":
            await layer.token_expired(run_id)
        elif kind == "reauth":
            await layer.reauthenticated(run_id)
        elif kind == "review_occurred":
            await layer.resolve_review(run_id, ReviewDecision.OCCURRED, *_OPERATOR)
        elif kind == "review_not_occurred":
            await layer.resolve_review(run_id, ReviewDecision.NOT_OCCURRED, *_OPERATOR)
        elif kind == "review_cancel":
            await layer.resolve_review(run_id, ReviewDecision.CANCEL, *_OPERATOR)
        elif kind == "continue_held":
            await layer.continue_held(run_id, *_OPERATOR)
        elif kind == "run_timeout":
            await layer.time_out(run_id)
        elif kind in ("compensate_ok", "compensate_fail"):
            await layer.compensation_result(run_id, kind == "compensate_ok")
        # worker_crash, control_down, control_up: nothing reaches the database.

    async def compare(self) -> None:
        model = self.model
        view = await self.layer.run(self.run_id)
        where = f"after {self.trace}"
        assert view.state == model.state.value, where
        assert view.position == model.position, where
        assert view.finished == model.final, where
        for got, want in zip(view.steps, model.steps, strict=True):
            assert (got.status, got.attempts, got.not_sent) == (
                want.status.value,
                want.attempts,
                want.not_sent,
            ), f"step {want.spec.id} {where}"
        journal = [(r.source, r.target) for r in await self.layer.journal(self.run_id)]
        assert journal[0] == (None, "queued"), where
        assert journal[1:] == [(e.source.value, e.target.value) for e in model.journal], where
        assert view.leased == (model.worker.phase != "none"), where
        assert view.compensation_pending == tuple(model.compensation_pending), where

    async def finish(self) -> None:
        """Bring the run to a final state with the model's fixed driver."""
        for _ in range(500):
            if self.model.final:
                return
            kind = next((k for k in DRIVER if _enabled(self.model, k)), None)
            assert kind is not None, f"dead end {self.trace}"
            await self.event(kind)
        pytest.fail(f"no final state {self.trace}")


def _enabled(model: Model, kind: str) -> bool:
    return kind in model.enabled()


async def _replay(env: Env, specs: list[StepSpec], events: list[str]) -> None:
    driver = Driver(env, specs)
    await driver.start()
    for kind in events:
        await driver.event(kind)
    await driver.finish()


def _cases() -> list[dict[str, Any]]:
    cases: list[dict[str, Any]] = json.loads(REGRESSIONS.read_text(encoding="utf-8"))
    return cases


def test_regression_cases_of_the_model(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn) as env:
            for case in _cases():
                await _replay(env, [StepSpec.from_dict(s) for s in case["steps"]], case["events"])

    run(body())


def test_random_sequences_of_the_model(dsn: str) -> None:  # noqa: F811
    sequences = int(os.environ.get("FLOW_ENGINE_CONFORMANCE_SEQUENCES", "150"))
    seed = int(os.environ.get("FLOW_ENGINE_CONFORMANCE_SEED", str(random.randrange(2**32))))
    print(f"conformance seed {seed}, {sequences} sequences")  # noqa: T201

    async def body() -> None:
        async with engine(dsn) as env:
            for number in range(sequences):
                specs, events = generate(seed, number)
                try:
                    await _replay(env, specs, events)
                except AssertionError as exc:
                    raise AssertionError(
                        f"seed {seed} sequence {number}: {exc}\n"
                        f"steps {[s.to_dict() for s in specs]}"
                    ) from exc

    run(body())
