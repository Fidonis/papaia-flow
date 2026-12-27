"""A release names one version everywhere and ships its notices (FLO-47, PLT-37, PLT-40).

The version of the release is the ``version`` of the add-on manifest
(``deploy/papaia-addon/papaia-app.yaml``). The check fails when

* a shipped manifest names another version: the Python projects of the
  repository (root, ``packages/*``, the standalone edition), their entries in
  the uv lock files, the console's ``package.json`` and ``package-lock.json``,
  the component ``papaia-flow`` of the add-on manifest and the edition's
  ``VERSION`` file;
* a delivery names the Flow image under another tag;
* a changelog has no dated section ``## [X.Y.Z] - YYYY-MM-DD`` for the version,
  or its ``[Unreleased]`` section is not above that section;
* the README calls the repository pre-alpha or lacks the sections
  ``Installation`` and ``Upgrade`` with the links to both handbooks;
* ``NOTICE`` is missing, ``THIRD_PARTY_LICENSES.md`` says nothing has shipped
  or lacks an image the deliveries pin, or the Flow image does not carry
  ``LICENSE``, ``NOTICE`` and ``THIRD_PARTY_LICENSES.md``.

Entries under ``[Unreleased]`` are the normal state between two releases, so
``make lint`` accepts them. ``--final`` (``make check-release-final``, run by
the release job of the version tag before anything is pushed) also fails when a
changelog still lists entries under ``[Unreleased]``.

Without ``editions/`` (``make core-isolated``) the edition's files are not read.

Usage: uv run python scripts/check_release.py [--root DIR] [--final]
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import tomllib
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
MANIFEST = "deploy/papaia-addon/papaia-app.yaml"
EDITION_DIR = "editions/standalone"
FLOW_IMAGE = "ghcr.io/fidonis/papaia-flow"
# The images built here; each carries the version of the release.
OWN_IMAGES = (FLOW_IMAGE, f"{FLOW_IMAGE}-postgres")
CHANGELOGS = ("CHANGELOG.md", "deploy/papaia-addon/CHANGELOG.md")
DELIVERIES = (
    "deploy/papaia-addon/docker-compose.yml",
    "deploy/papaia-addon/.env.example",
    f"{EDITION_DIR}/docker-compose.yml",
    f"{EDITION_DIR}/.env.example",
)
HANDBOOKS = ("deploy/papaia-addon/README.md", f"{EDITION_DIR}/docs/handbuch.md")
DOCKERFILE = "deploy/images/flow/Dockerfile"
POSTGRES_DOCKERFILE = "deploy/images/postgres/Dockerfile"
NOTICES = ("LICENSE", "NOTICE", "THIRD_PARTY_LICENSES.md")
NOTICE_DIR = "/usr/share/doc/papaia-flow/"
_SEMVER = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+$")
_IMAGE_REF = re.compile(r"([a-z0-9][a-z0-9./_-]*):([A-Za-z0-9._-]+)@sha256:[0-9a-f]{64}")


def _read(root: Path, name: str) -> str | None:
    try:
        return (root / name).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def release_version(root: Path) -> str | None:
    text = _read(root, MANIFEST)
    try:
        data: Any = yaml.safe_load(text) if text is not None else None
    except yaml.YAMLError:
        return None
    version = str(data.get("version")) if isinstance(data, dict) else ""
    return version if _SEMVER.match(version) else None


def _has_edition(root: Path) -> bool:
    return (root / EDITION_DIR).is_dir()


def _pyprojects(root: Path) -> list[str]:
    names = ["pyproject.toml"]
    names += sorted(p.relative_to(root).as_posix() for p in root.glob("packages/*/pyproject.toml"))
    if _has_edition(root):
        names.append(f"{EDITION_DIR}/pyproject.toml")
    return names


def _lock_members(text: str) -> dict[str, str]:
    """Name and version of the projects of this repository in a uv lock file."""
    data = tomllib.loads(text)
    return {
        str(p["name"]): str(p.get("version"))
        for p in data.get("package", [])
        if {"editable", "virtual"} & set(p.get("source", {}))
    }


def check_versions(root: Path, version: str) -> list[str]:
    findings = _check_python(root, version)
    findings += _check_console(root, version)
    findings += _check_manifest_component(root, version)
    if _has_edition(root):
        found = (_read(root, f"{EDITION_DIR}/VERSION") or "").strip()
        if found != version:
            findings.append(f"{EDITION_DIR}/VERSION: {found or 'missing'} is not {version}")
    for name in DELIVERIES:
        if name.startswith(EDITION_DIR) and not _has_edition(root):
            continue
        text = _read(root, name) or ""
        tags = {tag for image, tag in _IMAGE_REF.findall(text) if image == FLOW_IMAGE}
        if not tags:
            findings.append(f"{name}: names no {FLOW_IMAGE} image")
        for image, tag in sorted(set(_IMAGE_REF.findall(text))):
            if image in OWN_IMAGES and tag != version:
                findings.append(f"{name}: {image}:{tag} is not {version}")
    return findings


def _check_python(root: Path, version: str) -> list[str]:
    """The Python projects of the repository and their entries in the uv lock files."""
    findings: list[str] = []
    for name in _pyprojects(root):
        text = _read(root, name)
        if text is None:
            findings.append(f"{name}: cannot be read")
            continue
        found = tomllib.loads(text).get("project", {}).get("version")
        if found != version:
            findings.append(f"{name}: version {found} is not {version}")
    locks = ["uv.lock"] + ([f"{EDITION_DIR}/uv.lock"] if _has_edition(root) else [])
    for name in locks:
        text = _read(root, name)
        if text is None:
            findings.append(f"{name}: cannot be read")
            continue
        for member, found in sorted(_lock_members(text).items()):
            if found != version:
                findings.append(f"{name}: {member} {found} is not {version}")
    return findings


def _check_console(root: Path, version: str) -> list[str]:
    findings: list[str] = []
    package = json.loads(_read(root, "apps/console/package.json") or "{}")
    if package.get("version") != version:
        findings.append(
            f"apps/console/package.json: version {package.get('version')} is not {version}"
        )
    lock = json.loads(_read(root, "apps/console/package-lock.json") or "{}")
    for where, found in (
        ("", lock.get("version")),
        (' packages[""]', lock.get("packages", {}).get("", {}).get("version")),
    ):
        if found != version:
            findings.append(
                f"apps/console/package-lock.json{where}: version {found} is not {version}"
            )
    return findings


def _check_manifest_component(root: Path, version: str) -> list[str]:
    data = yaml.safe_load(_read(root, MANIFEST) or "{}") or {}
    flow = [
        c
        for c in data.get("components", [])
        if isinstance(c, dict) and c.get("id") == "papaia-flow"
    ]
    if not flow or str(flow[0].get("version")) != version:
        found = flow[0].get("version") if flow else "missing"
        return [f"{MANIFEST}: component papaia-flow {found} is not {version}"]
    return []


def _section(text: str, heading: str) -> str | None:
    match = re.search(
        rf"^## {re.escape(heading)}[^\n]*\n(.*?)(?=^## |\Z)", text, re.MULTILINE | re.DOTALL
    )
    return match.group(1) if match else None


def check_changelogs(root: Path, version: str, *, final: bool = False) -> list[str]:
    """The dated section of the version; with ``final`` also an empty ``[Unreleased]``."""
    findings: list[str] = []
    dated = re.compile(rf"^## \[{re.escape(version)}\] - \d{{4}}-\d{{2}}-\d{{2}}$", re.MULTILINE)
    for name in CHANGELOGS:
        text = _read(root, name)
        if text is None:
            findings.append(f"{name}: cannot be read")
            continue
        sections = list(dated.finditer(text))
        if len(sections) != 1:
            findings.append(f"{name}: no single dated section ## [{version}] - YYYY-MM-DD")
        heading = re.search(r"^## \[Unreleased\]", text, re.MULTILINE)
        if heading is not None and sections and heading.start() > sections[0].start():
            findings.append(f"{name}: [Unreleased] is not above ## [{version}]")
        unreleased = _section(text, "[Unreleased]")
        if final and unreleased is not None and re.search(r"^\s*[-*] ", unreleased, re.MULTILINE):
            findings.append(f"{name}: entries are left under [Unreleased]")
    return findings


def check_readme(root: Path) -> list[str]:
    text = _read(root, "README.md") or ""
    findings: list[str] = []
    if re.search(r"pre-alpha", text, re.IGNORECASE):
        findings.append("README.md: still calls the repository pre-alpha")
    handbooks = [h for h in HANDBOOKS if not h.startswith(EDITION_DIR) or _has_edition(root)]
    for heading in ("Installation", "Upgrade"):
        section = _section(text, heading)
        if section is None:
            findings.append(f"README.md: no section {heading}")
            continue
        for handbook in handbooks:
            if f"]({handbook}" not in section:
                findings.append(f"README.md: the section {heading} does not link {handbook}")
    return findings


def check_notices(root: Path, pinned: list[str]) -> list[str]:
    findings: list[str] = []
    if not (root / "NOTICE").is_file():
        findings.append("NOTICE: missing")
    text = _read(root, "THIRD_PARTY_LICENSES.md") or ""
    if re.search(r"has not shipped", text):
        findings.append("THIRD_PARTY_LICENSES.md: says that nothing has shipped")
    rows = [line for line in text.splitlines() if line.startswith("| `")]
    for ref in pinned:
        image, tag = ref.rsplit("@", 1)[0].rsplit(":", 1)
        tag = tag.removeprefix("v")
        if not any(row.startswith(f"| `{image}` | {tag} |") for row in rows):
            findings.append(f"THIRD_PARTY_LICENSES.md: no row | `{image}` | {tag} |")
    dockerfile = _read(root, DOCKERFILE) or ""
    copies = [
        line for line in dockerfile.splitlines() if line.startswith("COPY ") and NOTICE_DIR in line
    ]
    for name in NOTICES:
        if not any(f" {name} " in f" {line} " for line in copies):
            findings.append(f"{DOCKERFILE}: does not copy {name} to {NOTICE_DIR}")
    for line in copies:
        mode = re.search(r"--chmod=([0-7]{3,4})\b", line)
        if mode and not int(mode.group(1), 8) & 0o111:
            copy = f"COPY --chmod={mode.group(1)} to {NOTICE_DIR}"
            findings.append(f"{DOCKERFILE}: {copy} leaves the folder without x")
    ignore = (_read(root, ".dockerignore") or "").splitlines()
    for name in NOTICES:
        if f"!{name}" not in ignore:
            findings.append(f".dockerignore: {name} is not in the build context")
    return findings


def pinned_images(root: Path) -> list[str]:
    """Every upstream image a delivery pins or its PostgreSQL image is built from."""
    base = _IMAGE_REF.finditer(_read(root, POSTGRES_DOCKERFILE) or "")
    refs = {match.group(0) for match in base}
    for name in DELIVERIES:
        if name.startswith(EDITION_DIR) and not _has_edition(root):
            continue
        for match in _IMAGE_REF.finditer(_read(root, name) or ""):
            if match.group(1) not in OWN_IMAGES:
                refs.add(match.group(0))
    return sorted(refs)


def scan(root: Path, *, final: bool = False) -> list[str]:
    version = release_version(root)
    if version is None:
        return [f"{MANIFEST}: no version X.Y.Z"]
    return (
        check_versions(root, version)
        + check_changelogs(root, version, final=final)
        + check_readme(root)
        + check_notices(root, pinned_images(root))
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="One version, changelogs, README and notices of a release"
    )
    parser.add_argument("--root", type=Path, default=REPO_ROOT)
    parser.add_argument(
        "--final",
        action="store_true",
        help="the version tag: no changelog may list entries under [Unreleased]",
    )
    args = parser.parse_args(argv)
    findings = scan(args.root, final=args.final)
    for finding in findings:
        print(f"check-release: {finding}", file=sys.stderr)
    if findings:
        return 1
    print(f"check-release: release {release_version(args.root)} is consistent.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
