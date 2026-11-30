"""Validation of plans handed to the execution layer (AR-05, AR-13, AR-49, AR-22)."""

from __future__ import annotations

import datetime as dt
from typing import Any

import pytest

from papaia_flow_engine.interface import Claim, RunPlan, StepPlan, check_scope

DIGEST = "sha256:" + "a" * 64


def test_calendar_due_time_round_trips_and_stays_out_of_old_plans() -> None:
    # ADR 0077; AR-28: a plan without a calendar wait has no new key.
    timer = StepPlan("pause", wait="timer", calendar=True)
    assert StepPlan.from_json(timer.to_json()) == timer
    assert "calendar" not in StepPlan("pause", wait="timer", wait_seconds=1.0).to_json()
    with pytest.raises(ValueError, match="calendar"):
        StepPlan("pause", wait="timer")
    with pytest.raises(ValueError, match="calendar"):
        StepPlan("x", calendar=True)
    with pytest.raises(ValueError, match="calendar"):
        StepPlan("pause", wait="timer", wait_seconds=1.0, calendar=True)


@pytest.mark.parametrize(
    "kw",
    [
        {"repeatability": "sometimes"},
        {"wait": "forever"},
        {"wait": "timer"},
        {"max_attempts": 0},
        {"timeout_s": 901},
        {"timeout_s": 0},
    ],
)
def test_invalid_steps(kw: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        StepPlan("a", **kw)


def test_default_step_is_at_most_once_and_limited_to_five_minutes() -> None:
    step = StepPlan("a")
    assert (step.repeatability, step.timeout_s) == ("at_most_once", 300.0)
    assert StepPlan.from_json(step.to_json()) == step


def test_run_needs_workflow_and_folder() -> None:
    with pytest.raises(ValueError):
        RunPlan("", "f", DIGEST, (StepPlan("a"),))


@pytest.mark.parametrize(
    "scope", ["global", "platform", "folder:x", "workflow:y", "provider:z", "capability:c"]
)
def test_kill_switch_scopes(scope: str) -> None:
    assert check_scope(scope) == scope


@pytest.mark.parametrize("scope", ["", "tenant:x", "folder:", "platform:x", "platforms"])
def test_invalid_kill_switch_scopes(scope: str) -> None:
    with pytest.raises(ValueError):
        check_scope(scope)


def test_step_carries_type_config_and_failure_handling_for_the_interpreter() -> None:
    step = StepPlan(
        "each[2]/send",
        type="notify@1",
        config={"text": "hi"},
        on_failure="continue",
        idempotency_key="order-7",
        backoff="fixed",
        backoff_initial_s=2.0,
        backoff_max_s=10.0,
        provider="mail",
        capability="notify",
    )
    assert StepPlan.from_json(step.to_json()) == step


@pytest.mark.parametrize(
    "kw",
    [
        {"on_failure": "ignore"},
        {"backoff": "linear"},
        {"backoff_initial_s": 0},
        {"backoff_initial_s": 5.0, "backoff_max_s": 1.0},
    ],
)
def test_invalid_interpreter_fields(kw: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        StepPlan("a", **kw)


def test_old_step_rows_without_the_new_fields_still_load() -> None:
    row = {
        "id": "a",
        "repeatability": "safe",
        "wait": None,
        "wait_seconds": None,
        "compensation": False,
        "max_attempts": 3,
        "timeout_s": 300.0,
        "provider": None,
        "capability": None,
    }
    assert StepPlan.from_json(row) == StepPlan("a", repeatability="safe")


def test_claim_uses_the_declared_idempotency_key() -> None:
    now = dt.datetime.now(dt.UTC)
    base: dict[str, Any] = {
        "run_id": 7,
        "idx": 0,
        "step_id": "each[1]/send",
        "fence": 1,
        "attempt": 1,
        "repeatability": "at_most_once",
        "worker": "w",
        "lease_until": now,
        "deadline": now,
    }
    assert Claim(**base).idempotency_key == "7:each[1]/send:0"
    declared = Claim(**base, plan=StepPlan("each[1]/send", idempotency_key="order-7"))
    assert declared.idempotency_key == "order-7"
