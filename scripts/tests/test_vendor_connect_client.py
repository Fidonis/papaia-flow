"""The vendored client of the connection registry is the registry's code,
unchanged and locked (PLT-53-A2, ADR 0158)."""

from __future__ import annotations

import io
import subprocess
import tomllib
import zipfile
from pathlib import Path

import pytest
import vendor_connect_client as vendor


def test_the_vendored_wheel_holds_what_the_lock_names() -> None:
    assert vendor.check() == []


def test_the_wheel_is_reproducible_and_holds_the_sources_unchanged() -> None:
    sources = {m: f"# {m}\n".encode() for m in vendor.MODULES}
    first = vendor.build(sources, b"MIT License\n")
    assert vendor.build(sources, b"MIT License\n") == first
    with zipfile.ZipFile(io.BytesIO(first)) as z:
        for m in vendor.MODULES:
            assert z.read(f"papaia_connect/{m}") == sources[m]
        info = f"{vendor.NAME}-{vendor.VERSION}.dist-info"
        metadata = z.read(f"{info}/METADATA").decode()
        assert "License-Expression: MIT" in metadata
        record = z.read(f"{info}/RECORD").decode()
        assert all(f"papaia_connect/{m}," in record for m in vendor.MODULES)


def test_a_changed_wheel_fails_the_check(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    lock = tmp_path / "connect.lock"
    lock.write_text(
        vendor.LOCK.read_text("utf-8").replace(
            vendor.wheel_path().relative_to(vendor.ROOT).as_posix(), "changed.whl"
        ),
        "utf-8",
    )
    sources = {m: b"# other\n" for m in vendor.MODULES}
    (tmp_path / "changed.whl").write_bytes(vendor.build(sources, b"MIT\n"))
    monkeypatch.setattr(vendor, "LOCK", lock)
    monkeypatch.setattr(vendor, "ROOT", tmp_path)
    assert vendor.check() == ["changed.whl: SHA-256 differs from the lock"]


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(  # noqa: S603 - fixed git calls on a test repository
        ["git", "-C", str(repo), *args],  # noqa: S607
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def test_only_a_commit_of_a_release_branch_of_the_registry_is_vendored(tmp_path: Path) -> None:
    """A commit no release branch holds can be collected by git; the build
    would then no longer be reproducible from the lock."""
    repo = tmp_path / "registry"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    commit = ("-c", "user.name=t", "-c", "user.email=t@example.test", "commit", "-q")
    _git(repo, *commit, "--allow-empty", "-m", "a")
    on_release = _git(repo, "rev-parse", "HEAD")
    _git(repo, "branch", "releases/0.1.0")
    _git(repo, *commit, "--allow-empty", "-m", "b")
    elsewhere = _git(repo, "rev-parse", "HEAD")
    assert vendor.on_release_branch(repo, on_release)
    assert not vendor.on_release_branch(repo, elsewhere)


def test_the_lock_names_a_commit_of_a_release_branch() -> None:
    lock = tomllib.loads(vendor.LOCK.read_text("utf-8"))
    # The head of releases/0.1.0 of papaia-connect, whose tree is the tree of
    # the tag v0.1.0 (the released registry with kit 0.1.0); the client
    # modules are those of the release.
    assert lock["commit"] == "ff17460c60128af68d67819cc424056e95a5ee2f"


def test_the_client_requires_a_kit_the_product_vendors() -> None:
    """The client's kit requirement admits the locked kit release; otherwise
    uv cannot resolve the product (kit 0.1.0 is the kit's first release)."""
    assert "papaia-kit>=0.1.0" in vendor.REQUIRES
    with zipfile.ZipFile(vendor.wheel_path()) as wheel:
        metadata = wheel.read(f"{vendor.NAME}-{vendor.VERSION}.dist-info/METADATA").decode()
    assert "Requires-Dist: papaia-kit>=0.1.0" in metadata.splitlines()
