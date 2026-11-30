"""Run state machine (spec 1.3) as an executable model (AR-26).

`ALLOWED` is used by flow-control to validate every transition it writes and
by the model test (tests/test_model.py), which drives random event sequences
through `ModelEngine` and checks the invariants.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field

TERMINAL = frozenset({"succeeded", "failed", "cancelled", "timed_out"})

# queued -> running <-> waiting; running -> needs_review -> running|succeeded|cancelled;
# running -> succeeded|failed|cancelled|timed_out. Re-queueing a repeatable step
# after a lost lease is running -> queued.
ALLOWED: frozenset[tuple[str | None, str]] = frozenset(
    {
        (None, "queued"),
        (None, "waiting"),
        ("queued", "running"),
        ("waiting", "running"),
        ("running", "waiting"),
        ("running", "queued"),
        ("running", "needs_review"),
        ("running", "succeeded"),
        ("running", "failed"),
        ("running", "cancelled"),
        ("running", "timed_out"),
        ("needs_review", "running"),
        ("needs_review", "succeeded"),
        ("needs_review", "cancelled"),
        ("queued", "cancelled"),
        ("waiting", "cancelled"),
    }
)


def check(src: str | None, dst: str) -> None:
    if (src, dst) not in ALLOWED:
        raise ValueError(f"illegal transition {src} -> {dst}")


@dataclass
class Step:
    repeat: str  # safe | idempotent | at_most_once
    wait_after: bool = False


@dataclass
class ModelRun:
    steps: list[Step]
    state: str = "queued"
    idx: int = 0
    fence: int = 0
    lease_ok: bool = False
    marks: set[int] = field(default_factory=set)
    effects: dict[int, int] = field(default_factory=dict)  # step -> executions with effect
    done_steps: set[int] = field(default_factory=set)
    history: list[str] = field(default_factory=list)


class ModelEngine:
    """Single-run model of flow-control decisions under faults."""

    def __init__(self, run: ModelRun) -> None:
        self.run = run
        self.next_fence = 1
        self.killed = False
        self.inflight: list[tuple[int, int]] = []  # (fence, step) a worker still holds
        self.executed: set[int] = set()  # fences whose worker already performed the effect
        self.started: set[int] = set()  # fences with an attempt marker

    def _go(self, dst: str) -> None:
        check(self.run.state, dst)
        if self.run.state in TERMINAL:
            raise AssertionError("end state changed")
        self.run.history.append(f"{self.run.state}->{dst}")
        self.run.state = dst

    # --- events -----------------------------------------------------------
    def claim(self) -> None:
        r = self.run
        if self.killed or r.state not in ("queued", "waiting"):
            return
        step = r.steps[r.idx]
        if step.repeat == "at_most_once" and r.idx in r.marks:
            self._go("running")
            self._go("needs_review")
            return
        self._go("running")
        r.fence = self.next_fence
        self.next_fence += 1
        r.lease_ok = True
        self.inflight.append((r.fence, r.idx))

    def start(self) -> None:
        """Worker announces the call of the task it holds; marker only with a valid lease."""
        r = self.run
        if not self.inflight:
            return
        fence, idx = self.inflight[0]
        if r.state == "running" and fence == r.fence and r.lease_ok:
            self.started.add(fence)
            r.marks.add(idx)

    def worker_executes(self) -> None:
        """A worker holding a task performs the side effect (maybe after its lease)."""
        if not self.inflight:
            return
        fence, idx = self.inflight[0]
        if fence in self.executed:
            return  # a worker performs each assigned task once
        if self.run.steps[idx].repeat == "at_most_once" and fence not in self.started:
            return  # workers call at_most_once targets only after the marker
        self.executed.add(fence)
        self.run.effects[idx] = self.run.effects.get(idx, 0) + 1

    def complete(self) -> None:
        r = self.run
        if not self.inflight:
            return
        fence, idx = self.inflight.pop(0)
        if r.state != "running" or fence != r.fence or not r.lease_ok:
            return  # fenced: result rejected
        if idx in r.done_steps:
            raise AssertionError("step ran again after success")
        r.done_steps.add(idx)
        r.idx += 1
        r.lease_ok = False
        if r.idx >= len(r.steps):
            self._go("succeeded")
        elif r.steps[idx].wait_after:
            self._go("waiting")
        else:
            self._go("queued")

    def worker_crash(self) -> None:
        self.inflight.clear()

    def lease_expiry(self) -> None:
        r = self.run
        if r.state != "running" or not r.lease_ok:
            return
        r.lease_ok = False
        if r.steps[r.idx].repeat == "at_most_once" and r.fence in self.started:
            self._go("needs_review")
        else:
            self._go("queued")

    def control_failover(self) -> None:
        # New leader extends running leases once; nothing else changes.
        if self.run.state == "running" and self.inflight:
            self.run.lease_ok = True

    def kill_switch(self) -> None:
        self.killed = True
        if self.run.state in ("queued", "waiting"):
            self._go("cancelled")

    def cancel(self) -> None:
        if self.run.state in ("queued", "waiting", "running", "needs_review"):
            self._go("cancelled")
            self.inflight.clear()

    def review_decision(self, ok: bool) -> None:
        if self.run.state == "needs_review":
            self._go("succeeded" if ok else "cancelled")


EVENTS = [
    "claim", "claim", "claim", "start", "worker_executes", "complete", "complete",
    "worker_crash", "lease_expiry", "control_failover", "kill_switch", "cancel",
    "review_ok", "review_no", "signal",
]


def run_sequence(rng: random.Random, max_events: int = 50) -> ModelRun:
    steps = [
        Step(rng.choice(["safe", "idempotent", "at_most_once"]), wait_after=rng.random() < 0.3)
        for _ in range(rng.randint(1, 4))
    ]
    run = ModelRun(steps=steps, state=rng.choice(["queued", "waiting"]))
    eng = ModelEngine(run)
    for _ in range(rng.randint(1, max_events)):
        ev = rng.choice(EVENTS)
        if ev == "review_ok":
            eng.review_decision(True)
        elif ev == "review_no":
            eng.review_decision(False)
        elif ev == "signal":
            if run.state == "waiting":
                eng.claim()
        else:
            getattr(eng, ev)()
    # Invariants.
    assert run.state in {"queued", "waiting", "running", "needs_review"} | TERMINAL
    for idx, step in enumerate(run.steps):
        if step.repeat == "at_most_once":
            assert run.effects.get(idx, 0) <= 1, (idx, run.history)
    return run
