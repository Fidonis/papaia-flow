"""Thumbs up and down on the result of a run (TEL-11; ADR 0245).

The receiver is a stand-in that checks every message against the schema of
the trace contract. The tests with a run need ``FLOW_TEST_DSN``.
"""

from __future__ import annotations

import asyncio
import base64
import json
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pytest
from api_support import HELLO, ApiRig, api_rig, auth, reset_api
from engine_support import dsn, require_dsn, run  # noqa: F401 - fixture
from interpreter_support import definition
from services_support import Rig, rig
from test_emergency import BEA, SUE, post
from test_run_traces import EVENT, PERSON, Traced, models, no_debug, traced
from trace_contract_support import quality, violations

from papaia_flow_access.model import FolderRole, SubjectKind
from papaia_flow_contract import tracing
from papaia_flow_interpreter.evaluator import Evaluator
from papaia_flow_services import erasure, platform_halt, run_ratings
from papaia_flow_services.api import PREFIX
from papaia_flow_services.commands import LocalControl
from papaia_flow_services.problems import ApiError
from papaia_flow_services.run_ratings import RunRatings, Sender, _shown
from papaia_flow_services.trace_modes import INSTALLATION, TraceModes, store

SECRET = "r" * 40
MODEL_RUN = definition(
    """
- {id: extract, type: llm@1, model: local-small, prompt: "${trigger.data.text}"}
"""
)
PLAIN_RUN = definition(
    """
- {id: keep, type: state.set@1, scope: workflow, key: last, value: "${trigger.data.text}"}
"""
)


@pytest.fixture(scope="module")
def evaluator() -> Iterator[Evaluator]:
    require_dsn()
    ev = Evaluator()
    try:
        yield ev
    finally:
        ev.close()


class Receiver:
    """Takes ratings as the add-on does, or answers what ``answer`` says."""

    def __init__(self) -> None:
        self.taken: list[tuple[str, str]] = []
        self.asked: list[str] = []
        self.headers: list[httpx.Headers] = []
        self.urls: list[str] = []
        self.text = ""
        self.answer: Callable[[str], Awaitable[int]] | None = None

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert violations("rating", body) == []
        self.headers.append(request.headers)
        self.urls.append(str(request.url))
        self.text += request.content.decode() + str(request.headers)
        self.asked.append(body["trace_id"])
        status = await self.answer(body["trace_id"]) if self.answer else 202
        if status < 300:  # noqa: PLR2004
            self.taken.append((body["trace_id"], body["rating"]))
        return httpx.Response(status)


def sender(receiver: Receiver, may: run_ratings.May | None = None) -> Sender:
    async def always(_run: int, _rating: str) -> bool:
        return True

    http = httpx.AsyncClient(transport=httpx.MockTransport(receiver))
    return Sender(http, "https://otel:4318/v1/ratings", may or always)


@dataclass
class Rated:
    r: Rig
    t: Traced
    receiver: Receiver
    ratings: RunRatings

    @property
    def sender(self) -> Sender:
        assert self.ratings.sender is not None
        return self.ratings.sender

    async def finished(self, text: str = MODEL_RUN) -> int:
        run_id = await self.r.start(text, EVENT)
        worker = await self.t.worker(local=models())
        assert await self.r.until(worker, run_id, {"succeeded", "failed"}) == "succeeded"
        return run_id

    async def trace(self, run_id: int) -> str:
        kept = tracing.TraceContext.parse((await self.r.env.layer.run(run_id)).own_trace)
        assert kept is not None
        return kept.trace_id

    async def rows(self) -> list[dict[str, Any]]:
        rows = await self.r.env.rows("SELECT * FROM flow_api.run_ratings ORDER BY run_id")
        return [dict(x) for x in rows]


@asynccontextmanager
async def rated(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> AsyncIterator[Rated]:
    await reset_api(dsn)
    async with rig(dsn, tmp_path, evaluator) as r:
        modes = TraceModes(r.env.pool, no_debug(r.env.pool))
        t = traced(r, modes=modes)
        receiver = Receiver()
        ratings = RunRatings(r.env.pool, r.env.layer, modes)
        ratings.sender = sender(receiver, ratings.may_leave)
        yield Rated(r, t, receiver, ratings)


# --- the right run, no person -----------------------------------------------


def test_tel_11_a_rating_belongs_to_its_run_and_names_no_person(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        async with rated(dsn, tmp_path, evaluator) as x:
            first, second = await x.finished(), await x.finished()
            assert await x.ratings.of(first) == _shown(first, None)
            await x.ratings.rate(second, "down")
            await x.ratings.rate(first, "up")
            assert await x.ratings.of(first) == _shown(first, "up")
            await x.sender.flush()
            assert x.receiver.taken == [
                (await x.trace(second), "down"),
                (await x.trace(first), "up"),
            ]
            assert PERSON not in x.receiver.text
            # What Flow keeps leads to nobody: the run and the thumb.
            assert await x.rows() == [
                {"run_id": first, "rating": "up"},
                {"run_id": second, "rating": "down"},
            ]

    run(body())


def test_tel_11_the_last_rating_counts_and_can_be_taken_back(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        async with rated(dsn, tmp_path, evaluator) as x:
            run_id = await x.finished()
            trace = await x.trace(run_id)
            # Changed while it waits: only the newest one leaves.
            await x.ratings.rate(run_id, "up")
            await x.ratings.rate(run_id, "down")
            await x.sender.flush()
            assert x.receiver.taken == [(trace, "down")]
            # A rating that another one replaced does not leave any more.
            assert not await x.ratings.may_leave(run_id, "up")
            await x.ratings.rate(run_id, "withdrawn")
            assert await x.ratings.of(run_id) == _shown(run_id, None)
            await x.sender.flush()
            assert x.receiver.taken[1:] == [(trace, "withdrawn")]
            assert await x.rows() == []

    run(body())


def test_tel_11_only_a_finished_run_with_a_model_and_a_trace_can_be_rated(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def refused(x: Rated, run_id: int) -> None:
        assert await x.ratings.of(run_id) == _shown(run_id, None, rateable=False)
        with pytest.raises(ApiError) as caught:
            await x.ratings.rate(run_id, "up")
        assert caught.value.code == "FLOW-API-NOT-FOUND"

    async def body() -> None:
        async with rated(dsn, tmp_path, evaluator) as x:
            await refused(x, 4711)  # no such run
            await refused(x, await x.finished(PLAIN_RUN))  # no model
            await refused(x, await x.r.start(MODEL_RUN, EVENT))  # not finished
            layer = x.r.env.layer
            own, layer.own_traces = layer.own_traces, None
            untraced = await x.finished()
            layer.own_traces = own
            await refused(x, untraced)
            held = await x.finished()
            await layer.restrict_run(held, True, actor="t", reason="art18")
            await refused(x, held)
            run_id = await x.finished()
            keep, x.ratings.sender = x.ratings.sender, None
            await refused(x, run_id)  # no receiver of ratings
            x.ratings.sender = keep
            assert (await x.ratings.of(run_id))["rateable"] is True
            await store(x.r.env.pool, INSTALLATION, tracing.OFF)
            await refused(x, run_id)
            await store(x.r.env.pool, INSTALLATION, tracing.QUALITY)
            await refused(x, run_id)  # its trace ended with the switch
            assert await x.rows() == []
            await x.sender.flush()
            assert x.receiver.asked == []

    run(body())


def test_tel_11_off_and_erasing_the_run_drop_a_rating_that_waits(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        async with rated(dsn, tmp_path, evaluator) as x:
            gone, off = await x.finished(), await x.finished()
            await x.ratings.rate(gone, "down")
            await erasure.erase(x.r.env.pool, x.r.env.layer, gone, actor="t", reason="art17")
            assert await x.rows() == []
            await x.ratings.rate(off, "down")
            await store(x.r.env.pool, INSTALLATION, tracing.OFF)
            await x.sender.flush()
            assert x.receiver.asked == []
            assert x.sender.waiting == 0
            with pytest.raises(ApiError):
                await x.ratings.rate(gone, "up")
            assert [row["run_id"] for row in await x.rows()] == [off]

    run(body())


# --- sending ----------------------------------------------------------------


def trace_id(n: int) -> str:
    return f"{n:032x}"


@dataclass
class Clock:
    now: float = 0.0
    _: Any = field(default=None, repr=False)

    def __call__(self) -> float:
        return self.now


def test_tel_11_a_rating_that_hangs_or_fails_does_not_hold_up_the_others(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(run_ratings, "SEND_S", 0.05)

    async def body() -> None:
        for bad in ("hangs", "fails"):
            receiver = Receiver()

            async def answer(trace: str, bad: str = bad) -> int:
                if trace == trace_id(1):
                    if bad == "hangs":
                        await asyncio.sleep(60)
                    return 500
                return 202

            receiver.answer = answer
            s = sender(receiver)
            for n in (1, 2, 3):
                s.add(n, trace_id(n), "up")
            assert await s.flush() is False
            assert [t for t, _ in receiver.taken] == [trace_id(2), trace_id(3)]
            assert s.waiting == 1

    run(body())


def test_tel_11_a_receiver_that_is_away_gets_a_pause_and_loses_nothing_within_the_hour() -> None:
    async def body() -> None:
        receiver, clock = Receiver(), Clock()
        status = 503

        async def answer(_trace: str) -> int:
            return status

        receiver.answer = answer
        s = sender(receiver)
        s.clock = clock
        for n in range(1, 11):
            s.add(n, trace_id(n), "up")
        assert await s.flush() is False
        assert len(receiver.asked) == run_ratings.FAILED_IN_A_ROW
        clock.now = run_ratings.MAX_AGE_S - 1
        s.add(11, trace_id(11), "down")
        status = 202
        assert await s.flush() is True
        assert len(receiver.taken) == 11  # noqa: PLR2004
        # Nothing waits longer than an hour, and a rating changed meanwhile
        # does not begin a new one.
        status = 503
        s.add(12, trace_id(12), "up")
        clock.now += run_ratings.MAX_AGE_S - 1
        s.add(12, trace_id(12), "down")
        clock.now += 2
        receiver.asked.clear()
        assert await s.flush() is True
        assert (receiver.asked, s.waiting) == ([], 0)

    run(body())


def test_tel_11_what_the_receiver_refuses_for_good_is_dropped_and_the_queue_is_bounded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(run_ratings, "QUEUE_MAX", 2)

    async def body() -> None:
        receiver = Receiver()

        async def answer(_trace: str) -> int:
            return 400

        receiver.answer = answer
        s = sender(receiver)
        for n in (1, 2, 3):
            s.add(n, trace_id(n), "up")
        s.add(1, trace_id(1), "down")  # a change still fits
        assert s.waiting == 2  # noqa: PLR2004
        assert await s.flush() is True
        assert len(receiver.asked) == 2  # noqa: PLR2004

    run(body())


def test_tel_11_a_change_while_it_is_sent_leaves_afterwards() -> None:
    async def body() -> None:
        receiver = Receiver()
        s = sender(receiver)

        async def answer(_trace: str) -> int:
            if len(receiver.asked) == 1:
                s.add(1, trace_id(1), "withdrawn")
            return 202

        receiver.answer = answer
        s.add(1, trace_id(1), "up")
        assert await s.flush() is True
        assert [value for _, value in receiver.taken] == ["up", "withdrawn"]

    run(body())


def test_tel_11_nothing_leaves_when_it_is_not_known_whether_it_may() -> None:
    async def body() -> None:
        receiver = Receiver()

        async def broken(_run: int, _rating: str) -> bool:
            raise OSError

        s = sender(receiver, broken)
        s.add(1, trace_id(1), "up")
        assert await s.flush() is False
        assert (receiver.asked, s.waiting) == ([], 1)

    run(body())


def test_tel_11_it_is_sent_in_the_background_and_once_more_at_the_stop() -> None:
    async def body() -> None:
        receiver, stop = Receiver(), asyncio.Event()
        s = sender(receiver)
        task = asyncio.create_task(s.run(stop))
        s.add(1, trace_id(1), "up")
        async with asyncio.timeout(5):
            while not receiver.taken:  # noqa: ASYNC110 - a stand-in, no event
                await asyncio.sleep(0.01)
        stop.set()
        s.add(2, trace_id(2), "down")
        await asyncio.wait_for(task, 1)
        await s.close()
        assert [t for t, _ in receiver.taken] == [trace_id(1), trace_id(2)]

    run(body())


@pytest.mark.parametrize("takes_s", [3600.0, 2.0])
def test_tel_11_a_silent_or_slow_receiver_does_not_hold_up_the_stop(takes_s: float) -> None:
    async def body() -> None:
        receiver, stop = Receiver(), asyncio.Event()

        async def answer(_trace: str) -> int:
            await asyncio.sleep(takes_s)
            return 202

        receiver.answer = answer
        s = sender(receiver)
        for n in range(1, 101):
            s.add(n, trace_id(n), "up")
        task = asyncio.create_task(s.run(stop))
        async with asyncio.timeout(5):
            while not receiver.asked:  # noqa: ASYNC110 - a stand-in, no event
                await asyncio.sleep(0.01)
        # In the middle of a request: the lead is given up right after this.
        loop = asyncio.get_running_loop()
        began = loop.time()
        stop.set()
        await task
        assert loop.time() - began < run_ratings.LAST_ASK_S + 0.5
        assert s.waiting == 100  # noqa: PLR2004
        await s.close()
        assert loop.time() - began < 5  # noqa: PLR2004

    run(body())


def test_tel_11_traces_and_ratings_end_together_within_five_seconds() -> None:
    """Both at their worst: the collector answers neither, the queue of the
    spans is full, and the database is slow to say what may still leave."""

    async def body() -> None:
        receiver, stop = Receiver(), asyncio.Event()

        async def silent(_trace: str) -> int:
            await asyncio.sleep(3600)
            return 202

        async def hangs(_request: httpx.Request) -> httpx.Response:
            await asyncio.sleep(3600)
            return httpx.Response(200)

        async def slow(_run: int, _rating: str) -> bool:
            await asyncio.sleep(0.05)
            return True

        receiver.answer = silent
        s = sender(receiver, slow)
        http = httpx.AsyncClient(transport=httpx.MockTransport(hangs))
        exporter = tracing.OtlpExporter(http, "https://otel:4318", modes=quality)
        tracer = tracing.Tracer("flow-control", exporter)
        for n in range(1, tracing.MAX_QUEUE + 1):
            with tracer.span(tracing.STEP, tracing.TraceContext.new(), run=n):
                pass
            if n <= 1000:  # noqa: PLR2004 - the bound of the ratings
                s.add(n, trace_id(n), "up")
        # As flow-control does: both, then the lead is given up, then the last try.
        both = asyncio.gather(tracer.run(stop, every_s=0.0), s.run(stop))
        await asyncio.sleep(0.1)
        loop = asyncio.get_running_loop()
        began = loop.time()
        stop.set()
        await both
        assert loop.time() - began < tracing.END_S + 0.5
        await s.close()
        assert loop.time() - began < 5  # noqa: PLR2004

    run(body())


def test_tel_11_the_last_try_sends_only_what_was_known_to_be_allowed() -> None:
    async def body() -> None:
        receiver, stop = Receiver(), asyncio.Event()

        async def one(run: int, _rating: str) -> bool:
            if run == 3:  # noqa: PLR2004
                raise OSError
            return run == 1

        s = sender(receiver, one)
        for n in (1, 2, 3):
            s.add(n, trace_id(n), "up")
        stop.set()
        await s.run(stop)
        await s.close()
        assert [t for t, _ in receiver.taken] == [trace_id(1)]

    run(body())


# --- the setting ------------------------------------------------------------


def test_tel_11_ratings_need_the_collector_and_a_secret_of_their_own(tmp_path: Path) -> None:
    async def body() -> None:
        good, empty, short = (tmp_path / n for n in ("good", "empty", "short"))
        good.write_text(SECRET)
        empty.write_text("")
        short.write_text("short")
        endpoint = {tracing.ENV_ENDPOINT: "https://otel:4318"}
        found = tracing.ratings_from_env(endpoint | {tracing.ENV_RATINGS_SECRET: str(good)})
        assert found is not None
        http, url = found
        assert url == "https://otel:4318/v1/ratings"
        sign_in = base64.b64encode(f"flow:{SECRET}".encode()).decode()
        assert http.headers["authorization"] == f"Basic {sign_in}"
        await http.aclose()
        for env in (
            {},
            endpoint,
            {tracing.ENV_RATINGS_SECRET: str(good)},
            # The secret of the traces is not the one of the ratings.
            endpoint | {tracing.ENV_SECRET: str(good)},
            endpoint | {tracing.ENV_RATINGS_SECRET: str(empty)},
            endpoint | {tracing.ENV_RATINGS_SECRET: str(short)},
            endpoint | {tracing.ENV_RATINGS_SECRET: str(tmp_path / "none")},
            {tracing.ENV_ENDPOINT: "http://otel", tracing.ENV_RATINGS_SECRET: str(good)},
        ):
            assert tracing.ratings_from_env(env) is None

    run(body())


# --- the API ----------------------------------------------------------------


class Kept(RunRatings):
    """The ratings of flow-control for runs the API rig cannot finish."""

    async def _trace(self, run_id: int) -> str | None:
        return trace_id(run_id)


async def _rate(r: ApiRig, run_id: int, rating: Any, *roles: str, **who: Any) -> Any:
    url = f"{PREFIX}/runs/{run_id}/rating"
    return await r.http.put(url, json={"rating": rating}, headers=auth(*roles, **who))


@asynccontextmanager
async def rating_api(dsn: str) -> AsyncIterator[tuple[ApiRig, Receiver, int]]:  # noqa: F811
    async with api_rig(dsn) as r:
        r.api.collector = True
        await r.apply(HELLO)
        run_id = await r.start()
        control, receiver = r.api.control, Receiver()
        assert isinstance(control, LocalControl)
        modes = TraceModes(r.env.pool, control.trace_debug)
        control.ratings = Kept(r.env.pool, r.env.layer, modes)
        control.ratings.sender = sender(receiver)
        yield r, receiver, run_id


def test_tel_11_who_sees_the_run_rates_it_and_nothing_names_the_person(
    dsn: str,  # noqa: F811
) -> None:
    async def body() -> None:
        async with rating_api(dsn) as (r, receiver, run_id):
            url = f"{PREFIX}/runs/{run_id}/rating"
            starter = auth("flow-user")
            assert (await r.http.get(url, headers=starter)).json() == _shown(run_id, None)
            marks = await r.env.rows("SELECT count(*) AS n FROM flow_gov.chain")
            tables = ("flow_api.idempotency", "flow_api.commands")
            before = [(await r.env.rows(f"SELECT count(*) AS n FROM {t}"))[0]["n"] for t in tables]  # noqa: S608 - fixed names
            answer = await _rate(r, run_id, "down", "flow-user")
            assert (answer.status_code, answer.json()["rating"]) == (200, "down")
            # Everybody who sees the result sees the one rating.
            again = (await r.http.get(url, headers=starter)).json()
            assert again == _shown(run_id, "down")
            # Neither a stored request nor an entry ties the person to it.
            after = [(await r.env.rows(f"SELECT count(*) AS n FROM {t}"))[0]["n"] for t in tables]  # noqa: S608 - fixed names
            assert after == before
            assert await r.env.rows("SELECT count(*) AS n FROM flow_gov.chain") == marks
            assert (await _rate(r, run_id, "withdrawn", "flow-user")).json()["rating"] is None
            for wrong in ("maybe", "", None, 1, ["up"]):
                assert (await _rate(r, run_id, wrong, "flow-user")).status_code == 400
            more = {"rating": "up", "comment": "x"}
            assert (await r.http.put(url, json=more, headers=starter)).status_code == 400
            await r.api.control.ratings.sender.flush()  # type: ignore[attr-defined]
            assert receiver.taken == [(trace_id(run_id), "withdrawn")]

    run(body())


def test_tel_11_who_does_not_see_the_run_cannot_rate_it(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with rating_api(dsn) as (r, _, run_id):
            stranger = await _rate(r, run_id, "up", "flow-user", sub="P-stranger")
            assert stranger.status_code == 404
            assert (await _rate(r, 4711, "up", "flow-admin", sub="adm")).status_code == 404
            assert await r.env.rows("SELECT * FROM flow_api.run_ratings") == []

    run(body())


def test_tel_11_who_sees_only_the_times_of_a_run_neither_reads_nor_changes_its_rating(
    dsn: str,  # noqa: F811
) -> None:
    async def body() -> None:
        async with rating_api(dsn) as (r, _, run_id):
            assert (await _rate(r, run_id, "up", "flow-user")).status_code == 200
            url = f"{PREFIX}/runs/{run_id}"
            for role, sub in (("flow-auditor", "P-audit"), ("flow-operator", "P-op")):
                who = auth(role, sub=sub)
                shown = await r.http.get(url, headers=who)
                assert (shown.status_code, shown.json().get("payload_view") == "full") == (
                    200,
                    False,
                )
                assert (await r.http.get(url + "/rating", headers=who)).status_code == 404
                assert (await _rate(r, run_id, "down", role, sub=sub)).status_code == 404
            kept = await r.env.rows("SELECT rating FROM flow_api.run_ratings")
            assert [x["rating"] for x in kept] == ["up"]

    run(body())


@pytest.mark.parametrize("way", ["support view", "break-glass"])
def test_tel_11_a_view_opened_for_help_is_not_enough_to_rate(
    dsn: str,  # noqa: F811
    way: str,
) -> None:
    """Both show the whole result for a limited time; neither reads nor
    changes its rating."""

    async def body() -> None:
        async with rating_api(dsn) as (r, _, run_id):
            assert (await _rate(r, run_id, "up", "flow-user")).status_code == 200
            who: dict[str, Any]
            if way == "support view":
                role, who = "flow-user", SUE
                await r.api.access.bind(
                    SubjectKind.PERSON, "P-sue", "/", FolderRole.SUPPORT, "dev", "rig"
                )
                opened = await post(
                    r, f"/runs/{run_id}/support-view", {"reason": "ticket"}, role, **who
                )
            else:
                role, who = "flow-breakglass", BEA
                made = await post(r, "/breakglass", {"reason": "x", "minutes": 30}, role, **who)
                assert made.status_code == 201, made.text
                confirm = f"/breakglass/{made.json()['id']}/confirm"
                opened = await post(r, confirm, {"reason": "ok"}, "flow-admin", sub="adm")
            assert opened.status_code < 300, opened.text  # noqa: PLR2004
            url = f"{PREFIX}/runs/{run_id}"
            shown = await r.http.get(url, headers=auth(role, **who))
            assert shown.json()["payload_view"] == "full"
            asked = await r.http.get(url + "/rating", headers=auth(role, **who))
            assert asked.status_code == 404
            assert (await _rate(r, run_id, "down", role, **who)).status_code == 404
            kept = await r.env.rows("SELECT rating FROM flow_api.run_ratings")
            assert [x["rating"] for x in kept] == ["up"]

    run(body())


def test_tel_11_it_stays_possible_while_the_platform_is_halted(
    dsn: str,  # noqa: F811
    tmp_path: Path,
) -> None:
    async def body() -> None:
        async with rating_api(dsn) as (r, _, run_id):
            # A mount that is missing counts as an active halt.
            r.api.control.halt = platform_halt.HaltWatch(tmp_path / "missing")  # type: ignore[attr-defined]
            assert (await _rate(r, run_id, "up", "flow-user")).status_code == 200

    run(body())


def test_tel_11_without_the_add_on_there_is_nothing_to_rate(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await r.apply(HELLO)
            run_id = await r.start()
            url = f"{PREFIX}/runs/{run_id}"
            before = (await r.http.get(url, headers=auth("flow-user"))).json()
            assert "rating" not in before
            for collector in (False, True):
                r.api.collector = collector
                assert (await _rate(r, run_id, "up", "flow-user")).status_code == 404
                shown = await r.http.get(url + "/rating", headers=auth("flow-user"))
                # No error for the page, only nothing to show.
                assert (shown.status_code, shown.json()) == (
                    200,
                    _shown(run_id, None, rateable=False),
                )
            assert await r.env.rows("SELECT * FROM flow_api.run_ratings") == []

    run(body())
