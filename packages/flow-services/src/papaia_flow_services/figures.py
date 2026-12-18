"""Figures of one workflow for its authors (#63).

``GET /workflows/{name}/figures?days=7|30|90``: the runs created in the
period by outcome, the share that failed, the median and 90th percentile of
the duration of the runs that ended, and the time saved when the workflow
names the minutes one successful run saves (``spec.ui.minutes_saved``,
outside the behaviour digest). Counts and durations only, never a person or
a value of a run. Shares and durations appear only from ``MIN_GROUP`` runs
on, so a single run cannot be read from them (P-34, as the review rate).
The right is the one of a test run: editing the draft in every folder the
workflow lived in.

``GET /figures?days=7|30|90`` sums the same over every workflow the caller
has that right for, for the overview: runs by outcome, the share that
failed and the time saved by the workflows that name their minutes. No
duration, since medians of several workflows do not add up; the check folder
stays out, as in the library.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING, Any

from papaia_flow_access.matrix import Action
from papaia_flow_access.model import in_check_folder
from papaia_flow_definition.errors import DefinitionError
from papaia_flow_definition.strict_yaml import load
from papaia_flow_engine.ops import StateFigures
from papaia_flow_services.problems import ApiError

if TYPE_CHECKING:
    from papaia_flow_services.api import Call, FlowApi

PERIODS = (7, 30, 90)
MIN_GROUP = 5
MINUTES_MAX = 10_000
SUCCEEDED = frozenset({"succeeded"})
FAILED = frozenset({"failed", "cancelled", "needs_review", "needs_reauth"})
ENDED = frozenset({"succeeded", "failed", "cancelled", "skipped"})


class FiguresError(ValueError):
    """A period that is not offered."""


def period(raw: str | None) -> int:
    if raw is None or raw == "":
        return PERIODS[1]
    if not raw.isdigit() or int(raw) not in PERIODS:
        raise FiguresError(f"days is one of {list(PERIODS)}")
    return int(raw)


def minutes_saved(definition: Mapping[str, Any]) -> int | None:
    """The minutes one successful run saves, as the workflow names them."""
    spec = definition.get("spec")
    ui = spec.get("ui") if isinstance(spec, Mapping) else None
    value = ui.get("minutes_saved") if isinstance(ui, Mapping) else None
    if isinstance(value, bool) or not isinstance(value, int) or not 0 < value <= MINUTES_MAX:
        return None
    return value


def summary(figures: Iterable[StateFigures], *, days: int, minutes: int | None) -> dict[str, Any]:
    rows = list(figures)
    total = sum(f.runs for f in rows)
    succeeded = sum(f.runs for f in rows if f.state in SUCCEEDED)
    failed = sum(f.runs for f in rows if f.state in FAILED)
    ended = sum(f.runs for f in rows if f.state in ENDED)
    open_runs = total - ended - sum(f.runs for f in rows if f.state in FAILED - ENDED)
    enough = total >= MIN_GROUP
    best = next((f for f in rows if f.state == "succeeded"), None)
    return {
        "days": days,
        "runs": total,
        "succeeded": succeeded,
        "failed": failed,
        "open": max(0, open_runs),
        "failure_rate": round(failed / total, 3) if enough and total else None,
        "median_seconds": _round(best.median_s) if enough and best else None,
        "p90_seconds": _round(best.p90_s) if enough and best else None,
        "minutes_saved": minutes,
        "hours_saved": round(succeeded * minutes / 60, 1) if minutes is not None else None,
        "enough": enough,
    }


def overall(
    per_workflow: Iterable[tuple[list[StateFigures], int | None]], *, days: int
) -> dict[str, Any]:
    """The figures of several workflows together: the runs of each state
    added up, the time saved by the workflows that name their minutes (null
    when none does), no duration."""
    counts: dict[str, int] = {}
    saved = 0.0
    named = False
    workflows = 0
    for rows, minutes in per_workflow:
        workflows += 1
        for row in rows:
            counts[row.state] = counts.get(row.state, 0) + row.runs
        if minutes is not None:
            named = True
            saved += sum(r.runs for r in rows if r.state in SUCCEEDED) * minutes / 60
    merged = [StateFigures(state, n, None, None) for state, n in sorted(counts.items())]
    out = summary(merged, days=days, minutes=None)
    del out["minutes_saved"]
    out["hours_saved"] = round(saved, 1) if named else None
    out["workflows"] = workflows
    return out


def _round(value: float | None) -> float | None:
    return None if value is None else round(value, 1)


OPERATIONS: tuple[dict[str, Any], ...] = (
    {
        "method": "GET",
        "path": "/workflows/{name}/figures",
        "name": "get_workflow_figures",
        "resource": "workflows",
        "summary": "Figures of a workflow for its authors: runs by outcome, failure share,"
        " durations and time saved over 7, 30 or 90 days; counts only, never a person",
        "action": Action.EDIT_DRAFT,
        "query": ("days",),
    },
    {
        "method": "GET",
        "path": "/figures",
        "name": "get_figures",
        "resource": "workflows",
        "summary": "Figures of every workflow the caller may edit, together, for the overview:"
        " runs by outcome, failure share and time saved over 7, 30 or 90 days; counts only",
        "action": Action.EDIT_DRAFT,
        "query": ("days",),
    },
)


async def get_workflow_figures(api: FlowApi, call: Call) -> tuple[int, Any]:
    name = call.params["name"]
    try:
        days = period(call.query.get("days"))
    except FiguresError as exc:
        raise ApiError("FLOW-API-INVALID-REQUEST", str(exc)) from exc
    history = await api.deployments.history(name)
    if not history:
        raise ApiError("FLOW-API-NOT-FOUND")
    # The right comes first: nothing is read of a workflow the caller may not edit.
    for each in sorted({h["folder"] for h in history}):
        call.guard.require(Action.EDIT_DRAFT, api._wf(each))  # noqa: SLF001 - the target of the API
    since = dt.datetime.now(dt.UTC) - dt.timedelta(days=days)
    figures = await api.layer.figures(name, since)
    return 200, {"workflow": name, **summary(figures, days=days, minutes=await _minutes(api, name))}


async def _minutes(api: FlowApi, name: str) -> int | None:
    """The minutes the active version of ``name`` names as saved per run."""
    active = await api.deployments.active(name)
    if active is None:
        return None
    try:
        return minutes_saved(load(str(active.get("definition") or "")).data)
    except DefinitionError:
        return None


async def get_figures(api: FlowApi, call: Call) -> tuple[int, Any]:
    try:
        days = period(call.query.get("days"))
    except FiguresError as exc:
        raise ApiError("FLOW-API-INVALID-REQUEST", str(exc)) from exc
    since = dt.datetime.now(dt.UTC) - dt.timedelta(days=days)
    found: list[tuple[list[StateFigures], int | None]] = []
    for newest in await api.deployments.workflows():
        name = str(newest["workflow"])
        if in_check_folder(str(newest["folder"])):
            continue
        # The right of the figures of one workflow, in every folder it lived
        # in; a workflow without it is left out before anything of it is read.
        folders = {str(h["folder"]) for h in await api.deployments.history(name)}
        targets = [api._wf(f) for f in sorted(folders)]  # noqa: SLF001 - the target of the API
        if not all(call.guard.allows(Action.EDIT_DRAFT, t) for t in targets):
            continue
        found.append((await api.layer.figures(name, since), await _minutes(api, name)))
    return 200, overall(found, days=days)


HANDLERS = {"get_workflow_figures": get_workflow_figures, "get_figures": get_figures}
