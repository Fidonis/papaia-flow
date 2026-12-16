"""Figures of one workflow (#63) without a database."""

from __future__ import annotations

import pytest

from papaia_flow_engine.ops import StateFigures
from papaia_flow_services import insights


def test_the_figures_count_outcomes_and_name_the_time_saved() -> None:
    rows = [
        StateFigures("succeeded", 8, 42.0, 120.04),
        StateFigures("failed", 1, 5.0, 5.0),
        StateFigures("cancelled", 1, 1.0, 1.0),
        StateFigures("waiting", 2, None, None),
    ]
    assert insights.summary(rows, days=30, minutes=15) == {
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
    small = insights.summary(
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
    assert insights.period(None) == 30
    assert insights.period("90") == 90
    for wrong in ("0", "31", "-7", "x"):
        with pytest.raises(insights.InsightsError):
            insights.period(wrong)
    assert insights.minutes_saved({"spec": {"ui": {"minutes_saved": 12}}}) == 12
    odd: tuple[object, ...] = (0, -1, True, "12", 10_001)
    for value in odd:
        assert insights.minutes_saved({"spec": {"ui": {"minutes_saved": value}}}) is None
    assert insights.minutes_saved({}) is None
