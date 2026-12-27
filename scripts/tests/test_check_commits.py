"""G0-3 / C4-01 / C4-02 acceptance: unsigned commits and unregistered authors are rejected."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

import check_commits

REGISTER = """
allowed_domains = ["fidonis.de"]

[[person]]
name = "Erika Muster"
email = "erika.muster@fidonis.de"
rights_grant = true
"""


def _git(repo: Path, *args: str, author: tuple[str, str] | None = None) -> None:
    env_args: list[str] = []
    if author:
        env_args = ["-c", f"user.name={author[0]}", "-c", f"user.email={author[1]}"]
    subprocess.run(["git", *env_args, *args], cwd=repo, check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    _git(tmp_path, "init", "-q", "-b", "main")
    _git(
        tmp_path,
        "commit",
        "-q",
        "--allow-empty",
        "-m",
        "base",
        author=("Erika Muster", "erika.muster@fidonis.de"),
    )
    _git(tmp_path, "tag", "base")
    (tmp_path / "register.toml").write_text(REGISTER)
    return tmp_path


def _run(repo: Path, *extra: str) -> int:
    return check_commits.main(
        ["base..HEAD", "--repo", str(repo), "--register", str(repo / "register.toml"), *extra]
    )


def test_signed_registered_commit_passes(repo: Path) -> None:
    _git(
        repo,
        "commit",
        "-q",
        "-s",
        "--allow-empty",
        "-m",
        "feat: ok",
        author=("Erika Muster", "erika.muster@fidonis.de"),
    )
    assert _run(repo) == 0


def test_commit_without_signoff_is_rejected(repo: Path) -> None:
    _git(
        repo,
        "commit",
        "-q",
        "--allow-empty",
        "-m",
        "feat: unsigned",
        author=("Erika Muster", "erika.muster@fidonis.de"),
    )
    assert _run(repo, "--only", "dco") == 1


def test_signoff_of_someone_else_is_rejected(repo: Path) -> None:
    _git(
        repo,
        "commit",
        "-q",
        "--allow-empty",
        "-m",
        "feat: x\n\nSigned-off-by: Max Muster <max.muster@fidonis.de>",
        author=("Erika Muster", "erika.muster@fidonis.de"),
    )
    assert _run(repo, "--only", "dco") == 1


def test_unregistered_author_is_rejected(repo: Path) -> None:
    _git(
        repo,
        "commit",
        "-q",
        "-s",
        "--allow-empty",
        "-m",
        "feat: stranger",
        author=("Max Muster", "max.muster@fidonis.de"),
    )
    assert _run(repo, "--only", "register") == 1


def test_foreign_domain_is_rejected(repo: Path) -> None:
    _git(
        repo,
        "commit",
        "-q",
        "-s",
        "--allow-empty",
        "-m",
        "feat: private address",
        author=("Erika Muster", "erika@example.org"),
    )
    assert _run(repo, "--only", "register") == 1


def _named(repo: Path, sha: str, counts_as: str) -> None:
    entry = f'\n[[commit]]\nsha = "{sha}"\ncounts_as = "{counts_as}"\n'
    (repo / "register.toml").write_text(REGISTER + entry)


def _private_commit(repo: Path, message: str) -> str:
    """A commit whose author address is private, as a merge on the website leaves it."""
    author = ("Erika Muster", "erika@home.example")
    _git(repo, "commit", "-q", "--allow-empty", "-m", message, author=author)
    done = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True, text=True
    )
    return done.stdout.strip()


SIGNED = "feat: website\n\nSigned-off-by: Erika Muster <erika.muster@fidonis.de>"


def test_a_named_commit_counts_as_the_registered_address_and_no_other_does(repo: Path) -> None:
    sha = _private_commit(repo, SIGNED)
    assert _run(repo) == 1
    _named(repo, sha, "erika.muster@fidonis.de")
    assert _run(repo) == 0
    assert _run(repo, "--only", "dco") == 0
    _private_commit(repo, SIGNED)
    assert _run(repo) == 1


@pytest.mark.parametrize(
    ("message", "counts_as"),
    [
        ("feat: unsigned", "erika.muster@fidonis.de"),
        (SIGNED, "nobody@fidonis.de"),
        (SIGNED, "erika@home.example"),
    ],
)
def test_a_named_commit_still_needs_sign_off_and_registered_person(
    repo: Path, message: str, counts_as: str
) -> None:
    _named(repo, _private_commit(repo, message), counts_as)
    assert _run(repo) == 1
