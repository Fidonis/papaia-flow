"""Every MUSS requirement of Flow is proven by a passing test; the standalone
edition is experimental in 0.1.0 and says so where users meet it."""

from __future__ import annotations

from pathlib import Path

import check_traceability as ct
import pytest

NOTE = ct.EXPERIMENTAL_NOTE
CI = """\
name: CI
on: push
jobs:
  test:
    runs-on: ubuntu-latest
    steps: [{run: make test}]
  test-db:
    runs-on: ubuntu-latest
    steps: [{run: make test-db}]
  standalone:
    runs-on: ubuntu-latest
    steps: [{run: make edition-test}]
  console-test:
    runs-on: ubuntu-latest
    steps: [{run: make console-test}]
"""
README = f"""\
# papaia Flow

## Repository layout

| Path | Content |
|---|---|
| `editions/standalone/` | Standalone edition, experimental in this release |

## Installation

{ct.NOTE_EN}

## License
"""
EDITION_README = f"# papaia Flow — standalone edition\n\n> {ct.NOTE_EN}\n\n## The delivery\n"
HANDBOOK = f"# papaia Flow standalone – Betriebshandbuch\n\n> {ct.NOTE_DE}\n\n## Voraussetzungen\n"
RELEASE = "## [0.1.0] - 2026-11-26"
CHANGELOG = (
    f"# Changelog\n\n## [Unreleased]\n\n{RELEASE}\n\n### Changed\n\n- {ct.NOTE_EN}\n\n"
    "## [0.0.1] - 2026-01-01\n"
)
PYPROJECT = 'description = "Standalone edition of papaia Flow (experimental)."\n'


def _row(key: str, status: str = "done", tests: str = "", run: str = "") -> str:
    tests = tests or "`packages/flow-services/tests/test_a.py::test_one`"
    run = run or "`ci.yml#test-db`"
    return f"| {key} | Requirement | {status} | {tests} | {run} |"


def _rows(overrides: dict[str, str] | None = None) -> list[str]:
    rows = []
    for requirement in ct.MUSS:
        if requirement in {"FLO-17", "FLO-18", "FLO-19", "FLO-21", "FLO-22"}:
            rows.append(_row(f"{requirement} (standalone)", "experimental", "—", NOTE))
        else:
            rows.append(_row(requirement))
    rows.append(_row("FLO-20 (standalone installation)", "experimental", "—", NOTE))
    rows.append(_row("FLO-24-A1 (shipped providers)", "experimental", "—", NOTE))
    rows.append(_row("FLO-52 (standalone audit view)", "experimental", "—", NOTE))
    for key, line in (overrides or {}).items():
        rows = [line if r.startswith(f"| {key} |") else r for r in rows]
    return rows


def _traceability(rows: list[str], extra: str = "") -> str:
    table = "\n".join(
        ["| ID | Requirement (short) | Status | Tests | Run |", "|---|---|---|---|---|", *rows]
    )
    return f"# Traceability\n\n{ct.SECTION}\n\n{table}\n\n## History\n\n{extra}"


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    files = {
        ".github/workflows/ci.yml": CI,
        "packages/flow-services/tests/test_a.py": "def test_one() -> None:\n    pass\n",
        "editions/standalone/tests/test_e.py": "def test_e() -> None:\n    pass\n",
        "apps/console/test/Page.test.tsx": "it('works', () => {});\n",
        "README.md": README,
        "CHANGELOG.md": CHANGELOG,
        "editions/standalone/README.md": EDITION_README,
        "editions/standalone/docs/handbuch.md": HANDBOOK,
        "editions/standalone/pyproject.toml": PYPROJECT,
        ct.TRACEABILITY: _traceability(_rows()),
    }
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text, encoding="utf-8")
    return tmp_path


def _write(repo: Path, rows: list[str], extra: str = "") -> None:
    (repo / ct.TRACEABILITY).write_text(_traceability(rows, extra), encoding="utf-8")


def test_a_complete_table_and_every_note_pass(repo: Path) -> None:
    assert ct.scan(repo) == []


def test_the_register_lists_the_47_must_requirements_of_flow() -> None:
    assert len(ct.MUSS) == 47
    assert {"FLO-14", "FLO-15", "FLO-16", "FLO-23", "FLO-25", "FLO-32"}.isdisjoint(ct.MUSS)
    assert {"FLO-40", "FLO-42", "FLO-43", "FLO-51", "FLO-57", "FLO-59"}.isdisjoint(ct.MUSS)


def test_only_the_standalone_criteria_may_be_experimental() -> None:
    assert {
        "FLO-17",
        "FLO-18",
        "FLO-19",
        "FLO-20",
        "FLO-21",
        "FLO-22",
        "FLO-24-A1",
        "FLO-52",
    } == ct.EXPERIMENTAL


def test_a_must_requirement_without_a_row_fails(repo: Path) -> None:
    _write(repo, [r for r in _rows() if not r.startswith("| FLO-30 |")])
    assert "docs/traceability.md: FLO-30 has no row" in ct.scan(repo)


def test_a_missing_section_fails(repo: Path) -> None:
    (repo / ct.TRACEABILITY).write_text("# Traceability\n", encoding="utf-8")
    assert any("section" in f and "missing" in f for f in ct.scan(repo))


@pytest.mark.parametrize("status", ["partial", "open", "blocked", "deferred", "covered", ""])
def test_any_other_status_fails(repo: Path, status: str) -> None:
    _write(repo, _rows({"FLO-30": _row("FLO-30", status)}))
    assert any("FLO-30: status" in f for f in ct.scan(repo))


@pytest.mark.parametrize("key", ["FLO-30", "FLO-24", "FLO-01", "FLO-50"])
def test_experimental_on_any_other_row_fails(repo: Path, key: str) -> None:
    _write(repo, _rows({key: _row(key, "experimental", "—", NOTE)}))
    findings = ct.scan(repo)
    assert any(f"{key}: only the standalone criteria may say experimental" in f for f in findings)


def test_flo_24_needs_a_done_row_besides_its_experimental_a1(repo: Path) -> None:
    _write(repo, [r for r in _rows() if not r.startswith("| FLO-24 |")])
    assert "docs/traceability.md: FLO-24 has no done row" in ct.scan(repo)


def test_an_experimental_row_without_the_note_fails(repo: Path) -> None:
    line = _row("FLO-19 (standalone)", "experimental", "—", "standalone, later")
    _write(repo, _rows({"FLO-19 (standalone)": line}))
    assert any("FLO-19: an experimental row says" in f for f in ct.scan(repo))


def test_experimental_outside_the_must_section_fails(repo: Path) -> None:
    extra = "| ID | Status |\n|---|---|\n| SE-16 | experimental: later |\n"
    _write(repo, _rows(), extra)
    assert any("only a MUSS row may say experimental" in f for f in ct.scan(repo))


def test_an_id_that_is_not_a_must_requirement_fails(repo: Path) -> None:
    _write(repo, [*_rows(), _row("FLO-23")])
    assert any("FLO-23: not a MUSS requirement" in f for f in ct.scan(repo))


def test_a_done_row_without_a_test_fails(repo: Path) -> None:
    _write(repo, _rows({"FLO-30": _row("FLO-30", tests="—")}))
    assert any("FLO-30: names no test" in f for f in ct.scan(repo))


def test_a_missing_test_file_fails(repo: Path) -> None:
    line = _row("FLO-30", tests="`packages/flow-services/tests/test_gone.py`")
    _write(repo, _rows({"FLO-30": line}))
    assert any("test_gone.py: no such test file" in f for f in ct.scan(repo))


def test_a_missing_test_function_fails(repo: Path) -> None:
    line = _row("FLO-30", tests="`packages/flow-services/tests/test_a.py::test_two`")
    _write(repo, _rows({"FLO-30": line}))
    assert any("no test function test_two" in f for f in ct.scan(repo))


def test_a_parametrised_test_function_is_found(repo: Path) -> None:
    line = _row("FLO-30", tests="`packages/flow-services/tests/test_a.py::test_one[x]`")
    _write(repo, _rows({"FLO-30": line}))
    assert ct.scan(repo) == []


def test_a_done_row_without_a_ci_job_fails(repo: Path) -> None:
    _write(repo, _rows({"FLO-30": _row("FLO-30", run="joint test on the release candidate")}))
    assert any("FLO-30: names no CI job" in f for f in ct.scan(repo))


def test_an_unknown_ci_job_fails(repo: Path) -> None:
    _write(repo, _rows({"FLO-30": _row("FLO-30", run="`ci.yml#console-e2e`")}))
    assert any("CI job 'ci.yml#console-e2e' is not a job" in f for f in ct.scan(repo))


def test_a_test_the_named_job_does_not_run_fails(repo: Path) -> None:
    line = _row("FLO-30", tests="`apps/console/test/Page.test.tsx`", run="`ci.yml#test`")
    _write(repo, _rows({"FLO-30": line}))
    assert any("none of the named CI jobs runs it" in f for f in ct.scan(repo))


def test_tests_of_several_jobs_pass(repo: Path) -> None:
    tests = "`apps/console/test/Page.test.tsx`<br>`editions/standalone/tests/test_e.py`"
    line = _row("FLO-24", tests=tests, run="`ci.yml#console-test`, `ci.yml#standalone`")
    _write(repo, _rows({"FLO-24": line}))
    assert ct.scan(repo) == []


def test_the_core_without_the_edition_skips_its_tests_and_notes(repo: Path) -> None:
    line = _row("FLO-24", tests="`editions/standalone/tests/test_e.py`", run="`ci.yml#standalone`")
    _write(repo, _rows({"FLO-24": line}))
    for name in ("tests/test_e.py", "README.md", "docs/handbuch.md", "pyproject.toml"):
        (repo / "editions/standalone" / name).unlink()
    for sub in ("tests", "docs", ""):
        (repo / "editions/standalone" / sub).rmdir()
    assert ct.scan(repo) == []


@pytest.mark.parametrize(
    ("name", "message"),
    [
        ("README.md", "README.md: the section Installation lacks the experimental note"),
        ("CHANGELOG.md", "CHANGELOG.md: the experimental note is missing under [0.1.0]"),
        (
            "editions/standalone/README.md",
            "editions/standalone/README.md: the experimental note is missing before the first",
        ),
        (
            "editions/standalone/docs/handbuch.md",
            "editions/standalone/docs/handbuch.md: the experimental note is missing before",
        ),
    ],
)
def test_a_missing_note_fails(repo: Path, name: str, message: str) -> None:
    path = repo / name
    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace(ct.NOTE_EN, "").replace(ct.NOTE_DE, ""), encoding="utf-8")
    assert any(f.startswith(message) for f in ct.scan(repo))


def test_a_note_below_the_head_of_the_handbook_fails(repo: Path) -> None:
    path = repo / "editions/standalone/docs/handbuch.md"
    path.write_text(f"# Handbuch\n\n## Voraussetzungen\n\n{ct.NOTE_DE}\n", encoding="utf-8")
    assert any("handbuch.md: the experimental note is missing" in f for f in ct.scan(repo))


@pytest.mark.parametrize(
    "text",
    [
        f"# Changelog\n\n## [Unreleased]\n\n- {ct.NOTE_EN}\n\n{RELEASE}\n\n- First.\n",
        f"# Changelog\n\n{RELEASE}\n\n## [0.0.1] - 2026-01-01\n\n- {ct.NOTE_EN}\n",
        f"# Changelog\n\n## [Unreleased]\n\n## [0.1.0]\n\n- {ct.NOTE_EN}\n",
    ],
    ids=["unreleased", "earlier-release", "undated"],
)
def test_a_note_outside_the_dated_section_of_the_release_fails(repo: Path, text: str) -> None:
    (repo / "CHANGELOG.md").write_text(text, encoding="utf-8")
    assert any(
        "CHANGELOG.md: the experimental note is missing under [0.1.0]" in f for f in ct.scan(repo)
    )


@pytest.mark.parametrize("marker", ["(FLOW-060)", "(E-103)", "see ADR 0109", "per OPS-23"])
def test_a_note_that_names_a_ticket_or_a_decision_fails(repo: Path, marker: str) -> None:
    path = repo / "editions/standalone/README.md"
    path.write_text(EDITION_README.replace(ct.NOTE_EN, f"{ct.NOTE_EN} {marker}"), encoding="utf-8")
    assert any("README.md: the experimental note names" in f for f in ct.scan(repo))


def test_a_note_wrapped_over_lines_of_a_quote_is_found(repo: Path) -> None:
    words = ct.NOTE_EN.split(" ")
    quoted = "> " + " ".join(words[:8]) + "\n> " + " ".join(words[8:])
    path = repo / "editions/standalone/README.md"
    path.write_text(EDITION_README.replace(f"> {ct.NOTE_EN}", quoted), encoding="utf-8")
    assert ct.scan(repo) == []


def test_the_edition_row_of_the_readme_says_experimental(repo: Path) -> None:
    path = repo / "README.md"
    path.write_text(README.replace("experimental in this release", "MIT"), encoding="utf-8")
    assert any("row of the standalone edition" in f for f in ct.scan(repo))


def test_the_description_of_the_edition_says_experimental(repo: Path) -> None:
    (repo / "editions/standalone/pyproject.toml").write_text(
        'description = "Standalone edition of papaia Flow."\n', encoding="utf-8"
    )
    assert any("pyproject.toml: the description" in f for f in ct.scan(repo))


def test_cli_reports_and_fails(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _write(repo, [r for r in _rows() if not r.startswith("| FLO-30 |")])
    assert ct.main(["--root", str(repo)]) == 1
    assert "FLO-30 has no row" in capsys.readouterr().err


def test_cli_passes_on_a_complete_repository(repo: Path) -> None:
    assert ct.main(["--root", str(repo)]) == 0


def test_this_repository_passes() -> None:
    assert ct.scan(ct.REPO_ROOT) == []
