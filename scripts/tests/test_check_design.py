"""The gate of the design job over the report of `pk-conform --design` (PLT-83, oberfl 3.8).

`ui/design-known.yaml` lists the design findings that only the page rebuild
(FLOW-047) removes. It has the form of `ui/a11y-known.yaml`, names only pages
of `ui/pages.yaml`, only checks of the vendored kit and only tickets of this
module; an entry that no longer matches a finding is stale and fails.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import check_design
import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
KNOWN = ROOT / "ui" / "design-known.yaml"


def _report(*findings: tuple[str, str], a11y_ok: bool = True) -> dict[str, Any]:
    pages: dict[str, list[dict[str, str]]] = {}
    for page, check in findings:
        pages.setdefault(page, []).append({"check": check, "message": "m"})
    return {
        "format": "papaia.pk-design/1",
        "status": "fail" if findings else "pass",
        "pages": [
            {"page": page, "theme": "light", "viewport": "1440x900", "findings": items}
            for page, items in pages.items()
        ]
        or [{"page": "/", "theme": "light", "viewport": "1440x900", "findings": []}],
        "a11y": {"ok": a11y_ok},
    }


ENTRY = """\
- check: target-gap
  page: /workflows
  ticket: FLOW-047
  reason: two targets of the library sit too close until the rebuild
"""


# -- ui/design-known.yaml of the repository -------------------------------------------


def test_design_known_is_well_formed() -> None:
    entries = check_design.parse_known(KNOWN.read_text(encoding="utf-8"))
    # Also plain YAML of the same shape as ui/a11y-known.yaml.
    data = yaml.safe_load(KNOWN.read_text(encoding="utf-8")) or []
    assert isinstance(data, list) and len(data) == len(entries)
    pages = check_design.page_paths(ROOT / "ui" / "pages.yaml")
    checks = check_design.kit_checks()
    for entry in entries:
        assert entry.page in pages, entry
        assert entry.check in checks, entry
        assert check_design.OWN_TICKET.fullmatch(entry.ticket), entry


def test_design_known_is_empty_after_the_page_rebuild() -> None:
    """FLOW-047 rebuilt every page; the design job passes without a known finding."""
    assert check_design.parse_known(KNOWN.read_text(encoding="utf-8")) == []


def test_kit_checks_are_read_from_the_vendored_kit() -> None:
    checks = check_design.kit_checks()
    assert {"font", "spacing-scale", "target-gap", "primary-action", "reflow"} <= checks
    assert "accessibility" not in checks
    # Kit 0.4 dropped it: running text takes the full width of the content area.
    assert "measure" not in checks


def test_design_pages_are_every_page_of_the_page_list() -> None:
    """Pages with a parameter are opened with the fixed id of the synthetic data."""
    listed = check_design.page_paths(ROOT / "ui" / "pages.yaml")
    pages = check_design.design_pages(ROOT / "ui" / "pages.yaml")
    assert len(pages) == len(listed)
    assert not [p for p in pages if "{" in p]
    for path in ("/", "/help", "/_kit/specimen", "/workflows", "/templates", "/start"):
        assert path in pages
    for path in ("/runs/7", "/tasks/approvals/1", "/tasks/runs/7", "/forms/leave-request"):
        assert path in pages
    for path in listed:
        entry = check_design.KnownEntry("font", path, "FLOW-047", "a page of the list")
        assert [p for p in pages if entry.matches("font", p)], path


def test_a_page_with_an_unknown_parameter_is_refused(tmp_path: Path) -> None:
    listed = tmp_path / "pages.yaml"
    listed.write_text("pages:\n  - module: flow\n    path: /things/{thing}\n", encoding="utf-8")
    with pytest.raises(ValueError, match="thing"):
        check_design.design_pages(listed)


# -- the parser -------------------------------------------------------------------------


def test_parse_reads_an_entry() -> None:
    (entry,) = check_design.parse_known(ENTRY)
    assert (entry.check, entry.page, entry.ticket) == ("target-gap", "/workflows", "FLOW-047")


def test_parse_accepts_an_empty_list_with_comments() -> None:
    assert check_design.parse_known("# nothing known\n\n") == []


@pytest.mark.parametrize(
    ("text", "named"),
    [
        (ENTRY.replace("  ticket", "  owner"), "unknown field owner"),
        (ENTRY.replace("  reason: the", "  page: /x\n  reason: the"), "given twice"),
        (ENTRY.replace("  ticket: FLOW-047\n", ""), "missing ticket"),
        (ENTRY.replace("FLOW-047", "flow-47"), "ticket has the wrong form"),
        (ENTRY.replace("reason: the library", "reason: [the library"), "plain value"),
        (ENTRY + ENTRY, "duplicate check and page"),
        ("  check: font\n", 'must start with "- "'),
        ("check: font\n", "expected"),
    ],
)
def test_parse_refuses_another_form(text: str, named: str) -> None:
    with pytest.raises(check_design.KnownListError, match=named):
        check_design.parse_known(text)


def test_parse_refuses_a_large_file() -> None:
    with pytest.raises(check_design.KnownListError, match="larger than"):
        check_design.parse_known("#" * (check_design.MAX_FILE + 1))


def test_only_tickets_of_this_module_count_as_own() -> None:
    for own in ("FLOW-047", "Fidonis/papaia-flow#12"):
        assert check_design.OWN_TICKET.fullmatch(own)
    for other in ("MEB-028", "Fidonis/papaia-me#3", "KIT-055"):
        assert not check_design.OWN_TICKET.fullmatch(other)


# -- the gate ---------------------------------------------------------------------------


def test_listed_findings_pass_and_unlisted_fail() -> None:
    known = check_design.parse_known(ENTRY)
    result = check_design.evaluate(_report(("/workflows", "target-gap")), known)
    assert result.ok and len(result.listed) == 1
    result = check_design.evaluate(_report(("/workflows", "font")), known)
    assert not result.ok
    assert [f.check for f in result.unlisted] == ["font"]


def test_a_stale_entry_fails() -> None:
    known = check_design.parse_known(ENTRY)
    result = check_design.evaluate(_report(), known)
    assert not result.ok
    assert result.stale == known


def test_a_placeholder_stands_for_one_path_segment() -> None:
    known = check_design.parse_known(ENTRY.replace("/workflows", "/forms/{name}"))
    assert check_design.evaluate(_report(("/forms/leave", "target-gap")), known).ok
    assert not check_design.evaluate(_report(("/forms/a/b", "target-gap")), known).ok


def test_an_accessibility_failure_fails() -> None:
    result = check_design.evaluate(_report(a11y_ok=False), [])
    assert not result.ok


@pytest.mark.parametrize(
    "doc",
    [
        {},
        {"format": "papaia.pk-design/1", "status": "x", "pages": [], "a11y": {"ok": True}},
        {"format": "papaia.pk-design/1", "status": "pass", "pages": {}, "a11y": {"ok": True}},
        {"format": "papaia.pk-design/1", "status": "pass", "pages": [], "a11y": {}},
        {"format": "papaia.pk-design/1", "status": "pass", "pages": [1], "a11y": {"ok": True}},
    ],
)
def test_a_malformed_report_is_refused(doc: dict[str, Any]) -> None:
    with pytest.raises(check_design.ReportError):
        check_design.evaluate(doc, [])


def test_main_exit_codes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    known = tmp_path / "known.yaml"
    known.write_text(ENTRY, encoding="utf-8")
    report = tmp_path / "report.json"
    report.write_text(json.dumps(_report(("/workflows", "target-gap"))), encoding="utf-8")
    assert check_design.main(["--report", str(report), "--known", str(known)]) == 0
    report.write_text(json.dumps(_report(("/", "font"))), encoding="utf-8")
    assert check_design.main(["--report", str(report), "--known", str(known)]) == 1
    err = capsys.readouterr().err
    assert "/ (light, 1440x900) font: not listed" in err
    assert "stale entry (FLOW-047)" in err
    report.write_text("{", encoding="utf-8")
    assert check_design.main(["--report", str(report), "--known", str(known)]) == 2  # noqa: PLR2004
    assert check_design.main(["--report", str(tmp_path / "missing"), "--known", str(known)]) == 2  # noqa: PLR2004


def test_main_prints_the_design_pages(capsys: pytest.CaptureFixture[str]) -> None:
    assert check_design.main(["--pages"]) == 0
    printed = capsys.readouterr().out.split()
    assert printed == list(check_design.design_pages(ROOT / "ui" / "pages.yaml"))
