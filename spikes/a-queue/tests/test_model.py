"""AR-26 model test: random fault sequences through the run state machine.

Count and seed come from the environment so the CI size (10,000) and the
nightly size (1,000,000) use the same code: MODEL_SEQUENCES, MODEL_SEED.
"""

from __future__ import annotations

import os
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from flowspike.model import TERMINAL, run_sequence  # noqa: E402


def test_random_sequences() -> None:
    n = int(os.environ.get("MODEL_SEQUENCES", "10000"))
    seed = int(os.environ.get("MODEL_SEED", "20261115"))
    print(f"model test: {n} sequences, seed {seed}, up to 50 events each")
    rng = random.Random(seed)
    ends: dict[str, int] = {}
    for _ in range(n):
        run = run_sequence(rng)
        ends[run.state] = ends.get(run.state, 0) + 1
    print("end states:", dict(sorted(ends.items())))
    assert sum(ends.values()) == n
    assert set(ends) <= {"queued", "waiting", "running", "needs_review"} | TERMINAL
