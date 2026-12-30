"""Bounded text functions of the expression language (AR-09, ADR 0103).

The template stage builds mail bodies, tables and prompts from run values.
CEL macros (``map``, ``filter`` …) stay outside the subset, so these
functions do what a template needs without a comprehension:

* ``<list>.join(separator)`` joins scalar items into one text,
* ``base64.encode(text)`` / ``base64.decode(text)`` convert UTF-8 text,
* ``table(rows, columns)`` renders a list of maps as an aligned text table,
* ``htmlTable(rows, columns)`` renders it as an HTML table, every cell escaped,
* ``htmlEscape(text)`` escapes a value for an HTML body,
* ``icalEvent(event)`` renders one appointment as an iCalendar file
  (RFC 5545) from ``{start, end, summary}`` and optionally ``location``,
  ``description`` and ``uid`` (ADR 0119),
* ``entryLink(link)`` takes the address of an entry of an app,
  ``<origin>/a/<app>/<page>/<entry>``, apart into ``{app, page, entry}``
  (ADR 0227).

Every function is pure: no file, network, environment or clock. Each one
bounds its input (``MAX_ITEMS`` items, ``MAX_COLUMNS`` columns) and its
result (``MAX_TEXT`` bytes, the inline step output of GW-01); above a bound
it fails the evaluation instead of growing. The size of a result is computed
before the result is built, so an oversized result is never allocated: the
helper's memory stays bounded by its input plus ``MAX_TEXT``. The time limit of P-42 applies
on top, because the functions run in the helper process like the rest of
the expression.

The same declarations serve the checker (``expressions.check``) and the
helper process that evaluates, so both accept exactly the same calls.
"""

from __future__ import annotations

import base64
import binascii
import datetime as dt
import functools
import hashlib
import html
import re
from collections.abc import Mapping
from typing import Any

from cel_expr_python import cel

from papaia_flow_definition.interpolation import InterpolationError, render_text

MAX_TEXT = 64 * 1024  # bytes of UTF-8, GW-01
MAX_ITEMS = 10_000  # list items or table rows (the comprehension budget of ADR 0002)
MAX_COLUMNS = 32

# Names of the functions as they appear in the checked syntax tree.
NAMES = frozenset(
    {
        "join",
        "base64.encode",
        "base64.decode",
        "table",
        "htmlTable",
        "htmlEscape",
        "icalEvent",
        "entryLink",
    }
)

_WHITESPACE = str.maketrans({"\r": None, "\n": None, "\t": None, " ": None})
_FLAT = str.maketrans({"\r": " ", "\n": " ", "\t": " "})


class FunctionError(ValueError):
    """A bound was exceeded or an argument has the wrong shape."""


def _too_long(name: str) -> FunctionError:
    return FunctionError(f"{name}: the result exceeds {MAX_TEXT} bytes")


def _size(text: str) -> int:
    """Bytes of ``text`` in UTF-8. Only non-ASCII text is encoded to count,
    a copy no larger than the argument, which is a value of the run already."""
    return len(text) if text.isascii() else len(text.encode("utf-8"))


# Extra bytes of html.escape(quote=True) per character.
_ESCAPE_GROWTH = {"&": 4, "<": 3, ">": 3, '"': 5, "'": 5}


def _escaped_size(text: str) -> int:
    return _size(text) + sum(text.count(ch) * extra for ch, extra in _ESCAPE_GROWTH.items())


def _check(name: str, size: int) -> None:
    if size > MAX_TEXT:
        raise _too_long(name)


def _items(name: str, items: Any, what: str = "items") -> list[Any]:
    if not isinstance(items, list):
        raise FunctionError(f"{name}: {what} must be a list")
    if len(items) > MAX_ITEMS:
        raise FunctionError(f"{name}: more than {MAX_ITEMS} {what}")
    return items


def _cell(name: str, value: Any) -> str:
    """Text of one value by the interpolation rules (AR-46)."""
    if isinstance(value, dt.datetime):
        return value.astimezone(dt.UTC).isoformat().replace("+00:00", "Z")
    try:
        return render_text(value)
    except (InterpolationError, TypeError, ValueError) as exc:
        raise FunctionError(f"{name}: a value cannot become text") from exc


def join(items: Any, separator: str) -> str:
    """``['a', 1].join(', ')``: scalar items by the interpolation rules;
    null is empty, a list or map item is an error."""
    parts: list[str] = []
    gap = _size(separator)
    total = 0
    for item in _items("join", items):
        if isinstance(item, list | Mapping):
            raise FunctionError("join: items must be text, numbers, booleans or null")
        part = _cell("join", item)
        total += _size(part) + (gap if parts else 0)
        _check("join", total)  # before the joined text exists
        parts.append(part)
    return separator.join(parts)


def base64_encode(text: str) -> str:
    """Standard base64 (with padding) of the UTF-8 bytes of ``text``."""
    _check("base64.encode", 4 * -(-_size(text) // 3))
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


def base64_decode(text: str) -> str:
    """The UTF-8 text in standard base64; line breaks and spaces are ignored.
    Bytes that are not UTF-8 are an error (bytes are no value of a run)."""
    try:
        raw = base64.b64decode(text.translate(_WHITESPACE), validate=True)
    except (binascii.Error, ValueError) as exc:
        raise FunctionError("base64.decode: the text is not base64") from exc
    try:
        decoded = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise FunctionError("base64.decode: the content is not UTF-8 text") from exc
    # At most 3/4 of the input, which is a value of the run already.
    _check("base64.decode", _size(decoded))
    return decoded


def _grid(name: str, rows: Any, columns: Any) -> tuple[list[str], list[list[str]]]:
    keys = _items(name, columns, "columns")
    if not keys or len(keys) > MAX_COLUMNS:
        raise FunctionError(f"{name}: between 1 and {MAX_COLUMNS} columns")
    if not all(isinstance(k, str) for k in keys):
        raise FunctionError(f"{name}: column names must be text")
    grid = []
    for row in _items(name, rows, "rows"):
        if not isinstance(row, Mapping):
            raise FunctionError(f"{name}: every row must be a map")
        grid.append([_cell(name, row.get(k)) for k in keys])
    return keys, grid


def table(rows: Any, columns: Any) -> str:
    """Rows as aligned text: a header line with the column names, a rule and
    one line per row; line breaks in a cell become spaces, a missing key an
    empty cell."""
    keys, grid = _grid("table", rows, columns)
    lines = [[k.translate(_FLAT) for k in keys]] + [[c.translate(_FLAT) for c in r] for r in grid]
    widths = [max(len(line[i]) for line in lines) for i in range(len(keys))]
    # Upper bound of the result, padding and separators included, before
    # any line is padded: every line is as wide as the widest cells, plus
    # the extra bytes of non-ASCII characters, plus the rule and line breaks.
    separators = 3 * (len(keys) - 1)
    width = sum(widths) + separators
    extra = sum(_size(c) - len(c) for line in lines for c in line)
    _check("table", (len(lines) + 1) * (width + 1) + extra)
    out = [_line(lines[0], widths), " | ".join("-" * w for w in widths)]
    out += [_line(line, widths) for line in lines[1:]]
    return "\n".join(out)


def _line(cells: list[str], widths: list[int]) -> str:
    return " | ".join(c.ljust(w) for c, w in zip(cells, widths, strict=True)).rstrip()


def html_table(rows: Any, columns: Any) -> str:
    """Rows as an HTML table; every column name and cell is escaped."""
    keys, grid = _grid("htmlTable", rows, columns)
    # Escaped size of every cell and the fixed markup, before escaping.
    size = len("<table><thead><tr></tr></thead><tbody></tbody></table>")
    size += sum(_escaped_size(k) + len("<th></th>") for k in keys)
    size += len(grid) * (len("<tr></tr>") + len(keys) * len("<td></td>"))
    for r in grid:
        size += sum(_escaped_size(c) for c in r)
        _check("htmlTable", size)
    _check("htmlTable", size)
    head = "".join(f"<th>{html.escape(k)}</th>" for k in keys)
    body = "".join(
        "<tr>" + "".join(f"<td>{html.escape(c)}</td>" for c in r) + "</tr>" for r in grid
    )
    return f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"


def html_escape(text: str) -> str:
    """``text`` with ``& < > " '`` escaped for an HTML body or attribute."""
    _check("htmlEscape", _escaped_size(text))
    return html.escape(text)


# -- icalEvent (ADR 0119) ------------------------------------------------------------

ICAL_REQUIRED = ("start", "end", "summary")
ICAL_TEXTS = {"summary": 1000, "location": 1000, "description": 8000}
ICAL_FIELDS = (*ICAL_REQUIRED, "location", "description", "uid")
ICAL_LINE_OCTETS = 75
_ICAL_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_ICAL_UID = re.compile(r"^[A-Za-z0-9._@-]{1,200}$")
_ICAL_ESCAPE = str.maketrans({"\\": "\\\\", ";": "\\;", ",": "\\,", "\n": "\\n", "\r": None})


def _ical_time(name: str, value: Any) -> tuple[str, bool]:
    """``value`` as an iCalendar date or UTC date-time, and whether it is a
    whole day. A time needs its offset: without one it names no moment."""
    if not isinstance(value, str):
        raise FunctionError(f"icalEvent: {name} is a date or a time with offset")
    try:
        if _ICAL_DATE.match(value):
            return dt.date.fromisoformat(value).strftime("%Y%m%d"), True
        moment = dt.datetime.fromisoformat(value)
    except ValueError as exc:
        raise FunctionError(f"icalEvent: {name} is a date or a time with offset") from exc
    if moment.tzinfo is None:
        raise FunctionError(f"icalEvent: {name} needs an offset such as +01:00 or Z")
    return moment.astimezone(dt.UTC).strftime("%Y%m%dT%H%M%SZ"), False


def _ical_fold(line: str) -> list[str]:
    """Lines of at most 75 octets (RFC 5545 3.1); a continuation starts with
    a blank, and no character is split."""
    out, current, size = [], "", 0
    for char in line:
        width = len(char.encode("utf-8"))
        if size + width > ICAL_LINE_OCTETS:
            out.append(current)
            current, size = " ", 1
        current += char
        size += width
    return [*out, current]


def ical_event(event: Any) -> str:
    """One appointment as an iCalendar file with a single ``VEVENT``.

    ``start`` and ``end`` are both dates (``2026-12-24``, a whole-day
    appointment, the end exclusive) or both times with an offset; times are
    written in UTC. Texts are escaped as RFC 5545 3.3.11 asks. The function
    has no clock and no random source: ``DTSTAMP`` is the start, and without
    ``uid`` the UID is a digest of the fields, so the same fields give the
    same file."""
    if not isinstance(event, Mapping):
        raise FunctionError("icalEvent: the event is a map")
    unknown = sorted(str(k) for k in event if k not in ICAL_FIELDS)
    if unknown:
        raise FunctionError(f"icalEvent: unknown field {unknown[0]}; use {', '.join(ICAL_FIELDS)}")
    for name in ICAL_REQUIRED:
        if event.get(name) in (None, ""):
            raise FunctionError(f"icalEvent: {name} is missing")
    start, whole_day = _ical_time("start", event["start"])
    end, end_whole_day = _ical_time("end", event["end"])
    if whole_day != end_whole_day:
        raise FunctionError("icalEvent: start and end are both dates or both times")
    if end <= start:
        raise FunctionError("icalEvent: end is after start")
    texts: dict[str, str] = {}
    for name, limit in ICAL_TEXTS.items():
        value = event.get(name)
        if value is None:
            continue
        if not isinstance(value, str) or len(value) > limit:
            raise FunctionError(f"icalEvent: {name} is a text of at most {limit} characters")
        texts[name] = value.translate(_ICAL_ESCAPE)
    uid = event.get("uid")
    if uid is None:
        seed = "\x00".join([start, end, *(texts.get(n, "") for n in ICAL_TEXTS)])
        uid = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:32] + "@flow"
    elif not isinstance(uid, str) or not _ICAL_UID.match(uid):
        raise FunctionError("icalEvent: uid is 1 to 200 letters, digits or . _ @ -")
    kind = ";VALUE=DATE" if whole_day else ""
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Fidonis//Flow//EN",
        "METHOD:PUBLISH",
        "BEGIN:VEVENT",
        f"UID:{uid}",
        # RFC 5545 asks for a stamp; a pure function takes the start.
        f"DTSTAMP:{start}T000000Z" if whole_day else f"DTSTAMP:{start}",
        f"DTSTART{kind}:{start}",
        f"DTEND{kind}:{end}",
        *(f"{name.upper()}:{texts[name]}" for name in ICAL_TEXTS if name in texts),
        "END:VEVENT",
        "END:VCALENDAR",
    ]
    return "".join(part + "\r\n" for line in lines for part in _ical_fold(line))


# -- entryLink (ADR 0227) ------------------------------------------------------------

ENTRY_LINK_MAX = 2048
# The address of an entry as an app hands it over: /a/<app>/<page>/<entry>,
# with the bounds of an app's slug and of a page and an entry id.
_ENTRY_PATH = re.compile(
    r"/a/(?P<app>[a-z0-9-]{3,40})/(?P<page>[A-Za-z0-9_.:-]{1,128})"
    r"/(?P<entry>[A-Za-z0-9_.:-]{1,128})/?"
)
_ORIGIN = re.compile(r"https?://[A-Za-z0-9.-]{1,253}(:[0-9]{1,5})?", re.IGNORECASE)


def entry_link(text: str) -> dict[str, str]:
    """``{app, page, entry}`` of the address of an entry of an app: an own
    path ``/a/<app>/<page>/<entry>`` or that path behind an ``http(s)``
    origin. Anything else (another path, a query, a fragment, user
    information) fails the evaluation; the message never repeats the value.
    The parts are data: the step that uses them still checks them against
    its schema, and the target checks the person's rights."""
    if len(text) > ENTRY_LINK_MAX:
        raise _too_long("entryLink")
    path = text
    origin = _ORIGIN.match(text)
    if origin is not None:
        path = text[origin.end() :]
    found = _ENTRY_PATH.fullmatch(path)
    if found is None or found["page"] in (".", "..") or found["entry"] in (".", ".."):
        raise FunctionError("entryLink: not the address of an entry of an app")
    return {"app": found["app"], "page": found["page"], "entry": found["entry"]}


@functools.cache
def declarations() -> tuple[cel.FunctionDecl, ...]:
    """The declarations with their implementations, for ``cel.NewEnv``."""
    text, dyn_list = cel.Type.STRING, cel.Type.List(cel.Type.DYN)

    def one(name: str, overload: str, params: list[Any], impl: Any, *, member: bool = False) -> Any:
        return cel.FunctionDecl(
            name, [cel.Overload(overload, text, params, is_member=member, impl=impl)]
        )

    return (
        one("join", "list_join_string", [dyn_list, text], join, member=True),
        one("base64.encode", "base64_encode_string", [text], base64_encode),
        one("base64.decode", "base64_decode_string", [text], base64_decode),
        one("table", "table_list_list", [dyn_list, dyn_list], table),
        one("htmlTable", "html_table_list_list", [dyn_list, dyn_list], html_table),
        one("htmlEscape", "html_escape_string", [text], html_escape),
        one("icalEvent", "ical_event_map", [cel.Type.Map(text, cel.Type.DYN)], ical_event),
        cel.FunctionDecl(
            "entryLink",
            [cel.Overload("entry_link_string", cel.Type.Map(text, text), [text], impl=entry_link)],
        ),
    )
