"""The content of a span is judged when it is kept and when it is sent
(TEL-05, TEL-20; ADR 0242)."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Collection, Mapping

import pytest
from trace_contract_support import CLASSES, CONTENT, Collector, conforming, notice

from papaia_flow_contract_core import trace_content as tc
from papaia_flow_contract_core import tracing

MARKER = "ZEBRA-7731"
UNTIL = int(time.time()) + 3600
DEBUG = tracing.Mode(UNTIL)


def _sent(content: tc.Content | None, mode: tracing.Mode = DEBUG) -> tuple[dict[str, object], str]:
    """The attributes of a tool call with ``content`` as the collector gets
    them, checked against the contract, and everything that was sent."""
    collector = Collector()

    async def modes(runs: Collection[int]) -> Mapping[int, tracing.Mode]:
        return dict.fromkeys(runs, mode)

    async def go() -> None:
        exporter = tracing.OtlpExporter(collector.http, "https://otel:4318", modes=modes)
        tracer = tracing.Tracer("flow-worker", exporter)
        named = {"gen_ai.operation.name": tracing.TOOL, "gen_ai.tool.name": "erp/book"}
        with tracer.span(tracing.TOOL, tracing.TraceContext.new(), attributes=named) as span:
            span.content = content
        await tracer.flush()

    asyncio.run(go())
    (span,) = conforming(collector.bodies, now=int(time.time()))
    return span["attributes"], collector.text


def _call(went_in: tc.Origin, came_out: tc.Origin) -> tc.Content | None:
    texts = {tc.ARGUMENTS: (f"in {MARKER}", went_in), tc.RESULT: (f"out {MARKER}", came_out)}
    return tc.judge(texts)


def test_tel_20_the_words_are_those_of_the_contract() -> None:
    assert list(tc.CLASSES) == CLASSES
    assert set(tc.FIELDS) == set(CONTENT["content_fields"])
    for data_class in [*CLASSES, None]:
        assert tc.notice(data_class) == notice(data_class)
    assert {tc.EXCLUDED, tc.HALTED, tc.NO_RELEASE, tc.TOO_HIGH} < set(CONTENT["reasons"])


@pytest.mark.parametrize("data_class", [*CLASSES, None, "secret", ""])
def test_tel_20_only_up_to_internal(data_class: str | None) -> None:
    attributes, text = _sent(_call(tc.Origin(data_class), tc.Origin(data_class)))
    if data_class in ("public", "internal"):
        assert attributes[tc.RESULT] == f"out {MARKER}"
        assert (attributes[tc.DATA_CLASS], tc.REASON in attributes) == (data_class, False)
        return
    assert MARKER not in text
    known = data_class if data_class in CLASSES else None
    assert attributes[tc.ARGUMENTS] == attributes[tc.RESULT] == notice(known)
    assert attributes.get(tc.DATA_CLASS) == known
    assert attributes[tc.REASON] == "data_class"


@pytest.mark.parametrize(
    ("hidden", "reason", "level"),
    [
        (tc.Origin("confidential"), "data_class", "confidential"),
        (tc.Origin(None), "data_class", None),
        (tc.Origin("internal", before=True), "no_release", "internal"),
        (tc.NOT_KNOWN, "no_release", None),
    ],
)
def test_tel_20_one_of_two_texts_is_replaced(
    hidden: tc.Origin, reason: str, level: str | None
) -> None:
    """The class names what is still shown, the notice its own level."""
    attributes, text = _sent(_call(tc.Origin("public"), hidden))
    assert attributes[tc.ARGUMENTS] == f"in {MARKER}"
    assert attributes[tc.RESULT] == notice(level)
    assert (attributes[tc.DATA_CLASS], attributes[tc.REASON]) == ("public", reason)
    assert f"out {MARKER}" not in text


def test_tel_20_with_nothing_left_the_notices_name_the_highest() -> None:
    attributes, _ = _sent(_call(tc.Origin("internal", before=True), tc.Origin("special")))
    assert attributes[tc.ARGUMENTS] == attributes[tc.RESULT] == notice("special")
    assert (attributes[tc.DATA_CLASS], attributes[tc.REASON]) == ("special", "no_release")


@pytest.mark.parametrize(
    ("mode", "reason"),
    [
        (tracing.Mode(), "no_release"),
        (tracing.Mode(UNTIL, "halted"), "halted"),
        (tracing.Mode(UNTIL, "excluded"), "excluded"),
        (tracing.Mode(UNTIL, "no_release"), "no_release"),
    ],
)
def test_tel_05_what_waits_is_replaced_when_it_is_sent(mode: tracing.Mode, reason: str) -> None:
    attributes, text = _sent(_call(tc.Origin("public"), tc.Origin("internal")), mode)
    assert MARKER not in text
    assert attributes[tc.ARGUMENTS] == notice("internal")
    assert attributes[tc.REASON] == reason


def test_tel_05_a_span_without_content_gets_none() -> None:
    attributes, _ = _sent(None, tracing.Mode(UNTIL, "halted"))
    assert not [key for key in attributes if key in tc.FIELDS or key == tc.REASON]


def test_a_worker_of_an_earlier_version_reads_the_mode() -> None:
    assert tracing.Mode(5).wire() == {"debug_until": 5}
    withheld = tracing.Mode(5, "halted")
    assert tracing.Mode(**withheld.wire()) == withheld  # type: ignore[arg-type]


def test_requests_and_the_queue_bound_the_content(monkeypatch: pytest.MonkeyPatch) -> None:
    """Nothing is lost but content: every span arrives with its measurements."""
    monkeypatch.setattr(tracing, "MAX_BATCH_BYTES", 1000)
    monkeypatch.setattr(tracing, "MAX_QUEUE_BYTES", 3000)
    collector = Collector()

    async def modes(runs: Collection[int]) -> Mapping[int, tracing.Mode]:
        return dict.fromkeys(runs, DEBUG)

    async def go() -> tuple[int, int]:
        exporter = tracing.OtlpExporter(collector.http, "https://otel:4318", modes=modes)
        for number in range(10):
            span = tracing.Span(tracing.TOOL, tracing.TraceContext.new(), "00f067aa0ba902b7", 3, 1)
            text = {tc.RESULT: (str(number) * 700, tc.Origin("public"))}
            span.content = tc.judge(text)
            exporter.add("flow-worker", span)
        return await exporter.flush(), exporter._bytes

    assert asyncio.run(go()) == (10, 0)
    with_content = [body for body in collector.bodies if tc.RESULT in str(body)]
    assert len(with_content) == 4  # noqa: PLR2004 - one each of 700 bytes
    sizes = [len(b["resourceSpans"][0]["scopeSpans"][0]["spans"]) for b in collector.bodies]
    assert sum(sizes) == 10  # noqa: PLR2004


def test_only_fields_of_the_contract_hold_content() -> None:
    with pytest.raises(ValueError, match="content field"):
        tc.judge({"flow.workflow": (MARKER, tc.Origin("public"))})
    assert tc.judge({}) is None
