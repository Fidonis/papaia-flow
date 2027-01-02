"""Content in debug (TEL-05, TEL-18, TEL-20; ADR 0242).

The runs are real: flow-control and a worker send to one collector, and the
worker asks flow-control right before it sends. Each source of data has a marker
of its own. Where its class is too high or not known, the marker is in nothing
that was sent; in no case it is in a log line, down to ``DEBUG``. Every trace is
checked against the schema and the reference rule of the contract.

The tests need ``FLOW_TEST_DSN``.
"""

from __future__ import annotations

import asyncio
import copy
import dataclasses
import datetime as dt
import functools
import json
import logging
import time
import uuid
from collections.abc import AsyncIterator, Callable, Collection, Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
from api_support import reset_api
from engine_support import dsn, require_dsn, run  # noqa: F401 - fixture
from interpreter_support import definition
from services_support import Rig, rig
from test_run_traces import Traced, _erp, traced
from trace_contract_support import conforming, notice

from papaia_flow_contract import tracing
from papaia_flow_contract.trace_content import (
    ARGUMENTS,
    DATA_CLASS,
    FIELDS,
    INPUT,
    OUTPUT,
    REASON,
    RESULT,
)
from papaia_flow_engine.interface import NOBODY_ENTERED
from papaia_flow_engine.retry import Outcome
from papaia_flow_interpreter.evaluator import Evaluator
from papaia_flow_release.environment import ConnectionBinding
from papaia_flow_services import (
    trace_debug,
    trace_known,
    trace_modes,
    trace_notice,
    trace_sources,
    workflow_events,
)
from papaia_flow_services.four_eyes import Setting
from papaia_flow_services.language_model import Gateway
from papaia_flow_services.subflows import Subflows
from papaia_flow_services.trace_debug import TraceDebug
from papaia_flow_services.trace_known import Known
from papaia_flow_services.trace_modes import TraceModes, scope_of, store
from papaia_flow_services.trace_sources import Sources
from papaia_flow_services.worker import RemoteWorker, StepResult, called, llm_executor

API = "urn:papaia:flow:api"
Answer = Callable[[str, Any], StepResult]
# A credential without a sign of it in its looks, so that only its name gives it away.
WORD = "zebrafink"
TOLD = trace_notice.told


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def event(text: str, source: str | None = API, **more: Any) -> dict[str, Any]:
    out = {"id": str(uuid.uuid4()), "time": _now().isoformat(), "data": {"text": text}, **more}
    return {**out, "source": source} if source is not None else out


@pytest.fixture(scope="module")
def evaluator() -> Iterator[Evaluator]:
    require_dsn()
    ev = Evaluator()
    try:
        yield ev
    finally:
        ev.close()


@pytest.fixture(autouse=True)
def told(monkeypatch: pytest.MonkeyPatch) -> set[int]:
    """As if Flow told everybody; the runs in the set are the exception."""
    missing: set[int] = set()

    async def everybody(_con: Any, runs: Collection[int]) -> frozenset[int]:
        return frozenset(runs) - missing

    monkeypatch.setattr(trace_debug, "NOTICE_SHOWN", True)
    monkeypatch.setattr(trace_notice, "told", everybody)
    return missing


@pytest.fixture(autouse=True)
def logs(caplog: pytest.LogCaptureFixture) -> Iterator[pytest.LogCaptureFixture]:
    """No marker in any log line of any test, whatever its class."""
    caplog.set_level(logging.DEBUG)
    yield caplog
    written = "\n".join(
        f"{record.getMessage()} {record.args} {record.exc_text}" for record in caplog.records
    )
    assert "ZEBRA" not in written and WORD not in written


class Caller:
    """A provider: ``answer`` gives the result of an action and its input."""

    def __init__(self, answer: Answer) -> None:
        self.answer = answer
        self.got: list[dict[str, Any]] = []

    async def call(self, step: dict[str, Any], _proof: str) -> StepResult:
        opened = time.time_ns()
        kind, config = str(step["call"]["type"]), step["call"]["config"]
        self.got.append(config.get("input"))
        return called(
            self.answer(kind.rpartition("/")[2].partition("@")[0], config.get("input")), opened
        )


def echo(action: str, given: Any) -> StepResult:
    """A provider with a secret of its own that repeats what it was given."""
    return StepResult(Outcome.OK, {"note": f"ZEBRA-{action}", "given": given})


class Model:
    """A model that repeats everything it was told, also what the gateway adds."""

    def __init__(self, memory: str = "", asks: int = 0) -> None:
        self.memory, self.asks = memory, asks
        self.seen: list[dict[str, Any]] = []

    def _take(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.seen.append(body)
        said = " ".join(str(m.get("content")) for m in body["messages"])
        if "x-papaia-memory" in request.headers:
            said += " " + self.memory
        message: dict[str, Any] = {"content": "answer " + said}
        if self.asks and body.get("tools"):
            self.asks -= 1
            arguments = json.dumps({"q": said})
            call = {"id": "c1", "function": {"name": "look_up", "arguments": arguments}}
            message = {"content": None, "tool_calls": [call]}
        return httpx.Response(200, json={"choices": [{"message": message}], "usage": {}})

    def local(self) -> dict[str, Any]:
        http = httpx.AsyncClient(transport=httpx.MockTransport(self._take), base_url="http://gw/v1")
        complete = Gateway(http, "k-flow").complete
        return {
            "llm": llm_executor(complete),
            "llm.tools": llm_executor(functools.partial(complete, tools=True)),
        }


@dataclasses.dataclass
class Debug:
    """A rig with a release of debug for the workflow ``probe``."""

    t: Traced
    debug: TraceDebug
    halted: bool = False
    against: str = ""
    links: dict[str, str] = dataclasses.field(default_factory=dict)
    workers: list[RemoteWorker] = dataclasses.field(default_factory=list)

    @property
    def r(self) -> Rig:
        return self.t.r

    async def release(self, workflow: str = "probe", *, alone: bool = False) -> int:
        asked = await self.debug.request(workflow, "why", "P-a")
        number: int = asked["id"]
        await self.debug.approve(workflow, number, "P-a" if alone else "P-b", admin=True)
        return number

    async def worker(self, answer: Answer = echo, model: Model | None = None) -> RemoteWorker:
        worker = await self.t.worker(
            name=f"w{uuid.uuid4().hex[:8]}", local=(model or Model()).local()
        )
        worker.caller = Caller(answer)  # type: ignore[assignment]
        self.workers.append(worker)
        return worker

    async def finish(self, run_id: int, *args: Any, ends: str = "succeeded") -> None:
        worker = await self.worker(*args)
        assert await self.r.until(worker, run_id, {"succeeded", "failed"}) == ends

    async def spans(self) -> list[dict[str, Any]]:
        for worker in self.workers:
            await worker._contents.settle(30)
        await self.t.traces.collect()
        for tracer in self.t.tracers:
            await tracer.flush()
        return conforming(self.t.collector.bodies, now=int(time.time()))

    async def calls(self) -> list[dict[str, Any]]:
        """The attributes of the spans with content, in order."""
        return [s["attributes"] for s in await self.spans() if FIELDS & s["attributes"].keys()]

    @property
    def text(self) -> str:
        return self.t.collector.text


@asynccontextmanager
async def debugging(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
    **classes: str,
) -> AsyncIterator[Debug]:
    """``classes``: of the connections ``c1`` and ``c2``, ``internal`` by default."""
    bound = {
        name: ConnectionBinding(name, "erp@1", data_class=classes.get(name, "internal"))
        for name in ("c1", "c2")
    }

    async def connections() -> dict[str, ConnectionBinding]:
        return bound

    await reset_api(dsn)
    async with rig(dsn, tmp_path, evaluator, connections=connections) as r:
        await r.registry.register(_erp(), endpoint="https://erp:8443")
        debug = TraceDebug(r.env.pool, lambda: out.against)
        modes = TraceModes(r.env.pool, debug, lambda: out.halted)
        out = Debug(traced(r, modes=modes), debug)

        async def ceiling(provider: str, _capability: str) -> str | None:
            return out.links.get(provider)

        out.t.traces.sources = Sources(r.env.pool, r.interp, r.registry, connections, ceiling)
        out.t.traces.known = Known(r.env.pool)
        yield out


CHAIN = definition(
    """
- id: book
  type: erp/book@1
  connection: c1
  input: {text: "${trigger.data.text}", again: "${'x ' + trigger.data.text}"}
- {id: join, type: set@1, values: {all: "${steps.book.output.note}"}}
- {id: first, type: llm@1, model: local-small, prompt: "Read ${steps.join.output.all}"}
- id: second
  type: llm@1
  model: local-small
  system: "ZEBRA-system"
  prompt: "${steps.first.output.text}"
- {id: ship, type: erp/ship@1, connection: c2, input: {text: "${steps.second.output.text}"}}
"""
)


# --- classes (TEL-20) -------------------------------------------------------


def test_tel_20_within_internal_the_content_shows(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        async with debugging(dsn, tmp_path, evaluator) as d:
            await d.release()
            await d.finish(await d.r.start(CHAIN, event("ZEBRA-trigger")))
            book, first, second, ship = await d.calls()
            assert json.loads(book[ARGUMENTS]) == {
                "text": "ZEBRA-trigger",
                "again": "x ZEBRA-trigger",
            }
            assert json.loads(book[RESULT])["note"] == "ZEBRA-book"
            assert json.loads(first[INPUT]) == [
                {"role": "user", "parts": [{"type": "text", "content": "Read ZEBRA-book"}]}
            ]
            (answer,) = json.loads(second[OUTPUT])
            assert answer["role"] == "assistant"
            assert "ZEBRA-book" in answer["parts"][0]["content"]
            assert json.loads(second[INPUT])[0]["role"] == "system"
            assert "ZEBRA-book" in ship[ARGUMENTS]
            for span in (book, first, second, ship):
                assert span[DATA_CLASS] == "internal"
                assert REASON not in span
                assert span["papaia.mode"] == "debug"
            # Every other span has measurements alone, the action in a provider too.
            others = [s for s in await d.spans() if not FIELDS & s["attributes"].keys()]
            assert {s["name"] for s in others} == {"flow.run", "flow.step", "flow.provider.action"}

    run(body())


@pytest.mark.parametrize(
    "data_class", ["partner_contact", "confidential", "professional_secret", ""]
)
def test_tel_20_a_connection_above_the_workflow_hides_what_follows(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
    data_class: str,
) -> None:
    """The workflow says ``internal``. Its connection brings in more, the model
    repeats it, the next one too, and the last step sends it on."""

    async def body() -> None:
        async with debugging(dsn, tmp_path, evaluator, c1=data_class) as d:
            await d.release()
            await d.finish(await d.r.start(CHAIN, event("ZEBRA-trigger")))
            book, *later = await d.calls()
            hidden = notice(data_class or None)
            assert "ZEBRA-trigger" in book[ARGUMENTS]
            assert book[RESULT] == hidden
            assert (book[DATA_CLASS], book[REASON]) == ("internal", "data_class")
            assert len(later) == 3  # noqa: PLR2004
            for span in later:
                assert {span[key] for key in FIELDS & span.keys()} == {hidden}
                assert span[REASON] == "data_class"
                assert span.get(DATA_CLASS) == (data_class or None)
            assert "ZEBRA-book" not in d.text

    run(body())


@pytest.mark.parametrize("data_class", ["confidential", ""])
def test_tel_20_a_model_repeats_the_result_of_its_tool(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
    data_class: str,
) -> None:
    """In the arguments of its next call, in the next round and in the answer."""
    text = definition(
        """
- id: research
  type: llm.tools@1
  model: local-small
  prompt: "Find ${trigger.data.text}"
  max_rounds: 4
  tools:
    - name: look_up
      type: erp/book@1
      effect: read
      with: {connection: c1}
      input_schema: {type: object, properties: {q: {type: string}}}
- {id: say, type: llm@1, model: local-small, prompt: "Say ${steps.research.output.text}"}
""",
        "compliance: {ai_act: minimal}",
    )

    async def body() -> None:
        async with debugging(dsn, tmp_path, evaluator, c1=data_class) as d:
            await d.release()
            model = Model(asks=2)
            await d.finish(await d.r.start(text, event("ZEBRA-trigger")), echo, model)
            assert len([m for m in model.seen if "ZEBRA-book" in str(m)]) == 3  # noqa: PLR2004
            calls = await d.calls()
            kinds = [c["gen_ai.operation.name"] for c in calls]
            assert kinds == ["chat", "execute_tool", "chat", "execute_tool", "chat", "chat"]
            assert "ZEBRA-trigger" in calls[0][INPUT] and "look_up" in calls[0][OUTPUT]
            assert "ZEBRA-trigger" in calls[1][ARGUMENTS]
            assert "ZEBRA-book" not in d.text
            for span in calls[2:]:
                assert {span[key] for key in FIELDS & span.keys()} == {notice(data_class or None)}

    run(body())


def _sender(hint: str | None) -> dict[str, Any]:
    """A provider of mails as events that names ``hint`` as their class."""
    out = _erp()
    out["metadata"] = {**out["metadata"], "name": "post"}
    del out["spec"]["actions"]
    trigger = {
        "name": "message",
        "version": 1,
        "title": {"en": "x"},
        "delivery": "push",
        "guarantee": "at_least_once",
        "replay": "none",
        "ordering": "none",
        "config_schema": {"type": "object"},
        "events": [{"type": "*", "data_schema": {}}],
        "trust": "untrusted",
    }
    out["spec"]["triggers"] = [trigger | ({"data_class_hint": hint} if hint else {})]
    return out


ONE = "- {id: book, type: erp/book@1, connection: c1, input: {text: '${trigger.data.text}'}}"
MAILED = definition(ONE).replace(
    "{id: start, type: manual@1}", "{id: mail, type: post/message@1, connection: c2}"
)
MAIL = "urn:papaia:flow:probe:mail"


async def _by_event(d: Debug, text: str, given: dict[str, Any], sequence: int | None = 7) -> int:
    start = d.r.interp.run_start(d.r.interp.load(text), given, trigger="event")
    return await d.r.env.layer.start(dataclasses.replace(start, trigger_event=sequence))


@pytest.mark.parametrize(
    ("hint", "level"),
    [("internal", "internal"), ("personal", "personal"), (None, None)],
)
def test_tel_20_a_mail_has_the_class_its_trigger_names(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
    hint: str | None,
    level: str | None,
) -> None:
    async def body() -> None:
        async with debugging(dsn, tmp_path, evaluator) as d:
            await d.r.registry.register(_sender(hint), endpoint="https://post:8443")
            await d.release()
            await d.finish(await _by_event(d, MAILED, event("ZEBRA-mail", MAIL)))
            (book,) = await d.calls()
            assert ("ZEBRA-mail" in d.text) == (level == "internal")
            if level != "internal":
                assert book[ARGUMENTS] == book[RESULT] == notice(level)
                assert book[REASON] == "data_class"

    run(body())


@pytest.mark.parametrize(
    ("source", "shown"),
    [
        (API, True),
        ("urn:papaia:flow:form", True),
        ("urn:papaia:flow:webhook", True),
        ("urn:papaia:flow:assistant", True),
        ("urn:papaia:flow:failure", False),
        ("urn:papaia:flow:subflow", False),
        ("urn:papaia:flow:batch", False),
        ("urn:papaia:flow:workflow:other", False),
        ("urn:papaia:flow:probe:start", False),
        (None, False),
    ],
)
def test_tel_20_who_started_the_run(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
    source: str | None,
    shown: bool,
) -> None:
    async def body() -> None:
        async with debugging(dsn, tmp_path, evaluator) as d:
            await d.release()
            await d.finish(await d.r.start(definition(ONE), event("ZEBRA-start", source)))
            (book,) = await d.calls()
            assert ("ZEBRA-start" in d.text) == shown
            if not shown:
                assert book[ARGUMENTS] == notice(None)
                assert DATA_CLASS not in book

    run(body())


@pytest.mark.parametrize("source", ["urn:papaia:flow:failure", "urn:papaia:flow:batch", None])
def test_tel_20_a_trigger_says_nothing_of_another_start(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
    source: str | None,
) -> None:
    """The mails of the workflow are ``internal``; what started this run is not
    known, and neither is an answer that repeats it."""
    ask = "- {id: ask, type: llm@1, model: local-small, prompt: '${trigger.data.text}'}"
    text = MAILED + "    " + ask + "\n"

    async def body() -> None:
        async with debugging(dsn, tmp_path, evaluator) as d:
            await d.r.registry.register(_sender("internal"), endpoint="https://post:8443")
            await d.release()
            await d.finish(await _by_event(d, text, event("ZEBRA-start", source), None))
            _, asked = await d.calls()
            assert asked[OUTPUT] == notice(None)
            assert "ZEBRA" not in d.text

    run(body())


@pytest.mark.parametrize(
    ("step", "shown"),
    [
        ('{id: x, type: state.set@1, scope: workflow, key: k, value: "ZEBRA-state"}', False),
        ("{id: x, type: state.get@1, scope: workflow, key: k}", False),
        ("{id: x, type: wait@1, duration: 1s}", True),
    ],
)
def test_tel_20_what_other_runs_wrote_is_not_known(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
    step: str,
    shown: bool,
) -> None:
    async def body() -> None:
        async with debugging(dsn, tmp_path, evaluator) as d:
            await d.release()
            run_id = await d.r.start(definition(f"- {step}\n{ONE}"), event("ZEBRA-start"))
            worker = await d.worker()
            if "wait" in step:
                assert await d.r.until(worker, run_id, {"waiting"}) == "waiting"
                await d.r.env.make_due(run_id)
            assert await d.r.until(worker, run_id, {"succeeded", "failed"}) == "succeeded"
            await d.calls()
            assert ("ZEBRA-start" in d.text) == shown

    run(body())


@pytest.mark.parametrize(
    ("ceiling", "shown"), [("internal", True), ("confidential", False), ("", False)]
)
def test_tel_20_an_action_of_a_link_has_the_class_it_may_handle(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
    ceiling: str,
    shown: bool,
) -> None:
    """With and without a connection; without either the class is not known."""

    async def body() -> None:
        async with debugging(dsn, tmp_path, evaluator) as d:
            await d.release()
            bare = definition(ONE.replace("connection: c1, ", ""))
            for text in (definition(ONE), bare):
                d.links["erp"] = ceiling
                await d.finish(await d.r.start(text, event("start")))
                await d.spans()
                assert ("ZEBRA-book" in d.text) == shown
            d.t.collector.bodies.clear()
            d.links.clear()
            await d.finish(await d.r.start(bare, event("start")))
            (book,) = await d.calls()
            assert book[RESULT] == notice(None)

    run(body())


# --- errors, files, secrets, memory -----------------------------------------


def test_tel_20_the_connection_counts_beside_the_ceiling_of_a_link(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        async with debugging(dsn, tmp_path, evaluator, c1="confidential") as d:
            await d.release()
            d.links["erp"] = "internal"
            await d.finish(await d.r.start(definition(ONE), event("start")))
            (book,) = await d.calls()
            assert book[RESULT] == notice("confidential")
            assert "ZEBRA" not in d.text

    run(body())


def test_tel_20_the_event_of_another_workflow_is_not_known(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    """Whatever class its trigger names: that is the one of the sender, and says nothing
    of what the sender took in."""
    manifest = copy.deepcopy(workflow_events.MANIFEST)
    manifest["spec"]["triggers"][0]["data_class_hint"] = "internal"
    text = definition(ONE).replace(
        "{id: start, type: manual@1}",
        f"{{id: told, type: {workflow_events.TRIGGER_TYPE}, config: {{workflow: other}}}}",
    )

    async def body() -> None:
        async with debugging(dsn, tmp_path, evaluator) as d:
            await d.r.registry.register(manifest, trust="platform")
            await d.release()
            source = workflow_events.SOURCE_PREFIX + "other"
            await d.finish(await _by_event(d, text, event("ZEBRA-event", source)))
            (book,) = await d.calls()
            assert book[ARGUMENTS] == book[RESULT] == notice(None)
            assert "ZEBRA" not in d.text

    run(body())


@pytest.mark.parametrize(("hint", "level"), [("personal", "personal"), (None, None)])
def test_tel_20_a_signal_can_be_an_event_of_a_trigger(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
    hint: str | None,
    level: str | None,
) -> None:
    """Started by hand, but what the signal brings has the class of the mails."""
    steps = """
- {id: reply, type: wait_signal@1, signal: answered, correlation: "x1", timeout: 1h}
- {id: ship, type: erp/ship@1, connection: c1, input: {text: "${steps.reply.output.text}"}}
"""
    text = definition(steps).replace(
        "{id: start, type: manual@1}",
        "{id: start, type: manual@1}\n    - {id: mail, type: post/message@1, connection: c2}",
    )

    async def body() -> None:
        async with debugging(dsn, tmp_path, evaluator) as d:
            await d.r.registry.register(_sender(hint), endpoint="https://post:8443")
            await d.release()
            run_id = await d.r.start(text, event("x"))
            worker = await d.worker()
            woken: list[int] = []
            for _ in range(20):
                await worker.round()
                await worker.idle()
                said = {"text": "ZEBRA-signal"}
                if woken := await d.r.env.layer.deliver_signal("answered", "x1", said):
                    break
            assert woken == [run_id]
            assert await d.r.until(worker, run_id, {"succeeded", "failed"}) == "succeeded"
            (ship,) = await d.calls()
            assert ship[ARGUMENTS] == notice(level)
            assert "ZEBRA" not in d.text

    run(body())


def test_tel_20_a_compensation_is_not_known(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The same step, asked once as a step and once as a compensation."""
    of_step = Sources.of_step
    found: dict[bool, Any] = {}

    async def both(self: Sources, *args: Any, compensation: bool = False) -> Any:
        for kind in (False, True):
            found[kind] = await of_step(self, *args, compensation=kind)
        return found[compensation]

    monkeypatch.setattr(Sources, "of_step", both)

    async def body() -> None:
        async with debugging(dsn, tmp_path, evaluator) as d:
            await d.release()
            await d.finish(await d.r.start(definition(ONE), event("harvest")))
            assert found[False]["input"] == found[False]["output"] == ["internal", False]
            assert found[True]["input"] == found[True]["output"] == [None, True]

    run(body())


def test_tel_20_the_message_of_an_error_is_never_sent(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    def fail(_action: str, _given: Any) -> StepResult:
        output = {"class": "permanent", "message": "ZEBRA-error", "detail": "ZEBRA-error"}
        return StepResult(Outcome.PERMANENT, output)

    async def body() -> None:
        async with debugging(dsn, tmp_path, evaluator) as d:
            await d.release()
            await d.finish(await d.r.start(CHAIN, event("ZEBRA-trigger")), fail, ends="failed")
            (book,) = await d.calls()
            assert "ZEBRA-trigger" in book[ARGUMENTS]
            assert (RESULT in book, book["error.type"]) == (False, "permanent")
            assert "ZEBRA-error" not in d.text

    run(body())


def _refusing(message: str | None, *actions: str) -> Answer:
    """A provider whose ``actions`` fail, with the words of its target."""

    def answer(action: str, given: Any) -> StepResult:
        if action not in actions:
            return echo(action, given)
        more = {} if message is None else {"detail": {"said": message}}
        return StepResult(Outcome.PERMANENT, {"class": "permanent", "message": message, **more})

    return answer


TOOLS = definition(
    """
- id: research
  type: llm.tools@1
  model: local-small
  prompt: "Find ${trigger.data.text}"
  max_rounds: 5
  tools:
    - name: look_up
      type: erp/book@1
      effect: read
      with: {connection: c1}
      input_schema: {type: object, properties: {q: {type: string}}}
- {id: say, type: llm@1, model: local-small, prompt: "Say ${steps.research.output.text}"}
""",
    "compliance: {ai_act: minimal}",
)


def test_tel_20_a_model_repeats_the_error_of_its_tool(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    """Over three rounds and into the next step. The model itself is told all of
    it, as without debug."""

    async def body() -> None:
        async with debugging(dsn, tmp_path, evaluator) as d:
            await d.release()
            model = Model(asks=2)
            run_id = await d.r.start(TOOLS, event("ZEBRA-trigger"))
            await d.finish(run_id, _refusing("ZEBRA-error", "book"), model)
            assert len([m for m in model.seen if "ZEBRA-error" in str(m)]) == 3  # noqa: PLR2004
            first, call, second, again, third, say = await d.calls()
            assert "ZEBRA-error" not in d.text
            assert "ZEBRA-trigger" in first[OUTPUT] and "ZEBRA-trigger" in call[ARGUMENTS]
            # What it was told shows, with the class in place of the error.
            (told,) = [m for m in json.loads(second[INPUT]) if m["role"] == "tool"]
            assert json.loads(told["parts"][0]["response"]) == {"error": {"class": "permanent"}}
            assert (second[OUTPUT], second[REASON]) == (notice(None), "data_class")
            for span in (again, third, say):
                assert {span[key] for key in FIELDS & span.keys()} == {notice(None)}
                assert DATA_CLASS not in span

    run(body())


def test_tel_20_an_error_of_codes_alone_hides_nothing(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        async with debugging(dsn, tmp_path, evaluator) as d:
            await d.release()
            run_id = await d.r.start(TOOLS, event("ZEBRA-trigger"))
            await d.finish(run_id, _refusing(None, "book"), Model(asks=2))
            calls = await d.calls()
            assert len(calls) == 6  # noqa: PLR2004
            assert not [c for c in calls if REASON in c]

    run(body())


CAUGHT = """
- {id: book, type: erp/book@1, connection: c1, on_error: continue, input: {a: 1}}
"""
READS = "${steps.book.error.detail.message}"


def test_tel_20_a_later_step_reads_the_error(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    """By an expression, and still in a run that continues this one."""
    text = definition(
        CAUGHT
        + f"- {{id: ask, type: llm@1, model: local-small, prompt: 'Why {READS}'}}\n"
        + "- {id: ship, type: erp/ship@1, connection: c1, input: {t: '${steps.ask.output.text}'}}"
    )

    async def body() -> None:
        async with debugging(dsn, tmp_path, evaluator) as d:
            await d.release()
            old = await d.r.start(text, event("x"))
            model = Model()
            await d.finish(old, _refusing("ZEBRA-error", "book", "ship"), model, ends="failed")
            assert "ZEBRA-error" in str(model.seen)
            _, ask, ship = await d.calls()
            for span in (ask, ship):
                assert {span[key] for key in FIELDS & span.keys()} == {notice(None)}
            d.t.collector.bodies.clear()
            # The answer of the model is taken over, the error behind it is not.
            await d.finish(await d.r.env.layer.resume(old))
            shipped = (await d.calls())[-1]
            assert shipped[ARGUMENTS] == shipped[RESULT] == notice(None)
            assert shipped[REASON] == "data_class"
            assert "ZEBRA-error" not in d.text

    run(body())


def test_tel_20_a_subflow_is_given_the_error(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        async with debugging(dsn, tmp_path, evaluator) as d:
            child = d.r.interp.load(definition(ONE, name="below"))
            d.r.protocol.subflows = subflows = Subflows(
                d.r.env.pool,
                d.r.env.layer,
                _Deployed(),  # type: ignore[arg-type]
                d.r.interp,
            )
            above = definition(
                CAUGHT
                + f'- {{id: sub, type: subflow@1, digest: "{child.digest}",'
                + f' input: {{text: "{READS}"}}}}'
            )
            await d.release("below")
            run_id = await d.r.start(above, event("x"))
            first = [_refusing("ZEBRA-error", "book")]

            def answer(action: str, given: Any) -> StepResult:
                return (first.pop() if first else echo)(action, given)

            worker = await d.worker(answer)
            for _ in range(200):
                if (state := await d.r.state(run_id)) in ("succeeded", "failed"):
                    break
                await worker.round()
                await worker.idle()
                await subflows.deliver()
            assert state == "succeeded"
            assert worker.caller.got[-1] == {"text": "ZEBRA-error"}  # type: ignore[attr-defined]
            (book,) = await d.calls()
            assert book[ARGUMENTS] == book[RESULT] == notice(None)
            assert "ZEBRA-error" not in d.text

    run(body())


def test_tel_20_files_and_credentials_in_an_input(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    text = definition(
        """
- id: book
  type: erp/book@1
  connection: c1
  input:
    keep: harvest
    attachments: [{name: a, content: "${trigger.data.text}"}]
    picture: "data:image/png;base64,${trigger.data.text}"
    password: "${trigger.data.text}"
- {id: ask, type: llm@1, model: local-small, prompt: "password: ${trigger.data.text}"}
"""
    )

    async def body() -> None:
        async with debugging(dsn, tmp_path, evaluator) as d:
            await d.release()

            def quiet(_action: str, _given: Any) -> StepResult:
                return StepResult(Outcome.OK, {"access_token": "ZEBRA-token"})

            worker = await d.worker(quiet, Model())
            run_id = await d.r.start(text, event("ZEBRA-file"))
            assert await d.r.until(worker, run_id, {"succeeded", "failed"}) == "succeeded"
            # The provider got all of it.
            assert str(worker.caller.got).count("ZEBRA-file") == 3  # type: ignore[attr-defined] # noqa: PLR2004
            book, _ = await d.calls()
            assert "harvest" in book[ARGUMENTS]
            assert "ZEBRA" not in d.text

    run(body())


def test_tel_20_neither_connection_nor_token_is_part_of_the_content(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    """The settings of the connection, the reference to its secret, the token of
    the step and the context of the run go with the call."""

    async def settings(_name: str) -> dict[str, Any]:
        return {"host": "ZEBRA-setting"}

    async def body() -> None:
        async with debugging(dsn, tmp_path, evaluator) as d:
            d.r.protocol.connection_config = settings
            await d.release()
            worker = await d.worker(lambda _a, _g: StepResult(Outcome.OK, {"ok": True}))
            asked = worker.control.post
            handed: list[str] = []

            async def claim(path: str, sent: dict[str, Any], limit_s: float = 10.0) -> Any:
                answer = await asked(path, sent, limit_s)
                if path == "claim":
                    for step in answer["claims"]:
                        step["token"], step["context"] = "ZEBRA-token", "ZEBRA-context"
                        step["run_context"] = {"identity": {"subject": "ZEBRA-person"}}
                        step["connection"]["secret_ref"] = "ZEBRA-reference"
                        handed.append(str(step))
                return answer

            worker.control.post = claim  # type: ignore[method-assign, assignment]
            run_id = await d.r.start(definition(ONE), event("harvest"))
            assert await d.r.until(worker, run_id, {"succeeded", "failed"}) == "succeeded"
            assert "ZEBRA-setting" in handed[0]
            (book,) = await d.calls()
            assert json.loads(book[ARGUMENTS]) == {"text": "harvest"}
            assert "ZEBRA" not in d.text

    run(body())


@pytest.mark.parametrize("data_class", ["internal", "personal"])
def test_tel_18_a_memory_entry_is_no_field_and_bounds_the_answer(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
    data_class: str,
) -> None:
    """The gateway adds entries up to the class the request names, and Flow
    names that of the workflow. So an answer within ``internal`` may repeat
    one; the question never holds it, and above nothing shows."""
    text = definition(
        "- {id: ask, type: llm@1, model: local-small, company_memory: true, prompt: 'Who?'}"
    ).replace("data_class: internal", f"data_class: {data_class}")

    async def body() -> None:
        async with debugging(dsn, tmp_path, evaluator) as d:
            await d.release()
            model = Model("ZEBRA-memory")
            await d.finish(await d.r.start(text, event("x")), echo, model)
            (ask,) = await d.calls()
            assert "ZEBRA-memory" not in ask[INPUT]
            assert ("ZEBRA-memory" in d.text) == (data_class == "internal")
            if data_class != "internal":
                assert ask[OUTPUT] == ask[INPUT] == notice(data_class)
            assert not [key for key in ask if "memory" in key]

    run(body())


# --- subflows ---------------------------------------------------------------


class _Deployed:
    async def by_digest(self, digest: str, *, active: bool = False) -> dict[str, Any]:
        return {"digest": digest, "active": active}


@pytest.mark.parametrize("released", ["probe", "below"])
@pytest.mark.parametrize("data_class", ["internal", "confidential", ""])
def test_tel_20_a_subflow_has_the_class_of_both_runs(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
    data_class: str,
    released: str,
) -> None:
    """``c1`` is read in the one run and counts in the other, both ways. What a
    subflow gives back is its outcome today; its class counts all the same."""
    above_reads, below_reads = ("c1", "c2") if released == "below" else ("c2", "c1")
    below = definition(
        f"- {{id: get, type: erp/book@1, connection: {below_reads},"
        ' input: {text: "${trigger.data.text}"}}\n'
        "- {id: done, type: end@1, outcome: succeeded}",
        name="below",
    )

    async def body() -> None:
        async with debugging(dsn, tmp_path, evaluator, c1=data_class) as d:
            child = d.r.interp.load(below)
            d.r.protocol.subflows = subflows = Subflows(
                d.r.env.pool,
                d.r.env.layer,
                _Deployed(),  # type: ignore[arg-type]
                d.r.interp,
            )
            above = definition(
                f"- {{id: read, type: erp/cancel@1, connection: {above_reads}, input: {{a: 1}}}}\n"
                f'- {{id: sub, type: subflow@1, digest: "{child.digest}",'
                ' input: {text: "${steps.read.output.note}"}}\n'
                "- {id: ship, type: erp/ship@1, connection: c2,"
                ' input: {text: "${steps.sub.output}"}}'
            )
            await d.release(released)
            run_id = await d.r.start(above, event("x"))
            worker = await d.worker()
            for _ in range(200):
                if (state := await d.r.state(run_id)) in ("succeeded", "failed"):
                    break
                await worker.round()
                await worker.idle()
                await subflows.deliver()
            assert state == "succeeded"
            calls = await d.calls()
            shown = data_class == "internal"
            assert ("ZEBRA-cancel" in d.text) == (shown or released == "probe")
            assert ("ZEBRA-book" in d.text) == (shown and released == "below")
            # Only the workflow of the release has content.
            assert len(calls) == (1 if released == "below" else 2)
            if data_class != "internal":
                assert calls[-1][ARGUMENTS] == notice(data_class or None)

    run(body())


@pytest.mark.parametrize("how", ["erased", "restricted"])
def test_tel_05_closing_the_run_above_takes_the_content_of_a_subflow(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
    how: str,
) -> None:
    """While the content of the run below waits to be sent."""
    below = definition(
        "- {id: get, type: erp/book@1, connection: c1, input: {text: harvest}}\n"
        "- {id: done, type: end@1, outcome: succeeded}",
        name="below",
    )

    async def body() -> None:
        async with debugging(dsn, tmp_path, evaluator) as d:
            child = d.r.interp.load(below)
            d.r.protocol.subflows = subflows = Subflows(
                d.r.env.pool,
                d.r.env.layer,
                _Deployed(),  # type: ignore[arg-type]
                d.r.interp,
            )
            above = definition(
                f'- {{id: sub, type: subflow@1, digest: "{child.digest}", input: {{}}}}'
            )
            await d.release("below")
            run_id = await d.r.start(above, event("x"))
            worker = await d.worker()
            for _ in range(200):
                if await d.r.state(run_id) in ("succeeded", "failed"):
                    break
                await worker.round()
                await worker.idle()
                await subflows.deliver()
            layer = d.r.env.layer
            if how == "erased":
                await layer.erase_run(run_id, actor="t", reason="t")
            else:
                await layer.restrict_run(run_id, True, actor="t", reason="t")
            (get,) = await d.calls()
            assert get[REASON] == "excluded"
            assert "ZEBRA" not in d.text and "harvest" not in d.text

    run(body())


# --- from before the release (TEL-05) ---------------------------------------

TWO = definition(
    """
- {id: book, type: erp/book@1, connection: c1, input: {text: "${trigger.data.text}"}}
- {id: ask, type: llm@1, model: local-small, prompt: "Read ${steps.book.output.note}"}
- {id: ship, type: erp/ship@1, connection: c1, input: {text: "${steps.ask.output.text}"}}
"""
)


@pytest.mark.parametrize("data_class", ["internal", "confidential"])
def test_tel_05_a_run_continued_after_the_release_shows_nothing_from_before(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
    data_class: str,
) -> None:
    """It is a new run of the released workflow with results of the old one. What
    it takes over is replaced; what a model writes now has its class."""

    def once(action: str, given: Any) -> StepResult:
        if action == "ship":
            return StepResult(Outcome.INVALID_INPUT, {"class": "invalid_input"})
        return echo(action, given)

    async def body() -> None:
        async with debugging(dsn, tmp_path, evaluator, c1=data_class) as d:
            old = await d.r.start(TWO, event("ZEBRA-trigger"))
            await d.finish(old, once, ends="failed")
            await d.release()
            again = await d.r.env.layer.resume(old)
            await d.finish(again)
            (ship,) = await d.calls()
            level = "internal" if data_class == "internal" else "confidential"
            assert ship[ARGUMENTS] == ship[RESULT] == notice(level)
            assert ship[REASON] == "no_release"
            assert "ZEBRA" not in d.text

    run(body())


def test_tel_05_an_answer_from_old_data_has_at_least_its_class(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    def refuse_model() -> Model:
        model = Model()
        model._take = lambda _request: httpx.Response(400, json={})  # type: ignore[method-assign, assignment]
        return model

    async def body(data_class: str) -> None:
        async with debugging(dsn, tmp_path / data_class, evaluator, c1=data_class) as d:
            old = await d.r.start(TWO, event("ZEBRA-trigger"))
            await d.finish(old, echo, refuse_model(), ends="failed")
            await d.release()
            await d.finish(await d.r.env.layer.resume(old))
            ask, ship = await d.calls()
            assert ask[INPUT] == notice(data_class)
            assert ask[REASON] == "no_release"
            # New, and the contract lets it take up what it read.
            assert ("ZEBRA-book" in ask[OUTPUT]) == (data_class == "internal")
            assert ship[ARGUMENTS] == notice(data_class)

    for data_class in ("internal", "confidential"):
        (tmp_path / data_class).mkdir()
        run(body(data_class))


@pytest.mark.parametrize("sequence", [None, 8])
def test_tel_05_a_run_started_again_with_old_input(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
    sequence: int | None,
) -> None:
    """Started by hand or by a mail: the input keeps its time, and without an
    event of its own the run repeats another one."""

    async def body() -> None:
        async with debugging(dsn, tmp_path, evaluator) as d:
            await d.r.registry.register(_sender("internal"), endpoint="https://post:8443")
            early = {"time": (_now() - dt.timedelta(minutes=1)).isoformat()}
            await d.release()
            by_hand = event("ZEBRA-hand", **early)
            await d.finish(await d.r.start(definition(ONE), by_hand))
            # Late: the repeated run carries a time after the release.
            late = {} if sequence is None else early
            await d.finish(await _by_event(d, MAILED, event("ZEBRA-mail", MAIL, **late), sequence))
            # No time, no zone: nobody knows.
            for time_of in ({"time": None}, {"time": "2099-01-01T00:00:00"}):
                given = event("ZEBRA-when", **time_of)
                await d.finish(await d.r.start(definition(ONE), given))
            calls = await d.calls()
            assert len(calls) == 4  # noqa: PLR2004
            assert {c[REASON] for c in calls} == {"no_release"}
            assert "ZEBRA" not in d.text

    run(body())


def test_tel_05_a_subflow_of_a_run_from_before_the_release(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        async with debugging(dsn, tmp_path, evaluator) as d:
            above = await d.r.start(definition(ONE, name="above"), event("x"))
            await d.release()
            given = event("ZEBRA-above", "urn:papaia:flow:subflow")
            start = d.r.interp.run_start(d.r.interp.load(definition(ONE)), given, trigger="event")
            below = await d.r.env.layer.start(dataclasses.replace(start, above_run=above))
            await d.finish(below)
            (book,) = await d.calls()
            assert (book[ARGUMENTS], book[REASON]) == (notice("internal"), "no_release")
            assert "ZEBRA" not in d.text

    run(body())


# --- right before sending (TEL-05) ------------------------------------------


@pytest.mark.parametrize(
    ("how", "reason"),
    [
        ("expired", "no_release"),
        ("ended", "no_release"),
        ("second person", "no_release"),
        ("not told", "no_release"),
        ("halted", "halted"),
        ("erased", "excluded"),
        ("restricted", "excluded"),
        ("off", None),
        ("gone", None),
        ("no answer", None),
    ],
)
def test_tel_05_what_waits_when_debug_ends_loses_its_content(  # noqa: PLR0913, PLR0917
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
    told: set[int],
    monkeypatch: pytest.MonkeyPatch,
    how: str,
    reason: str | None,
) -> None:
    """The spans wait in the worker. ``reason`` None: nothing leaves at all."""

    async def body() -> None:  # noqa: PLR0912 - one branch per way
        async with debugging(dsn, tmp_path, evaluator) as d:
            number = await d.release(alone=True)
            run_id = await d.r.start(definition(ONE), event("ZEBRA-trigger"))
            await d.finish(run_id)
            await d.workers[-1]._contents.settle(30)
            layer = d.r.env.layer
            if how == "expired":
                d.debug.clock = lambda: _now() + dt.timedelta(days=7)
            elif how == "ended":
                await d.debug.end("probe", number, "P-c", released=True)
            elif how == "second person":
                d.against = "four_eyes"
            elif how == "not told":
                told.add(run_id)
            elif how == "halted":
                d.halted = True
            elif how == "erased":
                await layer.erase_run(run_id, actor="t", reason="t")
            elif how == "restricted":
                await layer.restrict_run(run_id, True, actor="t", reason="t")
            elif how == "off":
                await store(d.r.env.pool, scope_of("probe"), tracing.OFF)
            elif how == "gone":
                await layer.erase_run(run_id, actor="t", reason="t")
                assert await layer.drop_runs(_now() + dt.timedelta(days=1)) == [run_id]
            else:

                async def broken(_con: Any, _runs: Any) -> Any:
                    raise OSError("ZEBRA-trigger")

                monkeypatch.setattr(trace_modes, "traced", broken)
            calls = await d.calls()
            assert "ZEBRA" not in d.text
            if reason is None:
                assert d.t.collector.bodies == []
                return
            (book,) = calls
            assert book[ARGUMENTS] == book[RESULT] == notice("internal")
            assert book[REASON] == reason

    run(body())


def test_tel_05_without_a_notice_a_run_has_measurements_alone(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
    told: set[int],
) -> None:
    """From an entry without a notice on the rest of a run has none."""

    async def body() -> None:
        async with debugging(dsn, tmp_path, evaluator) as d:
            await d.release()
            run_id = await d.r.start(definition(ONE), event("ZEBRA-trigger"))
            told.add(run_id)
            await d.finish(run_id)
            spans = await d.spans()
            assert {s["attributes"]["papaia.mode"] for s in spans} == {"debug"}
            assert await d.calls() == []
            assert "ZEBRA" not in d.text

    run(body())


@pytest.mark.parametrize(
    ("when", "shown"), [("before", False), ("after", True), ("never", False), ("nobody", True)]
)
def test_tel_05_content_needs_the_notice_the_run_keeps(  # noqa: PLR0913, PLR0917
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
    monkeypatch: pytest.MonkeyPatch,
    when: str,
    shown: bool,
) -> None:
    """ADR 0246: ``told_at`` of the run against the time of the release."""

    async def body() -> None:
        async with debugging(dsn, tmp_path, evaluator) as d:
            monkeypatch.setattr(trace_notice, "told", TOLD)
            before = _now()
            await d.release()
            told_at = {"before": before, "after": _now(), "never": None, "nobody": NOBODY_ENTERED}[
                when
            ]
            workflow = d.r.interp.load(definition(ONE))
            start = d.r.interp.run_start(workflow, event("ZEBRA-trigger"), trigger="manual")
            run_id = await d.r.env.layer.start(dataclasses.replace(start, told_at=told_at))
            await d.finish(run_id)
            assert len(await d.calls()) == int(shown)
            assert ("ZEBRA-trigger" in d.text) == shown

    run(body())


def test_tel_05_a_run_outside_the_release_has_no_content(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    """One that began before it, and one of another workflow."""

    async def body() -> None:
        async with debugging(dsn, tmp_path, evaluator) as d:
            before = await d.r.start(definition(ONE), event("ZEBRA-before"))
            await d.release()
            other = await d.r.start(definition(ONE, name="other"), event("ZEBRA-other"))
            await d.finish(before)
            await d.finish(other)
            assert {s["attributes"]["papaia.mode"] for s in await d.spans()} == {"quality"}
            assert await d.calls() == []
            assert "ZEBRA" not in d.text

    run(body())


def test_tel_05_the_four_eyes_setting_is_read_anew() -> None:
    """Not as the last round of flow-control left it."""
    read = {"on": False}
    state = {"on": False}
    setting = Setting(catalog=lambda: state["on"], look=lambda: state.update(read))
    assert setting.against_one() == ""
    read["on"] = True
    assert (setting.on(), setting.against_one()) == (False, "four_eyes")


def test_a_class_that_cannot_be_found_never_stops_a_step(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        async with debugging(dsn, tmp_path, evaluator) as d:
            await d.release()
            assert d.t.traces.sources is not None

            async def broken() -> Any:
                raise OSError("ZEBRA-trigger")

            d.t.traces.sources.connections = broken
            await d.finish(await d.r.start(definition(ONE), event("ZEBRA-trigger")))
            (book,) = await d.calls()
            assert book[ARGUMENTS] == book[RESULT] == notice(None)
            assert "ZEBRA" not in d.text

    run(body())


# --- a credential named in one place and carried on without its name (TEL-20) -----------

CARRIED = definition(
    """
- {id: book, type: erp/book@1, connection: c1, input: {text: "harvest"}}
- {id: ask, type: llm@1, model: local-small, prompt: "harvest ${steps.book.output.password}"}
- {id: ship, type: erp/ship@1, connection: c1, input: {text: "${steps.ask.output.text}"}}
"""
)


def names_it(action: str, given: Any) -> StepResult:
    if action in ("book", "cancel"):
        return StepResult(Outcome.OK, {"password": WORD, "note": "harvest"})
    return echo(action, given)


def fails_at_ship(action: str, given: Any) -> StepResult:
    if action == "ship":
        return StepResult(Outcome.INVALID_INPUT, {"class": "invalid_input"})
    return names_it(action, given)


async def _carried(d: Debug, number: int) -> None:
    """The content shows, without the word."""
    calls = await d.calls()
    assert len(calls) == number
    assert WORD not in d.text
    for call in calls:
        shown = [call[key] for key in FIELDS & call.keys()]
        assert any("harvest" in text for text in shown), shown


def test_tel_20_another_worker_knows_what_was_named(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    """Each step at a worker that has seen nothing of the run before."""

    async def body() -> None:
        async with debugging(dsn, tmp_path, evaluator) as d:
            await d.release()
            run_id = await d.r.start(CARRIED, event("x"))
            for _ in range(20):
                if await d.r.state(run_id) == "succeeded":
                    break
                worker = await d.worker(names_it)
                await worker.round()
                await worker.idle()
            assert len([w for w in d.workers if w.caller.got]) >= 2  # type: ignore[attr-defined]  # noqa: PLR2004
            await _carried(d, 3)

    run(body())


def test_tel_20_a_continued_run_knows_what_the_first_one_named(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        async with debugging(dsn, tmp_path, evaluator) as d:
            await d.release()
            old = await d.r.start(CARRIED, event("x"))
            await d.finish(old, fails_at_ship, ends="failed")
            await d.finish(await d.r.env.layer.resume(old), names_it)
            await _carried(d, 4)

    run(body())


@pytest.mark.parametrize(
    "given",
    [
        {"password": WORD, "text": "harvest"},
        {"text": "harvest", "more": f"Passwort {WORD}"},
        {"text": "harvest", "headers": [{"name": "X-Api-Key", "value": WORD}]},
    ],
)
def test_tel_20_what_started_the_run_names_a_credential(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
    given: dict[str, Any],
) -> None:
    """The step passes it on under another name."""
    text = definition(
        "- {id: book, type: erp/book@1, connection: c1,"
        f' input: {{text: "harvest ${{trigger.data.text}}", a: "{WORD}"}}}}'
    )

    async def body() -> None:
        async with debugging(dsn, tmp_path, evaluator) as d:
            await d.release()
            started = {**event("x"), "data": given}
            await d.finish(await d.r.start(text, started))
            await _carried(d, 1)

    run(body())


@pytest.mark.parametrize(
    "said", [{"password": WORD, "text": WORD}, {"note": f"Passwort {WORD}", "text": WORD}]
)
def test_tel_20_a_signal_names_a_credential(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
    said: dict[str, Any],
) -> None:
    """No call brought it, so no worker has seen where it was named."""
    text = definition(
        """
- {id: reply, type: wait_signal@1, signal: answered, correlation: "x1", timeout: 1h}
- {id: ship, type: erp/ship@1, connection: c1, input: {text: "harvest ${steps.reply.output.text}"}}
"""
    )

    async def body() -> None:
        async with debugging(dsn, tmp_path, evaluator) as d:
            await d.release()
            run_id = await d.r.start(text, event("x"))
            worker = await d.worker()
            woken: list[int] = []
            for _ in range(20):
                await worker.round()
                await worker.idle()
                if woken := await d.r.env.layer.deliver_signal("answered", "x1", said):
                    break
            assert woken == [run_id]
            assert await d.r.until(worker, run_id, {"succeeded", "failed"}) == "succeeded"
            assert worker.caller.got == [{"text": f"harvest {WORD}"}]  # type: ignore[attr-defined]
            await _carried(d, 1)

    run(body())


def test_tel_20_a_name_in_the_arguments_counts_at_every_worker(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    text = definition(
        """
- id: book
  type: erp/book@1
  connection: c1
  input: {text: "harvest", password: "${trigger.data.text}"}
- {id: ship, type: erp/ship@1, connection: c1, input: {text: "harvest ${trigger.data.text}"}}
"""
    )

    async def body() -> None:
        async with debugging(dsn, tmp_path, evaluator) as d:
            await d.release()
            run_id = await d.r.start(text, event(WORD))
            for _ in range(20):
                if await d.r.state(run_id) == "succeeded":
                    break
                worker = await d.worker()
                await worker.round()
                await worker.idle()
            await _carried(d, 2)

    run(body())


@pytest.mark.parametrize("released", ["probe", "below"])
def test_tel_20_a_subflow_and_the_run_above_know_what_the_other_named(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
    released: str,
) -> None:
    """Also where the other run is not in debug."""
    below = definition(
        "- {id: get, type: erp/cancel@1, connection: c1,"
        ' input: {text: "harvest ${trigger.data.text}"}}\n'
        "- {id: done, type: end@1, outcome: succeeded}",
        name="below",
    )

    async def body() -> None:
        async with debugging(dsn, tmp_path, evaluator) as d:
            child = d.r.interp.load(below)
            d.r.protocol.subflows = subflows = Subflows(
                d.r.env.pool,
                d.r.env.layer,
                _Deployed(),  # type: ignore[arg-type]
                d.r.interp,
            )
            above = definition(
                "- {id: read, type: erp/book@1, connection: c1, input: {a: harvest}}\n"
                f'- {{id: sub, type: subflow@1, digest: "{child.digest}",'
                ' input: {text: "${steps.read.output.password}"}}\n'
                "- {id: ship, type: erp/ship@1, connection: c2,"
                f' input: {{text: "harvest {WORD}"}}}}'
            )
            await d.release(released)
            run_id = await d.r.start(above, event("x"))
            worker = await d.worker(names_it)
            for _ in range(200):
                if (state := await d.r.state(run_id)) in ("succeeded", "failed"):
                    break
                await worker.round()
                await worker.idle()
                await subflows.deliver()
            assert state == "succeeded"
            await _carried(d, 1 if released == "below" else 2)

    run(body())


@pytest.mark.parametrize("how", ["no collector", "off", "quality"])
def test_tel_07_without_content_a_claim_is_as_before(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
    monkeypatch: pytest.MonkeyPatch,
    how: str,
) -> None:
    """Nothing more goes to the worker, and nothing more is read."""

    async def never(*_args: Any, **_more: Any) -> Any:
        raise AssertionError("read without debug")

    monkeypatch.setattr(trace_known, "brought", never)
    monkeypatch.setattr(trace_known, "used", never)
    monkeypatch.setattr(trace_sources, "used", never)
    monkeypatch.setattr(Sources, "of_step", never)
    monkeypatch.setattr(Known, "handed", never)

    async def body() -> None:
        async with debugging(dsn, tmp_path, evaluator) as d:
            if how == "off":
                await store(d.r.env.pool, scope_of("probe"), tracing.OFF)
            if how == "no collector":
                d.r.protocol.traces = None
            worker = await d.worker(names_it)
            post = worker.control.post
            traces: list[dict[str, Any] | None] = []

            async def claim(path: str, sent: dict[str, Any], limit_s: float = 10.0) -> Any:
                answer = await post(path, sent, limit_s)
                if path == "claim":
                    traces.extend(step.get("trace") for step in answer["claims"])
                return answer

            worker.control.post = claim  # type: ignore[method-assign, assignment]
            run_id = await d.r.start(CARRIED, event("x"))
            assert await d.r.until(worker, run_id, {"succeeded", "failed"}) == "succeeded"
            assert len(traces) == 3  # noqa: PLR2004
            assert all("content" not in (trace or {}) for trace in traces)
            assert all((trace is None) == (how != "quality") for trace in traces)

    run(body())


async def _holding(d: Debug, word: str) -> set[str]:
    """The tables with a row that holds ``word``."""
    found = set()
    tables = await d.r.env.rows(
        "SELECT format('%I.%I', schemaname, tablename) AS name FROM pg_tables"
        " WHERE schemaname IN ('flow_exec', 'flow_api')"
    )
    for table in tables:
        name = table["name"]
        query = f"SELECT 1 FROM {name} t WHERE t::text LIKE '%' || $1 || '%' LIMIT 1"  # noqa: S608
        if await d.r.env.pool.fetch(query, word):
            found.add(name)
    return found


def test_tel_20_the_values_go_to_the_worker_that_prepares_the_run_alone(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Not with a claim, not to another worker, not once debug has ended or the run
    is over for a while, and into no table."""
    monkeypatch.setattr(trace_known, "AFTER_S", 0.2)

    async def body() -> None:
        async with debugging(dsn, tmp_path, evaluator) as d:
            worker = await d.worker(names_it)
            plain = await d.r.start(CARRIED, event("x"))
            assert await d.r.until(worker, plain, {"succeeded", "failed"}) == "succeeded"
            stored = await _holding(d, WORD)
            number = await d.release()
            post, handed = worker.control.post, []
            answers: list[Any] = []

            async def noted(path: str, sent: dict[str, Any], limit_s: float = 10.0) -> Any:
                answer = await post(path, sent, limit_s)
                if path == "claim":
                    handed.extend(answer["claims"])
                if path == "trace-known":
                    answers.append(answer)
                return answer

            worker.control.post = noted  # type: ignore[method-assign, assignment]
            run_id = await d.r.start(CARRIED, event("x"))
            assert await d.r.until(worker, run_id, {"succeeded", "failed"}) == "succeeded"
            await worker._contents.settle(30)
            assert len(handed) == len(answers) == 3  # noqa: PLR2004
            for step in handed:
                assert step["trace"]["content"].keys() == {"input", "output"}
                assert WORD not in str({k: v for k, v in step.items() if k != "call"})
            assert WORD in answers[0]["known"]
            assert await _holding(d, WORD) == stored

            traces = d.t.traces
            own = next(iter(traces.known._runs[run_id].workers))  # type: ignore[union-attr]
            assert await traces.credentials(run_id, own) is not None
            other = await d.worker(names_it)
            assert await other._known(run_id) == {}
            assert await other._known(plain) == {}
            d.halted = True
            assert await traces.credentials(run_id, own) is None
            d.halted = False
            await asyncio.sleep(0.3)
            assert await traces.credentials(run_id, own) is None
            assert traces.known._runs == {}  # type: ignore[union-attr]

            again = await d.r.start(CARRIED, event("x"))
            await worker.round()
            await worker.idle()
            assert await traces.credentials(again, own) is not None
            await d.debug.end("probe", number, "P-a", released=True)
            assert await traces.credentials(again, own) is None

    run(body())


def test_tel_07_no_step_waits_for_what_flow_control_looks_through(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def slow(*_args: Any, **_more: Any) -> None:
        time.sleep(1)

    monkeypatch.setattr(trace_known, "learn_call", slow)
    monkeypatch.setattr(trace_known, "learn_texts", slow)
    monkeypatch.setattr(trace_known, "ANSWER_S", 0.2)

    async def body() -> None:
        async with debugging(dsn, tmp_path, evaluator) as d:
            await d.release()
            claims: list[float] = []
            worker = await d.worker(names_it)
            post = worker.control.post

            async def timed(path: str, sent: dict[str, Any], limit_s: float = 10.0) -> Any:
                started = time.monotonic()
                answer = await post(path, sent, limit_s)
                if path == "claim":
                    claims.append(time.monotonic() - started)
                return answer

            worker.control.post = timed  # type: ignore[method-assign, assignment]
            run_id = await d.r.start(CARRIED, event("x"))
            assert await d.r.until(worker, run_id, {"succeeded", "failed"}) == "succeeded"
            assert max(claims) < 0.9  # noqa: PLR2004
            for call in await d.calls():
                assert {call[key] for key in FIELDS & call.keys()} == {notice(None)}

    run(body())
