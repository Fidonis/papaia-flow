"""Expressions in their own process with a hard time limit (AR-07, P-42, T-33, AR-09)."""

from __future__ import annotations

import datetime as dt
import os
import signal
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from papaia_flow_definition.interpolation import interpolate
from papaia_flow_interpreter.evaluator import (
    ABORT_LIMIT_MS,
    LIMIT_MS,
    MEMORY_LIMIT_BYTES,
    Evaluator,
    ExpressionFailedError,
    ExpressionMemoryError,
    ExpressionTimeoutError,
)

NOW = dt.datetime(2026, 11, 16, 8, 0, tzinfo=dt.UTC)


@pytest.fixture(scope="module")
def ev() -> Iterator[Evaluator]:
    evaluator = Evaluator()
    try:
        yield evaluator
    finally:
        evaluator.close()


def scope(**kw: object) -> dict[str, object]:
    return {"trigger": {}, "steps": {}, "env": {}, "input": {}, "now": NOW, "item": None} | kw


def test_limits_are_the_spec_values() -> None:
    assert (LIMIT_MS, ABORT_LIMIT_MS) == (50.0, 100.0)  # P-42, threshold of spike c
    # FLO-54: at most 100 ms and 16 MiB; the 50 ms of P-42 are stricter and stay.
    assert LIMIT_MS <= 100.0  # noqa: PLR2004
    assert MEMORY_LIMIT_BYTES == 16 * 1024 * 1024
    page = (Path(__file__).resolve().parents[3] / "docs" / "cel-subset.md").read_text("utf-8")
    assert f"{LIMIT_MS:g} ms per evaluation" in page
    assert f"{MEMORY_LIMIT_BYTES // 2**20} MiB for the expression" in page


@pytest.mark.parametrize(
    ("expr", "data", "want"),
    [
        ("trigger.data.n + 1", {"trigger": {"data": {"n": 2}}}, 3),
        ("steps.a.output.items", {"steps": {"a": {"output": {"items": [1, "x"]}}}}, [1, "x"]),
        ("size(item) > 2", {"item": "abc"}, True),
        ("now", {}, "2026-11-16T08:00:00Z"),
        ("now + duration('1h') > timestamp('2026-11-16T08:30:00Z')", {}, True),
        ("{'a': input.x}", {"input": {"x": 1.5}}, {"a": 1.5}),
        ("trigger.data.missing == null", {"trigger": {"data": {"missing": None}}}, True),
    ],
)
def test_values(ev: Evaluator, expr: str, data: dict[str, object], want: object) -> None:
    assert ev.evaluate(expr, scope(**data)) == want


def test_a_step_id_with_a_dash_resolves_by_index(ev: Evaluator) -> None:
    """The index form the editor writes for ``docs-pdf_text``; after a dot
    the dash would be a subtraction."""
    data = scope(steps={"docs-pdf_text": {"output": {"text": "hallo"}}})
    field = "${steps['docs-pdf_text'].output.text}"
    assert interpolate(field, lambda expr: ev.evaluate(expr, data)) == "hallo"
    with pytest.raises(ExpressionFailedError, match="FLOW-EXPR-UNDECLARED"):
        ev.evaluate("steps.docs-pdf_text.output.text", data)


def test_evaluation_error_is_reported(ev: Evaluator) -> None:
    with pytest.raises(ExpressionFailedError, match="missing"):
        ev.evaluate("trigger.missing", scope())


def test_expressions_outside_the_subset_are_refused_before_evaluation(ev: Evaluator) -> None:
    # AR-09: no function reaches files, network or the environment.
    for expr in ("readFile('/etc/passwd')", "env.HOME + getenv('HOME')", "[1,2].map(x, x)"):
        with pytest.raises(ExpressionFailedError):
            ev.evaluate(expr, scope())


def test_helper_process_sees_no_environment_of_the_parent(monkeypatch: pytest.MonkeyPatch) -> None:
    # AR-09 / SE-30: secrets in the environment of the interpreter never
    # reach the process that evaluates expressions.
    monkeypatch.setenv("FLOW_SENTINEL_SECRET", "s3cr3t")
    evaluator = Evaluator()
    try:
        keys = evaluator.helper_environment()
    finally:
        evaluator.close()
    assert "FLOW_SENTINEL_SECRET" not in keys
    assert set(keys) <= {
        "PATH",
        "PYTHONPATH",
        "PYTHONSAFEPATH",
        "LC_CTYPE",
        "__CF_USER_TEXT_ENCODING",
    }
    assert os.environ["FLOW_SENTINEL_SECRET"] == "s3cr3t"


def test_long_expression_is_killed_from_outside_within_the_abort_limit(ev: Evaluator) -> None:
    # T-33: far beyond the 50 ms limit; the abort is confirmed by the dead helper.
    # The needle changes with every element and starts like the haystack, so
    # each step scans the whole text; a needle that does not depend on the
    # element costs about as much as sending the data, which a fast host does
    # within the limit.
    heavy = "input.l.all(a, !input.s.contains('a' + string(a) + 'zz'))"
    data = scope(input={"l": list(range(5000)), "s": "a" * 200_000})
    for _ in range(3):
        with pytest.raises(ExpressionTimeoutError) as caught:
            ev.evaluate(heavy, data, checked=False)
        assert caught.value.elapsed_ms <= ABORT_LIMIT_MS, caught.value.elapsed_ms
    # A fresh helper answers the next request.
    assert ev.evaluate("1 + 1", scope()) == 2


@pytest.mark.skipif(not hasattr(signal, "SIGSTOP"), reason="needs SIGSTOP")
def test_a_helper_the_host_did_not_schedule_costs_no_expression(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # #242: the limit is wall-clock time; a stopped helper exceeds it without
    # having evaluated anything. The fresh helper answers the same request.
    evaluator = Evaluator()
    try:
        stopped = evaluator.helper_pid()
        os.kill(stopped, signal.SIGSTOP)
        with caplog.at_level("WARNING", "papaia.flow.evaluator"):
            assert evaluator.evaluate("env.model", scope(env={"model": "s3cr3t"})) == "s3cr3t"
        assert evaluator.helper_pid() != stopped
    finally:
        evaluator.close()
    (line,) = caplog.messages
    assert line.startswith("FLOW-EXPR-TIMEOUT: expression exceeded 50 ms;")
    assert "s3cr3t" not in line and "env.model" not in line


def test_an_expression_out_of_time_gets_exactly_one_more_attempt(
    ev: Evaluator, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list[float | None] = []

    def late(payload: bytes, limit_ms: float | None) -> None:
        sent.append(limit_ms)
        raise ExpressionTimeoutError(56.7)

    monkeypatch.setattr(ev, "_exchange", late)
    with pytest.raises(ExpressionTimeoutError) as caught:
        ev.evaluate("1 + 1", scope())
    assert sent == [50.0, 50.0]  # the limit is the same both times
    assert caught.value.code == "FLOW-EXPR-TIMEOUT"


def test_every_failure_of_an_expression_has_its_code(ev: Evaluator) -> None:
    with pytest.raises(ExpressionFailedError) as missing:
        ev.evaluate("trigger.missing", scope())
    assert missing.value.code == "FLOW-EXPR-FAILED"
    with pytest.raises(ExpressionFailedError) as refused:
        ev.evaluate("unknown.name", scope())
    assert refused.value.code == "FLOW-EXPR-UNDECLARED"
    with pytest.raises(ExpressionFailedError) as large:
        ev.evaluate("size(input.s)", scope(input={"s": "a" * (17 * 1024 * 1024)}))
    assert large.value.code == "FLOW-EXPR-MEMORY"


ROWS = [{"region": "North", "revenue": 3400.5}, {"region": "<South>", "revenue": 980}]


@pytest.mark.parametrize(
    ("expr", "want"),
    [
        ("steps.q.output.names.join(', ')", "Ada, Grace"),
        ("base64.encode('Grüße')", "R3LDvMOfZQ=="),
        ("base64.decode(base64.encode(steps.q.output.names[0]))", "Ada"),
        (
            "icalEvent({'start': '2026-12-24', 'end': '2026-12-25', 'summary': 'Ada'}).contains("
            "'DTSTART;VALUE=DATE:20261224')",
            True,
        ),
        (
            "table(steps.q.output.rows, ['region', 'revenue'])",
            "region  | revenue\n------- | -------\nNorth   | 3400.5\n<South> | 980",
        ),
        (
            "htmlTable(steps.q.output.rows, ['region'])",
            "<table><thead><tr><th>region</th></tr></thead><tbody>"
            "<tr><td>North</td></tr><tr><td>&lt;South&gt;</td></tr></tbody></table>",
        ),
    ],
)
def test_text_functions_in_the_helper(ev: Evaluator, expr: str, want: str) -> None:
    # AR-09: the template stage builds tables and encodings (ADR 0103).
    data = scope(steps={"q": {"output": {"names": ["Ada", "Grace"], "rows": ROWS}}})
    assert ev.evaluate(expr, data) == want


def test_a_text_function_beyond_its_bound_fails_the_expression(ev: Evaluator) -> None:
    data = scope(input={"parts": ["x" * 40_000, "y" * 40_000]})
    with pytest.raises(ExpressionFailedError, match="exceeds"):
        ev.evaluate("input.parts.join('')", data)
    with pytest.raises(ExpressionFailedError, match="not base64"):
        ev.evaluate("base64.decode('no base64!')", scope())
    # The helper keeps answering after a failed function.
    assert ev.evaluate("['a', 'b'].join('-')", scope()) == "a-b"


def test_run_data_beyond_the_memory_limit_never_reaches_the_helper(ev: Evaluator) -> None:
    # FLO-54: the request alone would not fit into the 16 MiB of the helper.
    before = ev.helper_pid()
    with pytest.raises(ExpressionMemoryError, match="16 MiB"):
        ev.evaluate("size(input.s)", scope(input={"s": "a" * (MEMORY_LIMIT_BYTES + 1)}))
    assert ev.helper_pid() == before
    assert ev.evaluate("size(input.s)", scope(input={"s": "abc"})) == 3


def test_an_expression_text_beyond_the_length_limit_is_refused_by_the_helper(
    ev: Evaluator,
) -> None:
    # Second line of defence behind the check: the helper compiles nothing longer.
    with pytest.raises(ExpressionFailedError, match="FLOW-EXPR-TOO-LONG"):
        ev.evaluate("1" + " + 1" * 2000, scope(), checked=False)
    assert ev.evaluate("1 + 1", scope()) == 2


def test_a_helper_that_ended_is_replaced_and_the_request_answered() -> None:
    # The kernel may end the helper at the memory limit; the next request
    # gets a fresh one instead of a broken pipe.
    evaluator = Evaluator()
    try:
        gone = evaluator.helper_pid()
        os.kill(gone, signal.SIGKILL)
        os.waitpid(gone, 0)
        assert evaluator.evaluate("1 + 1", scope()) == 2
        assert evaluator.helper_pid() != gone
    finally:
        evaluator.close()


def test_the_memory_limit_is_enforced_by_the_kernel_where_the_product_runs() -> None:
    evaluator = Evaluator()
    try:
        assert evaluator.memory_enforced == sys.platform.startswith("linux")
    finally:
        evaluator.close()


@pytest.mark.skipif(
    not sys.platform.startswith("linux"),
    reason="the address space limit of the helper exists on Linux only",
)
def test_growth_beyond_the_memory_limit_ends_with_the_memory_error(ev: Evaluator) -> None:
    # 3 MiB of run data fit; twelve joined copies (36 MiB) do not.
    data = scope(input={"s": "a" * (3 * 1024 * 1024)})
    assert ev.evaluate("size(input.s)", data) == 3 * 1024 * 1024
    growing = " + ".join(["input.s"] * 12)
    with pytest.raises((ExpressionMemoryError, ExpressionTimeoutError)):
        ev.evaluate(f"size({growing})", data)
    patient = Evaluator(limit_ms=5000.0)  # the time limit out of the way
    try:
        with pytest.raises(ExpressionMemoryError):
            patient.evaluate(f"size({growing})", data)
        assert patient.evaluate("1 + 1", scope()) == 2
    finally:
        patient.close()
    assert ev.evaluate("1 + 1", scope()) == 2


@pytest.mark.parametrize(
    "hostile",
    [
        "${1 + 1}",
        "${env.token} and ${steps.q.output}",
        "$${literal} ${trigger.data.other}",
        "size(trigger.data) > 0 ? getenv('HOME') : ''",
    ],
)
def test_expression_syntax_in_run_data_stays_data(ev: Evaluator, hostile: str) -> None:
    # FLO-54-A3: what an event, a form or a model answer carries is a value.
    # Only the text of the definition is parsed for ${...}; a value is never
    # parsed again, whether it keeps its type or becomes part of a text.
    data = scope(
        trigger={"data": {"text": hostile, "other": "OTHER"}},
        steps={"form": {"output": {"note": hostile}}, "model": {"output": {"text": hostile}}},
    )

    def evaluate(expr: str) -> object:
        return ev.evaluate(expr, data)

    assert interpolate("${trigger.data.text}", evaluate) == hostile
    assert interpolate("${steps.form.output.note}", evaluate) == hostile
    assert interpolate("Answer: ${steps.model.output.text}!", evaluate) == f"Answer: {hostile}!"
    assert interpolate("${steps.model.output}", evaluate) == {"text": hostile}


def test_entry_link_takes_the_address_of_an_entry_apart(ev: Evaluator) -> None:
    # ADR 0227: app, page and entry of a hand-over link, as data for a step.
    link = "https://studio.example.com/a/dispatch/orders/0b9d4c1e-5f7a-4c3b-9e2d-1a2b3c4d5e6f"
    data = scope(trigger={"data": {"link": link}})
    assert ev.evaluate("entryLink(trigger.data.link)", data) == {
        "app": "dispatch",
        "page": "orders",
        "entry": "0b9d4c1e-5f7a-4c3b-9e2d-1a2b3c4d5e6f",
    }
    assert ev.evaluate("entryLink('/a/dispatch/orders/7').entry", scope()) == "7"
    with pytest.raises(ExpressionFailedError, match="not the address of an entry"):
        ev.evaluate("entryLink('https://studio.example.com/a/dispatch/../x/7')", scope())
