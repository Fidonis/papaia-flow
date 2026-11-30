"""Property test of the executable model (AR-26).

At least 10,000 sequences per CI run, up to 50 events each, from crash, lease
expiry, signal, cancel, kill switch and outage of flow-control; the start seed
is printed. Every counterexample becomes a fixed case in regressions.json.
"""

from __future__ import annotations

import json
import os
import random
from pathlib import Path

import pytest

from papaia_flow_model import model as model_module
from papaia_flow_model.explore import EVENT_KINDS, explore, replay

REGRESSIONS = Path(__file__).with_name("regressions.json")
SEQUENCES = int(os.environ.get("FLOW_MODEL_SEQUENCES", "10000"))


def test_explore(capsys: pytest.CaptureFixture[str]) -> None:
    seed = int(os.environ.get("FLOW_MODEL_SEED", random.SystemRandom().randrange(2**32)))
    with capsys.disabled():
        print(f"\nflow-model: seed={seed} sequences={SEQUENCES}")
    result = explore(seed=seed, sequences=SEQUENCES, max_events=50)
    assert result.counterexample is None, json.dumps(result.counterexample, indent=2)
    assert result.sequences == SEQUENCES
    # The generator reaches every kind of event and every state of part 1.3.
    assert result.event_kinds_applied == set(EVENT_KINDS)
    assert len(result.states_reached) == 13
    assert SEQUENCES < 10_000 or result.events_applied > SEQUENCES * 5


def test_regressions_replay() -> None:
    cases = json.loads(REGRESSIONS.read_text(encoding="utf-8"))
    assert cases
    for case in cases:
        violations = replay(case["steps"], case["events"])
        assert violations == [], case["note"]


def test_replay_reports_violations_of_a_broken_rule(monkeypatch: pytest.MonkeyPatch) -> None:
    # Break the attempt-mark rule: an unclear at_most_once step is retried.
    monkeypatch.setattr(model_module, "REVIEW_ON_UNCLEAR", False)
    steps = [{"id": "a", "repeatability": "at_most_once"}]
    events = [
        "claim",
        "mark",
        "call_ok",
        "worker_crash",
        "lease_expiry",
        "claim",
        "mark",
        "call_ok",
    ]
    assert any("at_most_once" in v for v in replay(steps, events))


def test_explore_finds_a_broken_rule(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(model_module, "REVIEW_ON_UNCLEAR", False)
    result = explore(seed=7, sequences=2000, max_events=50)
    assert result.counterexample is not None
    assert result.counterexample["violations"]
    # The counterexample is shrunk and replays to the same violation.
    assert replay(result.counterexample["steps"], result.counterexample["events"])
