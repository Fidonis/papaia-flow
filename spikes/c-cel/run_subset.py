"""Run the own subset test set against every installed candidate.

Usage: uv run --locked --group unverified python run_subset.py [--out DIR]
Writes subset-<candidate>-<os>-<machine>.json (one record per case) and prints a summary.
"""

from __future__ import annotations

import argparse
import json
import platform
from pathlib import Path
from typing import Any

import yaml
from celspike import candidates
from celspike.fixtures import default_activation, merge

HERE = Path(__file__).resolve().parent


def run_case(cand: candidates.Candidate, case: dict[str, Any]) -> dict[str, Any]:
    data = merge(default_activation(), case.get("data") or {})
    record: dict[str, Any] = {"id": case["id"], "expr": case["expr"]}
    try:
        handle = cand.compile(case["expr"])
        value = cand.evaluate(handle, data)
        record.update(phase="ok", value=value)
    except candidates.CompileError as exc:
        record.update(phase="compile_error", message=str(exc)[:300])
    except candidates.EvalError as exc:
        record.update(phase="eval_error", message=str(exc)[:300])
    except Exception as exc:  # noqa: BLE001 - a crash is a finding, not a test abort
        record.update(phase="crash", message=f"{type(exc).__name__}: {exc}"[:300])
    if case.get("error"):
        record["passed"] = record["phase"] in ("compile_error", "eval_error")
    else:
        got = record.get("value")
        want = case["expect"]
        # bool is an int subclass in Python; compare type-strictly.
        record["passed"] = record["phase"] == "ok" and got == want and type(got) is type(want)
    return record


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, default=HERE.parent.parent / "docs/m0/raw/c")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    cases = yaml.safe_load((HERE / "cases/subset.yaml").read_text(encoding="utf-8"))
    summary = {}
    tag = f"{platform.system().lower()}-{platform.machine()}"
    for name in candidates.available():
        cand = candidates.load(name)
        results = [run_case(cand, c) for c in cases]
        failed = [r for r in results if not r["passed"]]
        summary[name] = {
            "total": len(results),
            "passed": len(results) - len(failed),
            "failed": [r["id"] for r in failed],
        }
        (args.out / f"subset-{name}-{tag}.json").write_text(
            json.dumps({"platform": platform.platform(), "results": results}, indent=1, default=str)
        )
    print(json.dumps(summary, indent=1))
    (args.out / f"subset-summary-{tag}.json").write_text(
        json.dumps({"platform": platform.platform(), "summary": summary}, indent=1)
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
