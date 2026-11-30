"""Read data paths from each candidate's syntax tree and compare with the
hand-written list for R1 and X1 (threshold: 100 %).

Usage: uv run --locked --group unverified python run_paths.py [--out DIR]
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from celspike import candidates
from celspike.expressions import EXTRA, R1, X1
from celspike.paths import celpy_tree, google_tree, read_paths

HERE = Path(__file__).resolve().parent


def extractors() -> dict[str, Callable[[str], set[str]] | None]:
    out: dict[str, Callable[[str], set[str]] | None] = {}
    names = candidates.available()
    if "cel-expr-python" in names:
        from cel_expr_python import cel as g  # noqa: PLC0415

        env = g.NewEnv(
            variables={v: g.Type.DYN for v in candidates.VARIABLES} | {"now": g.Type.TIMESTAMP}
        )
        out["cel-expr-python"] = lambda e: read_paths(google_tree(env.compile(e).serialize()))
    if "cel-python" in names:
        import celpy  # noqa: PLC0415

        cenv = celpy.Environment()
        out["cel-python"] = lambda e: read_paths(celpy_tree(cenv.compile(e)))
    if "common-expression-language" in names:
        out["common-expression-language"] = None  # no syntax tree (see paths.py)
    return out


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, default=HERE.parent.parent / "docs/m0/raw/c")
    args = parser.parse_args()
    report: dict[str, Any] = {}
    for name, fn in extractors().items():
        rows = []
        for group, items in (("R1", R1), ("X1", X1), ("extra", EXTRA)):
            for where, expr, want in items:
                if fn is None:
                    import cel  # noqa: PLC0415

                    got = set(cel.compile(expr).references()["variables"]) & {"trigger", "steps"}
                else:
                    got = fn(expr)
                rows.append(
                    {
                        "group": group,
                        "where": where,
                        "expr": expr,
                        "expected": sorted(want),
                        "got": sorted(got),
                        "match": got == want,
                    }
                )
        core = [r for r in rows if r["group"] != "extra"]
        report[name] = {
            "syntax_tree": fn is not None,
            "r1_x1_matched": sum(r["match"] for r in core),
            "r1_x1_total": len(core),
            "extra_matched": sum(r["match"] for r in rows if r["group"] == "extra"),
            "rows": rows,
        }
        print(
            name,
            report[name]["r1_x1_matched"],
            "/",
            report[name]["r1_x1_total"],
            "extra",
            report[name]["extra_matched"],
        )
        for r in rows:
            if not r["match"]:
                print("   MISMATCH", r["expr"], r["expected"], r["got"])
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "paths.json").write_text(json.dumps(report, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
