"""The own audit view of a standalone installation (FL-37, FLO-52; ADR 0132).

``GET /audit`` shows two records of Flow in one list, newest first:

* the run audit of the execution layer: the start of every run
  (``run.started``) and the operator actions (cancel, continue, erase, kill
  switch, restriction);
* the outcomes of approval decisions from the governance chain
  (``approval.decided``), read through ``flow_gov.run_decisions``.

The filters ``run``, ``action``, ``actor`` and ``limit`` mean the same for
both. A row names the subject id; the display name is added at read time
from the directory of the installation, never stored.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from papaia_flow_engine.interface import AuditRow
from papaia_flow_services.governance import Decision
from papaia_flow_services.problems import STATUS, ApiError

DECIDED = "approval.decided"
STARTED = "run.started"
LIMIT_DEFAULT, LIMIT_MAX = 200, 1000
FILTER_MAX = 200
# Answers of the API that mean the person may not, as opposed to an error
# (the same rule as the platform row of a failed governed command).
_DENIED_STATUS = frozenset({401, 403, 404})
_EPOCH = dt.datetime.min.replace(tzinfo=dt.UTC)


def query(params: Mapping[str, str]) -> tuple[int, dict[str, str]]:
    """``limit`` and the filters ``action`` and ``actor`` of the view,
    checked at the boundary."""
    raw = params.get("limit")
    if raw is None:
        limit = LIMIT_DEFAULT
    elif raw.isdigit() and 1 <= int(raw) <= LIMIT_MAX:
        limit = int(raw)
    else:
        raise ApiError("FLOW-API-INVALID-REQUEST", f"limit is 1 to {LIMIT_MAX}")
    wanted = {}
    for name in ("action", "actor"):
        value = params.get(name)
        if value is None:
            continue
        if not 0 < len(value) <= FILTER_MAX:
            raise ApiError("FLOW-API-INVALID-REQUEST", f"{name} is 1 to {FILTER_MAX} characters")
        wanted[name] = value
    return limit, wanted


def _time(at: dt.datetime | None) -> str | None:
    return None if at is None else at.isoformat()


def _kept(row: dict[str, Any]) -> dict[str, Any]:
    """The row without empty optional fields; ``run`` is always named."""
    return {k: v for k, v in row.items() if v is not None or k == "run"}


def run_row(row: AuditRow) -> dict[str, Any]:
    """A row of the run audit. The start names the deployment it runs as
    its version; the reason of an operator action is the text the person
    gave, the reason of a start the way of the start."""
    detail = row.detail if isinstance(row.detail, Mapping) else {}
    version = detail.get("deployment_digest") if row.action == STARTED else None
    return _kept(
        {
            "at": _time(row.at),
            "action": row.action,
            "actor": row.actor,
            "run": row.run_id,
            "scope": row.scope,
            "result": "done",
            "version": version if isinstance(version, str) else None,
            "reason": row.reason,
        }
    )


def decision_row(decision: Decision) -> dict[str, Any]:
    """The outcome of a decision: done, or denied/error with its code."""
    result = "done"
    if decision.phase != "done":
        status = STATUS.get(decision.code or "")
        result = "denied" if status in _DENIED_STATUS else "error"
    return _kept(
        {
            "at": _time(decision.at),
            "action": DECIDED,
            "actor": decision.actor,
            "run": decision.run_id,
            "object": None if decision.task is None else f"approval_task/{decision.task}",
            "result": result,
            "code": decision.code if result != "done" else None,
            "reason": decision.via,
        }
    )


def page(
    rows: Iterable[dict[str, Any]],
    *,
    action: str | None,
    actors: frozenset[str] | None,
    limit: int,
) -> list[dict[str, Any]]:
    """Newest first by time, only those of ``action`` and of one of
    ``actors`` when given, at most ``limit``. Rows of the same time keep the
    order of their source, newest first."""
    kept = [
        r
        for r in rows
        if (action is None or r.get("action") == action)
        and (actors is None or r.get("actor") in actors)
    ]
    kept.sort(key=lambda r: _parsed(r.get("at")), reverse=True)
    return kept[:limit]


def _parsed(at: object) -> dt.datetime:
    if isinstance(at, str):
        try:
            return dt.datetime.fromisoformat(at)
        except ValueError:
            return _EPOCH
    return _EPOCH


def numbered(rows: Sequence[dict[str, Any]], numbers: Mapping[str, str]) -> list[dict[str, Any]]:
    """Each start with the number of the version it ran (``version_number``,
    #66) where the digest and the start name one; the digest stays."""
    out = []
    for row in rows:
        number = numbers.get(version_key(row)) if row.get("version") else None
        out.append(row | {"version_number": number} if number else row)
    return out


def version_key(row: Mapping[str, Any]) -> str:
    """The key of the version of a start in :meth:`Versions.of_runs`."""
    at = row.get("at")
    when = dt.datetime.fromisoformat(at) if isinstance(at, str) else None
    return f"{row['version']}@{when.isoformat()}" if when is not None else str(row["version"])


def named(rows: Sequence[dict[str, Any]], names: Mapping[str, str]) -> list[dict[str, Any]]:
    """Each row with the display name of its actor where the directory has
    one; a service or an unknown subject keeps the id only."""
    out = []
    for row in rows:
        name = names.get(str(row.get("actor")))
        out.append(row | {"actor_name": name} if name else row)
    return out
