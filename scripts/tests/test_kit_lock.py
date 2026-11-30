"""The vendored kit of the product and the tools is one release (PLT-83, PLT-24, PLT-37).

The wheel under ``vendor/papaia-kit/<version>/`` and the npm package under
``vendor/papaia-kit/js/`` come from the same kit commit. ``kit.lock``,
``kit-js.lock``, the pin and path source of ``packages/flow-services``,
``uv.lock`` and the console's ``package.json`` and ``package-lock.json`` must
name the same version and the same files, and no older release may stay next
to them. The check tool under ``tools/kit`` runs the same release (same
version, commit and wheel bytes), so the bill of materials of the suite names
one kit version for Flow. Kit 0.1.0 is the kit's first release, licensed
under MIT; the license list names it so, without a NOTICE duty.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import subprocess
import tarfile
import tomllib
from importlib import metadata
from pathlib import Path
from typing import Any

import papaia_kit
import pytest

ROOT = Path(__file__).resolve().parents[2]
VENDOR = ROOT / "vendor" / "papaia-kit"
TOOLS = ROOT / "tools" / "kit"
VERSION = "0.1.0"
# The release build record of the final kit 0.1.0: the kit kept the version
# 0.1.0 up to its first release, so an earlier build carries the same version
# number and only the commit, the build time and the checksums tell them apart.
COMMIT = "b0d9d819b7eef89ad3efd3c9916d604c776663dc"
SOURCE_DATE_EPOCH = 1795884962
WHEEL = f"papaia_kit-{VERSION}-py3-none-any.whl"
TARBALL = f"papaia-kit-{VERSION}.tgz"
# SHA256SUMS of the release build of COMMIT, for the files this repository vendors.
RELEASE_SHA256 = {
    WHEEL: "e95ed57af96e1514b4cc3e5f773aa5b0ffb00478c741c2237833a1b55689a7e2",
    TARBALL: "a2e2f11b3b85412f4b6dd84804e742d6e3676d6364c04439622da3b1011847ad",
}


def _lock(path: Path) -> Any:
    return tomllib.loads(path.read_text(encoding="utf-8"))


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_kit_lock_names_the_wheel_of_this_version_with_its_hash() -> None:
    lock = _lock(VENDOR / "kit.lock")
    assert lock["version"] == VERSION
    assert re.fullmatch(r"[0-9a-f]{40}", str(lock["commit"]))
    (entry,) = lock["files"]
    assert entry["name"] == WHEEL
    assert entry["path"] == f"vendor/papaia-kit/{VERSION}/{WHEEL}"
    assert _sha256(ROOT / entry["path"]) == entry["sha256"]


def test_only_the_locked_release_is_vendored() -> None:
    folders = sorted(p.name for p in VENDOR.iterdir() if p.is_dir() and p.name != "js")
    assert folders == [VERSION]
    assert sorted(p.name for p in (VENDOR / VERSION).iterdir()) == [WHEEL]
    tarballs = sorted(p.name for p in (VENDOR / "js").glob("*.tgz"))
    assert tarballs == [TARBALL]


def test_services_pin_the_locked_wheel_and_uv_lock_carries_its_hash() -> None:
    project = _lock(ROOT / "packages" / "flow-services" / "pyproject.toml")
    dependencies = project["project"]["dependencies"]
    assert f"papaia-kit=={VERSION}" in [d.split("#")[0].strip() for d in dependencies]
    source = project["tool"]["uv"]["sources"]["papaia-kit"]
    assert source == {"path": f"../../vendor/papaia-kit/{VERSION}/{WHEEL}"}
    lock = _lock(VENDOR / "kit.lock")
    (entry,) = lock["files"]
    uv_lock = _lock(ROOT / "uv.lock")
    (package,) = [p for p in uv_lock["package"] if p["name"] == "papaia-kit"]
    assert package["version"] == VERSION
    assert package["source"] == {"path": f"vendor/papaia-kit/{VERSION}/{WHEEL}"}
    assert package["wheels"] == [{"filename": WHEEL, "hash": f"sha256:{entry['sha256']}"}]


def test_the_installed_kit_is_the_locked_release() -> None:
    assert papaia_kit.__version__ == VERSION


def test_kit_js_lock_names_the_tarball_of_the_same_commit() -> None:
    lock = _lock(VENDOR / "js" / "kit-js.lock")
    assert lock["version"] == VERSION
    assert lock["commit"] == _lock(VENDOR / "kit.lock")["commit"]
    (entry,) = lock["files"]
    assert entry["name"] == TARBALL
    assert entry["path"] == f"vendor/papaia-kit/js/{TARBALL}"
    assert _sha256(ROOT / entry["path"]) == entry["sha256"]


def test_console_installs_the_locked_tarball() -> None:
    console = ROOT / "apps" / "console"
    spec = f"file:../../vendor/papaia-kit/js/{TARBALL}"
    package = json.loads((console / "package.json").read_text(encoding="utf-8"))
    assert package["dependencies"]["@papaia/kit"] == spec
    lock = json.loads((console / "package-lock.json").read_text(encoding="utf-8"))
    assert lock["packages"][""]["dependencies"]["@papaia/kit"] == spec
    installed = lock["packages"]["node_modules/@papaia/kit"]
    assert installed["version"] == VERSION
    assert installed["resolved"] == spec
    tarball = (VENDOR / "js" / TARBALL).read_bytes()
    integrity = "sha512-" + base64.b64encode(hashlib.sha512(tarball).digest()).decode()
    assert installed["integrity"] == integrity


def test_kit_lock_names_the_release_commit() -> None:
    assert _lock(VENDOR / "kit.lock")["commit"] == COMMIT


def test_product_and_tools_lock_the_same_kit_release() -> None:
    """One kit version for Flow in the bill of materials (PLT-37-A2, KIT-R4)."""
    product = _lock(VENDOR / "kit.lock")
    tools = _lock(TOOLS / "kit.lock")
    assert tools["version"] == product["version"] == VERSION
    assert tools["commit"] == product["commit"]
    (product_wheel,) = product["files"]
    (tools_wheel,) = tools["files"]
    assert Path(tools_wheel["path"]).name == product_wheel["name"]
    assert tools_wheel["sha256"] == product_wheel["sha256"]
    assert _sha256(ROOT / tools_wheel["path"]) == product_wheel["sha256"]


def test_tools_pin_and_lock_the_same_release() -> None:
    project = _lock(TOOLS / "pyproject.toml")
    assert f"papaia-kit=={VERSION}" in project["project"]["dependencies"]
    uv_lock = _lock(TOOLS / "uv.lock")
    (package,) = [p for p in uv_lock["package"] if p["name"] == "papaia-kit"]
    assert package["version"] == VERSION
    (entry,) = _lock(VENDOR / "kit.lock")["files"]
    assert package["wheels"] == [{"filename": WHEEL, "hash": f"sha256:{entry['sha256']}"}]


def test_the_installed_kit_is_licensed_under_mit() -> None:
    assert metadata.metadata("papaia-kit")["License-Expression"] == "MIT"


def _license_rows(name: str) -> list[list[str]]:
    text = (ROOT / "THIRD_PARTY_LICENSES.md").read_text(encoding="utf-8")
    rows = [[cell.strip() for cell in line.strip("|").split("|")] for line in text.splitlines()]
    return [row for row in rows if row and row[0] == name]


@pytest.mark.parametrize("name", ["papaia-kit", "`@papaia/kit`"])
def test_the_license_list_names_the_locked_kit_as_mit(name: str) -> None:
    rows = _license_rows(name)
    assert rows, name
    for row in rows:
        assert row[1] == VERSION
        assert row[2] == "MIT"
        assert "NOTICE" not in " ".join(row)
        assert "Apache" not in " ".join(row)


def test_the_vendored_npm_package_carries_the_kit_license() -> None:
    with tarfile.open(VENDOR / "js" / TARBALL) as archive:
        license_text = archive.extractfile("package/LICENSE")
        assert license_text is not None
        assert license_text.read().decode().startswith("MIT License")
        assert "package/NOTICE" not in archive.getnames()


def test_every_lock_is_the_release_build_record_of_the_final_kit() -> None:
    """Commit, build time and checksums equal the kit's release build record."""
    product = _lock(VENDOR / "kit.lock")
    assert (product["commit"], product["source_date_epoch"]) == (COMMIT, SOURCE_DATE_EPOCH)
    assert _lock(TOOLS / "kit.lock")["commit"] == COMMIT
    assert _lock(VENDOR / "js" / "kit-js.lock")["commit"] == COMMIT
    for path in (VENDOR / "kit.lock", TOOLS / "kit.lock", VENDOR / "js" / "kit-js.lock"):
        for entry in _lock(path)["files"]:
            assert entry["sha256"] == RELEASE_SHA256[Path(entry["path"]).name], path


@pytest.mark.parametrize(
    "path",
    [
        f"vendor/papaia-kit/{VERSION}/{WHEEL}",
        f"tools/kit/{WHEEL}",
        f"vendor/papaia-kit/js/{TARBALL}",
    ],
)
def test_the_vendored_kit_files_are_the_release_build_files(path: str) -> None:
    assert _sha256(ROOT / path) == RELEASE_SHA256[Path(path).name]


def test_no_file_names_a_superseded_kit_build() -> None:
    """Kit builds before the final 0.1.0 are named only in the changelog's history."""
    # in parts, so this file does not name them either
    old_commits = ("0ce" + "4127", "849" + "e344")
    old_version = re.compile(r"(?<![0-9.])0\.1\.[12](?![0-9])")
    hits = []
    for name in _tracked_text_files():
        if Path(name).name == "CHANGELOG.md" or ROOT / name == Path(__file__).resolve():
            continue
        lines = (ROOT / name).read_text(encoding="utf-8", errors="ignore").splitlines()
        for number, line in enumerate(lines, 1):
            old_build = any(c in line for c in old_commits)
            if old_build or ("kit" in line.lower() and old_version.search(line)):
                hits.append(f"{name}:{number}")
    assert hits == []


def _tracked_text_files() -> list[str]:
    listed = subprocess.run(
        ["git", "ls-files", "-z"], cwd=ROOT, check=True, capture_output=True
    ).stdout.decode()
    binary = {".whl", ".tgz", ".gz", ".png", ".jpg", ".ico", ".woff2"}
    names = [name for name in listed.split("\0") if name and Path(name).suffix not in binary]
    return [name for name in names if (ROOT / name).is_file()]
