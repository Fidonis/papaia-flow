"""The content of spans is looked through beside the steps (TEL-07, TEL-20; ADR 0242)."""

from __future__ import annotations

import asyncio
import gc
import threading
import time
from typing import Any

import pytest
from test_trace_texts import ENDLESS, LONG, MARKER, OPEN, RECORDS
from trace_contract_support import notice

from papaia_flow_contract import tracing
from papaia_flow_contract.trace_content import RESULT
from papaia_flow_services import trace_preparation
from papaia_flow_services.trace_content import MOST, CallContent, of_call
from papaia_flow_services.trace_credentials import Search
from papaia_flow_services.trace_preparation import Preparation


async def nothing_named(_run: int) -> dict[str, Any]:
    return {"known": []}


def _span(run: int = 1) -> tracing.Span:
    return tracing.Span(tracing.TOOL, tracing.TraceContext.new(), "00f067aa0ba902b7", 3, 1, run=run)


def _call(output: Any, **more: Any) -> CallContent:
    call = {"config": {"input": {"q": 1}}}
    found = of_call(call, OPEN, model=False, output=output, succeeded=True, **more)
    assert found is not None
    return found


def _result(span: tracing.Span) -> str:
    assert span.content is not None
    return span.content.fields[RESULT]


def test_tel_20_what_was_found_first_is_known_afterwards() -> None:
    """In the order the calls ended, per run."""

    async def go() -> list[tracing.Span]:
        sent: list[tracing.Span] = []
        work = Preparation(sent.append, nothing_named)
        work.add(_span(), _call({"password": MARKER, "rows": RECORDS}))
        work.add(_span(), _call({"text": f"again {MARKER}"}))
        work.add(_span(2), _call({"text": f"another {MARKER}"}))
        assert sent == []
        await work.settle(30)
        return sent

    first, second, other = asyncio.run(go())
    assert MARKER not in _result(first) + _result(second)
    assert "again" in _result(second)
    assert MARKER in _result(other)


def test_tel_20_connected_runs_share_what_was_found() -> None:
    async def ask(run: int) -> dict[str, Any]:
        return {"runs": [1, 2] if run < 3 else [run], "known": []}  # noqa: PLR2004

    async def go() -> list[tracing.Span]:
        sent: list[tracing.Span] = []
        work = Preparation(sent.append, ask)
        work.add(_span(1), _call({"password": MARKER}))
        work.add(_span(2), _call({"text": f"below {MARKER}"}))
        work.add(_span(3), _call({"text": f"another {MARKER}"}))
        await work.settle(30)
        return sent

    _, below, other = asyncio.run(go())
    assert "below" in _result(below) and MARKER not in _result(below)
    assert MARKER in _result(other)


@pytest.mark.parametrize("known_by", ["setting", "token", "name", "not clear"])
@pytest.mark.parametrize("how", ["error", "nothing", "no room"])
@pytest.mark.parametrize(("first", "second"), [(7, 7), (7, 3), (3, 7)])
def test_tel_20_a_question_without_an_answer_loses_nothing(
    monkeypatch: pytest.MonkeyPatch, known_by: str, how: str, first: int, second: int
) -> None:
    """The first call of a run, of a subflow or of the run a later one continues: what it
    brought is known as soon as flow-control names the connected runs."""
    word = "moorhuhnpfad"
    brought: dict[str, dict[str, Any]] = {
        "setting": {"settings": {"user": word}},
        "token": {"given_with": (word,)},
        "name": {},
        "not clear": {},
    }
    output = {
        "setting": {"text": "harvest"},
        "token": {"text": word},
        "name": {"password": word},
        "not clear": {"text": f"Passwort:\n\n{word}"},
    }[known_by]
    asked = 0

    async def ask(_run: int) -> dict[str, Any]:
        nonlocal asked
        asked += 1
        if asked == 1 and how == "error":
            raise TimeoutError
        return {} if asked == 1 and how == "nothing" else {"runs": [3, 7], "known": []}

    async def go() -> list[tracing.Span]:
        sent: list[tracing.Span] = []
        work = Preparation(sent.append, ask)
        with monkeypatch.context() as full:
            if how == "no room":
                full.setattr(trace_preparation, "WAITING", 0)
            work.add(_span(first), _call(output, **brought[known_by]))
            await work.settle(30)
        for run in (second, first):
            work.add(_span(run), _call({"text": f"harvest {word}"}))
        await work.settle(30)
        return sent

    spans = asyncio.run(go())
    assert len(spans) == 3  # noqa: PLR2004
    assert word not in str([_result(span) for span in spans])
    # What was not looked through at all, or not clear, leaves the rest unknown.
    shown = how != "no room" and known_by != "not clear"
    assert all(("harvest" in _result(span)) == shown for span in spans[1:])


def test_tel_20_a_call_without_room_counts_while_another_is_looked_through(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    look = CallContent.look

    def slow(self: CallContent, search: Search) -> Any:
        time.sleep(0.1)
        return look(self, search)

    monkeypatch.setattr(CallContent, "look", slow)

    async def go() -> list[tracing.Span]:
        sent: list[tracing.Span] = []
        work = Preparation(sent.append, nothing_named)
        work.add(_span(), _call({"a": "harvest"}))
        await asyncio.sleep(0.05)
        monkeypatch.setattr(trace_preparation, "WAITING", 0)
        work.add(_span(), _call({"password": MARKER}))
        monkeypatch.setattr(trace_preparation, "WAITING", 64)
        await work.settle(30)
        work.add(_span(), _call({"a": "harvest"}))
        await work.settle(30)
        return sent

    assert _result(asyncio.run(go())[-1]) == notice(None)


@pytest.mark.parametrize("how", ["error", "nothing", "late"])
def test_tel_07_without_an_answer_nothing_shows(caplog: pytest.LogCaptureFixture, how: str) -> None:
    async def ask(_run: int) -> dict[str, Any]:
        if how == "error":
            raise ValueError(MARKER)
        if how == "late":
            await asyncio.sleep(60)
        return {}

    async def go() -> tuple[list[tracing.Span], float]:
        sent: list[tracing.Span] = []
        work = Preparation(sent.append, ask)
        work.add(_span(), _call({"a": "harvest"}))
        started = time.monotonic()
        await work.settle(0.05 if how == "late" else 30)
        return sent, time.monotonic() - started

    (span,), took = asyncio.run(go())
    assert _result(span) == notice(None)
    assert MARKER not in caplog.text
    assert took < 1


def test_tel_07_it_runs_in_a_thread_of_its_own(monkeypatch: pytest.MonkeyPatch) -> None:
    threads = set()
    look = CallContent.look

    def noted(self: CallContent, search: Search) -> Any:
        threads.add(threading.get_ident())
        return look(self, search)

    monkeypatch.setattr(CallContent, "look", noted)

    async def go() -> None:
        work = Preparation(lambda _span: None, nothing_named)
        for run in range(5):
            work.add(_span(run), _call({"a": "b"}))
        await work.settle(30)

    asyncio.run(go())
    assert len(threads) == 1
    assert threading.get_ident() not in threads


def test_without_room_the_content_goes_and_the_span_stays(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(trace_preparation, "WAITING", 2)

    async def go() -> list[tracing.Span]:
        sent: list[tracing.Span] = []
        work = Preparation(sent.append, nothing_named)
        for _ in range(3):
            work.add(_span(), _call({"a": "harvest"}))
        await work.settle(30)
        work.add(_span(), _call({"a": "harvest"}))
        await work.settle(30)
        return sent

    full, *rest = asyncio.run(go())
    assert _result(full) == notice(None)
    # What it could have taught is missing, so the others of the run show nothing.
    assert {_result(span) for span in rest} == {notice(None)}
    assert len(rest) == 3  # noqa: PLR2004


@pytest.mark.parametrize("how", ["stop", "error"])
def test_what_was_not_looked_through_is_replaced(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, how: str
) -> None:
    def look(_self: CallContent, _search: Search) -> Any:
        if how == "error":
            raise ValueError(MARKER)
        time.sleep(0.5)

    monkeypatch.setattr(CallContent, "look", look)

    async def go() -> tuple[list[tracing.Span], float]:
        sent: list[tracing.Span] = []
        work = Preparation(sent.append, nothing_named)
        for _ in range(3):
            work.add(_span(), _call({"a": MARKER}))
        started = time.monotonic()
        await work.settle(0.05 if how == "stop" else 30)
        return sent, time.monotonic() - started

    sent, took = asyncio.run(go())
    assert [_result(span) for span in sent] == [notice(None)] * 3
    assert MARKER not in caplog.text
    if how == "stop":
        assert took < 0.4  # noqa: PLR2004 - it does not wait for the thread


async def _longest_gap(calls: list[CallContent]) -> tuple[float, list[tracing.Span]]:
    """Of the loop, while ``calls`` end at the same moment and are looked through."""
    sent: list[tracing.Span] = []
    work = Preparation(sent.append, nothing_named)
    longest, done = 0.0, asyncio.Event()

    async def beat() -> None:
        nonlocal longest
        last = time.monotonic()
        while not done.is_set():
            await asyncio.sleep(0)
            now = time.monotonic()
            longest, last = max(longest, now - last), now

    beating = asyncio.create_task(beat())
    await asyncio.sleep(0)
    for number, call in enumerate(calls):
        work.add(_span(number % 4), call)
    await work.settle(120)
    done.set()
    await beating
    return longest, sent


def test_tel_07_the_loop_goes_on_meanwhile() -> None:
    """20 steps end at once, with 200 known values and 3,000 records each. The
    longest gap is printed (``-s``); the bound is far above it, for slow machines."""
    calls = []
    for run in range(20):
        values = {f"v{n}": f"{MARKER}-{run % 4}-{n}-{'x' * (n % 40)}" for n in range(190)}
        calls.append(_call({"rows": RECORDS}, settings=values, given_with=("t" * 900,)))
    longest, sent = asyncio.run(_longest_gap(calls))
    print(f"longest gap of the loop {longest * 1000:.0f} ms")  # noqa: T201 - a measurement
    assert ["Muster 7" in _result(span) for span in sent] == [True] * 20
    assert longest < 0.5  # noqa: PLR2004


@pytest.mark.parametrize("value", LONG, ids=range(len(LONG)))
def test_tel_07_no_text_holds_up_the_loop(value: Any) -> None:
    longest, sent = asyncio.run(_longest_gap([_call({"text": value})]))
    print(f"gap {longest * 1000:.0f} ms")  # noqa: T201 - a measurement
    assert len(sent) == 1
    assert longest < 0.5  # noqa: PLR2004


@pytest.mark.parametrize(
    "text", [v for v in ENDLESS if isinstance(v, str)] + ["harvest 4711.\n", '{"a": "b"}, ']
)
def test_tel_07_no_text_of_full_length_holds_up_the_loop(text: str) -> None:
    whole = (text * (MOST // len(text) + 1))[: MOST - 1_000]
    started = time.monotonic()
    longest, sent = asyncio.run(_longest_gap([_call({"text": whole})]))
    took = time.monotonic() - started
    print(f"full gap {longest * 1000:.0f} ms took {took:.2f} s {text[:20]!r}")  # noqa: T201
    assert len(sent) == 1
    assert longest < 0.5  # noqa: PLR2004


@pytest.mark.parametrize("slow", ["copy", "look", "answer", "both"])
def test_tel_07_the_stop_leaves_nothing_running_behind(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, slow: str
) -> None:
    """Whatever is under way at the stop: each span goes once, and no task ends with an
    error that only shows in the log."""
    failed: list[dict[str, Any]] = []
    copy, look = CallContent.trimmed, CallContent.look

    def copying(self: CallContent) -> CallContent:
        # The first is looked through while the second is copied.
        time.sleep(0.15 if slow in ("copy", "both") and self.size == 0 and copied else 0)
        copied.append(1)
        return copy(self)

    def looking(self: CallContent, search: Search) -> Any:
        time.sleep(0.1 if slow in ("look", "both") else 0.02)
        return look(self, search)

    async def ask(_run: int) -> dict[str, Any]:
        await asyncio.sleep(0.1 if slow == "answer" else 0)
        return {"runs": [1], "known": []}

    copied: list[int] = []
    monkeypatch.setattr(CallContent, "trimmed", copying)
    monkeypatch.setattr(CallContent, "look", looking)

    async def go() -> list[tracing.Span]:
        asyncio.get_running_loop().set_exception_handler(lambda _loop, what: failed.append(what))
        sent: list[tracing.Span] = []
        work = Preparation(sent.append, ask)
        spans = [_span() for _ in range(8)]
        for span in spans:
            work.add(span, _call({"a": "harvest"}))
        await work.settle(0.05)
        await asyncio.sleep(0.4)
        assert sorted(map(id, sent)) == sorted(map(id, spans))
        return sent

    sent = asyncio.run(go())
    gc.collect()
    assert all(span.content is not None for span in sent)
    assert failed == [] and "never retrieved" not in caplog.text


def test_what_waits_is_bounded_by_its_size(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(trace_preparation, "HELD_MOST", 100_000)

    async def go() -> list[tracing.Span]:
        sent: list[tracing.Span] = []
        work = Preparation(sent.append, nothing_named)
        for run in range(3):
            work.add(_span(run), _call({"a": "harvest " * 8_000}))
        await work.settle(30)
        return sent

    shown = ["harvest" in _result(span) for span in asyncio.run(go())]
    assert len(shown) == 3 and not all(shown) and any(shown)  # noqa: PLR2004
