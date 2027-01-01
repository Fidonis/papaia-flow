"""The modes of the traces: off and quality, for the installation and per
workflow (TEL-04, TEL-10; ADR 0240).

The runs are real: flow-control, a worker and a provider send to one
collector, and the worker asks flow-control for the modes before it sends.

The tests need ``FLOW_TEST_DSN``.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from api_support import HELLO, ApiRig, api_rig, auth, reset_api
from engine_support import dsn, require_dsn, run  # noqa: F401 - fixture
from interpreter_support import definition
from services_support import Rig, rig
from test_run_traces import (
    EVENT,
    FLOW,
    MARKER,
    PERSON,
    Control,
    Traced,
    _files,
    _step,
    _worker,
    models,
    no_debug,
    traced,
)
from trace_contract_support import Collector, conforming, quality

from papaia_flow_contract import tracing
from papaia_flow_engine.interface import RunStart
from papaia_flow_engine.retry import Outcome
from papaia_flow_interpreter.evaluator import Evaluator
from papaia_flow_services import trace_modes
from papaia_flow_services.api import PREFIX
from papaia_flow_services.trace_modes import INSTALLATION, TraceModes, scope_of, store
from papaia_flow_services.worker import ProviderCaller, StepResult

PROBE = scope_of("probe")
SLOW = definition(
    """
- id: store
  type: files/write_file@1
  connection: share
  input: {path: "a.txt", text: "${trigger.data.text}"}
- {id: ask, type: notify@1, to: {groups: [r]}, text: hello}
"""
)
LONG = definition(
    """
- {id: first, type: notify@1, to: {groups: [r]}, text: hello}
- {id: pause, type: wait@1, duration: 1h}
- {id: last, type: notify@1, to: {groups: [r]}, text: hello}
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


def _modes(r: Rig) -> TraceModes:
    return TraceModes(r.env.pool, no_debug(r.env.pool))


async def _notify(_call: dict[str, Any]) -> StepResult:
    return StepResult(Outcome.OK, {})


async def _finish(t: Traced, run_id: int, **local: Any) -> None:
    worker = await t.worker(local=local or models())
    assert await t.r.until(worker, run_id, {"succeeded", "failed"}) == "succeeded"


def test_tel_04_in_quality_the_marker_is_nowhere(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        await reset_api(dsn)
        async with rig(dsn, tmp_path, evaluator) as r:
            t = traced(r, modes=_modes(r))
            await _files(t, tmp_path)
            await _finish(t, await r.start(FLOW, EVENT))
            spans = await t.spans()
            assert {s["name"] for s in spans} == tracing.SPANS
            assert {s["attributes"]["papaia.mode"] for s in spans} == {"quality"}
            for word in (MARKER, PERSON):
                assert word not in t.collector.text

    run(body())


@pytest.mark.parametrize("scope", [INSTALLATION, PROBE])
def test_tel_10_a_workflow_that_is_off_leaves_nothing(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
    scope: str,
) -> None:
    async def body() -> None:
        await reset_api(dsn)
        async with rig(dsn, tmp_path, evaluator) as r:
            await store(r.env.pool, scope, tracing.OFF)
            t = traced(r, modes=_modes(r))
            await _files(t, tmp_path)
            seen: list[httpx.Headers] = []

            async def keep(request: httpx.Request) -> None:
                seen.append(request.headers)

            run_id = await r.start(FLOW, EVENT)
            worker = await t.worker(local=models())
            worker.caller.http.event_hooks["request"].append(keep)
            assert await r.until(worker, run_id, {"succeeded", "failed"}) == "succeeded"
            assert await t.spans() == []
            assert t.collector.bodies == []
            # No trace at the run, and none handed to a provider.
            assert (await r.env.layer.run(run_id)).own_trace is None
            assert seen and not [h for h in seen if tracing.HEADER in h]

    run(body())


def test_tel_10_another_workflow_goes_on(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        await reset_api(dsn)
        async with rig(dsn, tmp_path, evaluator) as r:
            await store(r.env.pool, scope_of("another"), tracing.OFF)
            t = traced(r, modes=_modes(r))
            text = definition("- {id: say, type: notify@1, to: {groups: [r]}, text: x}")
            await _finish(t, await r.start(text), notify=_notify)
            assert [s["name"] for s in await t.spans()] == ["flow.run", "flow.step"]

    run(body())


def test_tel_10_a_run_under_way_ends_its_trace_with_the_switch(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    """The spans of a finished step and its provider wait in the worker, the
    next step is running: none of them leaves after the switch."""

    async def body() -> None:
        await reset_api(dsn)
        async with rig(dsn, tmp_path, evaluator) as r:
            t = traced(r, modes=_modes(r))
            await _files(t, tmp_path)
            reached, go_on = asyncio.Event(), asyncio.Event()

            async def slow(_call: dict[str, Any]) -> StepResult:
                reached.set()
                await go_on.wait()
                return StepResult(Outcome.OK, {})

            run_id = await r.start(SLOW, EVENT)
            worker = await t.worker(local={"notify": slow})
            while not reached.is_set():
                await worker.round()
                await asyncio.sleep(0.02)
            exporter = worker._tracer.exporter
            assert exporter is not None
            waiting = [span.name for _, span in exporter._queue]
            assert waiting == [tracing.ACTION, tracing.STEP]
            await store(r.env.pool, PROBE, tracing.OFF)
            go_on.set()
            assert await r.until(worker, run_id, {"succeeded", "failed"}) == "succeeded"
            assert await t.spans() == []
            assert t.collector.bodies == []

    run(body())


def test_tel_10_an_action_running_in_a_provider_leaves_nothing_after_the_switch(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    """The provider got its call before the switch and answers after it."""

    async def body() -> None:
        await reset_api(dsn)
        async with rig(dsn, tmp_path, evaluator) as r:
            t = traced(r, modes=_modes(r))
            await _files(t, tmp_path)
            run_id = await r.start(SLOW, EVENT)
            worker = await t.worker(local={"notify": _notify})

            async def switch(_response: httpx.Response) -> None:
                await store(r.env.pool, PROBE, tracing.OFF)

            worker.caller.http.event_hooks["response"].append(switch)
            assert await r.until(worker, run_id, {"succeeded", "failed"}) == "succeeded"
            assert await t.spans() == []

    run(body())


def test_tel_10_switching_back_counts_for_new_runs_only(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    """A run from before the switch and one started while it was off both wait
    and go on after it: neither gets its trace back or a new one."""

    async def body() -> None:
        await reset_api(dsn)
        async with rig(dsn, tmp_path, evaluator) as r:
            t = traced(r, modes=_modes(r))
            worker = await t.worker(local={"notify": _notify})
            before = await r.start(LONG)
            assert await r.until(worker, before, {"waiting"}) == "waiting"
            sent = len(await t.spans())
            assert sent == 1  # the first step of the run, while it was on
            await store(r.env.pool, PROBE, tracing.OFF)
            between = await r.start(LONG)
            assert await r.until(worker, between, {"waiting"}) == "waiting"
            await store(r.env.pool, PROBE, tracing.QUALITY)
            for run_id in (before, between):
                await r.env.make_due(run_id)
                assert await r.until(worker, run_id, {"succeeded", "failed"}) == "succeeded"
            assert len(await t.spans()) == sent
            assert (await r.env.layer.run(between)).own_trace is None
            text = definition("- {id: say, type: notify@1, to: {groups: [r]}, text: x}")
            await _finish(t, await r.start(text), notify=_notify)
            assert len(await t.spans()) == sent + 2

    run(body())


def test_tel_10_saving_the_same_mode_ends_no_trace(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        await reset_api(dsn)
        async with rig(dsn, tmp_path, evaluator) as r:
            modes = _modes(r)
            text = definition("- {id: pause, type: wait@1, duration: 1h}")
            run_id = await r.start(text)
            assert await store(r.env.pool, PROBE, tracing.QUALITY) is False
            assert await modes.of([run_id]) == {run_id: tracing.Mode()}
            assert await store(r.env.pool, PROBE, tracing.OFF) is True
            assert await store(r.env.pool, PROBE, tracing.OFF) is False
            assert await modes.of([run_id]) == {}

    run(body())


@pytest.mark.parametrize("batch", [False, True])
def test_tel_10_a_run_below_one_that_is_off_is_off(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
    batch: bool,
) -> None:
    """A subflow and the run of a batch belong to the run above them, two
    levels up as well. The run above does not follow the one below."""

    def start(workflow: str, above: int | None = None) -> RunStart:
        event: dict[str, Any] = {"type": "manual"}
        if above is not None:
            event = {"type": "batch" if batch else "subflow", "parent": {"run_id": above}}
        return RunStart(workflow, "demo", "sha256:" + "0" * 64, input=event)

    async def link(r: Rig, above: int, below: int) -> None:
        if not batch:
            await r.env.sql(
                "INSERT INTO flow_api.subflows (parent_run, step, child_run, deployment_digest)"
                " VALUES ($1, 's', $2, 'sha256:' || repeat('0', 64))",
                above,
                below,
            )
            return
        await r.env.sql(
            "WITH b AS (INSERT INTO flow_api.batches (run_id, step, workflow, folder,"
            " deployment_digest, run_mode, pointer, path, frame, size, parallel, total)"
            " VALUES ($1, 's', 'w', 'demo', 'sha256:' || repeat('0', 64), 'service', '/', 'p',"
            " '{}', 1, 1, 1) RETURNING id)"
            " INSERT INTO flow_api.batch_chunks (batch_id, n, first_row, count, child_run, state)"
            " SELECT id, 0, 0, 1, $2, 'started' FROM b",
            above,
            below,
        )

    async def created(r: Rig, workflow: str) -> int:
        found: int = await r.env.pool.fetchval(
            "INSERT INTO flow_exec.runs (workflow, folder, deployment_digest, steps)"
            " VALUES ($1, 'demo', 'sha256:' || repeat('0', 64), '[]') RETURNING run_id",
            workflow,
        )
        return found

    async def body() -> None:
        await reset_api(dsn)
        async with rig(dsn, tmp_path, evaluator) as r:
            modes = _modes(r)
            top, middle, low = [await created(r, w) for w in ("top", "middle", "low")]
            await link(r, top, middle)
            await link(r, middle, low)
            runs = [top, middle, low]
            async with r.env.pool.acquire() as con:
                assert sorted(await modes.of(runs)) == runs
                assert await modes.starts(con, start("new", above=low))
                await store(r.env.pool, scope_of("middle"), tracing.OFF)
                assert sorted(await modes.of(runs)) == [top]
                assert not await modes.starts(con, start("new", above=low))
                assert await modes.starts(con, start("new", above=top))
                assert await modes.starts(con, start("new"))
                # Switched back, the runs of before stay without a trace and
                # so does what they start now.
                await store(r.env.pool, scope_of("middle"), tracing.QUALITY)
                assert sorted(await modes.of(runs)) == [top]
                assert not await modes.starts(con, start("new", above=low))

    run(body())


def test_tel_10_modes_that_cannot_be_read_send_nothing(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    """Neither the run nor its steps notice, and nothing is sent."""

    async def body() -> None:
        await reset_api(dsn)
        async with rig(dsn, tmp_path, evaluator) as r:
            await r.env.sql("DROP TABLE flow_api.trace_modes")
            t = traced(r, modes=_modes(r))
            text = definition("- {id: say, type: notify@1, to: {groups: [r]}, text: x}")
            await _finish(t, await r.start(text), notify=_notify)
            assert await t.spans() == []

    run(body())


# --- without a run ----------------------------------------------------------


def test_tel_10_the_switch_waits_until_no_answer_can_be_used(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A worker that was told "quality" right before may still be sending."""
    now = 1000.0
    slept: list[float] = []

    async def sleep(seconds: float) -> None:
        slept.append(seconds)

    async def go() -> None:
        nonlocal now
        modes = TraceModes(None, no_debug(None), clock=lambda: now)  # type: ignore[arg-type]
        monkeypatch.setattr(trace_modes.asyncio, "sleep", sleep)
        now += tracing.SEND_S + 1
        await modes.settled()
        await modes.now([1])  # not readable without a database, but asked
        now += 2
        await modes.settled()

    asyncio.run(go())
    assert slept == [0.0, tracing.SEND_S - 2]


def test_tel_10_an_exporter_sends_only_what_it_is_told() -> None:
    """Asked right before every request; without an answer, with an error or
    too late nothing is sent."""
    parent = tracing.TraceContext.new()

    async def broken(_runs: Any) -> dict[int, tracing.Mode]:
        raise RuntimeError(MARKER)

    async def one(runs: Any) -> dict[int, tracing.Mode]:
        assert set(runs) == {1, 2}
        return {1: tracing.Mode()}

    async def never(_runs: Any) -> dict[int, tracing.Mode]:
        await asyncio.sleep(3600)
        return {}

    async def off(_runs: Any) -> dict[int, tracing.Mode]:
        return {}

    async def go(modes: Any) -> tuple[int, Collector]:
        collector = Collector()
        exporter = tracing.OtlpExporter(collector.http, "https://otel:4318", modes=modes)
        tracer = tracing.Tracer("flow-worker", exporter)
        for number in (1, 2):
            with tracer.span(tracing.STEP, parent, run=number) as span:
                span.set("flow.attempt", number)
        sent = await tracer.flush()
        assert not exporter._queue
        return sent, collector

    monkey = pytest.MonkeyPatch()
    monkey.setattr(tracing, "SEND_S", 0.05)
    try:
        for modes in (None, broken, never, off):
            sent, collector = asyncio.run(go(modes))
            assert (sent, collector.bodies) == (0, [])
    finally:
        monkey.undo()
    sent, collector = asyncio.run(go(one))
    assert sent == 1
    assert [s["attributes"]["flow.attempt"] for s in conforming(collector.bodies)] == [1]
    assert asyncio.run(go(quality))[0] == 2  # noqa: PLR2004


PROVIDED = {
    "provider": "files",
    "action": "read_file",
    "workflow": "probe",
    "step_id": "ask",
}


def _provided(header: str | None, body: dict[str, Any], status: int = 200) -> dict[str, Any]:
    """The step and the action of a provider that answers this."""
    collector = Collector()

    def provider(_request: httpx.Request) -> httpx.Response:
        headers = {} if header is None else {tracing.ACTION_TIME: header}
        return httpx.Response(status, json=body, headers=headers)

    step = _step("files/read_file@1", trace=PROVIDED)
    step |= {
        "deadline": (dt.datetime.now(dt.UTC) + dt.timedelta(seconds=30)).isoformat(),
        "target": {"provider": "files", "endpoint": "https://p", "reach": "direct"},
    }
    step["call"] |= {"run_id": 7, "idempotency_key": "k"}

    async def go() -> None:
        worker = _worker(Control(), collector.http)
        http = httpx.AsyncClient(transport=httpx.MockTransport(provider))
        worker.caller = ProviderCaller(worker.control, http)
        await worker.run_step(step)
        await worker._tracer.flush()

    asyncio.run(go())
    assert "ZEBRA" not in collector.text
    return {s["name"]: s for s in conforming(collector.bodies)}


@pytest.mark.parametrize(
    "said",
    [
        None,
        "",
        "ZEBRA",
        "1-2",
        "1000000000000000000-1000000000000000001",  # long before the call
        "9000000000000000000-9000000000000000001",  # long after it
        "9000000000000000000-1000000000000000000",
    ],
)
def test_tel_06_a_provider_cannot_choose_the_times_of_its_span(said: str | None) -> None:
    spans = _provided(said, {"status": "succeeded", "output": {"ZEBRA": 1}})
    step, action = spans["flow.step"], spans["flow.provider.action"]
    assert action["service"] == "flow-provider"
    assert action["parentSpanId"] == step["spanId"]
    times = [
        int(step["startTimeUnixNano"]),
        int(action["startTimeUnixNano"]),
        int(action["endTimeUnixNano"]),
        int(step["endTimeUnixNano"]),
    ]
    assert times == sorted(times)


def test_tel_06_the_times_of_a_provider_are_kept_within_the_call() -> None:
    assert tracing.action_time(f"{5:019d}-{8:019d}", 1, 9) == (5, 8)
    assert tracing.action_time(f"{5:019d}-{20:019d}", 1, 9) == (5, 9)
    assert tracing.action_time(f"{0:019d}-{8:019d}", 1, 9) == (1, 8)
    assert tracing.action_time(f"{20:019d}-{30:019d}", 1, 9) == (1, 9)


@pytest.mark.parametrize(
    ("status", "body", "outcome", "error"),
    [
        (200, {"status": "succeeded"}, "ok", None),
        (200, {"status": "failed", "error": {"class": "auth"}}, "refused", "auth"),
        (200, {"status": "failed", "error": {"class": "ZEBRA"}}, "failed", "other"),
        (200, {"status": "ZEBRA"}, "failed", "unknown_outcome"),
        (500, {"ZEBRA": 1}, "failed", "unknown_outcome"),
    ],
)
def test_tel_06_no_word_of_a_provider_is_in_its_span(
    status: int, body: dict[str, Any], outcome: str, error: str | None
) -> None:
    action = _provided(None, body, status)["flow.provider.action"]["attributes"]
    assert action == {
        "papaia.mode": "quality",
        "papaia.outcome": outcome,
        "flow.provider": "files",
        "flow.action": "read_file",
        **({} if error is None else {"error.type": error}),
    }


# --- the API ----------------------------------------------------------------

WORKFLOW = PREFIX + "/workflows/hello/trace-mode"
WHOLE = PREFIX + "/trace-mode"


async def _set(r: ApiRig, url: str, mode: Any, role: str = "flow-admin", **who: Any) -> Any:
    return await r.http.post(
        url, json={"mode": mode}, headers=auth(role, key=str(uuid.uuid4()), **who)
    )


def test_tel_10_administrators_set_the_modes_and_each_change_is_audited(
    dsn: str,  # noqa: F811
) -> None:
    async def body() -> None:
        async with api_rig(dsn) as r:
            r.api.collector = True
            await r.apply(HELLO, state="draft")
            reader = auth("flow-author")
            shown = (await r.http.get(WORKFLOW, headers=reader)).json()
            assert shown == {
                "workflow": "hello",
                "mode": "quality",
                "installation": "quality",
                "may_change": False,
            }
            # Reading needs the right on the workflow, changing an administrator.
            assert (await r.http.get(WHOLE, headers=reader)).status_code == 403
            for url in (WORKFLOW, WHOLE):
                assert (await _set(r, url, "off", "flow-author")).status_code == 403
                for wrong in ("debug", "", None, ["off"]):
                    assert (await _set(r, url, wrong)).status_code == 400
            assert (await _set(r, WORKFLOW, "off")).json()["mode"] == "off"
            assert (await _set(r, WHOLE, "off")).json() == {"mode": "off"}
            shown = (await r.http.get(WORKFLOW, headers=auth("flow-admin"))).json()
            assert (shown["mode"], shown["installation"]) == ("off", "off")
            assert shown["may_change"] is True
            unknown = PREFIX + "/workflows/nope/trace-mode"
            assert (await r.http.get(unknown, headers=auth("flow-admin"))).status_code == 404
            rows = await r.env.rows(
                "SELECT body::jsonb AS body FROM flow_gov.chain"
                " WHERE body::jsonb ->> 'action' = 'trace_mode.set' ORDER BY seq"
            )
            bodies = [x["body"] for x in rows]
            entries = [b if isinstance(b, dict) else json.loads(b) for b in bodies]
            done = [e for e in entries if e["detail"].get("phase") == "done"]
            assert [e["object_id"] for e in done] == ["workflow:hello=off", "installation=off"]

    run(body())


def test_tel_10_without_a_collector_there_is_nothing_to_set(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await r.apply(HELLO, state="draft")
            for url in (WORKFLOW, WHOLE):
                assert (await r.http.get(url, headers=auth("flow-admin"))).status_code == 404
                assert (await _set(r, url, "off")).status_code == 404
            assert await r.env.rows("SELECT * FROM flow_api.trace_modes") == []

    run(body())
