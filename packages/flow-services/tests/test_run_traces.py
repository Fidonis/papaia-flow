"""A run is one trace after the trace contract (TEL-02, TEL-03, TEL-06; ADR 0237).

Everything the processes send goes to one collector and is checked against
the schema and the reference rule of the contract (``trace_contract_support``).

The tests with a run need ``FLOW_TEST_DSN``.
"""

from __future__ import annotations

import asyncio
import dataclasses
import datetime as dt
import functools
import inspect
import json
import re
from collections.abc import Collection, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from api_support import reset_api
from engine_support import dsn, require_dsn, run  # noqa: F401 - fixture
from interpreter_support import definition
from services_support import Rig, rig
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route
from trace_contract_support import Collector, conforming, quality

from papaia_flow_contract import tracing
from papaia_flow_contract.metrics import Registry as Metrics
from papaia_flow_definition.walk import iter_steps
from papaia_flow_engine.interface import RunEnding
from papaia_flow_engine.retry import Outcome
from papaia_flow_interpreter.evaluator import Evaluator
from papaia_flow_providers import files
from papaia_flow_services import control, trace_codes
from papaia_flow_services.access_store import AccessStore, migrate_access
from papaia_flow_services.control import trace_runs
from papaia_flow_services.language_model import Gateway
from papaia_flow_services.observability import Telemetry
from papaia_flow_services.run_traces import RunTraces
from papaia_flow_services.trace_debug import TraceDebug
from papaia_flow_services.trace_modes import TraceModes
from papaia_flow_services.worker import ProviderCaller, RemoteWorker, StepResult, llm_executor

MARKER = "ZEBRA-7731"
MODEL = "local-small"
PERSON = "erika.mustermann@example.org"
CALLER = "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01"
EVENT = {
    "id": "e-1",
    "data": {"text": MARKER, "person": PERSON},
    "traceparent": CALLER,
}
FLOW = definition(
    """
- id: store
  type: files/write_file@1
  connection: share
  input: {path: "a.txt", text: "${trigger.data.text}"}
- id: keep
  type: state.set@1
  scope: workflow
  key: last
  value: "${trigger.data.text}"
- id: extract
  type: llm@1
  model: local-small
  prompt: "Read ${trigger.data.text} of ${trigger.data.person}"
- id: research
  type: llm.tools@1
  model: local-small
  prompt: "Find it."
  max_rounds: 3
  tools:
    - name: look_up
      type: files/read_file@1
      effect: read
      with: {connection: share}
      input_schema: {type: object, properties: {path: {type: string}}}
""",
    "compliance: {ai_act: minimal}",
)


@pytest.fixture(scope="module")
def evaluator() -> Iterator[Evaluator]:
    require_dsn()
    ev = Evaluator()
    try:
        yield ev
    finally:
        ev.close()


@dataclasses.dataclass
class Traced:
    """The processes of a rig with one collector."""

    r: Rig
    collector: Collector
    traces: RunTraces
    tracers: list[tracing.Tracer]

    def tracer(self, service: str) -> tracing.Tracer:
        exporter = tracing.OtlpExporter(
            self.collector.http, "https://collector:4318", modes=quality
        )
        self.tracers.append(tracing.Tracer(service, exporter))
        return self.tracers[-1]

    async def worker(self, name: str = "w1", **kw: Any) -> RemoteWorker:
        telemetry = Telemetry("flow-worker", Metrics(), self.tracer("flow-worker"))
        return await self.r.worker(name=name, telemetry=telemetry, **kw)

    async def spans(self) -> list[dict[str, Any]]:
        await self.traces.collect()
        for tracer in self.tracers:
            await tracer.flush()
        return conforming(self.collector.bodies)


def no_debug(pool: Any) -> TraceDebug:
    """Releases of debug, which are not in use (ADR 0241)."""
    return TraceDebug(pool, lambda: "")


class Every(TraceModes):
    """Every run may be traced; test_trace_modes.py has the modes (ADR 0240)."""

    async def of(self, runs: Collection[int]) -> dict[int, tracing.Mode]:
        return await quality(runs)

    async def starts(self, _con: Any, _start: Any) -> bool:
        return True

    async def goes_on(self, _con: Any, _run_id: int) -> bool:
        return True


def traced(r: Rig, *, private: bool = False, modes: TraceModes | None = None) -> Traced:
    async def own(_folder: str) -> bool:
        return private

    out = Traced(r, Collector(), None, [])  # type: ignore[arg-type]
    modes = modes or Every(r.env.pool, no_debug(r.env.pool))
    out.traces = RunTraces(out.tracer("flow-control"), r.env.layer, modes, own, MODEL.__eq__)
    r.protocol.traces = out.traces
    r.env.layer.own_traces = modes
    for tracer in out.tracers:
        assert tracer.exporter is not None
        tracer.exporter.modes = modes.of
    r.env.layer.on_finished = out.traces.finished
    return out


def gateway() -> Gateway:
    """Answers the model step, then a round that asks for the tool and for one
    it was not offered, then the end."""
    look = {"name": "look_up", "arguments": json.dumps({"path": "a.txt"})}
    made_up = {"name": "mueller", "arguments": "{}"}
    replies: list[dict[str, Any]] = [
        {"content": MARKER},
        {
            "content": None,
            "tool_calls": [{"id": "c1", "function": look}, {"id": "c2", "function": made_up}],
        },
        {"content": MARKER},
    ]

    def answer(_request: httpx.Request) -> httpx.Response:
        n = 4 - len(replies)
        usage = {"prompt_tokens": 100 * n, "completion_tokens": 10 * n, "total_tokens": 110 * n}
        return httpx.Response(200, json={"choices": [{"message": replies.pop(0)}], "usage": usage})

    http = httpx.AsyncClient(transport=httpx.MockTransport(answer), base_url="http://gw/v1")
    return Gateway(http, "k-flow")


def models() -> dict[str, Any]:
    complete = gateway().complete
    rounds = functools.partial(complete, tools=True)
    return {"llm": llm_executor(complete), "llm.tools": llm_executor(rounds)}


async def _files(t: Traced, tmp_path: Path) -> None:
    root = tmp_path / "share"
    root.mkdir()
    url = await t.r.provider("files", files.create_app(root))
    await t.r.registry.register(files.MANIFEST, endpoint=url)


def _tree(spans: list[dict[str, Any]]) -> list[tuple[Any, ...]]:
    """Name, service, the step or tool and the name of the parent, in order."""
    names = {s["spanId"]: s["name"] for s in spans}
    return [
        (
            s["name"],
            s["service"],
            s["attributes"].get("flow.step_id") or s["attributes"].get("gen_ai.tool.name"),
            names.get(s.get("parentSpanId")),
        )
        for s in spans
    ]


def test_tel_02_tel_03_tel_06_a_run_is_one_trace_with_model_tokens_and_tools(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        # State steps keep their values in the schema of flow-api.
        await reset_api(dsn)
        async with rig(dsn, tmp_path, evaluator) as r:
            t = traced(r)
            await _files(t, tmp_path)
            run_id = await r.start(FLOW, EVENT)
            worker = await t.worker(local=models())
            assert await r.until(worker, run_id, {"succeeded", "failed"}) == "succeeded"
            spans = await t.spans()

            # TEL-03: one trace in the order of the run, the root around it.
            assert _tree(spans) == [
                ("flow.run", "flow-control", None, None),
                ("flow.step", "flow-worker", "store", "flow.run"),
                ("flow.provider.action", "flow-provider", None, "flow.step"),
                ("flow.step", "flow-control", "keep", "flow.run"),
                ("flow.step", "flow-worker", "extract", "flow.run"),
                ("chat", "flow-worker", None, "flow.step"),
                ("flow.step", "flow-worker", "research", "flow.run"),
                ("chat", "flow-worker", None, "flow.step"),
                ("flow.step", "flow-worker", "research", "flow.run"),
                ("execute_tool", "flow-worker", "look_up", "flow.step"),
                ("flow.provider.action", "flow-provider", None, "execute_tool"),
                ("flow.step", "flow-worker", "research", "flow.run"),
                ("chat", "flow-worker", None, "flow.step"),
            ]
            # A trace of its own, kept with the run; not the one of the event.
            kept = tracing.TraceContext.parse((await r.env.layer.run(run_id)).own_trace)
            assert kept is not None
            assert {s["traceId"] for s in spans} == {kept.trace_id}
            assert spans[0]["spanId"] == kept.span_id
            assert kept.trace_id not in CALLER

            # TEL-02: model, tokens, duration and result of every call.
            calls = [s["attributes"] for s in spans if s["name"] == "chat"]
            assert [c["gen_ai.request.model"] for c in calls] == ["local-small"] * 3
            assert [c["gen_ai.usage.input_tokens"] for c in calls] == [100, 200, 300]
            assert [c["gen_ai.usage.output_tokens"] for c in calls] == [10, 20, 30]
            took = [int(s["endTimeUnixNano"]) - int(s["startTimeUnixNano"]) for s in spans]
            assert all(
                # The times of a provider are in milliseconds (ADR 0240).
                ns >= 0 if s["name"] == tracing.ACTION else ns > 0
                for s, ns in zip(spans, took, strict=True)
            )
            # Reading needs the artifact channel, which this provider has not:
            # the tool fails, the model goes on and the run succeeds.
            failed = [s for s in spans if s["attributes"]["papaia.outcome"] != "ok"]
            assert [s["name"] for s in failed] == [
                "flow.step",
                "execute_tool",
                "flow.provider.action",
            ]
            assert {s["attributes"]["error.type"] for s in failed} == {"permanent"}
            assert {s["attributes"]["papaia.mode"] for s in spans} == {"quality"}
            assert spans[0]["attributes"]["flow.workflow"] == "probe"
            assert spans[1]["attributes"] == {
                "papaia.mode": "quality",
                "papaia.outcome": "ok",
                "flow.workflow": "probe",
                "flow.step_id": "store",
                "flow.step_type": "files/write_file",
                "flow.attempt": 1,
                "flow.provider": "files",
                "flow.action": "write_file",
                "gen_ai.operation.name": "execute_tool",
                "gen_ai.tool.name": "files/write_file",
            }

            # TEL-06: no person, no content, no run number, no made-up name.
            for word in (MARKER, PERSON, "mueller", "a.txt", "svc-flow-ops"):
                assert word not in t.collector.text
            assert not re.search(r"flow\.(run_id|folder|http)", t.collector.text)

    run(body())


def test_tel_03_a_restart_and_a_long_wait_stay_in_the_trace(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    text = definition(
        """
- {id: first, type: notify@1, to: {groups: [r]}, text: hello}
- {id: pause, type: wait@1, duration: 1h}
- {id: last, type: notify@1, to: {groups: [r]}, text: hello}
"""
    )

    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator) as r:
            t = traced(r)

            async def notify(_call: dict[str, Any]) -> StepResult:
                return StepResult(Outcome.OK, {})

            run_id = await r.start(text)
            lost = await t.worker("w1", local={"notify": notify})
            (claimed,) = (await lost.control.post("claim", {"slots": 1}))["claims"]
            await r.env.expire_lease(run_id)
            await r.env.layer.reap()
            # Another worker takes the step over, and the next one after the wait.
            second = await t.worker("w2", local={"notify": notify})
            assert await r.until(second, run_id, {"waiting"}) == "waiting"
            third = await t.worker("w3", local={"notify": notify})
            await r.env.make_due(run_id)
            assert await r.until(third, run_id, {"succeeded", "failed"}) == "succeeded"

            spans = await t.spans()
            steps = [s["attributes"]["flow.step_id"] for s in spans if s["name"] == "flow.step"]
            assert steps == ["first", "last"]
            context = tracing.TraceContext.parse(claimed["traceparent"])
            assert context is not None
            assert {s["traceId"] for s in spans} == {context.trace_id}
            assert {s["parentSpanId"] for s in spans[1:]} == {context.span_id}

    run(body())


def test_tel_03_two_runs_of_one_event_and_a_repeated_run_have_traces_of_their_own(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator) as r:
            t = traced(r)

            async def refuse(_call: dict[str, Any]) -> StepResult:
                return StepResult(Outcome.INVALID_INPUT, {"class": "invalid_input"})

            text = definition("- {id: say, type: notify@1, to: {groups: [r]}, text: hello}")
            worker = await t.worker(local={"notify": refuse})
            runs = [await r.start(text, EVENT), await r.start(text, EVENT)]
            for run_id in runs:
                assert await r.until(worker, run_id, {"failed"}) == "failed"
            again = await r.env.layer.resume(runs[0])
            assert await r.until(worker, again, {"failed"}) == "failed"

            roots = [s for s in await t.spans() if s["name"] == "flow.run"]
            assert len({s["traceId"] for s in roots}) == 3  # noqa: PLR2004
            assert {s["attributes"]["error.type"] for s in roots} == {"invalid_input"}
            assert {s["status"]["code"] for s in roots} == {tracing.STATUS_ERROR}

    run(body())


def _erp() -> dict[str, Any]:
    """The registration of a provider with three actions."""
    action = {
        "version": 1,
        "title": {"en": "x"},
        "effect": "send",
        "retry": "safe",
        "input_schema": {"type": "object"},
        "output_schema": {"type": "object"},
        "errors": ["retryable"],
    }
    meta = {"vendor": "v", "version": "1.0.0", "license": "MIT", "contract": "v1alpha"}
    return {
        "apiVersion": "provider.flow.papaia/v1alpha",
        "kind": "Provider",
        "metadata": {"name": "erp", **meta},
        "spec": {
            "endpoint": {"base_path": "/v1"},
            "actions": [{"name": n, **action} for n in ("book", "cancel", "ship")],
        },
    }


@pytest.mark.parametrize("asked", [PERSON, "mueller", "cancel"])
def test_tel_06_the_target_of_a_compensation_names_no_data_of_the_run(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
    asked: str,
) -> None:
    """The tool of an ``mcp@1`` step is rendered with data of the run. Only a
    target that is allowed and registered is called and named."""

    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator) as r:
            t = traced(r)
            called: list[str] = []

            async def act(request: Request) -> JSONResponse:
                called.append(request.path_params["name"])
                if called[-1] == "ship":
                    return JSONResponse({"status": "failed", "error": {"class": "permanent"}})
                return JSONResponse({"status": "succeeded", "output": {}})

            app = Starlette(routes=[Route("/v1/actions/{name}", act, methods=["POST"])])
            url = await r.provider("erp", app)
            await r.registry.register(_erp(), endpoint=url)
            text = definition(
                """
- id: book
  type: erp/book@1
  connection: c1
  compensate:
    - id: undo
      type: mcp@1
      server: erp
      tool: "${trigger.data.tool}"
      allow: [erp/cancel]
- {id: ship, type: erp/ship@1, connection: c1}
"""
            )
            run_id = await r.start(text, {"id": "e-1", "data": {"tool": asked}})
            ends = {"compensated", "compensation_failed"}
            ended = await r.until(await t.worker(), run_id, ends)
            steps = [s["attributes"] for s in await t.spans() if s["name"] == "flow.step"]
            assert steps[-1]["flow.step_id"] == "undo"
            named = [steps[-1][k] for k in ("flow.provider", "flow.action", "gen_ai.tool.name")]
            if asked == "cancel":
                assert ended == "compensated"
                assert called == ["book", "ship", "cancel"]
                assert named == ["erp", "cancel", "erp/cancel"]
            else:
                assert ended == "compensation_failed"
                assert called == ["book", "ship"]
                assert named == ["other", "other", "other"]
                assert asked not in t.collector.text

    run(body())


@pytest.mark.parametrize("asked", [MODEL, PERSON])
def test_tel_06_a_model_without_a_route_is_not_named(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
    asked: str,
) -> None:
    """The model of a step is rendered too, and a compensation is not checked
    against the routes."""

    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator) as r:
            t = traced(r)

            async def model(_call: dict[str, Any]) -> StepResult:
                return StepResult(Outcome.OK, {"text": MARKER})

            async def notify(call: dict[str, Any]) -> StepResult:
                outcome = Outcome.OK if call["step_id"] == "first" else Outcome.INVALID_INPUT
                return StepResult(outcome, {})

            text = definition(
                """
- id: first
  type: notify@1
  to: {groups: [r]}
  text: hello
  compensate:
    - {id: undo, type: llm@1, model: "${trigger.data.model}", prompt: "Undo."}
- {id: last, type: notify@1, to: {groups: [r]}, text: hello}
""",
                "compliance: {ai_act: minimal}",
            )
            run_id = await r.start(text, {"id": "e-1", "data": {"model": asked}})
            worker = await t.worker(local={"llm": model, "notify": notify})
            ends = {"compensated", "compensation_failed"}
            assert await r.until(worker, run_id, ends) == "compensated"
            (chat,) = [s["attributes"] for s in await t.spans() if s["name"] == "chat"]
            assert chat["gen_ai.request.model"] == (MODEL if asked == MODEL else "other")
            assert PERSON not in t.collector.text

    run(body())


@pytest.mark.parametrize("cancel", [False, True])
def test_tel_02_a_compensated_run_says_what_came_before(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
    cancel: bool,
) -> None:
    """``failed`` after an error, ``stopped`` after a cancellation; the calls
    of the compensation are steps of the same trace."""

    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator) as r:
            t = traced(r)

            async def act(request: Request) -> JSONResponse:
                if request.path_params["name"] == "ship":
                    # A provider may name any class and text.
                    error = {"class": PERSON, "message": MARKER}
                    return JSONResponse({"status": "failed", "error": error})
                return JSONResponse({"status": "succeeded", "output": {"id": MARKER}})

            app = Starlette(routes=[Route("/v1/actions/{name}", act, methods=["POST"])])
            url = await r.provider("erp", app)
            await r.registry.register(_erp(), endpoint=url)
            text = definition(
                """
- id: book
  type: erp/book@1
  connection: c1
  compensate:
    - {id: undo, type: erp/cancel@1, connection: c1}
- {id: pause, type: wait@1, duration: 1h}
- {id: ship, type: erp/ship@1, connection: c1}
"""
            )
            run_id = await r.start(text)
            worker = await t.worker()
            assert await r.until(worker, run_id, {"waiting"}) == "waiting"
            if cancel:
                await r.env.layer.cancel(run_id)
            else:
                await r.env.make_due(run_id)
            ends = {"compensated", "compensation_failed"}
            assert await r.until(worker, run_id, ends) == "compensated"

            spans = await t.spans()
            root = spans[0]["attributes"]
            steps = [s["attributes"] for s in spans if s["name"] == "flow.step"]
            assert {s["traceId"] for s in spans} == {spans[0]["traceId"]}
            assert steps[-1]["flow.step_id"] == "undo"
            assert steps[-1]["flow.action"] == "cancel"
            if cancel:
                assert (root["papaia.outcome"], root["error.type"]) == ("stopped", "cancelled")
            else:
                assert (root["papaia.outcome"], root["error.type"]) == ("failed", "permanent")
                assert steps[1]["error.type"] == "permanent"
            assert MARKER not in t.collector.text
            assert PERSON not in t.collector.text

    run(body())


def test_tel_06_names_given_by_one_person_alone_do_not_leave_flow(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        # State steps keep their values in the schema of flow-api.
        await reset_api(dsn)
        async with rig(dsn, tmp_path, evaluator) as r:
            t = traced(r, private=True)
            await _files(t, tmp_path)
            run_id = await r.start(FLOW, EVENT)
            worker = await t.worker(local=models())
            assert await r.until(worker, run_id, {"succeeded", "failed"}) == "succeeded"
            spans = [s["attributes"] for s in await t.spans()]
            assert {a["flow.workflow"] for a in spans if "flow.workflow" in a} == {"other"}
            assert {a["flow.step_id"] for a in spans if "flow.step_id" in a} == {"other"}
            for word in ("probe", "research", "look_up"):
                assert word not in t.collector.text

    run(body())


def test_tel_02_without_an_endpoint_a_claim_says_nothing_new(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator) as r:
            # As flow-control wires it: an endpoint switches it on, nothing else.
            access = AccessStore(r.env.pool)
            debug = no_debug(r.env.pool)
            quiet = Telemetry("flow-control", Metrics(), tracing.Tracer("flow-control"))
            assert trace_runs(quiet, access, "dev", r.env.layer, r.protocol, debug=debug) is None
            assert r.protocol.traces is None
            assert r.env.layer.on_finished is None
            assert r.env.layer.own_traces is None
            text = definition("- {id: say, type: notify@1, to: {groups: [r]}, text: x}")
            start = r.interp.run_start(r.interp.load(text), EVENT, trigger="manual")
            start = dataclasses.replace(start, traceparent=CALLER)
            run_id = await r.env.layer.start(start)
            worker = await r.worker()
            (step,) = (await worker.control.post("claim", {"slots": 1}))["claims"]
            assert "trace" not in step
            assert step["traceparent"] == CALLER
            assert (await r.env.layer.run(run_id)).own_trace is None

    run(body())


def test_tel_03_flow_control_traces_runs_with_an_endpoint(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    """The wiring of ``flow-control``: a run started before gets its trace at
    its next claim, and the trace of its event never leaves Flow."""

    async def body() -> None:
        await reset_api(dsn)
        async with rig(dsn, tmp_path, evaluator) as r:
            con = await r.env.pool.acquire()
            try:
                await migrate_access(con)
            finally:
                await r.env.pool.release(con)
            text = definition("- {id: say, type: notify@1, to: {groups: [r]}, text: x}")
            start = r.interp.run_start(r.interp.load(text), EVENT, trigger="manual")
            start = dataclasses.replace(start, traceparent=CALLER)
            run_id = await r.env.layer.start(start)

            collector = Collector()
            exporter = tracing.OtlpExporter(collector.http, "https://collector:4318")
            telemetry = Telemetry(
                "flow-control", Metrics(), tracing.Tracer("flow-control", exporter)
            )
            access = AccessStore(r.env.pool)
            traces = trace_runs(
                telemetry, access, "dev", r.env.layer, r.protocol, debug=no_debug(r.env.pool)
            )
            assert traces is not None

            async def notify(_call: dict[str, Any]) -> StepResult:
                return StepResult(Outcome.OK, {})

            sending = tracing.OtlpExporter(collector.http, "https://collector:4318")
            tel = Telemetry("flow-worker", Metrics(), tracing.Tracer("flow-worker", sending))
            worker = await r.worker(local={"notify": notify}, telemetry=tel)
            assert await r.until(worker, run_id, {"succeeded", "failed"}) == "succeeded"
            # The worker asks flow-control for the modes before it sends.
            await tel.tracer.flush()
            stop = asyncio.Event()
            stop.set()
            await traces.collect()
            await traces.run(stop)  # the last batch at the end of the process
            spans = conforming(collector.bodies)
            assert [s["name"] for s in spans] == ["flow.run", "flow.step"]
            assert CALLER.split("-")[1] not in collector.text

    run(body())


@pytest.mark.parametrize("worker_on", [False, True])
@pytest.mark.parametrize("control_on", [False, True])
def test_tel_06_the_trace_of_a_caller_stays_inside_whoever_exports(  # noqa: PLR0913, PLR0917
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
    monkeypatch: pytest.MonkeyPatch,
    control_on: bool,
    worker_on: bool,
) -> None:
    """The processes read the endpoint one by one, at a restart or when a file
    of the collector is repaired: only the run's own trace may leave, and each
    span that leaves has a parent that is known."""
    headers: list[dict[bytes, bytes]] = []

    async def body() -> None:
        await reset_api(dsn)
        async with rig(dsn, tmp_path, evaluator) as r:
            collector = Collector()

            def tracer(service: str, on: bool) -> tracing.Tracer:
                exporter = tracing.OtlpExporter(collector.http, "https://collector:4318")
                return tracing.Tracer(service, exporter if on else None)

            root = tmp_path / "share"
            root.mkdir()
            app = files.create_app(root)

            async def recording(scope: Any, receive: Any, send: Any) -> None:
                if scope["type"] == "http" and "/actions/" in scope["path"]:
                    headers.append(dict(scope["headers"]))
                await app(scope, receive, send)

            url = await r.provider("files", recording)
            await r.registry.register(files.MANIFEST, endpoint=url)
            telemetry = Telemetry("flow-control", Metrics(), tracer("flow-control", control_on))
            access = AccessStore(r.env.pool)
            traces = trace_runs(
                telemetry, access, "dev", r.env.layer, r.protocol, debug=no_debug(r.env.pool)
            )
            if traces is not None:
                monkeypatch.setattr(traces, "private", _shared)
            text = definition(
                """
- {id: store, type: files/write_file@1, connection: share, input: {path: a.txt, text: x}}
"""
            )
            start = r.interp.run_start(r.interp.load(text), EVENT, trigger="manual")
            run_id = await r.env.layer.start(dataclasses.replace(start, traceparent=CALLER))
            tel = Telemetry("flow-worker", Metrics(), tracer("flow-worker", worker_on))
            worker = await r.worker(telemetry=tel)
            assert await r.until(worker, run_id, {"succeeded", "failed"}) == "succeeded"
            if traces is not None:
                await traces.collect()
            await telemetry.tracer.flush()
            await tel.tracer.flush()

            assert CALLER.split("-")[1] not in collector.text
            spans = conforming(collector.bodies)
            expected = [
                *(["flow.run"] if control_on else []),
                *(["flow.step"] if control_on and worker_on else []),
                *(["flow.provider.action"] if control_on and worker_on else []),
            ]
            assert [s["name"] for s in spans] == expected
            known = {s["spanId"] for s in spans}
            assert all(s["parentSpanId"] in known for s in spans[1:])
            (sent,) = headers
            if not control_on and not worker_on:
                # As before (ADR 0081): the provider gets the trace of the run.
                assert CALLER.split("-")[1] in sent[b"traceparent"].decode()

    run(body())


async def _shared(_folder: str) -> bool:
    return False


def test_tel_05_the_wiring_hands_on_the_halt_and_the_ceiling_of_links(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    class Watch:
        on = False

        def active(self) -> bool:
            return self.on

    async def ceiling(provider: str, capability: str) -> str | None:
        return f"{provider}/{capability}"

    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator) as r:
            exporter = tracing.OtlpExporter(Collector().http, "https://collector:4318")
            telemetry = Telemetry(
                "flow-control", Metrics(), tracing.Tracer("flow-control", exporter)
            )
            watch = Watch()
            r.protocol.halt = watch  # type: ignore[assignment]
            traces = trace_runs(
                telemetry,
                AccessStore(r.env.pool),
                "dev",
                r.env.layer,
                r.protocol,
                debug=no_debug(r.env.pool),
                link_ceiling=ceiling,
            )
            assert traces is not None and traces.sources is not None
            assert traces.modes.halted() is False
            watch.on = True
            assert traces.modes.halted() is True
            assert traces.sources.link_ceiling is ceiling
            assert traces.known is not None

    run(body())


def test_tel_05_the_process_reads_four_eyes_anew_and_knows_the_links() -> None:
    source = " ".join(inspect.getsource(control._serve).split())
    assert "look=catalog.reader.refresh if catalog is not None else None" in source
    assert "TraceDebug(pool, loops.four_eyes.against_one)" in source
    assert "debug=debug, link_ceiling=link_registry.ceiling" in source


def test_tel_03_the_process_of_flow_control_uses_that_wiring() -> None:
    source = inspect.getsource(control._serve)
    assert "traces = trace_runs(" in source
    assert "create_task(traces.run(stop))" in source


def test_tel_02_a_claim_does_not_fail_for_its_trace(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def broken(*_args: Any, **_kw: Any) -> dict[str, str]:
        raise RuntimeError(MARKER)

    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator) as r:
            t = traced(r)
            monkeypatch.setattr(t.traces, "names", broken)

            async def notify(_call: dict[str, Any]) -> StepResult:
                return StepResult(Outcome.OK, {})

            text = definition("- {id: say, type: notify@1, to: {groups: [r]}, text: x}")
            run_id = await r.start(text)
            worker = await t.worker(local={"notify": notify})
            assert await r.until(worker, run_id, {"succeeded", "failed"}) == "succeeded"
            (step,) = [s["attributes"] for s in await t.spans() if s["name"] == "flow.step"]
            assert (step["flow.workflow"], step["flow.step_id"]) == ("other", "other")

    run(body())


@pytest.mark.parametrize("exporting", [False, True])
def test_tel_03_only_the_own_trace_of_a_run_leaves_flow(exporting: bool) -> None:
    """A claim flow-control did not mark carries the trace of a caller. A
    worker with an endpoint sends neither a span of it nor hands it on; one
    without passes it to the provider as before (ADR 0081)."""
    collector = Collector()
    seen: list[httpx.Headers] = []

    def provider(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers)
        return httpx.Response(200, json={"status": "succeeded", "output": {}})

    step = _step("files/read_file@1", traceparent=CALLER)
    del step["trace"]
    step |= {
        "deadline": (dt.datetime.now(dt.UTC) + dt.timedelta(seconds=30)).isoformat(),
        "target": {"provider": "files", "endpoint": "https://p", "reach": "direct"},
    }
    step["call"] |= {"run_id": 7, "idempotency_key": "k"}

    async def go() -> None:
        worker = _worker(Control(), collector.http)
        if not exporting:
            worker._tracer = tracing.Tracer("flow-worker")
        http = httpx.AsyncClient(transport=httpx.MockTransport(provider))
        worker.caller = ProviderCaller(worker.control, http)
        await worker.run_step(step)
        await worker._tracer.flush()

    asyncio.run(go())
    assert collector.bodies == []
    (headers,) = seen
    old = CALLER.split("-")[1]
    assert (old in headers.get("traceparent", "")) is not exporting


# --- without a database -----------------------------------------------------


class Control:
    """The worker protocol, reduced to what ``run_step`` needs."""

    def __init__(self, heartbeat: str = "continue") -> None:
        self.heartbeat = heartbeat
        self.reports: list[dict[str, Any]] = []

    async def post(self, path: str, body: dict[str, Any], limit_s: float = 10.0) -> Any:
        if path == "report":
            self.reports.append(body)
        if path == "trace-modes":
            return {"modes": {str(run): {"debug_until": None} for run in body["runs"]}}
        return {"status": self.heartbeat} if path == "heartbeat" else None


def _step(kind: str = "llm@1", **kw: Any) -> dict[str, Any]:
    call = {"type": kind, "config": {"model": "local-small"}, "step_id": "ask", "attempt": 2}
    names = {"workflow": "probe", "step_id": "ask", "model": MODEL}
    context = tracing.TraceContext.new()
    return {"proof": "p", "call": call, "traceparent": context.header, "trace": names, **kw}


def _worker(control: Control, http: httpx.AsyncClient, **kw: Any) -> RemoteWorker:
    exporter = tracing.OtlpExporter(http, "https://collector:4318")
    telemetry = Telemetry("flow-worker", Metrics(), tracing.Tracer("flow-worker", exporter))
    caller = ProviderCaller(control, None)  # type: ignore[arg-type]
    return RemoteWorker(control, caller, telemetry=telemetry, **kw)  # type: ignore[arg-type]


def _spans_of(step: dict[str, Any], result: StepResult) -> dict[str, dict[str, Any]]:
    collector = Collector()

    async def model(_call: dict[str, Any]) -> StepResult:
        return result

    async def go() -> None:
        worker = _worker(Control(), collector.http, local={"llm": model})
        await worker.run_step(step)
        await worker._tracer.flush()

    asyncio.run(go())
    return {s["name"]: s["attributes"] for s in conforming(collector.bodies)}


def test_tel_02_a_step_refused_for_its_budget_calls_no_model() -> None:
    spans = _spans_of(_step(refused="llm_budget"), StepResult(Outcome.OK, {}))
    assert list(spans) == ["flow.step"]
    assert spans["flow.step"]["papaia.outcome"] == "refused"
    assert spans["flow.step"]["error.type"] == "FLOW-LLM-BUDGET-EXCEEDED"
    assert spans["flow.step"]["flow.attempt"] == 2  # noqa: PLR2004


def test_tel_02_unknown_tokens_are_left_out() -> None:
    usage = {"prompt_tokens": True, "completion_tokens": -1}
    spans = _spans_of(_step(), StepResult(Outcome.OK, {"text": MARKER, "usage": usage}))
    assert spans["chat"]["gen_ai.request.model"] == "local-small"
    assert not [key for key in spans["chat"] if key.startswith("gen_ai.usage")]


def test_tel_02_the_halt_of_the_platform_is_a_refusal() -> None:
    class Halt:
        on = False

        def active(self) -> bool:
            return self.on

    halt = Halt()
    collector = Collector()

    async def model(_call: dict[str, Any]) -> StepResult:
        halt.on = True
        await asyncio.sleep(60)
        raise AssertionError

    async def go() -> None:
        worker = _worker(
            Control("abort"),
            collector.http,
            local={"llm": model},
            halt=halt,
            heartbeat_s=0.01,
        )
        await worker.run_step(_step())
        await worker._tracer.flush()

    asyncio.run(go())
    for span in conforming(collector.bodies):
        assert span["attributes"]["papaia.outcome"] == "refused"
        assert span["attributes"]["error.type"] == "platform_halt"


def test_tel_03_a_collector_that_does_not_answer_holds_up_no_step() -> None:
    async def hang(_request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(60)
        raise AssertionError

    async def model(_call: dict[str, Any]) -> StepResult:
        return StepResult(Outcome.OK, {"text": "x"})

    async def go() -> int:
        control = Control()
        http = httpx.AsyncClient(transport=httpx.MockTransport(hang))
        worker = _worker(control, http, local={"llm": model})
        stop = asyncio.Event()
        sending = asyncio.create_task(worker._tracer.run(stop, every_s=0.0))
        async with asyncio.timeout(5):
            for _ in range(20):
                await worker.run_step(_step())
        sending.cancel()
        return len(control.reports)

    assert asyncio.run(go()) == 20  # noqa: PLR2004


@pytest.mark.parametrize(
    ("outcome", "output", "expected"),
    [
        ("ok", {"class": "x"}, ("ok", "")),
        ("not_sent", {"class": "not_sent"}, ("failed", "not_sent")),
        ("retryable", None, ("failed", "retryable")),
        ("rate_limited", {}, ("failed", "rate_limited")),
        ("invalid_input", {}, ("failed", "invalid_input")),
        ("not_found", {}, ("failed", "not_found")),
        ("conflict", {}, ("failed", "conflict")),
        ("unknown_outcome", "text", ("failed", "unknown_outcome")),
        ("auth", {}, ("refused", "auth")),
        ("forbidden", {}, ("refused", "forbidden")),
        ("permanent", {"class": "no_endpoint"}, ("failed", "no_endpoint")),
        ("permanent", {"class": MARKER, "code": "FLOW-" + MARKER}, ("failed", "permanent")),
        (
            "permanent",
            {"class": "model_class", "code": "FLOW-MODEL-CLASS"},
            ("refused", "FLOW-MODEL-CLASS"),
        ),
        (
            "permanent",
            {"class": "link_data_class", "code": "FLOW-LINK-DATA-CLASS"},
            ("refused", "FLOW-LINK-DATA-CLASS"),
        ),
        (
            "permanent",
            {"class": "model_route_unknown", "code": "FLOW-LLM-ROUTE-REFUSED"},
            ("failed", "FLOW-LLM-ROUTE-REFUSED"),
        ),
    ],
)
def test_tel_02_outcome_of_a_step(outcome: str, output: Any, expected: tuple[str, str]) -> None:
    assert trace_codes.of_step(outcome, output) == expected


@pytest.mark.parametrize(
    ("state", "failed", "error", "expected"),
    [
        ("succeeded", False, (None, None, None), ("ok", "")),
        ("failed", True, ("permanent", None, "no_endpoint"), ("failed", "no_endpoint")),
        ("failed", True, ("expression", None, None), ("failed", "expression")),
        ("failed", True, ("tools_limit", None, None), ("failed", "tools_limit")),
        (
            "failed",
            True,
            ("permanent", None, "subflow_data_class"),
            ("refused", "subflow_data_class"),
        ),
        ("failed", True, (PERSON, "other", MARKER), ("failed", "other")),
        ("timed_out", False, ("run_timeout", None, None), ("failed", "timed_out")),
        ("compensation_failed", True, ("permanent", None, None), ("failed", "compensation_failed")),
        # A hold left its error, then a person cancelled the run.
        ("cancelled", False, ("unknown_outcome", None, None), ("stopped", "cancelled")),
        ("compensated", False, (None, None, None), ("stopped", "cancelled")),
        ("compensated", True, ("conflict", None, None), ("failed", "conflict")),
        (
            "failed",
            True,
            ("permanent", "FLOW-LLM-BUDGET-EXCEEDED", "llm_budget"),
            ("refused", "FLOW-LLM-BUDGET-EXCEEDED"),
        ),
    ],
)
def test_tel_02_outcome_of_a_run(
    state: str, failed: bool, error: tuple[Any, Any, Any], expected: tuple[str, str]
) -> None:
    now = dt.datetime.now(dt.UTC)
    ending = RunEnding("w", "f", state, None, now, now, failed, *error)
    assert trace_codes.of_run(ending) == expected


def test_tel_02_a_used_up_token_budget_is_a_refusal() -> None:
    now = dt.datetime.now(dt.UTC)
    ending = RunEnding(
        "w", "f", "failed", None, now, now, True, "tools_limit", None, None, budget=True
    )
    assert trace_codes.of_run(ending) == ("refused", "tools_limit")


def test_tel_02_every_class_flow_names_is_listed() -> None:
    """A class a part of Flow gives a result by name is one ``error.type``
    may carry."""
    src = Path(trace_codes.__file__).parents[3]
    planner = src / "flow-interpreter/src/papaia_flow_interpreter/planner.py"
    names = (
        *("batches", "connection_use", "control_api", "exchange", "input_artifacts"),
        *("language_model", "notifications", "run_artifacts", "run_context", "state_store"),
        *("subflows", "webhook_answers", "worker", "workflow_events"),
    )
    here = [Path(trace_codes.__file__).with_name(f"{n}.py") for n in names]
    given = re.compile(
        r'(?:"class": |_refuse\(|_Refused\(\s*|_fail\(|StepCredentials\(refused=)"([a-z_]+)"'
    )
    named = {
        name
        for path in (*here, planner)
        for name in given.findall(path.read_text(encoding="utf-8"))
    }
    # A test run is no run and sends no trace; the others halt a run before
    # its step starts.
    assert named - trace_codes.CLASSES == {"trial_write", "reauth", "identity_revoked"}
    assert {"subflow_data_class", "state_limit", "read_only", "batch_mode"} <= named


def test_tel_06_the_step_of_a_path_is_the_declared_one() -> None:
    from papaia_flow_definition.strict_yaml import load  # noqa: PLC0415
    from papaia_flow_services.run_traces import declared_step  # noqa: PLC0415

    text = definition(
        """
- id: each
  type: for@1
  items: "${trigger.data.rows}"
  steps:
    - {id: model, type: notify@1, to: {groups: [r]}, text: x}
- id: research
  type: llm.tools@1
  model: m
  prompt: p
  tools: [{name: a, type: files/read_file@1}]
"""
    )
    steps = {str(ref.step["id"]): ref.step for ref in iter_steps(load(text).data)}
    assert declared_step(steps, "each[3]/model") == "model"
    assert declared_step(steps, "research[0]/model") == "research"
    assert declared_step(steps, "research[1]/call[2]") == "research"
    assert declared_step(steps, "nobody/start") == "other"


def test_tel_06_the_worker_takes_no_name_from_the_configuration() -> None:
    """Without names from flow-control nothing of the call is named, whatever
    the rendered configuration holds."""
    collector = Collector()
    config = {"server": "erp", "tool": PERSON, "connection": MARKER}

    async def go() -> None:
        worker = _worker(Control(), collector.http)
        for kind in ("mcp@1", "erp/mueller@1"):
            step = _step(kind, refused="unknown_provider")
            step["call"]["config"] = config
            await worker.run_step(step)
        await worker._tracer.flush()

    asyncio.run(go())
    spans = [s["attributes"] for s in conforming(collector.bodies)]
    assert [s["flow.step_type"] for s in spans] == ["mcp", "other"]
    for span in spans:
        assert span["flow.provider"] == span["flow.action"] == span["gen_ai.tool.name"] == "other"
    for word in (PERSON, MARKER, "mueller"):
        assert word not in collector.text
