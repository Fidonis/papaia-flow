"""Shipped provider ``docs`` (AR-51; A1, A7): readers with limits, no formula
injection in CSV, hostile XML, ZIP and PDF refused."""

from __future__ import annotations

import asyncio
import base64
import io
import zipfile
from typing import Any

import httpx
import pytest

from papaia_flow_contract import limits
from papaia_flow_providers import docs
from papaia_flow_sdk import ActionFailure
from papaia_flow_sdk.conformance import Target, run_suite


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode()


def test_csv_read_with_header_and_semicolon() -> None:
    text = "name;amount\r\nA;1\r\nB;2\r\n"
    out = docs.csv_read({"content": _b64(("﻿" + text).encode()), "delimiter": ";"})
    assert out == {
        "columns": ["name", "amount"],
        "rows": [{"name": "A", "amount": "1"}, {"name": "B", "amount": "2"}],
        "row_count": 2,
    }
    plain = docs.csv_read({"text": "a,b\n1,2\n", "header": False})
    assert plain["rows"] == [["a", "b"], ["1", "2"]]


@pytest.mark.parametrize(
    ("text", "header", "rows"),
    [
        # A German export: ``;`` between cells, a decimal comma inside them.
        (
            "Betrag;Datum\r\n1,50;2026-01-01\r\n2,75;2026-01-02\r\n",
            True,
            [{"Betrag": "1,50", "Datum": "2026-01-01"}, {"Betrag": "2,75", "Datum": "2026-01-02"}],
        ),
        ("1,50;2,75\r\n3,10;4,20\r\n", False, [["1,50", "2,75"], ["3,10", "4,20"]]),
        (
            "name,amount\nA,1\nB,2\n",
            True,
            [{"name": "A", "amount": "1"}, {"name": "B", "amount": "2"}],
        ),
        ('name,note\nA,"x; y"\n', True, [{"name": "A", "note": "x; y"}]),
        ("a\tb\n1\t2\n", True, [{"a": "1", "b": "2"}]),
        ("a|b\n1|2\n", True, [{"a": "1", "b": "2"}]),
        # One column, or no steady split: read with ``,`` as before.
        ("name\nA\nB\n", True, [{"name": "A"}, {"name": "B"}]),
        ("", True, []),
    ],
)
def test_csv_read_detects_the_delimiter_when_none_is_given(
    text: str, header: bool, rows: list[Any]
) -> None:
    assert docs.csv_read({"text": text, "header": header})["rows"] == rows


def test_csv_read_detection_prefers_semicolon_which_a_given_delimiter_overrides() -> None:
    # The documented limit: ``;`` is tried first, so a comma file with the
    # same number of ``;`` in every row is split at ``;``.
    text = "A,x;y\nB,u;v\n"
    assert docs.csv_read({"text": text, "header": False})["rows"] == [["A,x", "y"], ["B,u", "v"]]
    given = docs.csv_read({"text": text, "header": False, "delimiter": ","})
    assert given["rows"] == [["A", "x;y"], ["B", "u;v"]]
    # A header without ``;`` breaks the steady split, and ``,`` is found.
    headed = docs.csv_read({"text": "name,note\n" + text})
    assert headed["rows"][0] == {"name": "A", "note": "x;y"}


def test_csv_read_takes_a_given_delimiter_as_given() -> None:
    text = "a;b\n1;2\n"
    assert docs.csv_read({"text": text, "delimiter": ","})["rows"] == [{"a;b": "1;2"}]
    sniffed = docs.csv_read({"content": _b64(text.encode()), "header": False})
    assert sniffed["rows"] == [["a", "b"], ["1", "2"]]


def test_csv_read_errors() -> None:
    with pytest.raises(ActionFailure, match="not utf-8"):
        docs.csv_read({"content": _b64(b"\xff\xfe"), "encoding": "utf-8"})
    with pytest.raises(ActionFailure, match="not base64"):
        docs.csv_read({"content": "@@@"})
    with pytest.raises(ActionFailure, match="one character"):
        docs.csv_read({"text": "a", "delimiter": ";;"})
    with pytest.raises(ActionFailure, match="not both"):
        docs.csv_read({"text": "a", "content": _b64(b"a")})
    with pytest.raises(ActionFailure, match="unknown encoding"):
        docs.csv_read({"content": _b64(b"a"), "encoding": "utf-16"})
    euro = {"content": _b64("€".encode("cp1252")), "header": False, "encoding": "cp1252"}
    assert docs.csv_read(euro)["rows"] == [["€"]]


@pytest.mark.parametrize("cell", ['=HYPERLINK("x")', "+1", "-2+3", "@SUM(A1)", "\tx"])
def test_csv_write_neutralises_formulas(cell: str) -> None:
    out = docs.csv_write({"rows": [{"v": cell}]})
    assert out["text"].splitlines()[1].strip('"').startswith("'")


def test_csv_write_rows_and_columns() -> None:
    out = docs.csv_write({"rows": [{"a": 1, "b": "x,y"}, {"a": 2}], "delimiter": ","})
    assert out["text"] == 'a,b\r\n1,"x,y"\r\n2,\r\n'
    lists = docs.csv_write({"rows": [[1, 2]], "columns": ["x", "y"], "delimiter": ";"})
    assert lists["text"] == "x;y\r\n1;2\r\n"
    with pytest.raises(ActionFailure, match="all objects"):
        docs.csv_write({"rows": [{"a": 1}, [1]]})


def test_csv_write_marks_utf8_for_excel_and_keeps_plain_utf8_by_default() -> None:
    rows = [{"Name": "Müller", "Ort": "Straßkirchen"}]
    plain = docs.csv_write({"rows": rows, "delimiter": ";"})
    assert plain["text"] == "Name;Ort\r\nMüller;Straßkirchen\r\n"
    assert "content_base64" not in plain
    marked = docs.csv_write({"rows": rows, "delimiter": ";", "encoding": "utf-8-sig"})
    # Written as UTF-8 by files/write_file or artifact.put, the text starts with the mark.
    assert marked["text"].encode("utf-8") == b"\xef\xbb\xbf" + plain["text"].encode("utf-8")
    assert docs.csv_read({"text": marked["text"], "delimiter": ";"})["rows"] == rows
    as_file = _b64(marked["text"].encode("utf-8"))
    assert docs.csv_read({"content": as_file, "delimiter": ";"})["rows"] == rows


@pytest.mark.parametrize("encoding", ["cp1252", "latin-1"])
def test_csv_write_gives_bytes_for_single_byte_encodings(encoding: str) -> None:
    out = docs.csv_write(
        {"rows": [["Müller", "5 €" if encoding == "cp1252" else "5"]], "encoding": encoding}
    )
    assert "text" not in out
    raw = base64.b64decode(out["content_base64"])
    assert raw.decode(encoding).startswith("Müller,")
    back = docs.csv_read({"content": out["content_base64"], "header": False, "encoding": encoding})
    assert back["rows"][0][0] == "Müller"


def test_csv_write_refuses_what_the_encoding_cannot_hold() -> None:
    with pytest.raises(ActionFailure, match="cannot hold"):
        docs.csv_write({"rows": [["5 €"]], "encoding": "latin-1"})
    with pytest.raises(ActionFailure, match="unknown encoding"):
        docs.csv_write({"rows": [["a"]], "encoding": "utf-16"})


def test_xml_read_and_hostile_xml() -> None:
    out = docs.xml_read({"text": '<order id="7"><item>a</item><item>b</item></order>'})
    assert out == {"root": "order", "value": {"@id": "7", "item": ["a", "b"]}}
    bomb = '<!DOCTYPE x [<!ENTITY a "a"><!ENTITY b "&a;&a;">]><x>&b;</x>'
    with pytest.raises(ActionFailure, match="document type"):
        docs.xml_read({"text": bomb})


def _xlsx(
    cells: str, *, shared: list[str] | None = None, extra: dict[str, bytes] | None = None
) -> bytes:
    main = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    pkg = "http://schemas.openxmlformats.org/package/2006/relationships"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(
            "xl/workbook.xml",
            f'<workbook xmlns="{main}" xmlns:r="{rel}"><sheets>'
            f'<sheet name="Daten" sheetId="1" r:id="rId1"/></sheets></workbook>',
        )
        z.writestr(
            "xl/_rels/workbook.xml.rels",
            f'<Relationships xmlns="{pkg}"><Relationship Id="rId1" '
            f'Target="worksheets/sheet1.xml" Type="x"/></Relationships>',
        )
        if shared is not None:
            items = "".join(f"<si><t>{s}</t></si>" for s in shared)
            z.writestr("xl/sharedStrings.xml", f'<sst xmlns="{main}">{items}</sst>')
        z.writestr(
            "xl/worksheets/sheet1.xml",
            f'<worksheet xmlns="{main}"><sheetData>{cells}</sheetData></worksheet>',
        )
        for name, raw in (extra or {}).items():
            z.writestr(name, raw)
    return buf.getvalue()


def test_xlsx_read() -> None:
    cells = (
        '<row r="1"><c r="A1" t="s"><v>0</v></c><c r="C1" t="s"><v>1</v></c></row>'
        '<row r="2"><c r="A2"><v>42</v></c><c r="B2"><v>1.5</v></c>'
        '<c r="C2" t="b"><v>1</v></c></row>'
        '<row r="3"><c r="A3" t="inlineStr"><is><t>inline</t></is></c></row>'
    )
    out = docs.xlsx_read({"content": _b64(_xlsx(cells, shared=["Nr", "Ok"]))})
    assert out["sheets"] == ["Daten"]
    assert out["rows"] == [{"Nr": 42, "Ok": True}, {"Nr": "inline", "Ok": None}]
    raw = docs.xlsx_read({"content": _b64(_xlsx(cells, shared=["Nr", "Ok"])), "header": False})
    assert raw["rows"][1] == [42, 1.5, True]
    with pytest.raises(ActionFailure, match="no sheet"):
        docs.xlsx_read({"content": _b64(_xlsx(cells, shared=["a", "b"])), "sheet": "X"})


def test_xlsx_zip_bomb_is_refused() -> None:
    bomb = _xlsx("", extra={"xl/media/pad.bin": b"\0" * (5 * 1024 * 1024)})
    with pytest.raises(ActionFailure, match="compression ratio"):
        docs.xlsx_read({"content": _b64(bomb)})
    with pytest.raises(ActionFailure, match="not an .xlsx"):
        docs.xlsx_read({"content": _b64(b"PK-not-a-zip")})


def _pdf(text: str) -> bytes:
    """A minimal one-page PDF with ``text`` in Helvetica (built by hand)."""
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode()
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")
    offsets = []
    for n, body in enumerate(objects, 1):
        offsets.append(out.tell())
        out.write(f"{n} 0 obj\n".encode() + body + b"\nendobj\n")
    xref = out.tell()
    out.write(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode())
    for off in offsets:
        out.write(f"{off:010d} 00000 n \n".encode())
    out.write(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    )
    return out.getvalue()


def test_pdf_text() -> None:
    out = asyncio.run(docs.pdf_text({"content": _b64(_pdf("Rechnung 4711"))}))
    assert out["page_count"] == 1
    assert "Rechnung 4711" in out["pages"][0]
    assert out["truncated"] is False


def test_pdf_errors() -> None:
    with pytest.raises(ActionFailure, match="not a PDF"):
        asyncio.run(docs.pdf_text({"content": _b64(b"hello")}))
    with pytest.raises(ActionFailure, match="not readable"):
        asyncio.run(docs.pdf_text({"content": _b64(b"%PDF-1.4\ngarbage")}))
    with pytest.raises(ActionFailure, match="max_pages"):
        asyncio.run(docs.pdf_text({"content": _b64(_pdf("x")), "max_pages": 0}))


def test_a_pdf_without_a_text_layer_fails_unless_empty_text_is_allowed() -> None:
    # A scan: pages without text. The step says so instead of handing empty
    # text to the next step.
    scan = _b64(_pdf(""))
    with pytest.raises(ActionFailure, match="no_text_layer") as caught:
        asyncio.run(docs.pdf_text({"content": scan}))
    assert caught.value.error_class == "invalid_input"
    out = asyncio.run(docs.pdf_text({"content": scan, "allow_empty": True}))
    assert out == {"pages": [""], "page_count": 1, "truncated": False}
    with pytest.raises(ActionFailure, match="allow_empty"):
        asyncio.run(docs.pdf_text({"content": scan, "allow_empty": "yes"}))


def test_an_encrypted_pdf_is_not_read() -> None:
    from pypdf import PdfReader, PdfWriter  # noqa: PLC0415 - only this test builds one

    writer = PdfWriter()
    writer.append(PdfReader(io.BytesIO(_pdf("geheim"))))
    writer.encrypt("pw", algorithm="RC4-128")
    out = io.BytesIO()
    writer.write(out)
    with pytest.raises(ActionFailure, match="encrypted"):
        asyncio.run(docs.pdf_text({"content": _b64(out.getvalue())}))


def test_size_limit() -> None:
    # A reader takes what a step can hand over as an artifact, no less.
    assert docs.CONTENT_MAX_BYTES == limits.ARTIFACT_MAX_BYTES
    big = _b64(b"a" * (docs.CONTENT_MAX_BYTES + 1))
    with pytest.raises(ActionFailure, match=r"larger than the 25\.0 MiB"):
        docs.csv_read({"content": big})
    with pytest.raises(ActionFailure, match=r"larger than the 25\.0 MiB"):
        docs.csv_read({"text": "a" * (docs.CONTENT_MAX_BYTES + 1)})


@pytest.mark.parametrize(
    ("action", "data", "invalid"),
    [
        ("csv_read", {"text": "a,b\n{n},2\n"}, {"text": 5}),
        ("csv_write", {"rows": [{"a": "{n}"}]}, {"rows": "x"}),
        ("xml_read", {"text": "<a>{n}</a>"}, {"text": "<a"}),
        ("pdf_text", {"content": _b64(_pdf("p"))}, {"content": "!"}),
    ],
)
def test_docs_passes_core(action: str, data: dict[str, Any], invalid: dict[str, Any]) -> None:
    target = Target(action=action, input=data, invalid_input=invalid)

    async def go() -> Any:
        transport = httpx.ASGITransport(app=docs.create_app())
        async with httpx.AsyncClient(transport=transport, base_url="http://provider") as http:
            return await run_suite(http, target, ["core"])

    report = asyncio.run(go())
    assert report.passed, [r for r in report.results if not r.passed]
