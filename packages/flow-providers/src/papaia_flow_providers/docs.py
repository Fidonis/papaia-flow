"""Shipped provider ``docs``: read and write documents (AR-51; A1, A7).

Pure transformations without a connection and without network access: CSV
read and write, XML read, Excel (``.xlsx``) read, PDF text and Word documents
from templates (:mod:`docx_template`, ADR 0216), and the check of the sources
a model names for its text (:mod:`cited_text`, ADR 0217). Every action
is ``read`` and ``safe``: the same input gives the same output, nothing
outside changes. Documents arrive base64-encoded in the input (``content``)
or, for text formats, as ``text``. In place of ``content`` a reader takes
``artifact``, an artifact of the run that Flow hands over with a fetch token
(ADR 0096), at most :data:`CONTENT_MAX_BYTES` like inline content. That is
the artifact limit (25 MiB, GW-02): a reader takes every file another step can
hand over (``files/read_file``, a mail attachment, ``http`` with
``as_artifact``), and a larger document is refused with its size and the
limit in the message.

Hostile documents are expected; every reader has limits:

* input size :data:`CONTENT_MAX_BYTES`; rows :data:`ROWS_MAX`;
* XML through :mod:`safe_xml` (no document type, no entities, depth);
* ``.xlsx`` is a ZIP: entries, uncompressed size and compression ratio are
  checked before anything is unpacked (ZIP bombs), and only the parts of the
  workbook format are read;
* PDF: at most :data:`PDF_MAX_PAGES` pages; encrypted files are refused;
  extraction runs in a thread and is bounded by the call's deadline.

``pdf_text`` fails with ``invalid_input`` and the reason ``no_text_layer``
when no page read holds text: a scanned PDF without a text layer, which
would otherwise reach the next step (often a language model) as empty text.
Such a document needs OCR, for example through the document archive. With
``allow_empty: true`` the step accepts empty pages instead.

``csv_read`` without ``delimiter`` detects it from the start of the text,
among ``,``, ``;``, tab and ``|`` (German spreadsheet exports use ``;``); a
text that shows none of them is read with ``,``. A given ``delimiter`` is
always used as given.

``csv_read`` with ``export: true`` hands the rows over as artifact pages
instead of inline (A9, ADR 0080): JSON lines, each page within GW-02, bound to
the call's execution; the output carries ``pages``, the references
``batch@1`` reads. An export needs a header row, since a batch row is an
object.

``csv_write`` neutralises cells that a spreadsheet would run as a formula
(leading ``=``, ``+``, ``-``, ``@``, tab, carriage return) by a leading
apostrophe, so data from an event cannot become a formula in a report.
Its ``encoding`` decides how a spreadsheet reads the file: ``utf-8`` (the
default) without a byte order mark, ``utf-8-sig`` with one, so that a German
Excel shows umlauts when it opens the file (``text`` then begins with
U+FEFF, which a step writing the text as UTF-8 turns into the mark), and
``cp1252`` or ``latin-1`` for older systems, as ``content_base64`` only,
since text cannot carry those bytes. A cell such an encoding cannot hold
fails the step with ``invalid_input``.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import csv
import io
import itertools
import os
import posixpath
import re
import zipfile
from typing import Any, Protocol

import httpx
import uvicorn
from starlette.applications import Starlette

from papaia_flow_contract import limits
from papaia_flow_providers import cited_text, docx_template, safe_xml
from papaia_flow_providers.form_texts import with_texts
from papaia_flow_sdk import ActionFailure, provider_app
from papaia_flow_sdk.artifacts import PAGE_MAX_BYTES, Fetcher, PageWriter, Uploader, fetch_input
from papaia_flow_sdk.serving import KEEP_ALIVE_SECONDS

# The artifact limit (GW-02): what a step can hand over, a reader takes.
CONTENT_MAX_BYTES = limits.ARTIFACT_MAX_BYTES
ROWS_MAX = 100_000
CELL_MAX_CHARS = 32_767
XLSX_ENTRIES_MAX = 1000
XLSX_UNPACKED_MAX = 100 * 1024 * 1024
XLSX_RATIO_MAX = 100
PDF_MAX_PAGES = 500
# Delimiters csv_read tells apart without a given one, in the order tried.
SNIFF_DELIMITERS = ";,\t|"
SNIFF_SAMPLE_CHARS = 64 * 1024
SNIFF_ROWS = 50
NO_TEXT_LAYER = "no_text_layer"
FORMULA_START = ("=", "+", "-", "@", "\t", "\r")
# Encodings of csv_write; the first is the default. Text carries the first two;
# the others only as bytes (content_base64).
WRITE_ENCODINGS = ("utf-8", "utf-8-sig", "cp1252", "latin-1")
_TEXT_ENCODINGS = ("utf-8", "utf-8-sig")
_CELL_REF = re.compile(r"^([A-Z]{1,3})([0-9]+)$")
_NS_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_NS_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_NS_PKG_REL = "http://schemas.openxmlformats.org/package/2006/relationships"

_CONTENT = {
    "content": {"type": "string", "contentEncoding": "base64"},
    # An artifact of the run in place of ``content`` (ADR 0096).
    "artifact": {"type": "object", "required": ["ref"], "properties": {"ref": {"type": "string"}}},
}
_ONE_OF_CONTENT = [{"required": ["content"]}, {"required": ["artifact"]}]
# A text format also takes the document as ``text``.
_ONE_OF_TEXT_CONTENT = [*_ONE_OF_CONTENT, {"required": ["text"]}]
_ROWS = {"type": "array"}
_PAGES = {
    "type": "array",
    "items": {
        "type": "object",
        "required": ["ref", "sha256", "size", "media_type"],
        "properties": {
            "ref": {"type": "string"},
            "sha256": {"type": "string"},
            "size": {"type": "integer"},
            "media_type": {"type": "string"},
        },
    },
}
_ERRORS = ["invalid_input"]


def _action(
    name: str, en: str, de: str, inp: dict[str, Any], out: dict[str, Any]
) -> dict[str, Any]:
    return {
        "name": name,
        "version": 1,
        "title": {"en": en, "de": de},
        "effect": "read",
        "retry": "safe",
        "timeout": "60s",
        "input_schema": {"type": "object", **inp},
        "output_schema": {"type": "object", "properties": out},
        "errors": _ERRORS,
    }


MANIFEST: dict[str, Any] = {
    "apiVersion": "provider.flow.papaia/v1alpha",
    "kind": "Provider",
    "metadata": {
        "name": "docs",
        "vendor": "fidonis",
        "version": "0.1.0",
        "license": "MIT",
        "contract": "v1alpha",
    },
    "spec": {
        "endpoint": {"base_path": "/v1", "auth": ["mtls"]},
        "actions": [
            _action(
                "csv_read",
                "Read CSV",
                "CSV lesen",
                {
                    "anyOf": _ONE_OF_TEXT_CONTENT,
                    "properties": {
                        **_CONTENT,
                        "text": {"type": "string"},
                        "delimiter": {"type": "string", "maxLength": 1},
                        "header": {"type": "boolean"},
                        "encoding": {"enum": ["utf-8", "utf-8-sig", "cp1252", "latin-1"]},
                        "export": {"type": "boolean"},
                    },
                },
                {
                    "rows": _ROWS,
                    "pages": _PAGES,
                    "columns": {"type": "array"},
                    "row_count": {"type": "integer"},
                },
            ),
            _action(
                "csv_write",
                "Write CSV",
                "CSV schreiben",
                {
                    "required": ["rows"],
                    "properties": {
                        "rows": _ROWS,
                        "columns": {"type": "array", "items": {"type": "string"}},
                        "delimiter": {"type": "string", "maxLength": 1},
                        "encoding": {"enum": list(WRITE_ENCODINGS)},
                    },
                },
                {
                    "text": {"type": "string"},
                    "content_base64": {"type": "string"},
                    "row_count": {"type": "integer"},
                },
            ),
            _action(
                "xml_read",
                "Read XML",
                "XML lesen",
                {
                    "anyOf": _ONE_OF_TEXT_CONTENT,
                    "properties": {**_CONTENT, "text": {"type": "string"}},
                },
                {"root": {"type": "string"}, "value": {}},
            ),
            _action(
                "xlsx_read",
                "Read Excel sheet",
                "Excel-Tabelle lesen",
                {
                    "anyOf": _ONE_OF_CONTENT,
                    "properties": {
                        **_CONTENT,
                        "sheet": {"type": "string"},
                        "header": {"type": "boolean"},
                    },
                },
                {"sheet": {"type": "string"}, "sheets": {"type": "array"}, "rows": _ROWS},
            ),
            _action(
                "pdf_text",
                "Read PDF text",
                "PDF-Text lesen",
                {
                    "anyOf": _ONE_OF_CONTENT,
                    "properties": {
                        **_CONTENT,
                        "max_pages": {"type": "integer", "minimum": 1},
                        "allow_empty": {"type": "boolean"},
                    },
                },
                {
                    "pages": {"type": "array"},
                    "page_count": {"type": "integer"},
                    "truncated": {"type": "boolean"},
                },
            ),
            _action(
                "docx_fields",
                "Fields of a Word template",
                "Felder einer Word-Vorlage",
                {"anyOf": _ONE_OF_CONTENT, "properties": dict(_CONTENT)},
                {
                    "schema": {"type": "object"},
                    "names": {"type": "array", "items": {"type": "string"}},
                },
            ),
            _action(
                "docx_fill",
                "Fill a Word template",
                "Word-Vorlage füllen",
                {
                    "required": ["data"],
                    "anyOf": _ONE_OF_CONTENT,
                    "properties": {
                        **_CONTENT,
                        "data": {"type": "object"},
                        "language": {"enum": list(docx_template.LANGUAGES)},
                        "missing": {"enum": list(docx_template.MISSING)},
                    },
                },
                {
                    "artifact": _PAGES["items"],
                    "missing": {"type": "array", "items": {"type": "string"}},
                },
            ),
            _action(
                "cited_text",
                "Check the proof of a text",
                "Belege eines Textes prüfen",
                {
                    "required": ["sections", "passages"],
                    "properties": {
                        "sections": {"type": "object"},
                        "passages": {"type": "array"},
                        "order": {"type": "array", "items": {"type": "string"}},
                        "language": {"enum": list(cited_text.LANGUAGES)},
                        "unsupported": {"enum": list(cited_text.UNSUPPORTED)},
                    },
                },
                {
                    "texts": {"type": "object"},
                    "plain": {"type": "object"},
                    "sources": {"type": "array"},
                    "unsupported": {"type": "array"},
                    "supported": {"type": "integer"},
                    "paragraphs": {"type": "integer"},
                },
            ),
        ],
    },
}
MANIFEST = with_texts(MANIFEST)


# -- input --------------------------------------------------------------------


def _bytes(data: dict[str, Any], *, text_ok: bool = True) -> bytes:
    if "content" in data and "text" in data:
        raise ActionFailure("invalid_input", "give content or text, not both")
    if "content" in data:
        raw = data["content"]
        if not isinstance(raw, str):
            raise ActionFailure("invalid_input", "content is base64 text")
        if len(raw) > CONTENT_MAX_BYTES * 4 // 3 + 4:
            raise ActionFailure("invalid_input", _too_large(len(raw) * 3 // 4))
        try:
            out = base64.b64decode(raw, validate=True)
        except binascii.Error as exc:
            raise ActionFailure("invalid_input", "content is not base64") from exc
    elif text_ok and "text" in data:
        if not isinstance(data["text"], str):
            raise ActionFailure("invalid_input", "text must be text")
        out = data["text"].encode("utf-8")
    else:
        raise ActionFailure("invalid_input", "content is required")
    if len(out) > CONTENT_MAX_BYTES:
        raise ActionFailure("invalid_input", _too_large(len(out)))
    return out


def _mib(size: int) -> str:
    return f"{size / (1024 * 1024):.1f} MiB"


def _too_large(size: int) -> str:
    return (
        f"document of about {_mib(size)} is larger than the {_mib(CONTENT_MAX_BYTES)}"
        " a document step reads"
    )


def _object(data: Any) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise ActionFailure("invalid_input", "input must be an object")
    return data


def _delimiter(data: dict[str, Any], sample: str | None = None) -> str:
    """The given delimiter; without one, the one detected in ``sample``
    (csv_read), else ``,``."""
    if "delimiter" not in data and sample is not None:
        return _sniff(sample)
    value = data.get("delimiter", ",")
    if not isinstance(value, str) or len(value) != 1 or value in '\r\n"':
        raise ActionFailure("invalid_input", "delimiter is one character")
    return value


def _sniff(text: str) -> str:
    """The first delimiter of :data:`SNIFF_DELIMITERS` that splits the first
    lines into the same number of columns, more than one; ``,`` when none
    does."""
    sample = text[:SNIFF_SAMPLE_CHARS]
    if len(text) > SNIFF_SAMPLE_CHARS and "\n" in sample:
        # A cut line would count as a row of its own.
        sample = sample[: sample.rindex("\n")]
    # Quoted cells (``"1,50"``) are respected. ``;`` is tried first: in a
    # German export a decimal comma stands in the cells it separates, and
    # ``1,50;2,75`` splits steadily at both.
    for candidate in SNIFF_DELIMITERS:
        try:
            reader = csv.reader(io.StringIO(sample, newline=""), delimiter=candidate)
            widths = {len(row) for row in itertools.islice(reader, SNIFF_ROWS) if row}
        except csv.Error:
            continue
        if len(widths) == 1 and widths.pop() > 1:
            return candidate
    return ","


# -- CSV ----------------------------------------------------------------------


def csv_read(data: Any) -> dict[str, Any]:
    data = _object(data)
    raw = _bytes(data)
    encoding = data.get("encoding", "utf-8-sig")
    if encoding not in ("utf-8", "utf-8-sig", "cp1252", "latin-1"):
        raise ActionFailure("invalid_input", "unknown encoding")
    try:
        # ``text`` is already text; ``encoding`` applies to ``content`` only.
        # A byte order mark read as text (csv_write with utf-8-sig) is no data.
        text = str(data["text"]).removeprefix("\ufeff") if "text" in data else raw.decode(encoding)
    except UnicodeDecodeError as exc:
        raise ActionFailure("invalid_input", f"not {encoding}") from exc
    csv.field_size_limit(CELL_MAX_CHARS)
    delimiter = _delimiter(data, sample=text)
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter, strict=True)
    try:
        table: list[list[str]] = []
        for row in reader:
            if len(table) > ROWS_MAX:
                raise ActionFailure("invalid_input", f"more than {ROWS_MAX} rows")
            table.append(row)
    except csv.Error as exc:
        raise ActionFailure("invalid_input", f"CSV not readable: {exc}") from exc
    if data.get("header", True) and table:
        columns = table[0]
        rows: list[Any] = [
            {col: (row[i] if i < len(row) else "") for i, col in enumerate(columns)}
            for row in table[1:]
        ]
    else:
        columns = []
        rows = table
    return {"columns": columns, "rows": rows, "row_count": len(rows)}


def _neutral(value: Any) -> str:
    text = "" if value is None else str(value)
    if text.startswith(FORMULA_START):
        return "'" + text
    return text


def csv_write(data: Any) -> dict[str, Any]:
    data = _object(data)
    rows = data.get("rows")
    if not isinstance(rows, list) or len(rows) > ROWS_MAX:
        raise ActionFailure("invalid_input", f"rows is a list of at most {ROWS_MAX}")
    out = io.StringIO()
    writer = csv.writer(out, delimiter=_delimiter(data), lineterminator="\r\n")
    columns = data.get("columns")
    if rows and all(isinstance(r, dict) for r in rows):
        if columns is None:
            columns = list(dict.fromkeys(k for r in rows for k in r))
        writer.writerow([_neutral(c) for c in columns])
        for row in rows:
            writer.writerow([_neutral(row.get(c)) for c in columns])
    elif all(isinstance(r, list) for r in rows):
        if columns is not None:
            writer.writerow([_neutral(c) for c in columns])
        for row in rows:
            writer.writerow([_neutral(v) for v in row])
    else:
        raise ActionFailure("invalid_input", "rows are all objects or all lists")
    encoding = data.get("encoding", WRITE_ENCODINGS[0])
    if encoding not in WRITE_ENCODINGS:
        raise ActionFailure("invalid_input", "unknown encoding")
    text = out.getvalue()
    if encoding in _TEXT_ENCODINGS:
        mark = "\ufeff" if encoding == "utf-8-sig" else ""
        return {"text": mark + text, "row_count": len(rows)}
    try:
        raw = text.encode(encoding)
    except UnicodeEncodeError as exc:
        raise ActionFailure(
            "invalid_input", f"a cell holds a character {encoding} cannot hold"
        ) from exc
    return {"content_base64": base64.b64encode(raw).decode("ascii"), "row_count": len(rows)}


# -- XML ----------------------------------------------------------------------


def xml_read(data: Any) -> dict[str, Any]:
    root = safe_xml.parse(_bytes(_object(data)))
    return {"root": safe_xml.local(root.tag), "value": safe_xml.to_value(root)}


# -- Excel --------------------------------------------------------------------


def _zip(raw: bytes) -> zipfile.ZipFile:
    try:
        archive = zipfile.ZipFile(io.BytesIO(raw))
    except zipfile.BadZipFile as exc:
        raise ActionFailure("invalid_input", "not an .xlsx file") from exc
    infos = archive.infolist()
    if len(infos) > XLSX_ENTRIES_MAX:
        raise ActionFailure("invalid_input", "too many parts in the file")
    total = sum(i.file_size for i in infos)
    if total > XLSX_UNPACKED_MAX:
        raise ActionFailure("invalid_input", "unpacked file too large")
    for info in infos:
        if info.compress_size and info.file_size / info.compress_size > XLSX_RATIO_MAX:
            raise ActionFailure("invalid_input", "suspicious compression ratio")
    return archive


def _part(archive: zipfile.ZipFile, name: str) -> Any:
    try:
        with archive.open(name) as fh:
            raw = fh.read(XLSX_UNPACKED_MAX + 1)
    except KeyError as exc:
        raise ActionFailure("invalid_input", f"part {name} missing") from exc
    return safe_xml.parse(raw, limit=XLSX_UNPACKED_MAX)


def _column(letters: str) -> int:
    n = 0
    for ch in letters:
        n = n * 26 + ord(ch) - 64
    return n - 1


def _cell_value(cell: Any, shared: list[str]) -> Any:  # noqa: PLR0911 - one return per cell type
    kind = cell.get("t", "n")
    if kind == "inlineStr":
        return "".join(t.text or "" for t in cell.iter(f"{{{_NS_MAIN}}}t"))
    v = cell.find(f"{{{_NS_MAIN}}}v")
    text = v.text if v is not None and v.text is not None else None
    if text is None:
        return None
    if kind == "s":
        try:
            return shared[int(text)]
        except (ValueError, IndexError) as exc:
            raise ActionFailure("invalid_input", "broken shared string index") from exc
    if kind == "b":
        return text == "1"
    if kind in ("str", "e"):
        return text
    try:
        number = float(text)
    except ValueError:
        return text
    return int(number) if number.is_integer() and "." not in text and "E" not in text else number


def xlsx_read(data: Any) -> dict[str, Any]:
    data = _object(data)
    archive = _zip(_bytes(data, text_ok=False))
    book = _part(archive, "xl/workbook.xml")
    rels = _part(archive, "xl/_rels/workbook.xml.rels")
    targets = {
        r.get("Id"): r.get("Target", "") for r in rels.iter(f"{{{_NS_PKG_REL}}}Relationship")
    }
    sheets = [
        (s.get("name", ""), targets.get(s.get(f"{{{_NS_REL}}}id"), ""))
        for s in book.iter(f"{{{_NS_MAIN}}}sheet")
    ]
    if not sheets:
        raise ActionFailure("invalid_input", "the workbook has no sheet")
    wanted = data.get("sheet", sheets[0][0])
    target = next((t for name, t in sheets if name == wanted), None)
    if target is None:
        raise ActionFailure("invalid_input", f"no sheet {wanted!r}")
    path = posixpath.normpath(posixpath.join("xl", target.lstrip("/").removeprefix("xl/")))
    if not path.startswith("xl/worksheets/"):
        raise ActionFailure("invalid_input", "sheet outside the worksheets part")
    shared: list[str] = []
    if "xl/sharedStrings.xml" in archive.namelist():
        for item in _part(archive, "xl/sharedStrings.xml").iter(f"{{{_NS_MAIN}}}si"):
            shared.append("".join(t.text or "" for t in item.iter(f"{{{_NS_MAIN}}}t")))
    table: list[list[Any]] = []
    for row in _part(archive, path).iter(f"{{{_NS_MAIN}}}row"):
        if len(table) >= ROWS_MAX:
            raise ActionFailure("invalid_input", f"more than {ROWS_MAX} rows")
        values: list[Any] = []
        for cell in row.iter(f"{{{_NS_MAIN}}}c"):
            ref = _CELL_REF.match(cell.get("r", ""))
            index = _column(ref[1]) if ref else len(values)
            if index > 16_383:  # noqa: PLR2004 - last column of the format
                raise ActionFailure("invalid_input", "cell outside the sheet")
            values.extend([None] * (index - len(values)))
            values.append(_cell_value(cell, shared))
        table.append(values)
    if data.get("header", True) and table:
        columns = [str(c) if c is not None else "" for c in table[0]]
        rows: list[Any] = [
            {col: (row[i] if i < len(row) else None) for i, col in enumerate(columns) if col}
            for row in table[1:]
        ]
    else:
        rows = table
    return {"sheet": wanted, "sheets": [name for name, _ in sheets], "rows": rows}


# -- PDF ----------------------------------------------------------------------


def _pdf_pages(raw: bytes, max_pages: int, allow_empty: bool) -> dict[str, Any]:
    from pypdf import PdfReader  # noqa: PLC0415 - only this action needs it
    from pypdf.errors import PdfReadError  # noqa: PLC0415

    try:
        reader = PdfReader(io.BytesIO(raw), strict=False)
        if reader.is_encrypted:
            raise ActionFailure("invalid_input", "encrypted PDF files are not read")
        count = len(reader.pages)
        pages = [reader.pages[i].extract_text() or "" for i in range(min(count, max_pages))]
    except ActionFailure:
        raise
    except (PdfReadError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise ActionFailure("invalid_input", "PDF not readable") from exc
    if not allow_empty and not any(page.strip() for page in pages):
        raise ActionFailure(
            "invalid_input",
            f"{NO_TEXT_LAYER}: the PDF has no text layer (a scan?); read it with OCR,"
            " for example through the document archive, or set allow_empty",
        )
    return {"pages": pages, "page_count": count, "truncated": count > max_pages}


async def pdf_text(data: Any) -> dict[str, Any]:
    data = _object(data)
    raw = _bytes(data, text_ok=False)
    if not raw.startswith(b"%PDF-"):
        raise ActionFailure("invalid_input", "not a PDF file")
    max_pages = data.get("max_pages", PDF_MAX_PAGES)
    if not isinstance(max_pages, int) or not 1 <= max_pages <= PDF_MAX_PAGES:
        raise ActionFailure("invalid_input", f"max_pages is 1 to {PDF_MAX_PAGES}")
    allow_empty = data.get("allow_empty", False)
    if not isinstance(allow_empty, bool):
        raise ActionFailure("invalid_input", "allow_empty is true or false")
    # The toolkit bounds the call by its deadline; the thread keeps the loop free.
    return await asyncio.to_thread(_pdf_pages, raw, max_pages, allow_empty)


# -- Word ---------------------------------------------------------------------


async def docx_fields(data: Any) -> dict[str, Any]:
    raw = _bytes(_object(data), text_ok=False)
    schema = await asyncio.to_thread(docx_template.fields, raw)
    return {"schema": schema, "names": list(schema["properties"])}


async def docx_fill(data: Any, call: dict[str, Any], artifacts: Uploader | None) -> dict[str, Any]:
    """The filled document as an artifact bound to the execution."""
    data = _object(data)
    if artifacts is None:
        raise ActionFailure("permanent", "no artifact channel to Flow is configured")
    execution = str(call.get("execution_id") or "")
    if not execution:
        raise ActionFailure("invalid_input", "filling a template needs the call's execution id")
    language = data.get("language", docx_template.LANGUAGES[0])
    if language not in docx_template.LANGUAGES:
        raise ActionFailure("invalid_input", "unknown language")
    missing = data.get("missing", docx_template.MISSING[0])
    if missing not in docx_template.MISSING:
        raise ActionFailure("invalid_input", "missing is error, empty or mark")
    template = _bytes(data, text_ok=False)
    filled, names = await asyncio.to_thread(
        docx_template.fill, template, data.get("data"), language=language, missing=missing
    )
    try:
        ref = await artifacts.upload_artifact(filled, docx_template.MEDIA_TYPE, execution=execution)
    except httpx.HTTPError as exc:
        raise ActionFailure("retryable", f"artifact upload failed: {type(exc).__name__}") from exc
    artifact = {k: ref[k] for k in ("ref", "sha256", "size", "media_type")}
    return {"artifact": artifact, "missing": names}


async def check_sources(data: Any) -> dict[str, Any]:
    data = _object(data)
    return await asyncio.to_thread(
        cited_text.cite,
        data.get("sections"),
        data.get("passages"),
        order=data.get("order"),
        language=data.get("language", cited_text.LANGUAGES[0]),
        unsupported=data.get("unsupported", cited_text.UNSUPPORTED[0]),
    )


async def csv_export(
    data: Any,
    call: dict[str, Any],
    artifacts: Uploader | None,
    page_max_bytes: int = PAGE_MAX_BYTES,
) -> dict[str, Any]:
    """``csv_read`` with the rows as artifact pages bound to the execution."""
    if artifacts is None:
        raise ActionFailure("permanent", "no artifact channel to Flow is configured")
    execution = str(call.get("execution_id") or "")
    if not execution:
        raise ActionFailure("invalid_input", "an export needs the call's execution id")
    if not _object(data).get("header", True):
        raise ActionFailure("invalid_input", "an export needs a header row (rows are objects)")
    table = csv_read({k: v for k, v in data.items() if k != "export"})
    writer = PageWriter(artifacts, execution, page_max_bytes)
    try:
        for row in table["rows"]:
            await writer.add(row)
        pages = await writer.close()
    except ValueError as exc:
        raise ActionFailure("invalid_input", str(exc)) from exc
    except httpx.HTTPError as exc:
        raise ActionFailure("retryable", f"artifact upload failed: {type(exc).__name__}") from exc
    return {"columns": table["columns"], "pages": pages, "row_count": writer.rows}


class _Channel(Uploader, Fetcher, Protocol):
    """The Flow client: uploads export pages, fetches input artifacts."""


async def _inline(data: Any, fetcher: Fetcher | None) -> Any:
    """``artifact`` fetched and put in as ``content`` (ADR 0096)."""
    if not isinstance(data, dict) or "artifact" not in data:
        return data
    if "content" in data or "text" in data:
        raise ActionFailure("invalid_input", "give artifact, content or text, not two")
    raw, _ = await fetch_input(fetcher, data["artifact"], CONTENT_MAX_BYTES)
    rest = {k: v for k, v in data.items() if k != "artifact"}
    return {**rest, "content": base64.b64encode(raw).decode("ascii")}


def create_app(
    artifacts: _Channel | None = None, page_max_bytes: int = PAGE_MAX_BYTES
) -> Starlette:
    """``artifacts``: the Flow client that uploads export pages and fetches
    input artifacts (AR-62)."""

    async def run_csv_read(data: Any, call: dict[str, Any]) -> Any:
        data = await _inline(data, artifacts)
        if isinstance(data, dict) and data.get("export") is True:
            return await csv_export(data, call, artifacts, page_max_bytes)
        if isinstance(data, dict) and data.get("export") not in (None, False):
            raise ActionFailure("invalid_input", "export is true or false")
        return csv_read(
            {k: v for k, v in data.items() if k != "export"} if isinstance(data, dict) else data
        )

    async def run_csv_write(data: Any, _call: dict[str, Any]) -> Any:
        return csv_write(data)

    async def run_xml_read(data: Any, _call: dict[str, Any]) -> Any:
        return xml_read(await _inline(data, artifacts))

    async def run_xlsx_read(data: Any, _call: dict[str, Any]) -> Any:
        return xlsx_read(await _inline(data, artifacts))

    async def run_pdf_text(data: Any, _call: dict[str, Any]) -> Any:
        return await pdf_text(await _inline(data, artifacts))

    async def run_docx_fields(data: Any, _call: dict[str, Any]) -> Any:
        return await docx_fields(await _inline(data, artifacts))

    async def run_docx_fill(data: Any, call: dict[str, Any]) -> Any:
        return await docx_fill(await _inline(data, artifacts), call, artifacts)

    async def run_cited_text(data: Any, _call: dict[str, Any]) -> Any:
        return await check_sources(data)

    return provider_app(
        MANIFEST,
        actions={
            "csv_read": run_csv_read,
            "csv_write": run_csv_write,
            "xml_read": run_xml_read,
            "xlsx_read": run_xlsx_read,
            "pdf_text": run_pdf_text,
            "docx_fields": run_docx_fields,
            "docx_fill": run_docx_fill,
            "cited_text": run_cited_text,
        },
    )


def main() -> None:  # pragma: no cover - process entry point
    port = int(os.environ.get("FLOW_DOCS_PORT", "8080"))
    uvicorn.run(
        create_app(),
        host="127.0.0.1",
        port=port,
        log_level="warning",
        timeout_keep_alive=KEEP_ALIVE_SECONDS,
    )


if __name__ == "__main__":  # pragma: no cover
    main()
