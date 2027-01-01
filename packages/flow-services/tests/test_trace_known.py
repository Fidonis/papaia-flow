"""What flow-control tells a worker of the credentials a run names (TEL-07, TEL-20)."""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import time
from collections.abc import Collection
from typing import Any

import pytest

from papaia_flow_engine.run_lines import RunUse, StepUse
from papaia_flow_services import trace_known
from papaia_flow_services.trace_known import Known

NOW = dt.datetime(2027, 1, 1, tzinfo=dt.UTC)
WORKER = "worker/default/w1"


class Runs:
    """Runs without a database: what they took in and how they are connected."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.given: dict[int, dict[int, Any]] = {}
        self.near: dict[int, dict[str, Any]] = {}
        monkeypatch.setattr(trace_known, "used", self._used)
        monkeypatch.setattr(trace_known, "brought", self._brought)

    async def _used(self, _pool: Any, run_id: int) -> RunUse | None:
        if run_id not in self.given:
            return None
        near = self.near.get(run_id, {})
        steps = tuple(
            StepUse("sub", "subflow@1", None, None, None, child) for child in near.get("below", ())
        )
        above, retry = near.get("above"), near.get("retry")
        return RunUse(run_id, "sha256:0", NOW, NOW, retry, None, None, False, above, steps)

    async def _brought(
        self, _pool: Any, run_id: int, known: Collection[int]
    ) -> dict[int, str] | None:
        found = self.given[run_id]
        if found.get(-1) is None:
            return None
        return {place: json.dumps(v) for place, v in found.items() if place not in known}


@pytest.fixture
def runs(monkeypatch: pytest.MonkeyPatch) -> Runs:
    return Runs(monkeypatch)


def _known() -> Known:
    known = Known(None)  # type: ignore[arg-type]
    known.handed(1, WORKER, {"input": {"q": "x"}}, model=False)
    return known


async def _values(known: Known, run_id: int = 1) -> list[str] | None:
    found = await known.of(run_id, WORKER)
    return None if found is None else found["known"]


@pytest.mark.parametrize(
    ("near", "family"),
    [
        ({3: {"retry": 2}, 2: {"retry": 1}}, 1),
        ({3: {"above": 2}, 2: {"above": 1, "below": [3]}, 1: {"below": [2]}}, 1),
        ({3: {"below": [4]}, 4: {"above": 3}}, 3),
    ],
)
def test_tel_20_connected_runs_count_as_one(runs: Runs, near: dict[int, Any], family: int) -> None:
    runs.near = near
    runs.given = {n: {-1: {}, 0: {"password": f"geheimhund{n}"}} for n in (1, 2, 3, 4)}
    members = {1: {1, 2, 3}, 3: {3, 4}}[family]

    async def body() -> None:
        known = Known(None)  # type: ignore[arg-type]
        known.handed(3, WORKER, {}, model=False)
        found = await known.of(3, WORKER)
        assert found == {"family": family, "known": [f"geheimhund{n}" for n in sorted(members)]}

    asyncio.run(body())


@pytest.mark.parametrize("gone", ["run", "data", "above", "too many"])
def test_tel_20_a_family_that_is_not_known_whole_gives_no_answer(runs: Runs, gone: str) -> None:
    runs.given = {n: {-1: {}} for n in range(1, 40)}
    runs.near = {1: {"retry": 2}}
    if gone == "run":
        del runs.given[2]
    if gone == "data":
        runs.given[2] = {-1: None}
    if gone == "above":
        runs.near = {1: {"above": 0}}
    if gone == "too many":
        runs.near = {1: {"below": list(range(2, 39))}}

    async def body() -> None:
        assert await _values(_known()) is None

    asyncio.run(body())


@pytest.mark.parametrize(
    "given",
    [
        {"text": "Passwort:\n\ngeheimhund"},
        {f"password{n}": f"geheimhund{n}" for n in range(300)},
        {"password": "geheimhund" * 10_000},
    ],
    ids=["not clear", "too many", "too long"],
)
def test_tel_20_what_cannot_be_told_is_not_kept(runs: Runs, given: Any) -> None:
    runs.given = {1: {-1: given}}

    async def body() -> None:
        known = _known()
        assert await _values(known) is None
        assert known._runs[1].search.known == set() or len(known._runs[1].search.known) > 200  # noqa: PLR2004

    asyncio.run(body())


def test_tel_20_later_data_and_the_arguments_of_calls_count(runs: Runs) -> None:
    runs.given = {1: {-1: {"text": "x"}}}

    async def body() -> None:
        known = _known()
        assert await _values(known) == []
        runs.given[1][0] = {"token": "geheimhund"}
        known.handed(1, WORKER, {"input": {"password": "nordwind"}}, model=False)
        known.handed(1, WORKER, {"prompt": "Passwort: ostwind"}, model=True)
        assert await _values(known) == ["geheimhund", "nordwind", "ostwind"]
        assert await known.of(1, "worker/default/w2") is None
        assert await known.of(2, WORKER) is None
        known.close()
        assert await _values(known) is None

    asyncio.run(body())


def test_memory_is_bounded(runs: Runs, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(trace_known, "REMEMBERED", 3)
    monkeypatch.setattr(trace_known, "WAITING", 5)
    runs.given = {n: {-1: {}} for n in range(1, 10)}

    async def body() -> None:
        known = Known(None)  # type: ignore[arg-type]
        for run in range(1, 10):
            known.handed(run, WORKER, {}, model=False)
        assert len(known._runs) == 3  # noqa: PLR2004
        # There was no room to look through the last ones.
        assert await _values(known, 9) is None

    asyncio.run(body())


@pytest.mark.parametrize("size", [10, 1_500])
def test_tel_07_flow_control_goes_on_meanwhile(
    runs: Runs, monkeypatch: pytest.MonkeyPatch, size: int
) -> None:
    """60 runs at once, with a few or with a few hundred kilobytes each. The longest gap
    is printed (``-s``)."""
    rows = [{"id": n, "name": f"Muster {n}", "note": "harvest " * 8} for n in range(size)]
    runs.given = {n: {-1: {}} for n in range(1, 61)}
    texts = {-1: json.dumps({"text": "x " * 30 * size}), 0: json.dumps({"rows": rows})}

    async def read(_pool: Any, _run_id: int, known: Collection[int]) -> dict[int, str]:
        await asyncio.sleep(0)
        return {place: text for place, text in texts.items() if place not in known}

    monkeypatch.setattr(trace_known, "brought", read)
    longest = 0.0

    async def body() -> list[Any]:
        known, done = Known(None), asyncio.Event()  # type: ignore[arg-type]

        async def beat() -> None:
            nonlocal longest
            last = time.monotonic()
            while not done.is_set():
                await asyncio.sleep(0)
                now = time.monotonic()
                longest, last = max(longest, now - last), now

        beating = asyncio.create_task(beat())
        for run in runs.given:
            known.handed(run, WORKER, {"input": {"rows": rows}}, model=False)
        found = await asyncio.gather(*(known.of(run, WORKER) for run in runs.given))
        done.set()
        await beating
        known.close()
        return found

    found = asyncio.run(body())
    answered = sum(one is not None for one in found)
    print(f"{size}: gap {longest * 1000:.0f} ms, {answered} of 60 answered")  # noqa: T201
    assert size > 10 or answered == 60  # noqa: PLR2004
    assert longest < 0.5  # noqa: PLR2004
