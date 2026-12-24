"""Word documents from templates: find the placeholders, fill them (ADR 0216).

A template is an ordinary ``.docx`` or ``.dotx`` somebody wrote in Word:

* ``{{customer.name}}`` stands for a value of the data, by path;
  ``{{total|money}}``, ``{{total|number}}`` and ``{{due|date}}`` write it the
  way the language does.
* ``{{#positions}}`` to ``{{/positions}}`` repeats what stands between them for
  every entry of a list and keeps or drops it for ``true`` and ``false`` (a
  missing or empty value drops it). ``{{^positions}}`` to ``{{/positions}}``
  shows it only when the value is missing, empty or ``false``.
  In a table the markers stand in the first and the last cell of what is
  repeated, usually one row; around paragraphs each stands in a paragraph of
  its own; within one paragraph they enclose words.
* Inside a repetition ``{{.}}`` is the entry itself, ``{{@number}}`` its number
  from 1, and names the entry does not have are looked up outside of it.

The file is not rebuilt: the text elements that hold a placeholder are replaced
where they stand and every other byte of the template stays as it was, so
styles, headers, pictures and content controls survive. Word splits text into
runs as it likes, also in the middle of a placeholder; a value takes the format
of the first character of its placeholder.

A value is text and nothing else. It is escaped, never read for placeholders
again, and cannot add fields, links or relationships. Line breaks become line
breaks; a value alone in its paragraph becomes one paragraph per block of text
separated by an empty line.

Templates are untrusted like every document (:mod:`docs`): macros, linked
external content and embedded programs are refused, and the unpacked size, the
number of repetitions and the size of the result are limited.
"""

from __future__ import annotations

import io
import re
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any
from xml.parsers import expat
from xml.sax.saxutils import escape

from papaia_flow_contract import limits
from papaia_flow_providers import safe_xml
from papaia_flow_sdk import ActionFailure

MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
ENTRIES_MAX = 2000
UNPACKED_MAX = 200 * 1024 * 1024
RATIO_MAX = 200
# Below this size a high ratio is harmless: an empty style sheet packs very well.
RATIO_FLOOR = 1024 * 1024
PART_MAX = 30 * 1024 * 1024
RESULT_PART_MAX = 60 * 1024 * 1024
REPEATS_MAX = 20_000
FIELDS_MAX = 2000
MISSING = ("error", "empty", "mark")
LANGUAGES = ("de", "en")
FORMATS = ("money", "number", "date")

_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_W_STRICT = "http://purl.oclc.org/ooxml/wordprocessingml/main"
_PARTS = re.compile(r"^word/(?:document|header|footer|footnotes|endnotes)\d*\.xml$")
_TAG = re.compile(r"\{\{(.*?)\}\}", re.DOTALL)
_NAME = r"[^\W\d][\w-]*(?:\.[\w-]+)*"
_FIELD = re.compile(rf"^(\.|@number|{_NAME})\s*(?:\|\s*(\w+))?$")
_MARKER = re.compile(rf"^([#^/])\s*({_NAME})$")
_ALONE = re.compile(r"^\s*\{\{\s*([#^/])\s*([^{}]+?)\s*\}\}\s*$")
_COPY_IDS = re.compile(rb'\s\w+:(?:paraId|textId)="[0-9A-Fa-f]{8}"')
_NOT_XML = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff￾￿]")
_BLOCKS = re.compile(r"\n[ \t]*\n\s*")
_LANGUAGE_MONTHS = [
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
]


def _refuse(message: str) -> ActionFailure:
    return ActionFailure("invalid_input", message)


# -- the document as spans of its bytes ---------------------------------------


@dataclass(eq=False)
class _Node:
    """An element and where it stands in the part."""

    name: str  # local name for an element of WordprocessingML, else ""
    start: int
    open_end: int = 0
    end: int = 0
    prefix: bytes = b""
    parent: _Node | None = None
    children: list[_Node] = field(default_factory=list)
    text: str = ""  # of a text element
    tagged: bool = False  # a placeholder stands in or below it
    cut: bool = False  # of a text element: a marker was taken out of ``text``

    def walk(self) -> Iterator[_Node]:
        stack = [self]
        while stack:
            node = stack.pop()
            yield node
            stack.extend(reversed(node.children))


# A start tag; ``>`` may stand in the value of an attribute.
_START_TAG = re.compile(rb"""[^"'>]*+(?:(?:"[^"]*+"|'[^']*+')[^"'>]*+)*+>""")


def _tag_end(raw: bytes, start: int) -> int:
    """Offset behind the start tag at ``start``."""
    match = _START_TAG.match(raw, start)
    if match is None:  # pragma: no cover - expat was satisfied
        raise _refuse("XML not well-formed")
    return match.end()


def _parse(raw: bytes) -> _Node:
    """The elements of a part with their offsets. ``safe_xml`` read it before:
    no document type, no entities, bounded depth."""
    try:
        raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise _refuse("the document is not UTF-8") from exc
    root: list[_Node] = []
    stack: list[_Node] = []
    parser = expat.ParserCreate(encoding="utf-8", namespace_separator="}")
    parser.buffer_text = True

    def start(tag: str, _attrs: dict[str, str]) -> None:
        space, _, local = tag.rpartition("}")
        at = parser.CurrentByteIndex
        node = _Node(local if space in (_W, _W_STRICT) else "", at)
        node.open_end = _tag_end(raw, at)
        if node.name == "t":
            written = raw[at + 1 : node.open_end].split(None, 1)[0].rstrip(b"/>")
            node.prefix = written[: -len(b"t")]
        if stack:
            node.parent = stack[-1]
            stack[-1].children.append(node)
        else:
            root.append(node)
        stack.append(node)

    def end(_tag: str) -> None:
        node = stack.pop()
        if raw[node.open_end - 2 : node.open_end] == b"/>":
            node.end = node.open_end
        else:
            node.end = raw.index(b">", parser.CurrentByteIndex) + 1

    def characters(data: str) -> None:
        if stack and stack[-1].name == "t":
            stack[-1].text += data

    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.CharacterDataHandler = characters
    try:
        parser.Parse(raw, True)
    except expat.ExpatError as exc:  # pragma: no cover - safe_xml read it before
        raise _refuse(f"XML not well-formed: {exc}") from exc
    return root[0]


def _texts(paragraph: _Node) -> list[_Node]:
    """The text elements of a paragraph, without those of a text box in it."""
    found: list[_Node] = []
    stack = list(reversed(paragraph.children))
    while stack:
        node = stack.pop()
        if node.name == "t":
            found.append(node)
        elif node.name != "p":
            stack.extend(reversed(node.children))
    return found


def _text(paragraph: _Node) -> str:
    return "".join(node.text for node in _texts(paragraph))


def _own_paragraphs(node: _Node) -> Iterator[_Node]:
    """The paragraphs of a cell or row that do not stand in a table inside it."""
    stack = list(reversed(node.children))
    while stack:
        child = stack.pop()
        if child.name == "p":
            yield child
        elif child.name != "tbl":
            stack.extend(reversed(child.children))


def _mark(root: _Node) -> bool:
    """Set ``tagged`` where a placeholder stands; True when there is any."""
    for node in root.walk():
        if node.name == "p" and "{{" in _text(node):
            up: _Node | None = node
            while up is not None and not up.tagged:
                up.tagged = True
                up = up.parent
    return root.tagged


# -- placeholders -------------------------------------------------------------


@dataclass(frozen=True)
class _Tag:
    start: int
    end: int
    kind: str  # "" for a value, "#", "^" or "/"
    name: str
    style: str = ""


def _tags(text: str) -> list[_Tag]:
    tags: list[_Tag] = []
    for match in _TAG.finditer(text):
        inner = match[1].strip()
        if marker := _MARKER.match(inner):
            tags.append(_Tag(match.start(), match.end(), marker[1], marker[2]))
            continue
        value = _FIELD.match(inner)
        if value is None:
            raise _refuse(f"placeholder not understood: {_shown(match[0])}")
        style = value[2] or ""
        if style and style not in FORMATS:
            raise _refuse(f"unknown format in {_shown(match[0])}; known are {', '.join(FORMATS)}")
        tags.append(_Tag(match.start(), match.end(), "", value[1], style))
    rest = _TAG.sub("", text)
    if "{{" in rest:
        raise _refuse(f"a placeholder is not closed: {_shown(rest[rest.index('{{') :])}")
    return tags


def _shown(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= 60 else text[:59] + "…"  # noqa: PLR2004 - length of a hint


def _closing(tags: list[_Tag], at: int) -> int:
    """Index of the tag that closes ``tags[at]``; -1 when there is none."""
    open_names = [tags[at].name]
    for i in range(at + 1, len(tags)):
        tag = tags[i]
        if tag.kind in ("#", "^"):
            open_names.append(tag.name)
        elif tag.kind == "/":
            if tag.name != open_names[-1]:
                raise _refuse(
                    f"{{{{/{tag.name}}}}} closes nothing here; {{{{#{open_names[-1]}}}}} is open"
                )
            open_names.pop()
            if not open_names:
                return i
    return -1


# -- values -------------------------------------------------------------------

_NONE = object()


@dataclass(frozen=True)
class _Scope:
    data: Any
    number: int = 0
    outer: _Scope | None = None

    def find(self, name: str) -> Any:
        """The value of a name, from the entry outwards; ``_NONE`` without one."""
        if name == ".":
            return self.data
        if name == "@number":
            scope: _Scope | None = self
            while scope is not None and not scope.number:
                scope = scope.outer
            return scope.number if scope is not None else _NONE
        first, _, rest = name.partition(".")
        scope = self
        while scope is not None:
            if isinstance(scope.data, dict) and first in scope.data:
                value = scope.data[first]
                for part in rest.split(".") if rest else []:
                    if not isinstance(value, dict) or part not in value:
                        return _NONE
                    value = value[part]
                return value
            scope = scope.outer
        return _NONE


def _grouped(number: Decimal, places: int | None, language: str) -> str:
    if places is not None:
        number = number.quantize(Decimal(1).scaleb(-places), ROUND_HALF_UP)
    text = f"{number:,f}"
    return text.translate(str.maketrans(",.", ".,")) if language == "de" else text


def _formatted(value: Any, style: str, name: str, language: str) -> str:
    if style == "date":
        try:
            day = date.fromisoformat(str(value)[:10])
        except ValueError as exc:
            raise _refuse(f"{name} is no date like 2026-12-31") from exc
        if language == "de":
            return f"{day.day:02}.{day.month:02}.{day.year}"
        return f"{day.day} {_LANGUAGE_MONTHS[day.month - 1]} {day.year}"
    try:
        number = Decimal(str(value))
        if isinstance(value, bool) or not number.is_finite() or abs(number.adjusted()) > 30:  # noqa: PLR2004
            raise InvalidOperation
        return _grouped(number, 2 if style == "money" else None, language)
    except InvalidOperation as exc:
        raise _refuse(f"{name} is no number") from exc


def _plain(value: Any, name: str) -> str:
    if isinstance(value, bool):
        raise _refuse(f"{name} is true or false; use it as {{{{#{name}}}}} … {{{{/{name}}}}}")
    if isinstance(value, dict | list):
        kind = "a list" if isinstance(value, list) else "an object"
        raise _refuse(f"{name} is {kind}, not a single value")
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


@dataclass
class _Filler:
    """One filling: the data, the options and what was found missing."""

    language: str
    missing: str
    names_missing: list[str] = field(default_factory=list)
    repeats: int = 0
    size: int = 0

    def value(self, tag: _Tag, scope: _Scope) -> str:
        found = scope.find(tag.name)
        if found is _NONE or found is None:
            if tag.name not in self.names_missing:
                self.names_missing.append(tag.name)
            if self.missing != "mark":
                return ""
            return f"[{tag.name}: {'fehlt' if self.language == 'de' else 'missing'}]"
        if isinstance(found, _Probe):
            return ""
        if tag.style:
            return _formatted(found, tag.style, tag.name, self.language)
        return _plain(found, tag.name)

    def scopes(self, tag: _Tag, scope: _Scope) -> list[_Scope]:
        """The scopes a section is shown with: none hides it."""
        found = scope.find(tag.name)
        there = found is not _NONE and found not in (None, False, "", [], {})
        if tag.kind == "^":
            return [] if there else [scope]
        if not there:
            return []
        if isinstance(found, list):
            self.repeats += len(found)
            if self.repeats > REPEATS_MAX:
                raise _refuse(f"more than {REPEATS_MAX} repetitions")
            return [_Scope(entry, i, scope) for i, entry in enumerate(found, 1)]
        return [_Scope(found, 0, scope)] if isinstance(found, dict) else [scope]

    def grown(self, piece: bytes) -> bytes:
        self.size += len(piece)
        if self.size > RESULT_PART_MAX:
            raise _refuse("the filled document is too large")
        return piece


# -- filling ------------------------------------------------------------------


class _Part:
    """One XML part of the template."""

    def __init__(self, raw: bytes) -> None:
        self.raw = raw
        self.root = _parse(raw)
        self.used = _mark(self.root)

    # A sequence is what stands side by side in one parent: paragraphs and
    # tables, or the rows of a table.

    def fill(self, filler: _Filler, scope: _Scope) -> bytes:
        return self._element(self.root, filler, scope)

    def _element(self, node: _Node, filler: _Filler, scope: _Scope) -> bytes:
        if not node.tagged:
            return self.raw[node.start : node.end]
        if node.name == "p":
            return self._paragraph(node, filler, scope)
        first, last = node.children[0].start, node.children[-1].end
        inner = self._sequence(node.children, filler, scope)
        return self.raw[node.start : first] + inner + self.raw[last : node.end]

    def _sequence(self, nodes: list[_Node], filler: _Filler, scope: _Scope) -> bytes:
        out: list[bytes] = []
        at = 0
        while at < len(nodes):
            node = nodes[at]
            section = self._section(nodes, at) if node.tagged else None
            if section is None:
                out.append(filler.grown(self._element(node, filler, scope)))
                at += 1
                if at < len(nodes):
                    out.append(self.raw[node.end : nodes[at].start])
                continue
            tag, body, after, edges = section
            for copy, inner in enumerate(filler.scopes(tag, scope)):
                for piece in self._body(body, filler, inner, edges):
                    out.append(filler.grown(_COPY_IDS.sub(b"", piece) if copy else piece))
            at = after
        return b"".join(out)

    def _body(
        self, body: list[_Node], filler: _Filler, scope: _Scope, edges: _Edges | None
    ) -> list[bytes]:
        if edges is None:
            return [self._sequence(body, filler, scope)] if body else []
        # Rows: the two markers stand in them and are taken out on the way.
        saved = edges.remove()
        try:
            # A row that held nothing but a marker was there for the marker.
            keep = [
                row
                for row in body
                if len(body) == 1 or row not in (body[0], body[-1]) or not edges.only_marker(row)
            ]
            return [self._sequence(keep, filler, scope)] if keep else []
        finally:
            edges.restore(saved)

    def _section(
        self, nodes: list[_Node], at: int
    ) -> tuple[_Tag, list[_Node], int, _Edges | None] | None:
        """The section that begins at ``nodes[at]``: its opening tag, what it
        encloses, the index behind it, and for rows where its markers stand."""
        if nodes[at].name == "p":
            return self._paragraph_section(nodes, at)
        return self._row_section(nodes, at) if nodes[at].name == "tr" else None

    @staticmethod
    def _paragraph_section(
        nodes: list[_Node], at: int
    ) -> tuple[_Tag, list[_Node], int, None] | None:
        alone = _ALONE.match(_text(nodes[at]))
        if alone is None:
            return None
        tags: list[_Tag] = []
        places: list[int] = []
        for i in range(at, len(nodes)):
            if nodes[i].name == "p" and nodes[i].tagged and _ALONE.match(text := _text(nodes[i])):
                tags.extend(_tags(text))
                places.append(i)
        if tags[0].kind == "/":
            raise _refuse(f"{{{{/{tags[0].name}}}}} closes nothing")
        end = _closing(tags, 0)
        if end < 0:
            raise _refuse(
                f"{{{{#{tags[0].name}}}}} is not closed; its {{{{/{tags[0].name}}}}} has to stand "
                "in a paragraph of its own at the same place (not in a table or another cell)"
            )
        return tags[0], nodes[at + 1 : places[end]], places[end] + 1, None

    @staticmethod
    def _row_section(nodes: list[_Node], at: int) -> tuple[_Tag, list[_Node], int, _Edges] | None:
        tags: list[_Tag] = []
        spots: list[tuple[int, _Node, _Node]] = []  # row, cell, paragraph of each marker
        for i in range(at, len(nodes)):
            if nodes[i].name != "tr" or not nodes[i].tagged:
                continue
            cells = [cell for cell in nodes[i].children if cell.name == "tc"]
            for cell in cells:
                for paragraph in _own_paragraphs(cell):
                    # What opens and closes in one cell belongs to that cell,
                    # except in a table of one column.
                    marks = [t for t in _tags(_text(paragraph)) if t.kind]
                    for tag in marks:
                        tags.append(tag)
                        spots.append((i, cell, paragraph))
        index = 0
        while index < len(tags) and spots[index][0] == at:
            if tags[index].kind == "/":
                raise _refuse(f"{{{{/{tags[index].name}}}}} closes nothing in its table")
            end = _closing(tags, index)
            if end < 0:
                raise _refuse(
                    f"{{{{#{tags[index].name}}}}} is not closed in its table; put "
                    f"{{{{/{tags[index].name}}}}} into the last cell of what is repeated"
                )
            (_, cell, paragraph), (last, last_cell, last_paragraph) = spots[index], spots[end]
            single = sum(1 for c in nodes[at].children if c.name == "tc") == 1
            alone = _ALONE.match(_text(paragraph)) and paragraph is not last_paragraph
            if cell is not last_cell or (single and not alone):
                edges = _Edges(paragraph, tags[index], last_paragraph, tags[end])
                return tags[index], nodes[at : last + 1], last + 1, edges
            index = end + 1
        return None

    def _paragraph(self, node: _Node, filler: _Filler, scope: _Scope) -> bytes:
        texts = _texts(node)
        text = "".join(t.text for t in texts)
        edits: list[tuple[int, int, bytes]] = []
        boxes: list[_Node] = []
        for child in node.walk():
            # A text box holds paragraphs of its own.
            box = child.parent
            if child is node or child.name != "p" or not child.tagged or box is None:
                continue
            if box not in boxes and self._outermost(box, node):
                boxes.append(box)
                edits.append((box.start, box.end, self._element(box, filler, scope)))
        if "{{" not in text:
            return self._spliced(node, [*edits, *self._text_edits(texts, [])])
        tags = _tags(text)
        alone = len(tags) == 1 and not tags[0].kind and not _TAG.sub("", text).strip()
        if alone and not edits:
            blocks = _BLOCKS.split(filler.value(tags[0], scope).replace("\r\n", "\n").strip("\n"))
            whole = _Tag(0, len(text), "", tags[0].name)
            pieces = [
                self._spliced(node, self._text_edits(texts, [(whole.start, whole.end, block)]))
                for block in blocks
            ]
            return b"".join([pieces[0], *(_COPY_IDS.sub(b"", p) for p in pieces[1:])])
        changes = self._changes(text, tags, filler, scope)
        return self._spliced(node, [*edits, *self._text_edits(texts, changes)])

    @staticmethod
    def _outermost(holder: _Node, paragraph: _Node) -> bool:
        """Whether no other paragraph stands between ``holder`` and ``paragraph``."""
        up = holder.parent
        while up is not None and up is not paragraph:
            if up.name == "p":
                return False
            up = up.parent
        return up is paragraph

    def _changes(
        self, text: str, tags: list[_Tag], filler: _Filler, scope: _Scope
    ) -> list[tuple[int, int, str]]:
        """(start, end, new text) for every placeholder of a paragraph."""
        changes: list[tuple[int, int, str]] = []
        at = 0
        while at < len(tags):
            tag = tags[at]
            if not tag.kind:
                changes.append((tag.start, tag.end, filler.value(tag, scope)))
                at += 1
                continue
            if tag.kind == "/":
                raise _refuse(f"{{{{/{tag.name}}}}} closes nothing in its paragraph")
            end = _closing(tags, at)
            if end < 0:
                raise _refuse(
                    f"{{{{#{tag.name}}}}} is not closed in its paragraph; to enclose whole "
                    "paragraphs, each marker stands in a paragraph of its own"
                )
            closing, inner = tags[end], tags[at + 1 : end]
            scopes = filler.scopes(tag, scope)
            if len(scopes) == 1 and not isinstance(scope.find(tag.name), list):
                # Shown once: only the markers go, and the words keep their formats.
                changes.append((tag.start, tag.end, ""))
                changes.extend(self._changes(text, inner, filler, scopes[0]))
                changes.append((closing.start, closing.end, ""))
            else:
                between = (tag.end, closing.start)
                shown = [self._inline(text, between, inner, filler, s) for s in scopes]
                changes.append((tag.start, closing.end, "".join(shown)))
            at = end + 1
        return changes

    def _inline(
        self, text: str, span: tuple[int, int], tags: list[_Tag], filler: _Filler, scope: _Scope
    ) -> str:
        """The words between two markers, filled, as plain text."""
        out: list[str] = []
        at, end = span
        for first, last, new in self._changes(text, tags, filler, scope):
            out += [text[at:first], new]
            at = last
        return "".join([*out, text[at:end]])

    @staticmethod
    def _text_edits(
        texts: list[_Node], changes: list[tuple[int, int, str]]
    ) -> list[tuple[int, int, bytes]]:
        """The text elements ``changes`` touch, written anew."""
        edits: list[tuple[int, int, bytes]] = []
        offset = 0
        for node in texts:
            first, last = offset, offset + len(node.text)
            offset = last
            out: list[str] = []
            at = first
            touched = node.cut
            for start, end, new in changes:
                if end <= first or start >= last:
                    continue
                touched = True
                out.append(node.text[max(at, first) - first : max(start, first) - first])
                if start >= first:  # the element its first character stands in
                    out.append(new)
                at = min(end, last)
            if touched:
                out.append(node.text[at - first :])
                edits.append((node.start, node.end, _written(node.prefix, "".join(out))))
        return edits

    def _spliced(self, node: _Node, edits: list[tuple[int, int, bytes]]) -> bytes:
        out: list[bytes] = []
        at = node.start
        for start, end, new in sorted(edits, key=lambda edit: edit[0]):
            out += [self.raw[at:start], new]
            at = end
        return b"".join([*out, self.raw[at : node.end]])


@dataclass
class _Edges:
    """The two markers of a section over rows and the paragraphs they stand in."""

    first: _Node
    opening: _Tag
    last: _Node
    closing: _Tag

    def remove(self) -> list[tuple[_Node, str, bool]]:
        """Take the markers out of the texts; returns what restores them."""
        paragraphs = [self.first] if self.first is self.last else [self.first, self.last]
        saved = [(t, t.text, t.cut) for p in paragraphs for t in _texts(p)]
        # The closing one first: in one paragraph it stands behind the other.
        _cut(self.last, self.closing)
        _cut(self.first, self.opening)
        return saved

    @staticmethod
    def restore(saved: list[tuple[_Node, str, bool]]) -> None:
        for node, text, cut in saved:
            node.text, node.cut = text, cut

    @staticmethod
    def only_marker(row: _Node) -> bool:
        """Whether nothing but the removed marker stood in the row."""
        return not any(n.name in ("t", "drawing", "pict") and (n.text or n.name != "t")
                       for n in row.walk())  # fmt: skip


def _cut(paragraph: _Node, tag: _Tag) -> None:
    offset = 0
    for node in _texts(paragraph):
        first, last = offset, offset + len(node.text)
        offset = last
        if tag.end > first and tag.start < last:
            node.cut = True
            node.text = (
                node.text[: max(tag.start - first, 0)] + node.text[min(tag.end, last) - first :]
            )


def _written(prefix: bytes, text: str) -> bytes:
    """``text`` as text elements of a run, line breaks and tabs as Word has them."""
    p = prefix.decode("utf-8")
    text = _NOT_XML.sub("", text.replace("\r\n", "\n").replace("\r", "\n"))
    out: list[str] = []
    for i, line in enumerate(text.split("\n")):
        if i:
            out.append(f"<{p}br/>")
        for j, cell in enumerate(line.split("\t")):
            if j:
                out.append(f"<{p}tab/>")
            out.append(f'<{p}t xml:space="preserve">{escape(cell)}</{p}t>')
    return "".join(out).encode("utf-8")


# -- the file -----------------------------------------------------------------

_MACRO = re.compile(r"(?:^|/)(?:vbaProject|vbaData|activeX)", re.IGNORECASE)
_HARMLESS_LINKS = ("/hyperlink", "/attachedTemplate")
# Word notes in most documents which template file they were made with, often a
# path on somebody's computer. The note is kept without the path.
_ATTACHED = re.compile(rb"<[^<>]*/attachedTemplate[\"'][^<>]*>")
_TARGET = re.compile(rb"""\bTarget\s*=\s*(?:"[^"]*"|'[^']*')""")
_REFUSED_KINDS = ("/oleObject", "/control", "/attachedToolbars", "/vbaProject", "/aFChunk")


def _open(raw: bytes) -> tuple[zipfile.ZipFile, dict[str, bytes]]:
    """The archive and the parts of a template that hold text."""
    try:
        archive = zipfile.ZipFile(io.BytesIO(raw))
        infos = archive.infolist()
    except (zipfile.BadZipFile, ValueError, NotImplementedError) as exc:
        raise _refuse("not a Word document (.docx)") from exc
    names = [info.filename for info in infos]
    _check_size(infos)
    if "[Content_Types].xml" not in names or not any(_PARTS.match(n) for n in names):
        raise _refuse("not a Word document (.docx)")
    if any(_MACRO.search(name) for name in names):
        raise _refuse("the template holds macros or controls; save it as .docx without them")
    parts: dict[str, bytes] = {}
    for name in names:
        if name.endswith(".rels"):
            _check_links(_read(archive, name))
        elif name == "[Content_Types].xml":
            if b"macroEnabled" in _read(archive, name):
                raise _refuse("the template holds macros; save it as .docx without them")
        elif _PARTS.match(name):
            parts[name] = _read(archive, name)
            safe_xml.parse(parts[name], limit=PART_MAX)
    return archive, parts


def _check_size(infos: list[zipfile.ZipInfo]) -> None:
    """What is known of the parts before anything is unpacked."""
    names = [info.filename for info in infos]
    if len(infos) > ENTRIES_MAX or len(set(names)) != len(names):
        raise _refuse("not a Word document (.docx): too many or repeated parts")
    if sum(info.file_size for info in infos) > UNPACKED_MAX:
        raise _refuse("unpacked document too large")
    for info in infos:
        if info.flag_bits & 0x1:
            raise _refuse("the document is encrypted")
        packed = max(info.compress_size, 1)
        if info.file_size > RATIO_FLOOR and info.file_size / packed > RATIO_MAX:
            raise _refuse("suspicious compression ratio")


def _read(archive: zipfile.ZipFile, name: str) -> bytes:
    try:
        with archive.open(name) as part:
            raw = part.read(PART_MAX + 1)
    except (zipfile.BadZipFile, NotImplementedError, EOFError, OSError, RuntimeError) as exc:
        raise _refuse(f"part {_shown(name)} is damaged") from exc
    if len(raw) > PART_MAX:
        raise _refuse(f"part {_shown(name)} is too large")
    return raw


def _check_links(raw: bytes) -> None:
    """Only links a reader clicks may lead outside: linked pictures and embedded
    programs would be loaded when the document opens. An attached template would
    be as well; :func:`fill` takes its address out."""
    for link in safe_xml.parse(raw, limit=PART_MAX):
        kind = link.get("Type", "")
        if kind.endswith(_REFUSED_KINDS):
            raise _refuse("the template embeds a program or another document")
        if link.get("TargetMode") == "External" and not kind.endswith(_HARMLESS_LINKS):
            raise _refuse(
                "the template loads content from outside, such as a linked picture;"
                " embed it instead"
            )


def fill(
    template: bytes, data: Any, *, language: str = "de", missing: str = "error"
) -> tuple[bytes, list[str]]:
    """The filled document and the names the data had no value for.

    With ``missing`` = ``error`` such a name refuses the filling, and the message
    lists all of them at once."""
    if not isinstance(data, dict):
        raise _refuse("data is an object of names and values")
    archive, parts = _open(template)
    names: list[str] = []
    filled: dict[str, bytes] = {}
    any_used = False
    for name, raw in parts.items():
        part = _Part(raw)
        if not part.used:
            continue
        any_used = True
        filler = _Filler(language, missing, names)
        filled[name] = (
            raw[: part.root.start] + part.fill(filler, _Scope(data)) + raw[part.root.end :]
        )
    if not any_used:
        raise _refuse("the template holds no placeholder such as {{name}}")
    if names and missing == "error":
        raise _refuse("no value for " + ", ".join(names[:50]))
    out = io.BytesIO()
    with archive, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as target:
        for info in archive.infolist():
            content = filled.get(info.filename)
            if content is None:
                content = _read(archive, info.filename)
            if info.filename == "[Content_Types].xml":
                # A .dotx becomes a document; Word refuses a .docx declared as a template.
                content = content.replace(
                    b"wordprocessingml.template.main+xml", b"wordprocessingml.document.main+xml"
                )
            if info.filename.endswith(".rels"):
                content = _ATTACHED.sub(
                    lambda link: _TARGET.sub(b'Target="Normal.dotm"', link[0]), content
                )
            # The date of the template: the same input gives the same file.
            copy = zipfile.ZipInfo(info.filename, info.date_time)
            copy.compress_type = zipfile.ZIP_DEFLATED
            target.writestr(copy, content)
    result = out.getvalue()
    if len(result) > limits.ARTIFACT_MAX_BYTES:
        raise _refuse("the filled document is larger than an artifact")
    return result, names


# -- what a template asks for -------------------------------------------------


def fields(template: bytes) -> dict[str, Any]:
    """The names a template uses, as JSON Schema of the data it takes.

    ``{{#x}}`` with names inside it is read as a list of entries, without any as
    yes or no; the template does not say more. Finds the same mistakes as
    filling does."""
    archive, parts = _open(template)
    archive.close()
    root: dict[str, Any] = _object_schema()
    count = 0
    for raw in parts.values():
        part = _Part(raw)
        if part.used:
            # Every way through the sections once, so that a marker without its
            # counterpart is found here and not at the first filling.
            for probe in (_Probe(True), _Probe(False)):
                part.fill(_Filler("en", "empty"), _Scope(probe))
            count += _collect(part, root)
    if count > FIELDS_MAX:
        raise _refuse(f"more than {FIELDS_MAX} placeholders")
    if not count:
        raise _refuse("the template holds no placeholder such as {{name}}")
    return root


class _Probe(dict[str, Any]):
    """Data that has every name: a section is shown once or hidden."""

    def __init__(self, shown: bool) -> None:
        super().__init__()
        self.shown = shown

    def __contains__(self, _key: object) -> bool:
        return True

    def __getitem__(self, _key: str) -> Any:
        return _ProbeValue(self.shown)


class _ProbeValue(_Probe):
    def __eq__(self, other: object) -> bool:
        # ``found not in (None, False, …)``: hidden when it equals one of them.
        return not self.shown and other is False

    __hash__ = None  # type: ignore[assignment]


def _object_schema() -> dict[str, Any]:
    return {"type": "object", "properties": {}, "required": []}


def _collect(part: _Part, root: dict[str, Any]) -> int:
    """Add the names of a part to ``root``; the sections follow the order of the text."""
    count = 0
    # (name, schema the names inside belong to, the schema outside)
    open_sections: list[tuple[_Tag, dict[str, Any], dict[str, Any]]] = []
    here = root
    for node in part.root.walk():
        if node.name != "p" or not node.tagged:
            continue
        text = _text(node)
        for tag in _tags(text) if "{{" in text else []:
            count += 1
            if tag.kind == "#":
                open_sections.append((tag, _object_schema(), here))
                here = open_sections[-1][1]
            elif tag.kind == "^":
                open_sections.append((tag, here, here))
            elif tag.kind == "/":
                if not open_sections:
                    raise _refuse(f"{{{{/{tag.name}}}}} closes nothing")
                opened, inside, here = open_sections.pop()
                if opened.kind == "#":
                    _put_section(here, opened.name, inside)
            elif tag.name not in (".", "@number"):
                _put(here, tag.name, _value_schema(tag))
            elif tag.name == "." and here is not root:
                here["x-scalar"] = True
    if open_sections:
        raise _refuse(f"{{{{#{open_sections[-1][0].name}}}}} is not closed")
    return count


def _value_schema(tag: _Tag) -> dict[str, Any]:
    if tag.style == "date":
        return {"type": "string", "format": "date"}
    return {"type": "number"} if tag.style else {"type": "string"}


def _put_section(target: dict[str, Any], name: str, inside: dict[str, Any]) -> None:
    if inside.pop("x-scalar", False) and not inside["properties"]:
        schema: dict[str, Any] = {"type": "array", "items": {"type": "string"}}
    elif inside["properties"]:
        schema = {"type": "array", "items": inside}
    else:
        schema = {"type": "boolean"}
    _put(target, name, schema)


def _put(target: dict[str, Any], name: str, schema: dict[str, Any]) -> None:
    *path, last = name.split(".")
    for step in path:
        known = target["properties"].get(step)
        if known is None or known.get("type") != "object":
            known = target["properties"][step] = _object_schema()
            _require(target, step)
        target = known
    known = target["properties"].get(last)
    if known is None or (known == {"type": "string"} and schema != known):
        target["properties"][last] = schema
    elif known.get("type") == schema["type"] == "array" and "properties" in known["items"]:
        for inner, value in schema["items"].get("properties", {}).items():
            _put(known["items"], inner, value)
    # A yes or no may be left out: a missing value hides the section.
    if schema["type"] not in ("boolean", "array"):
        _require(target, last)


def _require(target: dict[str, Any], name: str) -> None:
    if name not in target["required"]:
        target["required"].append(name)
