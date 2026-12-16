"""Figures of one workflow (#63) without a database, and who may see them."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any, cast

import pytest

from papaia_flow_access.matrix import Action
from papaia_flow_engine.ops import StateFigures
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
        self.deployments = SimpleNamespace(history=self._history, active=self._active)
        self.layer = SimpleNamespace(figures=self._figures)
        self._rows = history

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
