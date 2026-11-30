"""Seeded exploration of the model (AR-26).

Each sequence draws 1 to 4 steps and up to ``max_events`` events; four of five
events are drawn from the events that apply in the current state, one from
all events. Replaying the sequence, the invariants of :meth:`Model.violations`
are checked after every event and a final run must not change any more. At the
end of a sequence a fixed driver must bring the run to a final state (no dead
end).

A counterexample is shrunk by removing events while the violation persists
and returned as a replayable case for ``regressions.json``.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from typing import Any

from papaia_flow_model.model import REPEATABILITY, WAITS, Model, StepSpec
from papaia_flow_model.states import RunState

EVENT_KINDS = Model.EVENTS

# Order in which the driver resolves a run at the end of a sequence.
_DRIVER = (
    "control_up",
    "kill_off",
    "reauth",
    "continue_held",
    "review_occurred",
    "review_not_occurred",
    "compensate_ok",
    "report",
    "call_ok",
    "mark",
    "claim",
    "approve",
    "signal",
    "timer",
    "lease_expiry",
)
_DRIVER_LIMIT = 500

# Events that end a run or block it are drawn less often, so that sequences
# get deep enough to reach retries, reviews and compensation.
_RARE = frozenset(
    {"cancel", "wait_timeout", "run_timeout", "review_cancel", "call_error_permanent"}
)
# The events of a step attempt are drawn more often, so that runs get past
# their first step; compensation needs a finished step before a failure.
_PROGRESS = frozenset({"claim", "mark", "call_ok", "report"})
_WEIGHT_RARE = 1
_WEIGHT = 8
_WEIGHT_PROGRESS = 24


def _weight(kind: str) -> int:
    if kind in _RARE:
        return _WEIGHT_RARE
    return _WEIGHT_PROGRESS if kind in _PROGRESS else _WEIGHT


def _pick(rng: random.Random, kinds: list[str] | tuple[str, ...]) -> str:
    weights = [_weight(k) for k in kinds]
    return rng.choices(kinds, weights=weights, k=1)[0]


@dataclass
class ExploreResult:
    seed: int
    sequences: int = 0
    events_applied: int = 0
    event_kinds_applied: set[str] = field(default_factory=set)
    states_reached: set[RunState] = field(default_factory=set)
    counterexample: dict[str, Any] | None = None


def _check(specs: list[StepSpec], events: list[str]) -> tuple[list[str], Model]:
    model = Model(specs)
    for kind in events:
        final_before = model.final
        journal_before = len(model.journal)
        model.apply(kind)
        violations = model.violations()
        if final_before and len(model.journal) != journal_before:
            violations.append("a final run changed")
        if violations:
            return violations, model
    for _ in range(_DRIVER_LIMIT):
        if model.final:
            return [], model
        driven = next((k for k in _DRIVER if model.apply(k)), None)
        if driven is None:
            return [f"dead end in state {model.state}"], model
        violations = model.violations()
        if violations:
            return violations, model
    return [f"no final state after {_DRIVER_LIMIT} driver events"], model


def replay(steps: list[dict[str, Any]], events: list[str]) -> list[str]:
    """Violations of a fixed case (empty list: the case holds)."""
    return _check([StepSpec.from_dict(s) for s in steps], events)[0]


def _shrink(specs: list[StepSpec], events: list[str]) -> list[str]:
    current = list(events)
    changed = True
    while changed:
        changed = False
        for index in range(len(current)):
            candidate = current[:index] + current[index + 1 :]
            if _check(specs, candidate)[0]:
                current = candidate
                changed = True
                break
    return current


def _steps(rng: random.Random) -> list[StepSpec]:
    out = []
    for index in range(rng.randint(1, 4)):
        wait = rng.choice(WAITS) if rng.random() < 0.25 else None  # noqa: PLR2004
        out.append(
            StepSpec(
                id=f"s{index}",
                repeatability=rng.choice(REPEATABILITY),
                wait=wait,
                compensation=wait is None and rng.random() < 0.3,  # noqa: PLR2004
                max_attempts=rng.randint(1, 3),
            )
        )
    return out


DRIVER = _DRIVER


def generate(seed: int, number: int, max_events: int = 50) -> tuple[list[StepSpec], list[str]]:
    """Steps and drawn events of sequence ``number``, as :func:`explore` draws them.

    Used by the conformance test of the execution layer (WP4) to replay the
    same sequences against the database.
    """
    rng = random.Random(f"{seed}:{number}")  # noqa: S311 - test data, not security
    specs = _steps(rng)
    model = Model(specs)
    events: list[str] = []
    for _ in range(rng.randint(1, max_events)):
        enabled = model.enabled()
        from_enabled = enabled and rng.random() < 0.8  # noqa: PLR2004
        kind = _pick(rng, enabled if from_enabled else EVENT_KINDS)
        events.append(kind)
        model.apply(kind)
    return specs, events


def explore(seed: int, sequences: int, max_events: int = 50) -> ExploreResult:
    result = ExploreResult(seed=seed)
    for number in range(sequences):
        specs, events = generate(seed, number, max_events)
        model = Model(specs)
        result.states_reached.add(model.state)
        for kind in events:
            if model.apply(kind):
                result.events_applied += 1
                result.event_kinds_applied.add(kind)
        violations, end = _check(specs, events)
        result.states_reached.update(e.target for e in end.journal)
        result.sequences += 1
        if violations:
            shrunk = _shrink(specs, events)
            result.counterexample = {
                "note": f"seed {seed}, sequence {number}",
                "steps": [s.to_dict() for s in specs],
                "events": shrunk,
                "violations": _check(specs, shrunk)[0],
            }
            return result
    return result
