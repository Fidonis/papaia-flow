"""Replay cost of long runs with and without the checkpoint (ADR 0030, ADR 0063).

Same run as ``docs/m1/bench/replay.py``; ``--checkpoint`` passes a run key to
``decide`` so the values of control steps are taken from the run's checkpoint.

The interpreter rebuilds the position of a run by walking the definition over
all recorded steps on every decision. This script drives one run of a
``for@1`` over ``--items`` elements (GW-15: up to 10,000) with one effect
step per item whose text uses ``${item}``, records every result as it comes,
and measures the wall time of each ``decide`` call. No database is involved;
the measured cost is the planner and the expression helper only.

Writes JSON to stdout: per-decision samples every ``--every`` decisions and
the total planning time of the run.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import platform
import time
from typing import Any

from papaia_flow_engine.interface import Extend
from papaia_flow_interpreter.evaluator import Evaluator
from papaia_flow_interpreter.planner import Interpreter, Record

STARTED = dt.datetime(2026, 11, 16, 8, 0, tzinfo=dt.UTC)

DEFINITION = """\
apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata: {name: replay-bench, folder: bench}
spec:
  data_class: internal
  run_as: {mode: service, identity: svc-flow-bench}
  triggers:
    - {id: start, type: manual@1}
  steps:
    - id: each
      type: for@1
      items: "${trigger.data.list}"
      steps:
        - id: write
          type: files/write_file@1
          connection: share
          idempotency_key: "${trigger.id}-${item}"
          input: {path: "out/${item}.txt", text: "item ${item}"}
    - {id: done, type: end@1, outcome: succeeded}
"""


def main(args: argparse.Namespace) -> dict[str, Any]:
    evaluator = Evaluator()
    try:
        interp = Interpreter(evaluator)
        workflow = interp.load(DEFINITION)
        event = {"id": "e-1", "data": {"list": [f"i{n}" for n in range(args.items)]}}
        records: dict[str, Record] = {}
        samples: list[dict[str, float]] = []
        total = 0.0
        worst = 0.0
        decisions = 0
        while True:
            t0 = time.perf_counter()
            decision = interp.decide(
                workflow, event, STARTED, records, run=("bench", 1) if args.checkpoint else None
            )
            took = time.perf_counter() - t0
            total += took
            worst = max(worst, took)
            if decisions % args.every == 0:
                samples.append({"history": len(records), "seconds": round(took, 6)})
            decisions += 1
            if not isinstance(decision, Extend):
                break
            for step in decision.steps:
                records[step.id] = Record("succeeded", {"ok": True}, None)
        samples.append({"history": len(records), "seconds": round(took, 6)})
    finally:
        evaluator.close()
    return {
        "measured_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "host": {"machine": platform.machine(), "system": platform.platform()},
        "parameters": vars(args),
        "decisions": decisions,
        "recorded_steps": len(records),
        "total_planning_s": round(total, 3),
        "last_decision_s": samples[-1]["seconds"],
        "worst_decision_s": round(worst, 6),
        "samples": samples,
    }


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--items", type=int, default=10_000)
    ap.add_argument("--every", type=int, default=100)
    ap.add_argument("--checkpoint", action="store_true")
    print(json.dumps(main(ap.parse_args()), indent=2))
