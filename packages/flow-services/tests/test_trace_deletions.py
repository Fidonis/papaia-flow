"""The traces of erased runs are deleted at the collector (TEL-08, TEL-21;
ADR 0243). The collector keeps what it gets, as the one of the telemetry add-on.

The tests need ``FLOW_TEST_DSN``.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import json
import logging
import time
from collections.abc import AsyncIterator, Callable, Collection, Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
from api_support import api_rig, auth, reset_api
from engine_support import Env, dsn, engine, queue_traces, require_dsn, run  # noqa: F401 - fixture
from interpreter_support import definition
from services_support import rig
from test_run_traces import EVENT, FLOW, Traced, _files, models, no_debug, traced
from trace_contract_support import flatten, spans, violations

from papaia_flow_contract import tracing
from papaia_flow_contract.metrics import Registry
from papaia_flow_engine import trace_deletions as stored
from papaia_flow_interpreter.evaluator import Evaluator
from papaia_flow_services import erasure, trace_deletions
from papaia_flow_services.api import PREFIX
from papaia_flow_services.control import delete_traces
from papaia_flow_services.ops_metrics import ControlMetrics
from papaia_flow_services.retention import RunPurge, RunRetention
from papaia_flow_services.run_ratings import Sender
from papaia_flow_services.trace_deletions import MAX_IDS, SECOND_AFTER, Deletions, together
from papaia_flow_services.trace_modes import INSTALLATION, TraceModes, store

URL = "https://otel:4318/v1/deletions"
Answer = Callable[[list[str]], httpx.Response | Exception]


def trace(number: int) -> str:
    return f"{number:032x}"


def fine(_ids: list[str]) -> httpx.Response:
    return httpx.Response(200, json={})


def pending(_ids: list[str]) -> httpx.Response:
    return httpx.Response(503, json={"error": "deletion_pending"})


class Receiver:
    """Takes deletions; ``answer`` says what it makes of them. Every message is
    checked against the schema of the contract."""

    def __init__(self, answer: Answer = fine) -> None:
        self.answer = answer
        self.got: list[list[str]] = []
        self.done: list[str] = []
        self.http = httpx.AsyncClient(transport=httpx.MockTransport(self._take))

    def _take(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert violations("deletion", body) == []
        self.got.append(body["trace_ids"])
        answer = self.answer(body["trace_ids"])
        if isinstance(answer, Exception):
            raise answer
        if answer.status_code == 200:  # noqa: PLR2004
            self.done += body["trace_ids"]
        return answer


class Clock:
    def __init__(self) -> None:
        self.at = dt.datetime.now(dt.UTC) + dt.timedelta(seconds=5)

    def __call__(self) -> dt.datetime:
        return self.at

    def later(self, **delta: float) -> None:
        self.at += dt.timedelta(**delta)


@pytest.fixture(scope="module")
def evaluator() -> Iterator[Evaluator]:
    require_dsn()
    ev = Evaluator()
    try:
        yield ev
    finally:
        ev.close()


async def _queued(env: Env, *numbers: int) -> None:
    await queue_traces(env.pool, list(numbers))


@asynccontextmanager
async def sending(
    dsn: str,  # noqa: F811
    receiver: Receiver,
    count: int = 0,
) -> AsyncIterator[tuple[Env, Deletions, Clock]]:
    async with engine(dsn) as env:
        clock = Clock()
        await _queued(env, *range(1, count + 1))
        yield env, Deletions(env.pool, receiver.http, URL, clock), clock


# --- twice ------------------------------------------------------------------


def test_tel_08_each_deletion_is_sent_twice_and_then_forgotten(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        receiver = Receiver()
        async with sending(dsn, receiver, 3) as (env, deletions, clock):
            every = [trace(n) for n in (1, 2, 3)]
            assert await deletions.flush()
            assert receiver.got == [every]
            clock.at += SECOND_AFTER - dt.timedelta(seconds=1)
            assert await deletions.flush()
            assert len(receiver.got) == 1
            assert await trace_deletions.waiting(env.pool) == 3  # noqa: PLR2004
            clock.later(seconds=2)
            await deletions.flush()
            assert receiver.got == [every, every]
            assert await trace_deletions.waiting(env.pool) == 0

    run(body())


def test_tel_08_a_message_has_at_most_1000(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        receiver = Receiver()
        async with sending(dsn, receiver, 2100) as (_, deletions, _clock):
            await deletions.flush()
            assert [len(ids) for ids in receiver.got] == [MAX_IDS, MAX_IDS, 100]
            assert len(set(receiver.done)) == 2100  # noqa: PLR2004

    run(body())


@pytest.mark.parametrize("step", [1, 2])
def test_tel_08_the_step_outlives_a_restart(dsn: str, step: int) -> None:  # noqa: F811
    """A new process goes on where the last one stopped, also in the middle of a
    request."""

    async def body() -> None:
        receiver = Receiver()
        async with sending(dsn, receiver, 2) as (env, deletions, clock):
            if step == 2:  # noqa: PLR2004
                await deletions.flush()
                clock.at += SECOND_AFTER
            reached, never = asyncio.Event(), asyncio.Event()

            async def hang(_request: httpx.Request) -> httpx.Response:
                reached.set()
                await never.wait()
                raise AssertionError

            http = httpx.AsyncClient(transport=httpx.MockTransport(hang))
            killed = Deletions(env.pool, http, URL, clock)
            stop = asyncio.Event()
            task = asyncio.create_task(killed.run(stop))
            await asyncio.wait_for(reached.wait(), 5)
            stop.set()
            # It does not wait for the collector (at most 3 s, ADR 0240).
            await asyncio.wait_for(task, 1)
            assert await trace_deletions.waiting(env.pool) == 2  # noqa: PLR2004
            after = Deletions(env.pool, receiver.http, URL, clock)
            await after.flush()
            clock.at += SECOND_AFTER
            await after.flush()
            assert await trace_deletions.waiting(env.pool) == 0
            assert len(receiver.got) == 2  # noqa: PLR2004

    run(body())


# --- a collector that fails (TEL-07) ----------------------------------------


@pytest.mark.parametrize(
    "failure",
    [
        httpx.Response(500),
        httpx.Response(503),
        httpx.Response(202),
        httpx.Response(413),
        httpx.ReadTimeout("slow"),
        httpx.RemoteProtocolError("gone"),
    ],
    ids=["500", "503", "202", "413", "timeout", "broken"],
)
def test_tel_08_one_trace_that_always_fails_holds_up_no_other(
    dsn: str,  # noqa: F811
    caplog: pytest.LogCaptureFixture,
    failure: httpx.Response | Exception,
) -> None:
    """In the middle of others, through both times and over a restart."""
    bad = trace(7)

    def answer(ids: list[str]) -> httpx.Response | Exception:
        return failure if bad in ids else fine(ids)

    async def body() -> None:
        receiver = Receiver(answer)
        async with sending(dsn, receiver, 64) as (env, deletions, clock):
            for _ in range(20):
                await deletions.flush()
                clock.later(seconds=301)
            assert sorted(set(receiver.done)) == [trace(n) for n in range(1, 65) if n != 7]  # noqa: PLR2004
            assert await trace_deletions.waiting(env.pool) == 1
            assert receiver.got[-1] == [bad]
            # A new one does not wait behind it, nor does a new process forget it.
            await _queued(env, 100)
            after = Deletions(env.pool, receiver.http, URL, clock)
            seen = len(receiver.got)
            await after.flush()
            assert receiver.got[seen : seen + 2] == [[trace(100)], [bad]]
            receiver.answer = fine
            for _ in range(3):
                clock.later(seconds=301)
                await after.flush()
            assert await trace_deletions.waiting(env.pool) == 0

    with caplog.at_level(logging.DEBUG):
        run(body())
    told = [r.getMessage() for r in caplog.records if r.name == "papaia.flow.traces"]
    assert any("1 traces cannot be deleted" in line for line in told)
    assert bad not in "\n".join(r.getMessage() for r in caplog.records)


@pytest.mark.parametrize(
    "failure",
    [httpx.ConnectError("away"), httpx.Response(401), httpx.Response(404)],
    ids=["away", "401", "404"],
)
def test_tel_07_a_collector_that_is_away_costs_nothing_but_time(
    dsn: str,  # noqa: F811
    failure: httpx.Response | Exception,
) -> None:
    """It says nothing about the traces: they stay together and keep their place."""

    async def body() -> None:
        receiver = Receiver(lambda _ids: failure)
        async with sending(dsn, receiver, 2500) as (env, deletions, clock):
            assert not await deletions.flush()
            assert len(receiver.got) == 1
            receiver.answer = fine
            assert await deletions.flush()
            assert [len(ids) for ids in receiver.got] == [1000, 1000, 1000, 500]
            assert (await stored.still_open(env.pool)).stuck == 0
            del clock

    run(body())


def test_tel_07_the_pause_grows_and_ends(monkeypatch: pytest.MonkeyPatch) -> None:
    slept: list[float] = []

    async def sleep(seconds: float) -> None:
        slept.append(seconds)
        if len(slept) == 12:  # noqa: PLR2004
            raise KeyboardInterrupt

    answers = iter([False] * 10 + [True, False])
    deletions = Deletions(None, None, URL)  # type: ignore[arg-type]

    async def flush() -> bool:
        return next(answers)

    monkeypatch.setattr(deletions, "flush", flush)
    monkeypatch.setattr(asyncio, "sleep", sleep)
    with pytest.raises(KeyboardInterrupt):
        asyncio.run(deletions._loop())
    assert slept == [1, 2, 4, 8, 16, 32, 64, 128, 256, 300, 10, 1]
    assert [together(n) for n in (0, 1, 5, 9, 10, 99)] == [1000, 500, 31, 1, 1, 1]


# --- every way a run goes ---------------------------------------------------


async def _finished(t: Traced, tmp_path: Path) -> int:
    await _files(t, tmp_path)
    run_id = await t.r.start(FLOW, EVENT)
    worker = await t.worker(local=models())
    assert await t.r.until(worker, run_id, {"succeeded", "failed"}) == "succeeded"
    return run_id


@pytest.mark.parametrize("way", ["erased", "retention", "dropped"])
def test_tel_08_tel_21_nothing_of_an_erased_run_is_left(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
    way: str,
) -> None:
    """What the collector has of the run is deleted, and what waits in Flow does
    not follow."""

    async def body() -> None:
        await reset_api(dsn)
        async with rig(dsn, tmp_path, evaluator) as r:
            t = traced(r, modes=TraceModes(r.env.pool, no_debug(r.env.pool)))
            run_id = await _finished(t, tmp_path)
            own = tracing.TraceContext.parse((await r.env.layer.run(run_id)).own_trace)
            assert own is not None
            # A part has left, the rest waits in the worker.
            await t.traces.collect()
            await t.tracers[0].flush()
            held = {s["traceId"] for b in t.collector.bodies for s in spans(flatten(b))}
            assert held == {own.trace_id}
            sent = len(t.collector.bodies)
            if way == "retention":
                at_once = RunRetention(0, 0)
                assert (await RunPurge(r.env.pool, r.env.layer, at_once).sweep())[0] == 1
            else:
                await erasure.erase_run(r.env.pool, r.env.layer, run_id, actor="t", reason="t")
            if way == "dropped":
                gone = await r.env.layer.drop_runs(dt.datetime.now(dt.UTC))
                assert gone == [run_id]
            for tracer in t.tracers:
                await tracer.flush()
            assert len(t.collector.bodies) == sent
            receiver, clock = Receiver(), Clock()
            deletions = Deletions(r.env.pool, receiver.http, URL, clock)
            await deletions.flush()
            clock.at += SECOND_AFTER
            await deletions.flush()
            assert receiver.got == [[own.trace_id], [own.trace_id]]
            assert await trace_deletions.waiting(r.env.pool) == 0
            if way != "dropped":
                view = await r.env.layer.run(run_id)
                assert (view.own_trace, view.traceparent) == (None, None)

    run(body())


def test_tel_08_off_deletes_what_was_sent_before(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        await reset_api(dsn)
        receiver = Receiver()
        async with sending(dsn, receiver, 1) as (env, deletions, _):
            await store(env.pool, INSTALLATION, tracing.OFF)
            await deletions.flush()
            assert receiver.done == [trace(1)]

    run(body())


def test_tel_01_without_a_collector_an_erasure_is_as_before(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        await reset_api(dsn)
        async with rig(dsn, tmp_path, evaluator) as r:
            run_id = await r.start(definition("- {id: done, type: end@1, outcome: succeeded}"))
            await erasure.erase_run(r.env.pool, r.env.layer, run_id, actor="t", reason="t")
            assert await trace_deletions.waiting(r.env.pool) == 0
            assert await delete_traces({}, r.env.pool) is None

    run(body())


# --- settings, numbers ------------------------------------------------------


def test_tel_08_what_is_open_is_told(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """At the start without a receiver, in the metrics and to administrators."""
    empty = tmp_path / "deletions.secret"
    empty.write_text("", encoding="ascii")
    env = {
        tracing.ENV_ENDPOINT: "https://otel:4318",
        tracing.ENV_DELETIONS_SECRET: str(empty),
    }

    async def body() -> None:
        async with api_rig(dsn) as r:
            r.api.collector = True
            url, headers = PREFIX + "/trace-mode", auth("flow-admin")
            assert (await r.http.get(url, headers=headers)).json() == {"mode": "quality"}
            await _queued(r.env, 1, 2)
            shown = (await r.http.get(url, headers=headers)).json()
            assert shown == {"mode": "quality", "open_deletions": 2}
            assert await delete_traces(env, r.env.pool) is None
            registry = Registry()
            await ControlMetrics(r.env.pool, registry)._trace_deletions()
            assert "flow_trace_deletions_open 2" in await registry.render()

    with caplog.at_level(logging.WARNING):
        run(body())
    assert "2 traces wait to be deleted" in caplog.text


def test_deletions_sign_in_with_a_secret_of_their_own(tmp_path: Path) -> None:
    secrets = {}
    for name in ("otlp", "ratings", "deletions"):
        secrets[name] = tmp_path / name
        secrets[name].write_text(name.ljust(32, "x"), encoding="ascii")
    env = {
        tracing.ENV_ENDPOINT: "https://otel:4318",
        tracing.ENV_SECRET: str(secrets["otlp"]),
        tracing.ENV_RATINGS_SECRET: str(secrets["ratings"]),
    }
    assert tracing.deletions_from_env(env) is None
    found = tracing.deletions_from_env(
        {**env, tracing.ENV_DELETIONS_SECRET: str(secrets["deletions"])}
    )
    assert found is not None
    http, url = found
    assert url == URL
    expected = httpx.BasicAuth("flow", "deletions".ljust(32, "x"))._auth_header
    assert http.headers["authorization"] == expected
    for changed in ({tracing.ENV_ENDPOINT: ""}, {tracing.ENV_DELETIONS_SECRET: "/none"}):
        every = {**env, tracing.ENV_DELETIONS_SECRET: str(secrets["deletions"]), **changed}
        assert tracing.deletions_from_env(every) is None


def test_the_message_has_the_form_of_the_contract() -> None:
    assert violations("deletion", {"trace_ids": [trace(1)]}) == []
    refused: tuple[dict[str, Any], ...] = (
        {"trace_ids": []},
        {"trace_ids": [trace(1)], "person": "x"},
        {"trace_ids": ["x"]},
    )
    for wrong in refused:
        assert violations("deletion", wrong)


class Hangs(httpx.AsyncBaseTransport):
    """A receiver that answers nothing and does not even let go of its connection."""

    def __init__(self) -> None:
        self.asked = 0

    async def handle_async_request(self, _request: httpx.Request) -> httpx.Response:
        self.asked += 1
        await asyncio.sleep(3600)
        raise AssertionError

    async def aclose(self) -> None:
        await asyncio.sleep(3600)


def test_tel_07_every_sender_has_ended_four_seconds_after_the_stop(dsn: str) -> None:  # noqa: F811
    """Traces, deletions and ratings at their worst, in the order of flow-control: all three
    end, the lead is given up, and only then the ratings try once more."""

    async def quality(runs: Collection[int]) -> dict[int, tracing.Mode]:
        return dict.fromkeys(runs, tracing.Mode())

    async def slow(_run: int, _rating: str) -> bool:
        await asyncio.sleep(0.05)
        return True

    async def body() -> None:
        async with engine(dsn) as env:
            await _queued(env, *range(1, 2001))
            hangs = [Hangs(), Hangs(), Hangs()]
            traced_by, orders, rated = (httpx.AsyncClient(transport=one) for one in hangs)
            exporter = tracing.OtlpExporter(traced_by, "https://otel:4318", modes=quality)
            tracer = tracing.Tracer("flow-control", exporter)
            deletions = Deletions(env.pool, orders, URL)
            ratings = Sender(rated, "https://otel:4318/v1/ratings", slow)
            for n in range(1, tracing.MAX_QUEUE + 1):
                with tracer.span(tracing.STEP, tracing.TraceContext.new(), run=n):
                    pass
                if n <= 1000:  # noqa: PLR2004 - the bound of the ratings
                    ratings.add(n, trace(n), "up")
            stop, loop = asyncio.Event(), asyncio.get_running_loop()
            senders = (tracer.run(stop, every_s=0.0), deletions.run(stop), ratings.run(stop))
            every = asyncio.gather(*senders)
            async with asyncio.timeout(10):
                while not all(one.asked for one in hangs):  # noqa: ASYNC110 - stand-ins
                    await asyncio.sleep(0.01)
            began = loop.time()
            stop.set()
            await every
            led = loop.time() - began
            await ratings.close()
            took = loop.time() - began
            print(f"led {led:.2f} s, ended after {took:.2f} s")  # noqa: T201 - a measurement
            assert led < tracing.END_S + 0.5
            assert took <= tracing.ALL_ENDED_S
            # Nothing of the deletions is lost.
            assert await trace_deletions.waiting(env.pool) == 2000  # noqa: PLR2004

    run(body())


def test_tel_07_the_stop_does_not_wait_for_a_database_that_hangs(
    dsn: str,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def stubborn(*_args: Any) -> Any:
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.sleep(3600)
        await asyncio.sleep(1)  # the driver waits for the server before it gives up

    async def body() -> None:
        async with engine(dsn) as env:
            monkeypatch.setattr(stored, "due", stubborn)
            stop = asyncio.Event()
            work = asyncio.create_task(Deletions(env.pool, Receiver().http, URL).run(stop))
            await asyncio.sleep(0.05)
            began = time.monotonic()
            stop.set()
            await work
            assert time.monotonic() - began < 0.8  # noqa: PLR2004 - both bounds and some air

    run(body())
