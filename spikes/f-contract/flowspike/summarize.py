"""Condense docs/m0/raw/f/run-*/ into docs/m0/raw/f/summary.json (one line per
measure and run). Usage: uv run --locked python -m flowspike.summarize"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

RAW = Path(__file__).resolve().parents[3] / "docs" / "m0" / "raw" / "f"


def _load(run: Path, name: str) -> dict[str, Any]:
    files = list(run.glob(f"{name}_*.json"))
    return json.loads(files[0].read_text()) if files else {"error": "missing"}


def measures(run: Path) -> dict[str, Any]:
    a, b, c, d = (_load(run, x) for x in "ABCD")
    e, f, g, h = (_load(run, x) for x in "EFGH")
    i, j, ll = _load(run, "I"), _load(run, "J"), _load(run, "L")
    ia = i.get("same_key", {})
    return {
        "exactly_one_after_ingress_kill": {
            "trials": len(a.get("trials", [])),
            "ok_trials": sum(t["stored"] == 1 and t["runs"] == 1 for t in a.get("trials", [])),
        },
        "ack_latency_s": a.get("ack_latency_s"),
        "stream_restart_provider_and_broker": {
            k: b.get(k) for k in ("expected", "distinct_with_run", "missing", "duplicates", "ok",
                                  "error")
        },
        "poll_worker_kill": {
            k: d.get(k) for k in ("rows", "distinct_rows_with_run", "duplicates", "missing",
                                  "runs_after_kill_after_poll", "runs_after_kill_mid_page",
                                  "position_after_kill_mid_page", "final_position_bytes",
                                  "page_size", "ok", "error")
        },
        "takeover": {
            k: e.get(k) for k in ("assignment_after_kill_s",
                                  "first_event_from_new_instance_after_kill_s",
                                  "stale_delivery_result", "expected", "distinct_with_run",
                                  "duplicates", "ok", "error")
        },
        "event_ids": {k: v for k, v in c.items() if k not in ("tag", "duration_s")},
        "backpressure": {
            k: f.get(k) for k in ("runs_while_backlog_full", "count_429", "retry_after_values",
                                  "buffer_full_at_1000_events", "buffer_full_after_600s",
                                  "distinct_with_run", "duplicates", "ok", "error")
        },
        "rate": {k: v for k, v in g.items() if k not in ("tag", "duration_s")},
        "heartbeat": {k: v for k, v in h.items() if k not in ("tag", "duration_s")},
        "action": {
            "same_key_same_answer": ia.get("same_answer"),
            "same_key_rows": ia.get("rows_written"),
            "at_most_once_unclear_state": i.get("at_most_once_unclear", {}).get("state"),
            "idempotent_unclear_state": i.get("idempotent_unclear", {}).get("state"),
            "idempotent_unclear_rows": i.get("idempotent_unclear", {}).get("rows_written"),
            "idempotent_unclear_attempts": i.get("idempotent_unclear", {}).get("attempts"),
            "error": i.get("error"),
        },
        "backchannel": {
            "abort_after_pickup_at_most_once": i.get("backchannel_abort_at_most_once", {})
            .get("state"),
            "roundtrip": i.get("backchannel_roundtrip", {}).get("state"),
        },
        "conformance": {"good_all_pass": j.get("good_provider_all_pass"),
                        "detected": j.get("detected"), "of": j.get("of"), "error": j.get("error")},
        "artifacts": {k: v for k, v in ll.items() if k not in ("tag", "duration_s")},
    }


def main() -> None:
    out = {run.name: measures(run) for run in sorted(RAW.glob("run-*")) if run.is_dir()}
    (RAW / "summary.json").write_text(json.dumps(out, indent=2) + "\n")
    print(json.dumps(out, indent=1)[:6000])


if __name__ == "__main__":
    main()
