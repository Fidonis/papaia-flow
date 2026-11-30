"""Every MUSS requirement of Flow is proven by a passing test (traceability).

``docs/traceability.md`` holds the section ``## Release 0.1.0 — MUSS
requirements`` with one or more rows per MUSS requirement of the frozen
requirement list (:data:`MUSS`)::

    | ID | Requirement (short) | Status | Tests | Run |

The check fails when

* a MUSS requirement has no row, or a row names an id that is not a MUSS
  requirement;
* a status is anything but ``done`` or ``experimental``;
* a ``done`` row names no test, a test that does not exist (file, and for
  ``path::name`` of a Python file the test function), no CI job, a job that
  no workflow of the repository defines, or a test that none of its jobs runs
  (:data:`JOB_SCOPES`);
* ``experimental`` stands on a row other than the standalone criteria of
  :data:`EXPERIMENTAL`, or such a row lacks :data:`EXPERIMENTAL_NOTE`; a
  requirement outside :data:`EXPERIMENTAL` (FLO-24 apart from its A1) needs a
  ``done`` row;
* any row outside the section says ``experimental``;
* the note that the standalone edition is experimental is missing where
  users meet the edition (:func:`check_notes`), or a paragraph with the note
  names a ticket or a decision id.

Without ``editions/`` (``make core-isolated`` builds the core without it) the
references into the edition and the notes inside it are not checked.

Usage: uv run python scripts/check_traceability.py [--root DIR]
"""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
TRACEABILITY = "docs/traceability.md"
RELEASE = "0.1.0"
SECTION = f"## Release {RELEASE} — MUSS requirements"
HEADER = ("ID", "Requirement (short)", "Status", "Tests", "Run")

# MUSS requirements of Flow in the frozen requirement list as amended by the
# change list. SOLL and KANN requirements are not listed.
MUSS = tuple(
    f"FLO-{n:02d}"
    for n in (
        *range(1, 14),
        *range(17, 23),
        24,
        *range(26, 32),
        *range(33, 40),
        41,
        *range(44, 51),
        *range(52, 57),
        58,
    )
)

# Standalone criteria that ship experimental in 0.1.0 and are not covered by
# the release acceptance. Nothing else may say ``experimental``.
EXPERIMENTAL = frozenset(
    {"FLO-17", "FLO-18", "FLO-19", "FLO-20", "FLO-21", "FLO-22", "FLO-24-A1", "FLO-52"}
)
EXPERIMENTAL_NOTE = (
    "standalone edition, experimental in 0.1.0, not covered by the release acceptance"
)
STATUSES = frozenset({"done", "experimental"})

# Which CI job runs which tests: the paths of its make targets.
_PACKAGES_TEST = ("flow-definition", "flow-release", "flow-model", "flow-access")
_PACKAGES_DB = (
    "flow-engine",
    "flow-interpreter",
    "flow-contract",
    "flow-contract-core",
    "flow-providers",
    "flow-sdk",
    "flow-services",
)
JOB_SCOPES: dict[str, tuple[str, ...]] = {
    "ci.yml#test": (
        "scripts/tests/",
        "deploy/tests/",
        *(f"packages/{p}/tests/" for p in _PACKAGES_TEST + _PACKAGES_DB),
    ),
    "ci.yml#test-db": tuple(f"packages/{p}/tests/" for p in _PACKAGES_DB),
    "ci.yml#standalone": ("editions/standalone/tests/",),
    "ci.yml#console-test": ("apps/console/test/",),
    "ci.yml#console-e2e": ("apps/console/e2e/",),
    "ci.yml#console-a11y": ("apps/console/e2e-a11y/",),
    "ci.yml#bundle-smoke": ("deploy/papaia-addon/tests/",),
    "providers.yml#providers-live": ("packages/flow-providers/tests/",),
}

EDITION_DIR = "editions/standalone"
NOTE_EN = (
    "The standalone edition is experimental in this release: it is included for "
    "evaluation and is not covered by the release acceptance."
)
NOTE_DE = (
    "Die Standalone-Edition ist in diesem Release experimentell: Sie liegt zur "
    "Erprobung bei und ist von der Release-Abnahme nicht erfasst."
)
# Ticket ids (FLOW-060, E-103, OPS-23) and decision records (ADR 0109).
INTERNAL_ID = re.compile(r"\b[A-Z][A-Z0-9]*-\d+\b|\bADR[ -]?\d+\b")
_ROW_ID = re.compile(r"^(FLO-\d{2}(?:-A\d+)?)(?:\s+\(([^)]*)\))?$")
_TICKS = re.compile(r"`([^`]+)`")


@dataclass
class Row:
    line: int
    key: str
    part: str
    status: str
    tests: list[str] = field(default_factory=list)
    jobs: list[str] = field(default_factory=list)
    run: str = ""

    @property
    def requirement(self) -> str:
        return self.key[:6]


def _cells(line: str) -> list[str]:
    return [c.strip() for c in line.strip()[1:-1].split(" | ")]


def section_lines(text: str) -> tuple[int, list[str]]:
    """First line number and lines of the MUSS section (empty when missing)."""
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if line.strip() == SECTION:
            end = next(
                (j for j in range(i + 1, len(lines)) if lines[j].startswith("## ")), len(lines)
            )
            return i + 1, lines[i + 1 : end]
    return 0, []


def parse_rows(text: str) -> tuple[list[Row], list[str]]:
    """Rows of the MUSS table and the findings of reading it."""
    start, lines = section_lines(text)
    if not start:
        return [], [f"{TRACEABILITY}: section '{SECTION}' is missing"]
    findings: list[str] = []
    rows: list[Row] = []
    header_seen = False
    for offset, line in enumerate(lines, start=1):
        if not line.startswith("|"):
            continue
        number = start + offset
        cells = _cells(line)
        if not header_seen:
            if tuple(cells) != HEADER:
                findings.append(f"{TRACEABILITY}:{number}: header must be {' | '.join(HEADER)}")
                return [], findings
            header_seen = True
            continue
        if set(line.replace("|", "").strip()) <= {"-", " ", ":"}:
            continue
        if len(cells) != len(HEADER):
            findings.append(f"{TRACEABILITY}:{number}: row needs {len(HEADER)} cells")
            continue
        match = _ROW_ID.match(cells[0])
        if not match:
            findings.append(f"{TRACEABILITY}:{number}: id '{cells[0]}' is not FLO-NN[-AN] (part)")
            continue
        run_ticks = _TICKS.findall(cells[4])
        rows.append(
            Row(
                line=number,
                key=match.group(1),
                part=match.group(2) or "",
                status=cells[2],
                tests=_TICKS.findall(cells[3]),
                jobs=run_ticks,
                run=cells[4],
            )
        )
    if not header_seen:
        findings.append(f"{TRACEABILITY}: section '{SECTION}' has no table")
    return rows, findings


def workflow_jobs(root: Path) -> set[str]:
    """``<workflow file>#<job id>`` of every workflow of the repository."""
    jobs: set[str] = set()
    for path in sorted((root / ".github" / "workflows").glob("*.yml")):
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, yaml.YAMLError):
            continue
        if isinstance(data, dict) and isinstance(data.get("jobs"), dict):
            jobs.update(f"{path.name}#{job}" for job in data["jobs"])
    return jobs


def _test_exists(root: Path, ref: str) -> str | None:
    """None when the test exists, else the reason."""
    path, _, name = ref.partition("::")
    file = root / path
    if path.endswith("/") or not file.is_file():
        return "no such test file"
    if not name:
        return None
    if file.suffix != ".py":
        return "only a Python test names a function"
    func = name.split("::")[-1].split("[")[0]
    source = file.read_text(encoding="utf-8")
    if not re.search(rf"^\s*(?:async\s+)?def {re.escape(func)}\(", source, re.MULTILINE):
        return f"no test function {func}"
    return None


def _in_scope(ref: str, jobs: list[str]) -> bool:
    path = ref.partition("::")[0]
    return any(path.startswith(p) for job in jobs for p in JOB_SCOPES.get(job, ()))


def _check_done(row: Row, root: Path, known_jobs: set[str], with_edition: bool) -> list[str]:
    where = f"{TRACEABILITY}:{row.line}: {row.key}"
    findings: list[str] = []
    if not row.tests:
        findings.append(f"{where}: names no test")
    if not row.jobs:
        findings.append(f"{where}: names no CI job")
    findings += [
        f"{where}: CI job '{job}' is not a job that runs tests"
        for job in row.jobs
        if job not in known_jobs or job not in JOB_SCOPES
    ]
    for ref in row.tests:
        if not with_edition and ref.startswith(f"{EDITION_DIR}/"):
            continue
        reason = _test_exists(root, ref)
        if reason:
            findings.append(f"{where}: {ref}: {reason}")
        elif not _in_scope(ref, row.jobs):
            findings.append(f"{where}: {ref}: none of the named CI jobs runs it")
    return findings


def _check_row(row: Row, root: Path, known_jobs: set[str], with_edition: bool) -> list[str]:
    where = f"{TRACEABILITY}:{row.line}: {row.key}"
    if row.requirement not in MUSS:
        return [f"{where}: not a MUSS requirement of Flow"]
    if row.status not in STATUSES:
        return [f"{where}: status '{row.status}' is not done or experimental"]
    if row.status == "done":
        return _check_done(row, root, known_jobs, with_edition)
    findings: list[str] = []
    if row.key not in EXPERIMENTAL:
        findings.append(f"{where}: only the standalone criteria may say experimental")
    if EXPERIMENTAL_NOTE not in row.run:
        findings.append(f"{where}: an experimental row says '{EXPERIMENTAL_NOTE}'")
    return findings


def check_rows(rows: list[Row], root: Path, known_jobs: set[str]) -> list[str]:
    with_edition = (root / EDITION_DIR).is_dir()
    findings: list[str] = []
    for row in rows:
        findings += _check_row(row, root, known_jobs, with_edition)
    keys = {row.key for row in rows}
    done = {row.requirement for row in rows if row.status == "done"}
    for requirement in MUSS:
        if not any(k == requirement or k.startswith(f"{requirement}-") for k in keys):
            findings.append(f"{TRACEABILITY}: {requirement} has no row")
        elif requirement not in EXPERIMENTAL and requirement not in done:
            findings.append(f"{TRACEABILITY}: {requirement} has no done row")
    return findings


def check_other_rows(text: str) -> list[str]:
    """No row outside the MUSS section says experimental."""
    start, lines = section_lines(text)
    inside = range(start + 1, start + 1 + len(lines)) if start else range(0)
    findings: list[str] = []
    for number, line in enumerate(text.splitlines(), start=1):
        if number in inside or not line.startswith("|"):
            continue
        if any(cell.lower().startswith("experimental") for cell in _cells(line)):
            findings.append(f"{TRACEABILITY}:{number}: only a MUSS row may say experimental")
    return findings


def _head(text: str) -> str:
    """Everything before the first second-level heading."""
    return re.split(r"^## ", text, maxsplit=1, flags=re.MULTILINE)[0]


def _release_notes(text: str) -> str:
    """The dated section of the release in a changelog (``## [0.1.0] - 2026-11-26``)."""
    pattern = rf"^## \[{re.escape(RELEASE)}\] - \d{{4}}-\d{{2}}-\d{{2}}\n(.*?)(?=^## |\Z)"
    match = re.search(pattern, text, re.MULTILINE | re.DOTALL)
    return match.group(1) if match else ""


def _normalised(text: str) -> str:
    return re.sub(r"\s+", " ", text.replace("> ", " "))


def _note_paragraphs(text: str, note: str) -> list[str]:
    return [p for p in re.split(r"\n\s*\n", text) if note in _normalised(p)]


def check_notes(root: Path) -> list[str]:
    """The experimental note where users meet the standalone edition."""
    places: list[tuple[str, str, str]] = [("README.md", "", NOTE_EN), ("CHANGELOG.md", "", NOTE_EN)]
    if (root / EDITION_DIR).is_dir():
        places += [
            (f"{EDITION_DIR}/README.md", "head", NOTE_EN),
            (f"{EDITION_DIR}/docs/handbuch.md", "head", NOTE_DE),
        ]
    findings: list[str] = []
    for name, part, note in places:
        try:
            text = (root / name).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            findings.append(f"{name}: cannot be read")
            continue
        if name == "CHANGELOG.md":
            text, where = _release_notes(text), f"under [{RELEASE}]"
        elif part == "head":
            text, where = _head(text), "before the first section"
        else:
            where = ""
        paragraphs = _note_paragraphs(text, note)
        if not paragraphs:
            findings.append(f"{name}: the experimental note is missing {where}".rstrip())
        for paragraph in paragraphs:
            found = sorted(set(INTERNAL_ID.findall(paragraph)))
            if found:
                findings.append(f"{name}: the experimental note names {', '.join(found)}")
    findings += _check_edition_lists(root)
    return findings


def _check_edition_lists(root: Path) -> list[str]:
    """The edition row of the README and the description of the edition."""
    findings: list[str] = []
    readme = (root / "README.md").read_text(encoding="utf-8")
    rows = [line for line in readme.splitlines() if line.startswith(f"| `{EDITION_DIR}/`")]
    if not rows or not all("experimental" in row.lower() for row in rows):
        findings.append("README.md: the row of the standalone edition does not say experimental")
    install = re.search(r"^## Installation\n(.*?)(?=^## |\Z)", readme, re.MULTILINE | re.DOTALL)
    if not install or not _note_paragraphs(install.group(1), NOTE_EN):
        findings.append("README.md: the section Installation lacks the experimental note")
    pyproject = root / EDITION_DIR / "pyproject.toml"
    if pyproject.is_file():
        match = re.search(r'^description = "([^"]*)"', pyproject.read_text(encoding="utf-8"), re.M)
        if not match or "experimental" not in match.group(1).lower():
            findings.append(f"{EDITION_DIR}/pyproject.toml: the description lacks experimental")
    return findings


def scan(root: Path) -> list[str]:
    try:
        text = (root / TRACEABILITY).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return [f"{TRACEABILITY}: cannot be read"]
    rows, findings = parse_rows(text)
    findings += check_rows(rows, root, workflow_jobs(root))
    findings += check_other_rows(text)
    findings += check_notes(root)
    return findings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Every MUSS requirement to a passing test")
    parser.add_argument("--root", type=Path, default=REPO_ROOT)
    args = parser.parse_args(argv)
    findings = scan(args.root)
    if findings:
        print("\n".join(findings), file=sys.stderr)
        return 1
    print(f"check-traceability: {len(MUSS)} MUSS requirements, each with a passing test.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
