"""Evaluate the exported run data of one measurement against the thresholds.

Run: python -m spike_b.analyze docs/m0/raw/b/strict
Writes analysis.json next to the CSV files.
"""

from __future__ import annotations

import csv
import itertools
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any


def _f(v: str) -> float | None:
    return float(v) if v not in ("", None) else None


def analyze(dest: Path) -> dict[str, Any]:
    runs = {r["run_id"]: r for r in csv.DictReader((dest / "runs.csv").open())}
    steps: dict[str, list[dict[str, str]]] = defaultdict(list)
    for s in csv.DictReader((dest / "steps.csv").open()):
        steps[s["run_id"]].append(s)
    result: dict[str, Any] = {}
    for cut in sorted({r["cut"] for r in runs.values()}):
        ids = [k for k, r in runs.items() if r["cut"] == cut]
        states = Counter(runs[k]["state"] for k in ids)
        reasons = Counter(runs[k]["reason"] for k in ids if runs[k]["reason"])
        issued = [s for k in ids for s in steps[k] if s["token_lifetime"]]
        lifetimes = [int(s["token_lifetime"]) for s in issued]
        aud_counts = Counter(len(json.loads(s["token_aud"])) for s in issued)
        caller_tokens = [s for s in issued if s["mode"] == "caller"]
        exp_eq = Counter(s["token_exp_equals_subject_exp"] for s in caller_tokens)
        silent_switch = 0
        section_over = 0
        caller_after_exp = 0
        worker_switch_missing = 0
        gaps: list[float] = []
        for k in ids:
            r = runs[k]
            ordered = sorted(steps[k], key=lambda s: int(s["idx"]))
            exp = float(r["subject_exp"])
            if r["state"] == "needs_reauth" and any(
                s["mode"] == "service" and s["state"] in ("leased", "done") for s in ordered
            ):
                silent_switch += 1
            callers = [s for s in ordered if s["mode"] == "caller" and s["state"] == "done"]
            if callers and float(callers[-1]["ended_at"]) > exp:
                section_over += 1
            caller_after_exp += sum(
                1
                for s in ordered
                if s["mode"] == "caller"
                and s["leased_at"]
                and s["token_lifetime"]
                and float(s["leased_at"]) > exp
            )
            for a, b in itertools.pairwise(ordered):
                if a["state"] == "done" and b["worker"]:
                    if a["worker"] == b["worker"]:
                        worker_switch_missing += 1
                    gaps.append(float(b["leased_at"]) - float(a["ended_at"]))
        # Share of needs_reauth by remaining lifetime at hand-over (sensitivity).
        buckets: dict[str, list[int]] = defaultdict(lambda: [0, 0])
        for k in ids:
            r = runs[k]
            rem = float(r["subject_exp"]) - float(r["received_at"])
            b = f"{int(max(rem, 0) // 60) * 60:03d}-{int(max(rem, 0) // 60) * 60 + 60:03d}s"
            buckets[b][0] += 1
            buckets[b][1] += r["state"] == "needs_reauth"
        gaps.sort()
        result[cut] = {
            "runs": len(ids),
            "states": dict(states),
            "needs_reauth_share": states.get("needs_reauth", 0) / len(ids),
            "reasons": dict(reasons),
            "tokens_issued": len(issued),
            "token_lifetime_max_s": max(lifetimes) if lifetimes else None,
            "token_lifetime_min_s": min(lifetimes) if lifetimes else None,
            "audiences_per_token": {str(k): v for k, v in aud_counts.items()},
            "caller_token_exp_equals_subject_exp": dict(exp_eq),
            "silent_switch_to_service": silent_switch,
            "runs_whose_caller_section_ended_after_subject_exp": section_over,
            "caller_tokens_issued_after_subject_exp": caller_after_exp,
            "consecutive_steps_on_same_worker": worker_switch_missing,
            "step_gap_s_p50": gaps[len(gaps) // 2] if gaps else None,
            "step_gap_s_p95": gaps[int(len(gaps) * 0.95)] if gaps else None,
            "needs_reauth_by_remaining_lifetime": {
                b: {"runs": n, "needs_reauth": x, "share": round(x / n, 3)}
                for b, (n, x) in sorted(buckets.items())
            },
        }
    (dest / "analysis.json").write_text(json.dumps(result, indent=2) + "\n")
    return result


if __name__ == "__main__":
    print(json.dumps(analyze(Path(sys.argv[1])), indent=2))
