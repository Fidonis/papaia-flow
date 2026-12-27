"""Word documents from templates (ADR 0216): placeholders, sections, hostile
files, and everything the template does not name staying byte for byte."""

from __future__ import annotations

import asyncio
import base64
import io
import re
import zipfile
from typing import Any

import httpx
import pytest

from papaia_flow_providers import docs, docx_template
from papaia_flow_providers.docx_template import fields, fill
from papaia_flow_sdk import ActionFailure

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
W14 = "http://schemas.microsoft.com/office/word/2010/wordml"
MC = "http://schemas.openxmlformats.org/markup-compatibility/2006"
RELS = "http://schemas.openxmlformats.org/package/2006/relationships"
KIND = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
TYPES = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    '<Default Extension="rels" '
    'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
    '<Default Extension="xml" ContentType="application/xml"/>'
    '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-'
    'officedocument.wordprocessingml.{kind}.main+xml"/></Types>'
)


def p(*runs: str, props: str = "") -> str:
    """A paragraph; every argument is one run."""
    inner = "".join(f"<w:r><w:t>{r}</w:t></w:r>" for r in runs)
    return f"<w:p>{props}{inner}</w:p>"


def tr(*cells: str) -> str:
    return "<w:tr>" + "".join(f"<w:tc>{c}</w:tc>" for c in cells) + "</w:tr>"


def tbl(*rows: str) -> str:
    return "<w:tbl><w:tblPr/>" + "".join(rows) + "</w:tbl>"


def document(*blocks: str) -> str:
    # mc:Ignorable names prefixes nothing else uses: losing one breaks the file.
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\r\n'
        f'<w:document xmlns:w="{W}" xmlns:w14="{W14}" xmlns:mc="{MC}" mc:Ignorable="w14">'
        f"<w:body>{''.join(blocks)}<w:sectPr/></w:body></w:document>"
    )


def docx(
    *blocks: str,
    parts: dict[str, str | bytes] | None = None,
    links: str = "",
    kind: str = "document",
) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", TYPES.replace("{kind}", kind))
        archive.writestr("word/document.xml", document(*blocks))
        archive.writestr(
            "word/_rels/document.xml.rels", f'<Relationships xmlns="{RELS}">{links}</Relationships>'
        )
        for name, content in (parts or {}).items():
            archive.writestr(name, content)
    return out.getvalue()


def xml(filled: bytes, part: str = "word/document.xml") -> str:
    with zipfile.ZipFile(io.BytesIO(filled)) as archive:
        assert archive.testzip() is None
        return archive.read(part).decode("utf-8")


def paragraphs(filled: bytes, part: str = "word/document.xml") -> list[str]:
    """The text of every paragraph, line breaks as ``/``."""
    found = []
    for paragraph in re.findall(r"<w:p>.*?</w:p>", xml(filled, part), re.DOTALL):
        text = re.sub(r"<w:br/>", "/", paragraph)
        found.append(re.sub(r"<[^>]+>", "", text))
    return found


def filled(*blocks: str, data: dict[str, Any], **options: Any) -> list[str]:
    return paragraphs(fill(docx(*blocks), data, **options)[0])


# ── values ───────────────────────────────────────────────────────────────────


def test_a_placeholder_split_over_runs_is_filled_and_keeps_the_first_format() -> None:
    bold = "<w:r><w:rPr><w:b/></w:rPr><w:t>{{kun</w:t></w:r><w:proofErr/>"
    rest = "<w:r><w:t>de.na</w:t></w:r><w:r><w:t>me}} gern</w:t></w:r>"
    out = fill(docx(f"<w:p>{bold}{rest}</w:p>"), {"kunde": {"name": "Muster"}})[0]
    assert paragraphs(out) == ["Muster gern"]
    assert '<w:rPr><w:b/></w:rPr><w:t xml:space="preserve">Muster</w:t>' in xml(out)


def test_everything_without_a_placeholder_stays_byte_for_byte() -> None:
    odd = '<w:p w14:paraId="0A0B0C0D"  ><w:r ><w:t>a  &#228; &gt; b</w:t></w:r ></w:p >'
    template = docx(odd, p("{{x}}"), parts={"word/styles.xml": "<styles  />"})
    out = fill(template, {"x": "1"})[0]
    assert odd in xml(out)
    assert 'mc:Ignorable="w14"' in xml(out)
    assert xml(out, "word/styles.xml") == "<styles  />"
    undone = xml(out).replace('<w:t xml:space="preserve">1</w:t>', "<w:t>{{x}}</w:t>")
    assert undone == xml(template)


def test_the_same_input_gives_the_same_file() -> None:
    template = docx(p("{{x}}"))
    assert fill(template, {"x": "1"}) == fill(template, {"x": "1"})


def test_a_value_is_text_and_nothing_else() -> None:
    evil = '</w:t></w:r><w:fldSimple w:instr="INCLUDETEXT x"/> {{secret}} & \x07"'
    out = fill(docx(p("a {{x}}")), {"x": evil, "secret": "leaked"})[0]
    assert "<w:fldSimple" not in xml(out) and "leaked" not in xml(out)
    assert "{{secret}}" in xml(out) and "\x07" not in xml(out)


def test_line_breaks_and_paragraphs_of_a_text() -> None:
    text = "Erste Zeile\nzweite Zeile\n\nNeuer Absatz"
    assert filled(p("{{t}}"), data={"t": text}) == ["Erste Zeile/zweite Zeile", "Neuer Absatz"]
    # Inside a sentence there is only one paragraph to stand in.
    assert filled(p("x {{t}}"), data={"t": "a\n\nb"}) == ["x a//b"]


def test_every_paragraph_of_a_text_keeps_the_style() -> None:
    style = '<w:pPr><w:pStyle w:val="Zitat"/></w:pPr>'
    out = xml(fill(docx(p("{{t}}", props=style)), {"t": "a\n\nb\n\nc"})[0])
    assert out.count('<w:pStyle w:val="Zitat"/>') == 3


@pytest.mark.parametrize(
    ("placeholder", "value", "language", "shown"),
    [
        ("{{v|money}}", 1234.5, "de", "1.234,50"),
        ("{{v|money}}", "1234.565", "de", "1.234,57"),
        ("{{v|money}}", -0.5, "en", "-0.50"),
        ("{{v|number}}", 1234.5, "de", "1.234,5"),
        ("{{v|number}}", 1234567, "en", "1,234,567"),
        ("{{v|date}}", "2026-12-24", "de", "24.12.2026"),
        ("{{v|date}}", "2026-12-04T09:15:00Z", "en", "4 December 2026"),
        ("{{ v }}", 2026, "de", "2026"),
        ("{{v}}", 3.0, "de", "3"),
        ("{{v}}", 0, "de", "0"),
    ],
)
def test_formats(placeholder: str, value: Any, language: str, shown: str) -> None:
    assert filled(p(placeholder), data={"v": value}, language=language) == [shown]


@pytest.mark.parametrize(
    ("placeholder", "value", "message"),
    [
        ("{{v|money}}", "viel", "v is no number"),
        ("{{v|money}}", True, "v is no number"),
        ("{{v|date}}", "morgen", "v is no date"),
        ("{{v|upper}}", "x", "unknown format"),
        ("{{v}}", True, "true or false"),
        ("{{v}}", [1], "is a list"),
        ("{{v}}", {"a": 1}, "is an object"),
        ("{{v w}}", "x", "not understood"),
        ("{{v", "x", "not closed"),
    ],
)
def test_what_cannot_be_written_is_refused(placeholder: str, value: Any, message: str) -> None:
    with pytest.raises(ActionFailure, match=message):
        fill(docx(p(placeholder)), {"v": value})


def test_missing_values_are_named_together_or_marked() -> None:
    template = docx(p("{{a}} {{b.c}}"), p("{{a}} {{d}}"))
    with pytest.raises(ActionFailure, match=r"no value for a, b\.c$"):
        fill(template, {"d": "da", "a": None, "b": {}})
    out, names = fill(template, {"d": "da"}, missing="empty")
    assert paragraphs(out) == [" ", " da"] and names == ["a", "b.c"]
    out, _ = fill(template, {"d": "da"}, missing="mark")
    assert paragraphs(out) == ["[a: fehlt] [b.c: fehlt]", "[a: fehlt] da"]


# ── sections ─────────────────────────────────────────────────────────────────

ITEMS = {"items": [{"n": "A", "p": 1}, {"n": "B", "p": 2.5}], "unit": "EUR"}


def test_a_table_row_is_repeated_for_every_entry() -> None:
    table = tbl(
        tr(p("Nr"), p("Name"), p("Preis")),
        tr(p("{{#items}}{{@number}}"), p("{{n}}"), p("{{p|money}} {{unit}}{{/items}}")),
        tr(p("Ende"), p(""), p("")),
    )
    out = fill(docx(table), ITEMS)[0]
    assert paragraphs(out) == [
        "Nr", "Name", "Preis", "1", "A", "1,00 EUR", "2", "B", "2,50 EUR", "Ende", "", "",
    ]  # fmt: skip
    assert "{{" not in xml(out) and xml(out).count("<w:tr>") == 4
    assert xml(fill(docx(table), {"items": []})[0]).count("<w:tr>") == 2


def test_a_marker_that_shares_its_element_with_plain_text_goes() -> None:
    table = tbl(tr(p("{{#items}}fest"), p("x{{/items}}")))
    assert filled(table, data=ITEMS) == ["fest", "x", "fest", "x"]


def test_several_rows_are_repeated_and_rows_with_only_a_marker_go() -> None:
    table = tbl(
        tr(p("{{#items}}"), p("")),
        tr(p("{{n}}"), p("a")),
        tr(p(""), p("")),
        tr(p(""), p("{{/items}}")),
    )
    # The empty row in between belongs to the layout and stays.
    assert filled(table, data=ITEMS) == ["A", "a", "", "", "B", "a", "", ""]


def test_a_table_of_one_column_repeats_its_row() -> None:
    assert filled(tbl(tr(p("{{#items}}{{n}}{{/items}}"))), data=ITEMS) == ["A", "B"]


def test_a_section_inside_one_cell_stays_in_the_cell() -> None:
    table = tbl(tr(p("{{#items}}") + p("{{n}}") + p("{{/items}}"), p("daneben")))
    out = fill(docx(table), ITEMS)[0]
    assert paragraphs(out) == ["A", "B", "daneben"] and xml(out).count("<w:tr>") == 1


def test_paragraphs_and_tables_are_repeated_with_nested_sections() -> None:
    blocks = [
        p("{{#chapters}}"),
        p("{{@number}} {{title}}"),
        tbl(tr(p("{{#rows}}{{.}}"), p("{{title}}{{/rows}}"))),
        p("{{/chapters}}"),
        p("Schluss"),
    ]
    data = {"chapters": [{"title": "Eins", "rows": ["x", "y"]}, {"title": "Zwei", "rows": []}]}
    # {{title}} is found outside of the entry of rows.
    assert filled(*blocks, data=data) == ["1 Eins", "x", "Eins", "y", "Eins", "2 Zwei", "Schluss"]


@pytest.mark.parametrize(
    ("value", "shown"),
    [(True, ["ja"]), ("text", ["ja"]), (False, ["nein"]), (None, ["nein"]), ("", ["nein"])],
)
def test_a_condition_shows_one_or_the_other(value: Any, shown: list[str]) -> None:
    blocks = [p("{{#v}}"), p("ja"), p("{{/v}}"), p("{{^v}}"), p("nein"), p("{{/v}}")]
    assert filled(*blocks, data={"v": value}) == shown
    assert filled(p("{{#v}}ja{{/v}}{{^v}}nein{{/v}}"), data={"v": value}) == shown


def test_words_inside_a_paragraph_keep_their_format_and_lists_are_joined() -> None:
    bold = "<w:r><w:rPr><w:b/></w:rPr><w:t>fett {{n}}</w:t></w:r>"
    block = f"<w:p><w:r><w:t>{{{{#v}}}}</w:t></w:r>{bold}<w:r><w:t>{{{{/v}}}}.</w:t></w:r></w:p>"
    out = fill(docx(block), {"v": True, "n": "7"})[0]
    assert paragraphs(out) == ["fett 7."] and "<w:b/>" in xml(out)
    assert filled(p("Teile: {{#t}}{{.}}; {{/t}}"), data={"t": ["a", "b"]}) == ["Teile: a; b; "]


@pytest.mark.parametrize(
    "blocks",
    [
        [p("{{#a}}"), p("x")],
        [p("x"), p("{{/a}}")],
        [p("{{#a}}"), p("{{#b}}"), p("{{/a}}"), p("{{/b}}")],
        [p("vor {{#a}} x"), p("{{/a}}")],
        [tbl(tr(p("{{#a}}"), p("x")))],
        [p("{{#a}}"), tbl(tr(p("{{/a}}"), p("")))],
    ],
)
def test_a_section_that_does_not_close_is_refused_by_both(blocks: list[str]) -> None:
    for shown in (True, False):
        with pytest.raises(ActionFailure, match="clos"):
            fill(docx(*blocks), {"a": shown, "b": shown})
    with pytest.raises(ActionFailure, match="clos"):
        fields(docx(*blocks))


def test_repeated_paragraphs_do_not_repeat_their_ids() -> None:
    marked = '<w:p w14:paraId="0A0B0C0D" w14:textId="77777777"><w:r><w:t>{{.}}</w:t></w:r></w:p>'
    out = xml(fill(docx(p("{{#v}}"), marked, p("{{/v}}")), {"v": ["a", "b", "c"]})[0])
    assert out.count("0A0B0C0D") == 1


# ── other parts, text boxes, templates ───────────────────────────────────────


def test_headers_text_boxes_and_content_controls_are_filled() -> None:
    box = (
        "<w:p><w:r><w:t>Text {{a}}</w:t></w:r><w:r>"
        '<mc:AlternateContent><mc:Choice Requires="w14">'
        f"<w:txbxContent>{p('Kasten {{b}}')}{p('{{a}}')}</w:txbxContent>"
        "</mc:Choice></mc:AlternateContent></w:r></w:p>"
    )
    control = f"<w:sdt><w:sdtPr/><w:sdtContent>{p('{{b}}')}</w:sdtContent></w:sdt>"
    header = f'<w:hdr xmlns:w="{W}">{p("Kopf {{a}}")}</w:hdr>'
    out = fill(docx(box, control, parts={"word/header2.xml": header}), {"a": "1", "b": "2"})[0]
    text = re.sub(r"<[^>]+>", "|", xml(out))
    assert re.findall(r"[^|\s][^|]*", text) == ["Text 1", "Kasten 2", "1", "2"]
    assert paragraphs(out, "word/header2.xml") == ["Kopf 1"]


def test_a_template_file_becomes_a_document() -> None:
    out = fill(docx(p("{{x}}"), kind="template"), {"x": "1"})[0]
    types = xml(out, "[Content_Types].xml")
    assert "document.main+xml" in types and "template.main+xml" not in types


def test_the_path_of_the_attached_template_does_not_leave_the_house() -> None:
    link = (
        f'<Relationship Id="r1" Type="{KIND}/attachedTemplate" '
        'Target="file:///C:/Users/anna/Vorlage.dotx" TargetMode="External"/>'
    )
    out = fill(docx(p("{{x}}"), links=link), {"x": "1"})[0]
    rels = xml(out, "word/_rels/document.xml.rels")
    assert "anna" not in rels and 'Target="Normal.dotm"' in rels and 'Id="r1"' in rels


# ── hostile files ────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("template", "message"),
    [
        (b"no zip", "not a Word document"),
        (docx(p("{{x}}"), parts={"word/vbaProject.bin": b"x"}), "macros"),
        (docx(p("{{x}}"), kind="document.macroEnabled"), "macros"),
        (
            docx(
                p("{{x}}"),
                links=f'<Relationship Id="r" Type="{KIND}/image" Target="http://h/x.png" '
                'TargetMode="External"/>',
            ),
            "from outside",
        ),
        (
            docx(
                p("{{x}}"),
                links=f'<Relationship Id="r" Type="{KIND}/oleObject" Target="e.bin"/>',
            ),
            "embeds a program",
        ),
        (docx(p("{{x}}"), parts={"word/media/a.bin": b"0" * (3 * 1024 * 1024)}), "ratio"),
        (
            docx(p("{{x}}"), parts={"word/header1.xml": '<!DOCTYPE a [<!ENTITY b "c">]><a/>'}),
            "type",
        ),
        (docx(p("ohne")), "no placeholder"),
    ],
)
def test_hostile_or_useless_templates_are_refused(template: bytes, message: str) -> None:
    for call in (lambda: fill(template, {"x": "1"}), lambda: fields(template)):
        with pytest.raises(ActionFailure, match=message):
            call()


def test_a_link_a_reader_clicks_is_allowed() -> None:
    link = (
        f'<Relationship Id="r" Type="{KIND}/hyperlink" Target="https://a.example" '
        'TargetMode="External"/>'
    )
    assert paragraphs(fill(docx(p("{{x}}"), links=link), {"x": "1"})[0]) == ["1"]


def test_repetitions_and_size_are_limited(monkeypatch: pytest.MonkeyPatch) -> None:
    template = docx(p("{{#a}}"), p("{{#a}}"), p("x"), p("{{/a}}"), p("{{/a}}"))
    monkeypatch.setattr(docx_template, "REPEATS_MAX", 50)
    with pytest.raises(ActionFailure, match="repetitions"):
        fill(template, {"a": [{}] * 10})
    monkeypatch.setattr(docx_template, "RESULT_PART_MAX", 1000)
    with pytest.raises(ActionFailure, match="too large"):
        fill(docx(p("{{#a}}"), p("{{.}}"), p("{{/a}}")), {"a": ["x" * 400] * 5})


# ── the fields of a template ─────────────────────────────────────────────────


def test_fields_describe_the_data_a_template_takes() -> None:
    template = docx(
        p("{{kunde.name}} {{kunde.ort}} am {{datum|date}}"),
        tbl(tr(p("{{#pos}}{{@number}}"), p("{{text}}"), p("{{preis|money}}{{/pos}}"))),
        p("{{#hinweise}}{{.}} {{/hinweise}}"),
        p("{{#eilig}}"), p("Eilt!"), p("{{/eilig}}"),
    )  # fmt: skip
    schema = fields(template)
    assert schema == {
        "type": "object",
        "properties": {
            "kunde": {
                "type": "object",
                "properties": {"name": {"type": "string"}, "ort": {"type": "string"}},
                "required": ["name", "ort"],
            },
            "datum": {"type": "string", "format": "date"},
            "pos": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {"text": {"type": "string"}, "preis": {"type": "number"}},
                    "required": ["text", "preis"],
                },
            },
            "hinweise": {"type": "array", "items": {"type": "string"}},
            "eilig": {"type": "boolean"},
        },
        "required": ["kunde", "datum"],
    }


# ── as actions ───────────────────────────────────────────────────────────────


class _Flow:
    def __init__(self) -> None:
        self.uploads: list[tuple[bytes, str, str | None]] = []

    async def upload_artifact(
        self, data: bytes, media_type: str, *, subscription: str | None = None,
        execution: str | None = None,
    ) -> dict[str, Any]:  # fmt: skip
        self.uploads.append((data, media_type, execution))
        return {"ref": "art_" + "c" * 32, "sha256": "sha256:x", "size": len(data),
                "media_type": media_type, "expires_at": "later"}  # fmt: skip

    async def fetch_artifact(self, ref: str, token: str) -> tuple[bytes, str]:
        raise AssertionError("not asked for")


def _call(action: str, data: dict[str, Any], flow: _Flow | None) -> dict[str, Any]:
    body = {"idempotency_key": "k", "execution_id": "7:fill:1",
            "deadline": "2099-01-01T00:00:00+00:00", "input": data}  # fmt: skip

    async def go() -> dict[str, Any]:
        transport = httpx.ASGITransport(app=docs.create_app(flow))
        async with httpx.AsyncClient(transport=transport, base_url="http://p") as http:
            answer = await http.post(
                f"/v1/actions/{action}", json=body, headers={"Idempotency-Key": "k"}
            )
        found: dict[str, Any] = answer.json()
        return found

    return asyncio.run(go())


def test_the_filled_document_is_an_artifact_of_the_step() -> None:
    flow = _Flow()
    content = base64.b64encode(docx(p("{{x}} {{y}}"))).decode()
    answer = _call("docx_fill", {"content": content, "data": {"x": "1"}, "missing": "empty"}, flow)
    assert answer["status"] == "succeeded", answer
    [(data, media, execution)] = flow.uploads
    assert paragraphs(data) == ["1 "] and execution == "7:fill:1"
    assert media == docx_template.MEDIA_TYPE
    assert answer["output"]["artifact"]["ref"] == "art_" + "c" * 32
    assert answer["output"]["missing"] == ["y"]


def test_fields_as_an_action_and_refusals() -> None:
    content = base64.b64encode(docx(p("{{x}}"))).decode()
    out = _call("docx_fields", {"content": content}, None)["output"]
    assert out["names"] == ["x"] and out["schema"]["required"] == ["x"]
    for data, kind in (
        ({"content": content, "data": {}}, "invalid_input"),
        ({"content": content, "data": {"x": "1"}, "language": "fr"}, "invalid_input"),
    ):
        assert _call("docx_fill", data, _Flow())["error"]["class"] == kind
    no_channel = _call("docx_fill", {"content": content, "data": {"x": "1"}}, None)
    assert no_channel["error"]["class"] == "permanent"
