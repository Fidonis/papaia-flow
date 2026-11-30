"""``flow-admin retention report`` (OP-94, OP-16, B-18; ADR 0106).

The report lists, per data class, how long each kind of data is kept by the
configuration of this installation and when it is gone for good: retention
plus the restore points of GW-35, which keep a copy until they expire. The
periods come from the same functions flow-control uses, so the report cannot
drift from what the purge does:

* run payload: GW-30 (succeeded) and GW-31 (other ends), capped by P-19
  (:class:`~papaia_flow_services.retention.RunRetention`);
* run metadata: GW-32;
* event payloads: GW-34, 30 days, 14 for dropped events (ADR 0106);
* unreferenced artifacts: their upload expiry (AR-62).

``FLOW_RESTORE_POINT_DAYS`` is the retention of restore points of the
installation (GW-35, default 30, at most P-27); the backup itself belongs to
the papaia core.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass

from papaia_flow_contract import limits
from papaia_flow_services.retention import P19_DAYS, RunRetention, retention_from

RESTORE_POINT_DAYS = 30  # GW-35
_DAY_S = 24 * 3600


@dataclass(frozen=True)
class Row:
    data_class: str
    kind: str
    retention_days: int
    effective_days: int


def restore_point_days(env: Mapping[str, str]) -> int:
    text = env.get("FLOW_RESTORE_POINT_DAYS", "").strip()
    days = int(text) if text else RESTORE_POINT_DAYS
    if not 0 <= days <= RESTORE_POINT_DAYS:
        raise ValueError("FLOW_RESTORE_POINT_DAYS must be between 0 and 30 (GW-35)")
    return days


def report(retention: RunRetention, restore_days: int) -> list[Row]:
    """Every data class with every kind of data and its periods in days."""
    events = math.ceil(limits.EVENT_RETENTION_S / _DAY_S)
    dropped = math.ceil(limits.EVENT_DROPPED_RETENTION_S / _DAY_S)
    artifacts = math.ceil(limits.ARTIFACT_UNREFERENCED_TTL_S / _DAY_S)
    rows: list[Row] = []
    for data_class in P19_DAYS:
        kinds = {
            "run payload, succeeded": retention.days("succeeded", data_class),
            "run payload, other ends": retention.days("failed", data_class),
            "run metadata": retention.metadata_days,
            "event payload": events,
            "event payload, dropped": dropped,
            "artifact, unreferenced": artifacts,
        }
        rows += [Row(data_class, k, d, d + restore_days) for k, d in kinds.items()]
    return rows


def render(rows: Sequence[Row], restore_days: int) -> str:
    head = ("data class", "data", "kept (days)", "gone after (days)")
    lines = [head] + [
        (r.data_class, r.kind, str(r.retention_days), str(r.effective_days)) for r in rows
    ]
    widths = [max(len(line[i]) for line in lines) for i in range(len(head))]
    out = [
        f"Retention of this installation; gone after = kept + {restore_days} days of"
        " restore points (GW-35, OP-94).",
        "",
    ]
    for n, line in enumerate(lines):
        out.append("  ".join(c.ljust(w) for c, w in zip(line, widths, strict=True)).rstrip())
        if n == 0:
            out.append("  ".join("-" * w for w in widths))
    return "\n".join(out) + "\n"


def main(argv: Sequence[str] | None = None, env: Mapping[str, str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="flow-admin")
    sub = parser.add_subparsers(dest="area", required=True)
    retention_cmd = sub.add_parser("retention").add_subparsers(dest="command", required=True)
    rep = retention_cmd.add_parser("report", help="periods per data class (OP-94)")
    rep.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    env = os.environ if env is None else env
    try:
        retention = retention_from(env)
        restore_days = restore_point_days(env)
    except ValueError as exc:
        print(f"flow-admin: {exc}", file=sys.stderr)
        return 2
    rows = report(retention, restore_days)
    if args.json:
        body = {"restore_point_days": restore_days, "rows": [asdict(r) for r in rows]}
        sys.stdout.write(json.dumps(body, indent=1) + "\n")
    else:
        sys.stdout.write(render(rows, restore_days))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
