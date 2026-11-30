"""Only the seven allowed Markdown files live at the repository root (PLT-55, RE-49)."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

import check_root_markdown

ALLOWED = (
    "AGENTS.md",
    "CHANGELOG.md",
    "CONTRIBUTING.md",
    "README.md",
    "SECURITY.md",
    "THIRD_PARTY_LICENSES.md",
    "TRADEMARK.md",
)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    for name in ALLOWED:
        (tmp_path / name).write_text(f"# {name}\n")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "notes.md").write_text("# notes\n")
    (tmp_path / "LICENSE").write_text("MIT\n")
    return tmp_path


def test_allowed_files_pass(repo: Path) -> None:
    assert check_root_markdown.scan(repo) == []


def test_markdown_below_the_root_is_not_checked(repo: Path) -> None:
    (repo / "docs" / "INSTRUCTIONS.md").write_text("x\n")
    (repo / "packages" / "a").mkdir(parents=True)
    (repo / "packages" / "a" / "README.md").write_text("x\n")
    assert check_root_markdown.scan(repo) == []


@pytest.mark.parametrize(
    "name",
    ["NOTES.md", "GUIDE.markdown", "TODO.MD", "CHANGELOG.md.bak.md"],
)
def test_seeded_extra_root_markdown_fails(repo: Path, name: str) -> None:
    (repo / name).write_text("x\n")
    assert check_root_markdown.scan(repo) == [name]


@pytest.mark.parametrize("name", ["readme.md", "Readme.md"])
def test_names_are_compared_exactly(repo: Path, name: str) -> None:
    # Remove the allowed spelling first: on a case-insensitive file system the
    # other spelling would otherwise land in the existing file.
    (repo / "README.md").unlink()
    (repo / name).write_text("x\n")
    assert check_root_markdown.scan(repo) == [name]


def test_tracked_file_fails_too(repo: Path) -> None:
    (repo / "EXTRA.md").write_text("x\n")
    subprocess.run(["git", "add", "EXTRA.md"], cwd=repo, check=True)
    assert check_root_markdown.scan(repo) == ["EXTRA.md"]


def test_ignored_file_is_out_of_scope(repo: Path) -> None:
    (repo / ".gitignore").write_text("LOCAL.md\n")
    (repo / "LOCAL.md").write_text("x\n")
    assert check_root_markdown.scan(repo) == []


def test_findings_are_sorted(repo: Path) -> None:
    for name in ("ZZ.md", "AA.md"):
        (repo / name).write_text("x\n")
    assert check_root_markdown.scan(repo) == ["AA.md", "ZZ.md"]


def test_cli_fails_on_a_seeded_file(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (repo / "EXTRA.md").write_text("x\n")
    assert check_root_markdown.main(["--root", str(repo)]) == 1
    assert "EXTRA.md" in capsys.readouterr().err


def test_cli_passes_on_a_clean_root(repo: Path) -> None:
    assert check_root_markdown.main(["--root", str(repo)]) == 0


def test_this_repository_root_passes() -> None:
    assert check_root_markdown.scan(check_root_markdown.REPO_ROOT) == []
