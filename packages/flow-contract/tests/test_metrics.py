"""Metrics in the Prometheus text format (OP-27, OP-87, B-20; ADR 0081).

The text form must parse line by line; a label can carry neither a person id,
a mail address nor free text (part 3: SE-61, DS-03), and ``/metrics`` answers
only with the scrape token.
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path

import httpx
import pytest

from papaia_flow_contract import metrics as m

SAMPLE = re.compile(
    r"^(?P<name>[a-z_][a-z0-9_]*)(\{(?P<labels>[a-z_]+=\"[^\"\\\n]*\"(,[a-z_]+=\"[^\"\\\n]*\")*)\})?"
    r" (?P<value>[-+]?([0-9]+(\.[0-9]+)?([eE][-+]?[0-9]+)?|Inf|NaN))$"
)
META = re.compile(r"^# (HELP|TYPE) [a-z_][a-z0-9_]* .+$")


def parse(text: str) -> dict[str, float]:
    """Every line is a comment of the format or a sample; returns the samples."""
    assert text.endswith("\n")
    samples: dict[str, float] = {}
    for line in text.splitlines():
        if line.startswith("#"):
            assert META.match(line), line
            continue
        found = SAMPLE.match(line)
        assert found, line
        key = found["name"] + ("{" + found["labels"] + "}" if found["labels"] else "")
        samples[key] = float(found["value"])
    return samples


def test_counter_gauge_and_histogram_render_in_the_text_format() -> None:
    reg = m.Registry()
    runs = reg.counter("flow_runs_finished_total", "Runs that ended.", ["state"])
    depth = reg.gauge("flow_queue_depth", "Queue entries.", ["state"])
    took = reg.histogram(
        "flow_step_seconds", "Step duration.", buckets=(0.1, 1.0), labels=["outcome"]
    )
    runs.inc(state="succeeded")
    runs.inc(2, state="failed")
    depth.set(7, state="ready")
    took.observe(0.05, outcome="ok")
    took.observe(0.5, outcome="ok")
    took.observe(5.0, outcome="ok")
    samples = parse(asyncio.run(reg.render()))
    assert samples['flow_runs_finished_total{state="succeeded"}'] == 1
    assert samples['flow_runs_finished_total{state="failed"}'] == 2  # noqa: PLR2004
    assert samples['flow_queue_depth{state="ready"}'] == 7  # noqa: PLR2004
    assert samples['flow_step_seconds_bucket{outcome="ok",le="0.1"}'] == 1
    assert samples['flow_step_seconds_bucket{outcome="ok",le="1"}'] == 2  # noqa: PLR2004
    assert samples['flow_step_seconds_bucket{outcome="ok",le="+Inf"}'] == 3  # noqa: PLR2004
    assert samples['flow_step_seconds_count{outcome="ok"}'] == 3  # noqa: PLR2004
    assert samples['flow_step_seconds_sum{outcome="ok"}'] == pytest.approx(5.55)


def test_a_counter_never_goes_down() -> None:
    reg = m.Registry()
    c = reg.counter("flow_x_total", "x")
    with pytest.raises(ValueError, match="counter"):
        c.inc(-1)


@pytest.mark.parametrize(
    "value",
    [
        "b30c1c4e-6af9-5c2f-87af-7672ef1f47b9",  # person_id (ADR 0069)
        "adam.admin@example.org",  # mail address
        "p-0123456789abcdef01234567",  # pseudonym of the governance export
        "Rechnung von Herrn Maier",  # free text
        "x" * 200,  # too long for a code
        "",
    ],
)
def test_a_label_value_is_never_a_person_or_free_text(value: str) -> None:
    reg = m.Registry()
    c = reg.counter("flow_x_total", "x", ["workflow"])
    with pytest.raises(m.LabelRefusedError):
        c.inc(workflow=value)


def test_only_declared_label_names_from_the_allowlist() -> None:
    reg = m.Registry()
    with pytest.raises(m.LabelRefusedError):
        reg.counter("flow_x_total", "x", ["person"])
    with pytest.raises(m.LabelRefusedError):
        reg.counter("flow_y_total", "y", ["user"])
    c = reg.counter("flow_z_total", "z", ["state"])
    with pytest.raises(m.LabelRefusedError):
        c.inc(outcome="ok")


def test_names_carry_the_flow_prefix_and_are_unique() -> None:
    reg = m.Registry()
    with pytest.raises(ValueError, match="name"):
        reg.gauge("queue_depth", "x")
    reg.gauge("flow_queue_depth", "x")
    with pytest.raises(ValueError, match="twice"):
        reg.gauge("flow_queue_depth", "x")


def test_a_failing_collector_is_counted_and_does_not_break_the_scrape() -> None:
    reg = m.Registry()
    g = reg.gauge("flow_db_bytes", "x")

    async def good() -> None:
        g.set(42)

    async def bad() -> None:
        raise RuntimeError("database gone")

    reg.collector("good", good)
    reg.collector("bad", bad)
    samples = parse(asyncio.run(reg.render()))
    assert samples["flow_db_bytes"] == 42  # noqa: PLR2004
    assert samples['flow_metrics_collector_errors_total{kind="bad"}'] == 1


def test_a_gauge_set_can_be_replaced_at_once() -> None:
    reg = m.Registry()
    g = reg.gauge("flow_subscription_lag_seconds", "x", ["subscription"])
    g.replace({("a",): 1.0, ("b",): 2.0})
    g.replace({("b",): 3.0})
    samples = parse(asyncio.run(reg.render()))
    assert 'flow_subscription_lag_seconds{subscription="a"}' not in samples
    assert samples['flow_subscription_lag_seconds{subscription="b"}'] == 3  # noqa: PLR2004


TOKEN = "s" * 40


def _client(reg: m.Registry) -> httpx.AsyncClient:
    app = m.metrics_app(reg, TOKEN.encode())
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://flow")


def test_metrics_endpoint_needs_the_scrape_token() -> None:
    reg = m.Registry()
    reg.counter("flow_x_total", "x").inc()

    async def go() -> tuple[int, int, int, str, str]:
        async with _client(reg) as c:
            none = await c.get("/metrics")
            wrong = await c.get("/metrics", headers={"Authorization": "Bearer " + "t" * 40})
            ok = await c.get("/metrics", headers={"Authorization": "Bearer " + TOKEN})
        return (
            none.status_code,
            wrong.status_code,
            ok.status_code,
            ok.headers["content-type"],
            ok.text,
        )

    none, wrong, ok, ctype, text = asyncio.run(go())
    assert (none, wrong, ok) == (401, 401, 200)
    assert ctype.startswith("text/plain; version=0.0.4")
    assert parse(text)["flow_x_total"] == 1


def test_the_scrape_token_has_at_least_32_bytes(tmp_path: Path) -> None:
    short = tmp_path / "short"
    short.write_text("abc\n")
    with pytest.raises(ValueError, match="32"):
        m.load_token(short)
    good = tmp_path / "good"
    good.write_text(TOKEN + "\n")
    assert m.load_token(good) == TOKEN.encode()
