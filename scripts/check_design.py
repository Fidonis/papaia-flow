#!/usr/bin/env python3
"""Gate over the report of the kit's design check (`pk-conform --design`, PLT-83).

`pk-conform --design` of the vendored kit checks the pages of the console in
both themes against the kit's design rules (`contract/design-review.md`) and
axe; it accepts known axe findings below "serious" through
`--known ui/a11y-known.yaml` but no known design findings. This gate reads its
report (`papaia.pk-design/1`) and `ui/design-known.yaml`, which lists the
design findings that only the page rebuild removes, each with its ticket:

- a design finding passes only when an entry names its check and page (the
  page as in ui/pages.yaml; `{name}` stands for one path segment);
- an entry names only a page of ui/pages.yaml, a check of the vendored kit and
  a ticket of this module (`FLOW-<nnn>` or `Fidonis/papaia-flow#<n>`);
- an entry that matches no finding is stale and fails, so the list shrinks
  with every rebuilt page;
- a failed accessibility part of the report fails.

The list has the form of ui/a11y-known.yaml: a YAML list of flat mappings with
exactly the fields check, page, ticket and reason, plain or double-quoted
values without escapes, comments on own lines. Messages name checks, pages,
themes, widths and line numbers only, never other values of the files.

Usage: scripts/check_design.py --report FILE [--known ui/design-known.yaml]
       scripts/check_design.py --pages   (the pages the design job checks, ids filled in)
Exit codes: 0 pass, 1 finding not listed, stale entry or accessibility failure,
2 a file is missing, unreadable, too large or malformed.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
PAGES = ROOT / "ui" / "pages.yaml"
MAX_FILE = 256 * 1024
MAX_REPORT = 16 * 1024 * 1024
# The ids the design job opens the pages with a parameter with: the run, the
# approval, the run waiting for a sign-in, the form, the workflow in the
# editor and the notification of the synthetic data of apps/console/e2e/design_serve.py.
SAMPLE_IDS: dict[str, str] = {
    "run_id": "7",
    "task": "1",
    "run": "7",
    "name": "leave-request",
    "id": "leave-request",
    "notice": "5",
}

# An issue of this repository or, until it exists, the plan's ticket id of Flow.
OWN_TICKET = re.compile(r"Fidonis/papaia-flow#[0-9]{1,7}|FLOW-[0-9]{3}[a-z]?")
_FIELDS: dict[str, re.Pattern[str]] = {
    "check": re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*"),
    "page": re.compile(r"/[A-Za-z0-9._~/{}-]{0,200}"),
    "ticket": OWN_TICKET,
    "reason": re.compile(r".{10,500}"),
}
_LINE = re.compile(r"(- |  )([a-z_]+):(?: (.*))?")
_PLACEHOLDER = re.compile(r"\{[A-Za-z_][A-Za-z0-9_]*\}")
# A row of the table of automatic checks in the kit's contract/design-review.md.
_CHECK_ROW = re.compile(r"\| `([a-z0-9]+(?:-[a-z0-9]+)*)` \|")


class KnownListError(ValueError):
    """design-known.yaml is malformed."""


class ReportError(ValueError):
    """The report is not a papaia.pk-design/1 document."""


@dataclass(frozen=True)
class KnownEntry:
    check: str
    page: str
    ticket: str
    reason: str

    def matches(self, check: str, page: str) -> bool:
        if check != self.check:
            return False
        if self.page == page:
            return True
        if "{" not in self.page:
            return False
        parts = _PLACEHOLDER.split(self.page)
        pattern = "[^/?#]+".join(re.escape(p) for p in parts)
        return re.fullmatch(pattern, page.split("?", 1)[0]) is not None


@dataclass(frozen=True)
class Finding:
    page: str
    theme: str
    viewport: str
    check: str


@dataclass
class Result:
    listed: list[Finding] = field(default_factory=list)
    unlisted: list[Finding] = field(default_factory=list)
    stale: list[KnownEntry] = field(default_factory=list)
    a11y_failed: bool = False

    @property
    def ok(self) -> bool:
        return not (self.unlisted or self.stale or self.a11y_failed)


def kit_checks() -> frozenset[str]:
    """The design checks of the installed (vendored) kit, from its design-review.md."""
    from papaia_kit import contract_dir  # noqa: PLC0415 - only the gate needs the kit

    text = (Path(str(contract_dir())) / "design-review.md").read_text(encoding="utf-8")
    section = text.split("## Automatic design checks", 1)[1].split("\n## ", 1)[0]
    return frozenset(_CHECK_ROW.findall(section))


def page_paths(pages: Path = PAGES) -> frozenset[str]:
    """The paths of the page list (ui/pages.yaml)."""
    data = yaml.safe_load(pages.read_text(encoding="utf-8"))
    return frozenset(
        str(page["path"]) for page in data["pages"] if isinstance(page, dict) and "path" in page
    )


def design_pages(pages: Path = PAGES) -> tuple[str, ...]:
    """The pages the design job opens: every path of the page list, a parameter
    filled with its id of the synthetic data (``SAMPLE_IDS``)."""
    data = yaml.safe_load(pages.read_text(encoding="utf-8"))

    def filled(match: re.Match[str]) -> str:
        name = match.group(0)[1:-1]
        if name not in SAMPLE_IDS:
            raise ValueError(f"no sample id for the parameter {name} of the page list")
        return SAMPLE_IDS[name]

    return tuple(
        _PLACEHOLDER.sub(filled, str(page["path"]))
        for page in data["pages"]
        if isinstance(page, dict) and "path" in page
    )


def _scalar(raw: str, where: str) -> str:
    text = raw.strip()
    if text.startswith('"'):
        if not re.fullmatch(r'"[^"\\]*"', text):
            raise KnownListError(f"{where}: quoted value without escapes expected")
        return text[1:-1]
    if re.match(r"[\[{&*!|>'%@`]", text) or " #" in text:
        raise KnownListError(f'{where}: plain value or "quoted" value expected')
    return text


def parse_known(text: str) -> list[KnownEntry]:
    """Read design-known.yaml strictly; raise KnownListError on any other form."""
    if len(text.encode("utf-8")) > MAX_FILE:
        raise KnownListError("design-known.yaml: larger than 256 KiB")
    raw: list[dict[str, str]] = []
    for number, line in enumerate(text.split("\n"), start=1):
        where = f"design-known.yaml line {number}"
        if re.fullmatch(r"\s*(#.*)?", line):
            continue
        match = _LINE.fullmatch(line)
        if match is None:
            raise KnownListError(f'{where}: expected "- key: value" or "  key: value"')
        lead, key, value = match.group(1), match.group(2), match.group(3) or ""
        if lead == "- ":
            raw.append({})
        if not raw:
            raise KnownListError(f'{where}: entry must start with "- "')
        if key not in _FIELDS:
            raise KnownListError(f"{where}: unknown field {key}")
        if key in raw[-1]:
            raise KnownListError(f"{where}: field {key} given twice")
        raw[-1][key] = _scalar(value, where)
    return _entries(raw)


def _entries(raw: Sequence[dict[str, str]]) -> list[KnownEntry]:
    """The read mappings as entries: every field there, in its form, no duplicate."""
    entries: list[KnownEntry] = []
    seen: set[tuple[str, str]] = set()
    for index, values in enumerate(raw, start=1):
        for name, pattern in _FIELDS.items():
            if name not in values:
                raise KnownListError(f"design-known.yaml entry {index}: missing {name}")
            if not pattern.fullmatch(values[name]):
                raise KnownListError(f"design-known.yaml entry {index}: {name} has the wrong form")
        key = (values["check"], values["page"])
        if key in seen:
            raise KnownListError(f"design-known.yaml entry {index}: duplicate check and page")
        seen.add(key)
        entries.append(KnownEntry(**values))
    return entries


def check_entries(
    entries: Sequence[KnownEntry], pages: frozenset[str], checks: frozenset[str]
) -> None:
    """Every entry names a page of the page list and a check of the kit."""
    for index, entry in enumerate(entries, start=1):
        if entry.page not in pages:
            raise KnownListError(f"design-known.yaml entry {index}: page not in ui/pages.yaml")
        if entry.check not in checks:
            raise KnownListError(f"design-known.yaml entry {index}: check is not one of the kit")


def _text(value: object, what: str) -> str:
    if not isinstance(value, str) or not value or len(value) > 500:  # noqa: PLR2004
        raise ReportError(f"report: {what} must be a non-empty string")
    return value


def _findings(doc: object) -> list[Finding]:
    if not isinstance(doc, dict) or doc.get("format") != "papaia.pk-design/1":
        raise ReportError("report: format papaia.pk-design/1 expected")
    if doc.get("status") not in ("pass", "fail"):
        raise ReportError("report: status must be pass or fail")
    pages = doc.get("pages")
    if not isinstance(pages, list):
        raise ReportError("report: pages must be a list")
    found: list[Finding] = []
    for index, page in enumerate(pages, start=1):
        if not isinstance(page, dict) or not isinstance(page.get("findings"), list):
            raise ReportError(f"report: page {index} malformed")
        path = _text(page.get("page"), f"page {index} path")
        theme = _text(page.get("theme"), f"page {index} theme")
        viewport = _text(page.get("viewport"), f"page {index} viewport")
        for item in page["findings"]:
            if not isinstance(item, dict):
                raise ReportError(f"report: finding of page {index} malformed")
            check = _text(item.get("check"), f"finding of page {index} check")
            found.append(Finding(path, theme, viewport, check))
    return found


def _a11y_failed(doc: dict[str, Any]) -> bool:
    a11y = doc.get("a11y")
    if not isinstance(a11y, dict) or not isinstance(a11y.get("ok"), bool):
        raise ReportError("report: a11y.ok must be true or false")
    return not a11y["ok"]


def evaluate(doc: Any, known: Sequence[KnownEntry]) -> Result:
    """Sort the findings of a pk-design report into listed and unlisted ones."""
    findings = _findings(doc)
    result = Result(a11y_failed=_a11y_failed(doc))
    used: set[KnownEntry] = set()
    for finding in findings:
        entry = next((k for k in known if k.matches(finding.check, finding.page)), None)
        if entry is None:
            result.unlisted.append(finding)
        else:
            used.add(entry)
            result.listed.append(finding)
    result.stale = [k for k in known if k not in used]
    return result


def _read(path: Path, limit: int) -> str:
    with path.open("rb") as handle:
        data = handle.read(limit + 1)
    if len(data) > limit:
        raise ValueError(f"{path.name}: too large")
    return data.decode("utf-8")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    parser.add_argument("--report", type=Path, help="report of pk-conform --design")
    parser.add_argument("--known", type=Path, default=ROOT / "ui" / "design-known.yaml")
    parser.add_argument("--pages", action="store_true", help="print the pages to check")
    args = parser.parse_args(argv)
    if args.pages:
        print("\n".join(design_pages()))
        return 0
    if args.report is None:
        parser.error("--report or --pages is required")
    try:
        known = parse_known(_read(args.known, MAX_FILE))
        check_entries(known, page_paths(), kit_checks())
        result = evaluate(json.loads(_read(args.report, MAX_REPORT)), known)
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        # ValueError covers JSON errors, KnownListError and ReportError; a decoding
        # error would quote bytes of the file, so only its kind is named.
        message = "not UTF-8" if isinstance(exc, UnicodeDecodeError) else str(exc)
        print(f"check-design: cannot read the input: {message}", file=sys.stderr)
        return 2
    for f in result.unlisted:
        print(f"{f.page} ({f.theme}, {f.viewport}) {f.check}: not listed", file=sys.stderr)
    for k in result.stale:
        print(f"{k.page} {k.check}: stale entry ({k.ticket}), remove it", file=sys.stderr)
    if result.a11y_failed:
        print("accessibility: the report has blocking or unlisted findings", file=sys.stderr)
    if result.ok:
        print(f"check-design: pass ({len(result.listed)} listed finding(s) wait for their ticket)")
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
