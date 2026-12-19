"""Figures of one workflow (#63) without a database, and who may see them."""

from __future__ import annotations

import asyncio
import datetime as dt
from types import SimpleNamespace
from typing import Any, cast

import pytest

from papaia_flow_access.matrix import Action
from papaia_flow_engine.ops import DigestFigures, StateFigures, StepFigures, WeekFigures
from papaia_flow_services import figures
from papaia_flow_services.problems import ApiError


def test_the_figures_count_outcomes_and_name_the_time_saved() -> None:
    rows = [
        StateFigures("succeeded", 8, 42.0, 120.04),
        StateFigures("failed", 1, 5.0, 5.0),
        StateFigures("cancelled", 1, 1.0, 1.0),
        StateFigures("waiting", 2, None, None),
    ]
    assert figures.summary(rows, days=30, minutes=15) == {
        "days": 30,
        "runs": 12,
        "succeeded": 8,
        "failed": 2,
        "open": 2,
        "failure_rate": 0.167,
        "median_seconds": 42.0,
        "p90_seconds": 120.0,
        "minutes_saved": 15,
        "hours_saved": 2.0,
        "enough": True,
    }


def test_below_five_runs_no_share_and_no_duration_is_given() -> None:
    small = figures.summary(
        [StateFigures("succeeded", 2, 3.0, 4.0), StateFigures("failed", 1, 1.0, 1.0)],
        days=7,
        minutes=None,
    )
    assert (small["runs"], small["failure_rate"], small["median_seconds"], small["enough"]) == (
        3,
        None,
        None,
        False,
    )
    assert small["hours_saved"] is None


def test_the_period_and_the_minutes_saved_are_checked() -> None:
    assert figures.period(None) == 30
    assert figures.period("90") == 90
    for wrong in ("0", "31", "-7", "x"):
        with pytest.raises(figures.FiguresError):
            figures.period(wrong)
    assert figures.minutes_saved({"spec": {"ui": {"minutes_saved": 12}}}) == 12
    odd: tuple[object, ...] = (0, -1, True, "12", 10_001)
    for value in odd:
        assert figures.minutes_saved({"spec": {"ui": {"minutes_saved": value}}}) is None
    assert figures.minutes_saved({}) is None


class _Guard:
    """Allows editing the draft only in the folders it names."""

    def __init__(self, folders: set[str]) -> None:
        self.folders = folders
        self.asked: list[str] = []

    def require(self, action: Action, target: Any) -> None:
        self.asked.append(target)
        if action is not Action.EDIT_DRAFT or target not in self.folders:
            raise ApiError("FLOW-API-FORBIDDEN")


class _Api:
    def __init__(self, history: list[dict[str, str]]) -> None:
        self.read: list[str] = []
        self.deployments = SimpleNamespace(
            history=self._history, active=self._active, pool=SimpleNamespace(fetch=self._none)
        )
        self.layer = SimpleNamespace(
            figures=self._figures,
            step_figures=self._none,
            digest_figures=self._none,
            week_figures=self._none,
            check_runs_among=self._none,
        )
        self.versions = SimpleNamespace(of_runs=self._numbers)
        self._rows = history

    async def _none(self, *_args: Any) -> list[Any]:
        return []

    async def _numbers(self, _runs: Any) -> dict[str, str]:
        return {}

    async def _history(self, _name: str) -> list[dict[str, str]]:
        return self._rows

    async def _active(self, _name: str) -> None:
        return None

    async def _figures(self, name: str, _since: Any) -> list[StateFigures]:
        self.read.append(name)
        return [StateFigures("succeeded", 6, 2.0, 3.0)]

    def _wf(self, folder: str) -> str:
        return folder


def _figures_of(api: _Api, guard: _Guard, days: str = "30") -> tuple[int, Any]:
    call = SimpleNamespace(params={"name": "x"}, query={"days": days}, guard=guard)
    return asyncio.run(figures.get_workflow_figures(cast("Any", api), cast("Any", call)))


def test_the_figures_need_the_right_to_edit_in_every_folder_before_anything_is_read() -> None:
    """A workflow that lived in a folder the caller may not edit shows nothing."""
    api = _Api([{"folder": "a"}, {"folder": "b"}])
    with pytest.raises(ApiError):
        _figures_of(api, _Guard({"a"}))
    assert api.read == []
    status, body = _figures_of(api, _Guard({"a", "b"}))
    assert (status, body["runs"], body["workflow"]) == (200, 6, "x")


def test_an_unknown_workflow_is_not_found_and_a_wrong_period_refused() -> None:
    with pytest.raises(ApiError) as missing:
        _figures_of(_Api([]), _Guard({"a"}))
    assert missing.value.code == "FLOW-API-NOT-FOUND"
    with pytest.raises(ApiError) as wrong:
        _figures_of(_Api([{"folder": "a"}]), _Guard({"a"}), days="31")
    assert wrong.value.code == "FLOW-API-INVALID-REQUEST"


def test_the_overall_figures_add_the_runs_and_the_time_saved_of_each_workflow() -> None:
    leave = [StateFigures("succeeded", 4, 2.0, 3.0), StateFigures("failed", 1, 1.0, 1.0)]
    invoice = [StateFigures("succeeded", 2, 9.0, 9.0), StateFigures("waiting", 3, None, None)]
    body = figures.overall([(leave, 15), (invoice, None)], days=30)
    assert body == {
        "days": 30,
        "runs": 10,
        "succeeded": 6,
        "failed": 1,
        "open": 3,
        "failure_rate": 0.1,
        # Medians of several workflows do not add up: none is given.
        "median_seconds": None,
        "p90_seconds": None,
        # Only the workflow that names its minutes counts: 4 runs of 15 minutes.
        "hours_saved": 1.0,
        "enough": True,
        "workflows": 2,
    }
    assert figures.overall([(leave, None)], days=7)["hours_saved"] is None
    assert figures.overall([], days=7)["runs"] == 0


def test_each_workflow_names_its_runs_and_its_share_only_from_five_runs() -> None:
    leave = [StateFigures("succeeded", 4, 2.0, 3.0), StateFigures("failed", 1, 1.0, 1.0)]
    small = [StateFigures("failed", 2, 1.0, 1.0)]
    assert figures.each([("small", small), ("leave", leave)], days=30) == [
        {"workflow": "leave", "runs": 5, "failure_rate": 0.2},
        {"workflow": "small", "runs": 2, "failure_rate": None},
    ]


class _Allows:
    """Allows editing the draft only in the folders it names, without raising."""

    def __init__(self, folders: set[str]) -> None:
        self.folders = folders

    def allows(self, action: Action, target: Any) -> bool:
        return action is Action.EDIT_DRAFT and target in self.folders


class _Many:
    """Three workflows: one in folder a, one that moved from a to b, one in the check folder."""

    def __init__(self) -> None:
        self.read: list[str] = []
        newest = [
            {"workflow": "leave", "folder": "a"},
            {"workflow": "moved", "folder": "a"},
            {"workflow": "probe", "folder": "pruefordner"},
        ]
        lived = {"leave": ["a"], "moved": ["a", "b"], "probe": ["pruefordner"]}
        self.deployments = SimpleNamespace(
            workflows=self._async(newest),
            history=lambda name: self._async([{"folder": f} for f in lived[name]])(),
            active=lambda _name: self._async(None)(),
        )
        self.layer = SimpleNamespace(figures=self._figures)

    @staticmethod
    def _async(value: Any) -> Any:
        async def answer() -> Any:
            return value

        return answer

    async def _figures(self, name: str, _since: Any) -> list[StateFigures]:
        self.read.append(name)
        return [StateFigures("succeeded", 3, 1.0, 1.0)]

    def _wf(self, folder: str) -> str:
        return folder


def test_the_overall_figures_read_only_workflows_editable_in_every_folder_they_lived_in() -> None:
    api = _Many()
    call = SimpleNamespace(params={}, query={"days": "30"}, guard=_Allows({"a", "pruefordner"}))
    status, body = asyncio.run(figures.get_figures(cast("Any", api), cast("Any", call)))
    # "moved" also lived in b, the check folder never counts.
    assert (status, api.read, body["runs"], body["workflows"]) == (200, ["leave"], 3, 1)
    # Below five runs no share is given, as for one workflow.
    assert (body["failure_rate"], body["enough"]) == (None, False)
    # The library names each workflow's runs; the share again only from five runs (#66 study).
    assert body["each"] == [{"workflow": "leave", "runs": 3, "failure_rate": None}]
    wrong = SimpleNamespace(params={}, query={"days": "8"}, guard=_Allows({"a"}))
    with pytest.raises(ApiError) as refused:
        asyncio.run(figures.get_figures(cast("Any", api), cast("Any", wrong)))
    assert refused.value.code == "FLOW-API-INVALID-REQUEST"


def test_a_step_a_version_and_a_week_show_shares_and_durations_only_from_five_runs() -> None:
    """The rule of the whole workflow holds in every bucket (P-34, #66)."""
    shown = figures.steps(
        [
            StepFigures("freigabe", "approval@1", 5, 3600.04, 7200.0),
            StepFigures("lesen", "http@1", 2, 1.0, 2.0),
        ]
    )
    assert [(s["step"], s["runs"], s["median_seconds"], s["p90_seconds"]) for s in shown] == [
        ("freigabe", 5, 3600.0, 7200.0),
        ("lesen", 2, None, None),
    ]
    assert shown[0]["type"] == "approval@1"
    rows = [
        DigestFigures("sha256:a", "succeeded", 4, 10.0),
        DigestFigures("sha256:a", "failed", 2, 5.0),
        DigestFigures("sha256:b", "succeeded", 3, 8.0),
        DigestFigures("sha256:c", "succeeded", 9, 1.0),
    ]
    # Two deployments of 1.10 add up; one without a number is left out.
    numbers = {"sha256:a": "1.10", "sha256:b": "1.2"}
    assert figures.versions(rows, numbers) == [
        {"version": "1.10", "runs": 6, "failed": 2, "failure_rate": 0.333, "median_seconds": 10.0},
        {"version": "1.2", "runs": 3, "failed": 0, "failure_rate": None, "median_seconds": None},
    ]
    monday, next_monday = dt.date(2026, 11, 16), dt.date(2026, 11, 23)
    assert figures.weeks(
        [
            WeekFigures(next_monday, "succeeded", 2),
            WeekFigures(monday, "succeeded", 4),
            WeekFigures(monday, "failed", 1),
        ]
    ) == [
        {"week": "2026-11-16", "runs": 5, "failed": 1, "failure_rate": 0.2},
        {"week": "2026-11-23", "runs": 2, "failed": 0, "failure_rate": None},
    ]


def test_the_usage_adds_up_tokens_and_cost_and_gives_a_run_s_share_from_five_runs() -> None:
    per_run = {1: (100, 0.01), 2: (300, None)}
    assert figures.usage(per_run, runs=5) == {
        "runs_with_calls": 2,
        "tokens": 400,
        "cost": 0.01,
        "tokens_per_run": 80.0,
        "cost_per_run": 0.002,
    }
    few = figures.usage({1: (100, None)}, runs=4)
    assert (few["cost"], few["tokens_per_run"], few["cost_per_run"]) == (None, None, None)
