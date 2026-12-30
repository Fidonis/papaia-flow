"""Bounded text functions of the template stage (AR-09, ADR 0103)."""

from __future__ import annotations

import base64
import html
import tracemalloc
from typing import Any

import pytest

from papaia_flow_definition import functions as fn
from papaia_flow_definition.expressions import ExpressionError, check

ROWS = [
    {"region": "North", "order_count": 12, "revenue": 3400.5},
    {"region": "South-East", "order_count": 7, "revenue": 980.0},
]


def test_join_renders_scalars_by_the_interpolation_rules() -> None:
    assert fn.join(["a", 1, 2.5, True, None], ", ") == "a, 1, 2.5, true, "
    assert fn.join([], "-") == ""


def test_join_refuses_nested_items() -> None:
    with pytest.raises(fn.FunctionError, match="items must be"):
        fn.join([["a"]], ",")
    with pytest.raises(fn.FunctionError, match="items must be"):
        fn.join([{"a": 1}], ",")


def test_base64_round_trip_of_utf8_text() -> None:
    encoded = fn.base64_encode("Grüße, Ünal")
    assert encoded == base64.b64encode("Grüße, Ünal".encode()).decode()
    assert fn.base64_decode(encoded) == "Grüße, Ünal"
    # Line breaks of a wrapped mail body are ignored.
    assert fn.base64_decode(encoded[:8] + "\r\n" + encoded[8:]) == "Grüße, Ünal"


@pytest.mark.parametrize("text", ["not base64!", "YQ", "//79"])
def test_base64_decode_refuses_invalid_input_and_non_text(text: str) -> None:
    with pytest.raises(fn.FunctionError):
        fn.base64_decode(text)


def test_table_is_aligned_text() -> None:
    assert fn.table(ROWS, ["region", "order_count", "revenue"]) == (
        "region     | order_count | revenue\n"
        "---------- | ----------- | -------\n"
        "North      | 12          | 3400.5\n"
        "South-East | 7           | 980.0"
    )


def test_table_flattens_line_breaks_and_leaves_missing_keys_empty() -> None:
    assert fn.table([{"a": "x\ny"}, {}], ["a", "b"]) == "a   | b\n--- | -\nx y |\n    |"


def test_html_table_escapes_every_cell() -> None:
    rows = [{"name": "<script>alert(1)</script>", "n": 1}]
    assert fn.html_table(rows, ["name", "n"]) == (
        "<table><thead><tr><th>name</th><th>n</th></tr></thead><tbody>"
        "<tr><td>&lt;script&gt;alert(1)&lt;/script&gt;</td><td>1</td></tr>"
        "</tbody></table>"
    )
    assert fn.html_escape('a & "b" <c>') == "a &amp; &quot;b&quot; &lt;c&gt;"


@pytest.mark.parametrize(
    ("rows", "columns", "message"),
    [
        ("x", ["a"], "rows must be a list"),
        ([1], ["a"], "every row must be a map"),
        ([], [], "between 1 and"),
        ([], ["c"] * (fn.MAX_COLUMNS + 1), "between 1 and"),
        ([], [1], "column names must be text"),
    ],
)
def test_table_refuses_wrong_shapes(rows: object, columns: object, message: str) -> None:
    with pytest.raises(fn.FunctionError, match=message):
        fn.table(rows, columns)


def test_item_and_row_counts_are_bounded() -> None:
    with pytest.raises(fn.FunctionError, match="more than"):
        fn.join(["a"] * (fn.MAX_ITEMS + 1), "")
    with pytest.raises(fn.FunctionError, match="more than"):
        fn.table([{}] * (fn.MAX_ITEMS + 1), ["a"])


def test_results_are_bounded_by_the_inline_output_limit() -> None:
    # Just below the limit is fine, just above fails (GW-01).
    assert len(fn.join(["x" * fn.MAX_TEXT], "")) == fn.MAX_TEXT
    with pytest.raises(fn.FunctionError, match="exceeds"):
        fn.join(["x" * fn.MAX_TEXT, "y"], "")
    with pytest.raises(fn.FunctionError, match="exceeds"):
        fn.base64_encode("x" * (fn.MAX_TEXT // 4 * 3 + 3))
    with pytest.raises(fn.FunctionError, match="exceeds"):
        fn.table([{"a": "x" * fn.MAX_TEXT}], ["a"])
    with pytest.raises(fn.FunctionError, match="exceeds"):
        fn.html_table([{"a": "<" * (fn.MAX_TEXT // 2)}], ["a"])


@pytest.mark.parametrize(
    ("source", "reads"),
    [
        ("steps.q.output.rows.join(', ')", {"steps.q.output.rows"}),
        ("base64.encode(steps.t.output.text)", {"steps.t.output.text"}),
        ("base64.decode(trigger.data.body)", {"trigger.data.body"}),
        ("table(steps.q.output.rows, ['region', 'revenue'])", {"steps.q.output.rows"}),
        ("htmlTable(steps.q.output.rows, ['region'])", {"steps.q.output.rows"}),
        ("htmlEscape(trigger.data.subject)", {"trigger.data.subject"}),
        (
            "icalEvent({'start': trigger.data.start, 'end': trigger.data.end, 'summary': 'x'})",
            {"trigger.data.start", "trigger.data.end"},
        ),
    ],
)
def test_functions_are_in_the_subset_and_keep_their_reads(source: str, reads: set[str]) -> None:
    assert check(source).reads == frozenset(reads)


@pytest.mark.parametrize(
    "source",
    ["'abc'.join(',')", "steps.a.join(1)", "base64.encode(1)", "table(steps.a, 'x')"],
)
def test_wrong_argument_types_are_type_errors(source: str) -> None:
    with pytest.raises(ExpressionError) as info:
        check(source)
    assert info.value.code == "FLOW-EXPR-TYPE"


def _peak(call: Any) -> int:
    """Peak of allocated bytes while ``call`` fails with FunctionError."""
    tracemalloc.start()
    try:
        with pytest.raises(fn.FunctionError, match="exceeds"):
            call()
        return tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()


@pytest.mark.parametrize(
    "call",
    [
        # 10 000 items with a separator of 60 000 bytes would be 600 MB.
        lambda: fn.join(["a"] * fn.MAX_ITEMS, "x" * 60_000),
        # One wide cell pads every one of 10 000 rows to its width.
        # (600 MB).
        lambda: fn.table([{"a": "x" * 60_000}] + [{}] * (fn.MAX_ITEMS - 1), ["a"]),
        # Escaping grows "'" six times: 2 million of them are 12 MB.
        lambda: fn.html_table([{"a": "'" * 2_000_000}], ["a"]),
        lambda: fn.html_escape("'" * 2_000_000),
        # 4 MB of text would be 5.3 MB of base64 plus a 4 MB copy.
        lambda: fn.base64_encode("x" * 4_000_000),
    ],
)
def test_an_oversized_result_is_refused_before_it_is_built(call: Any) -> None:
    # The peak (arguments and per-row bookkeeping included) stays far below
    # the result that was asked for, which is 5 MB to 600 MB.
    assert _peak(call) < 8 * 1024 * 1024


@pytest.mark.parametrize("text", ["plain", "a & b <c> \"d\" 'e'", "Grüße €𝄞", ""])
def test_sizes_are_computed_exactly_without_building(text: str) -> None:
    assert fn._size(text) == len(text.encode("utf-8"))
    assert fn._escaped_size(text) == len(html.escape(text).encode("utf-8"))


def test_the_table_bound_is_never_below_the_result() -> None:
    rows = [{"a": "Grüße", "b": 1}, {"a": "x" * 30, "b": None}, {}]
    out = fn.table(rows, ["a", "b"])
    lines = out.split("\n")
    widths = [30, 1]
    bound = (len(lines)) * (sum(widths) + 3 + 1) + 2
    assert len(out.encode("utf-8")) <= bound


# -- icalEvent (ADR 0119) ---------------------------------------------------------

VISIT = {
    "start": "2026-11-24T09:30:00+01:00",
    "end": "2026-11-24T10:15:00+01:00",
    "summary": "Abnahme Halle 3; Tor B, Rampe",
    "location": "Werk Süd\nHalle 3",
}


def test_ical_event_is_one_vevent_in_utc_with_escaped_text() -> None:
    text = fn.ical_event(VISIT)
    assert text.endswith("\r\n")
    lines = text.split("\r\n")[:-1]
    uid = next(line for line in lines if line.startswith("UID:"))
    assert lines == [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Fidonis//Flow//EN",
        "METHOD:PUBLISH",
        "BEGIN:VEVENT",
        uid,
        # No clock in a pure function: the stamp is the start.
        "DTSTAMP:20261124T083000Z",
        "DTSTART:20261124T083000Z",
        "DTEND:20261124T091500Z",
        "SUMMARY:Abnahme Halle 3\\; Tor B\\, Rampe",
        "LOCATION:Werk Süd\\nHalle 3",
        "END:VEVENT",
        "END:VCALENDAR",
    ]
    # The same fields give the same file, so a repeated step attaches the same.
    assert fn.ical_event(dict(VISIT)) == text
    assert fn.ical_event({**VISIT, "summary": "other"}) != text
    assert uid.endswith("@flow") and len(uid) == len("UID:") + 32 + len("@flow")
    assert "UID:visit-7@example.org" in fn.ical_event({**VISIT, "uid": "visit-7@example.org"})


def test_ical_event_takes_whole_days_and_folds_long_lines() -> None:
    text = fn.ical_event(
        {"start": "2026-12-24", "end": "2026-12-27", "summary": "Betriebsruhe " + "ä" * 60}
    )
    assert "DTSTART;VALUE=DATE:20261224\r\n" in text
    assert "DTEND;VALUE=DATE:20261227\r\n" in text
    # RFC 5545 3.1: no line is longer than 75 octets; a fold never splits a character.
    for line in text.split("\r\n"):
        assert len(line.encode()) <= 75
    unfolded = text.replace("\r\n ", "")
    assert "SUMMARY:Betriebsruhe " + "ä" * 60 + "\r\n" in unfolded
    assert "LOCATION" not in text


@pytest.mark.parametrize(
    ("event", "message"),
    [
        ("x", "a map"),
        ({"start": "2026-11-24T09:30:00+01:00", "end": "2026-11-24T10:00:00+01:00"}, "summary"),
        ({**VISIT, "start": "24.11.2026 09:30"}, "start"),
        # A time without an offset names no moment.
        ({**VISIT, "start": "2026-11-24T09:30:00"}, "start"),
        ({**VISIT, "end": "2026-11-24T09:00:00+01:00"}, "after"),
        ({**VISIT, "end": "2026-11-25"}, "both"),
        ({**VISIT, "color": "red"}, "color"),
        ({**VISIT, "summary": "x" * 1001}, "summary"),
        ({**VISIT, "uid": "a b"}, "uid"),
    ],
)
def test_ical_event_refuses_what_is_not_an_appointment(event: object, message: str) -> None:
    with pytest.raises(fn.FunctionError, match=message):
        fn.ical_event(event)


# -- entryLink (ADR 0227) ---------------------------------------------------------

ENTRY = "0b9d4c1e-5f7a-4c3b-9e2d-1a2b3c4d5e6f"


@pytest.mark.parametrize(
    "text",
    [
        f"https://studio.example.com/a/dispatch/orders/{ENTRY}",
        f"http://studio:8080/a/dispatch/orders/{ENTRY}/",
        f"/a/dispatch/orders/{ENTRY}",
    ],
)
def test_entry_link_gives_app_page_and_entry(text: str) -> None:
    assert fn.entry_link(text) == {"app": "dispatch", "page": "orders", "entry": ENTRY}


@pytest.mark.parametrize(
    "text",
    [
        "",
        "/a/dispatch/orders",
        "/a/dispatch/orders/1/2",
        "/b/dispatch/orders/1",
        "/a/Dispatch/orders/1",
        "/a/dispatch/orders/1?next=/x",
        "/a/dispatch/orders/1#top",
        "https://user@studio.example.com/a/dispatch/orders/1",
        "/a/dispatch/../1",
        "/a/dispatch/orders/..",
        "/a/dispatch/orders/%2e%2e",
        "javascript:/a/dispatch/orders/1",
        "/prefix/a/dispatch/orders/1",
    ],
)
def test_entry_link_refuses_what_is_no_address_of_an_entry(text: str) -> None:
    with pytest.raises(fn.FunctionError, match="entryLink"):
        fn.entry_link(text)


def test_entry_link_is_bounded() -> None:
    with pytest.raises(fn.FunctionError, match="exceeds"):
        fn.entry_link("/a/dispatch/orders/" + "1" * fn.ENTRY_LINK_MAX)
