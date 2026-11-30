"""A release names one version everywhere and ships its notices (FLO-47, PLT-37, PLT-40)."""

from __future__ import annotations

import json
from pathlib import Path

import check_release as cr
import pytest
import yaml

DIGEST = "sha256:" + "a" * 64
FLOW = f"ghcr.io/fidonis/papaia-flow:0.1.0@{DIGEST}"
POSTGRES = f"postgres:18.7@{DIGEST}"
PROMETHEUS = f"prom/prometheus:v3.16.0@{DIGEST}"
EDGE = f"nginx:1.31.9-alpine@{DIGEST}"

MANIFEST = """\
name: papaia-flow
version: 0.1.0
components:
  - id: papaia-flow
    image_var: PAPAIA_FLOW_IMAGE
    version: "0.1.0"
  - id: postgres
    image_var: PAPAIA_FLOW_POSTGRES_IMAGE
    version: "18.7"
"""
LOCK = """\
version = 1

[[package]]
name = "papaia-flow-repo"
version = "0.1.0"
source = { virtual = "." }

[[package]]
name = "papaia-flow-services"
version = "0.1.0"
source = { editable = "packages/flow-services" }

[[package]]
name = "pyyaml"
version = "6.0.3"
source = { registry = "https://pypi.org/simple" }
"""
EDITION_LOCK = """\
version = 1

[[package]]
name = "papaia-flow-standalone"
version = "0.1.0"
source = { editable = "." }
"""
CHANGELOG = (
    "# Changelog\n\n## [Unreleased]\n\n## [0.1.0] - 2026-11-26\n\n### Added\n\n- First release.\n"
)
README = """\
# papaia Flow

## Installation

[add-on](deploy/papaia-addon/README.md), [standalone](editions/standalone/docs/handbuch.md)

## Upgrade

[add-on](deploy/papaia-addon/README.md), [standalone](editions/standalone/docs/handbuch.md)

## License
"""
THIRD_PARTY = """\
# Third-party licenses

| Image | Version | License |
|---|---|---|
| `postgres` | 18.7 | PostgreSQL |
| `prom/prometheus` | 3.16.0 | Apache-2.0 |
| `nginx` | 1.31.9-alpine | BSD-2-Clause |
"""
DOCKERFILE = """\
FROM scratch AS services
COPY --chmod=a=rX LICENSE NOTICE THIRD_PARTY_LICENSES.md /usr/share/doc/papaia-flow/
"""
DOCKERIGNORE = "**\n!LICENSE\n!NOTICE\n!THIRD_PARTY_LICENSES.md\n"


def _pyproject(name: str, version: str = "0.1.0") -> str:
    return f'[project]\nname = "{name}"\nversion = "{version}"\n'


def _console(version: str = "0.1.0") -> tuple[str, str]:
    package = {"name": "@papaia-flow/console", "version": version}
    lock = {
        "name": "@papaia-flow/console",
        "version": version,
        "packages": {"": {"version": version}},
    }
    return json.dumps(package), json.dumps(lock)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    package, lock = _console()
    files = {
        "deploy/papaia-addon/papaia-app.yaml": MANIFEST,
        "pyproject.toml": _pyproject("papaia-flow-repo"),
        "packages/flow-services/pyproject.toml": _pyproject("papaia-flow-services"),
        "editions/standalone/pyproject.toml": _pyproject("papaia-flow-standalone"),
        "uv.lock": LOCK,
        "editions/standalone/uv.lock": EDITION_LOCK,
        "editions/standalone/VERSION": "0.1.0\n",
        "apps/console/package.json": package,
        "apps/console/package-lock.json": lock,
        "deploy/papaia-addon/docker-compose.yml": (
            f"services:\n  a:\n    image: ${{X:-{FLOW}}}\n  b:\n    image: ${{Y:-{POSTGRES}}}\n"
            f"  c:\n    image: ${{Z:-{PROMETHEUS}}}\n"
        ),
        "deploy/papaia-addon/.env.example": f"PAPAIA_FLOW_IMAGE={FLOW}\n",
        "editions/standalone/docker-compose.yml": (
            f"services:\n  a:\n    image: {FLOW}\n  e:\n    image: {EDGE}\n"
        ),
        "editions/standalone/.env.example": f"PAPAIA_FLOW_IMAGE={FLOW}\n",
        "CHANGELOG.md": CHANGELOG,
        "deploy/papaia-addon/CHANGELOG.md": CHANGELOG,
        "README.md": README,
        "NOTICE": "papaia Flow\n",
        "LICENSE": "MIT\n",
        "THIRD_PARTY_LICENSES.md": THIRD_PARTY,
        "deploy/images/flow/Dockerfile": DOCKERFILE,
        ".dockerignore": DOCKERIGNORE,
    }
    for name, text in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return tmp_path


def _replace(repo: Path, name: str, old: str, new: str) -> None:
    path = repo / name
    text = path.read_text(encoding="utf-8")
    assert old in text
    path.write_text(text.replace(old, new), encoding="utf-8")


def test_a_consistent_release_passes(repo: Path) -> None:
    assert cr.scan(repo) == []


@pytest.mark.parametrize(
    ("name", "message"),
    [
        ("pyproject.toml", "pyproject.toml: version 0.0.0 is not 0.1.0"),
        (
            "packages/flow-services/pyproject.toml",
            "packages/flow-services/pyproject.toml: version 0.0.0",
        ),
        ("editions/standalone/pyproject.toml", "editions/standalone/pyproject.toml: version 0.0.0"),
    ],
)
def test_a_python_project_with_another_version_fails(repo: Path, name: str, message: str) -> None:
    _replace(repo, name, 'version = "0.1.0"', 'version = "0.0.0"')
    assert any(f.startswith(message) for f in cr.scan(repo))


def test_a_lock_entry_of_a_project_with_another_version_fails(repo: Path) -> None:
    _replace(
        repo,
        "uv.lock",
        'version = "0.1.0"\nsource = { virtual',
        'version = "0.0.0"\nsource = { virtual',
    )
    assert "uv.lock: papaia-flow-repo 0.0.0 is not 0.1.0" in cr.scan(repo)


def test_a_lock_entry_of_a_dependency_is_not_a_version_of_flow(repo: Path) -> None:
    assert not any("pyyaml" in f for f in cr.scan(repo))


def test_the_edition_lock_is_checked(repo: Path) -> None:
    _replace(repo, "editions/standalone/uv.lock", '"0.1.0"', '"0.0.0"')
    assert "editions/standalone/uv.lock: papaia-flow-standalone 0.0.0 is not 0.1.0" in cr.scan(repo)


def test_the_console_versions_are_checked(repo: Path) -> None:
    package, lock = _console("0.0.0")
    (repo / "apps/console/package.json").write_text(package, encoding="utf-8")
    (repo / "apps/console/package-lock.json").write_text(lock, encoding="utf-8")
    findings = cr.scan(repo)
    assert "apps/console/package.json: version 0.0.0 is not 0.1.0" in findings
    assert "apps/console/package-lock.json: version 0.0.0 is not 0.1.0" in findings
    assert 'apps/console/package-lock.json packages[""]: version 0.0.0 is not 0.1.0' in findings


def test_the_flow_component_of_the_manifest_is_checked(repo: Path) -> None:
    _replace(repo, "deploy/papaia-addon/papaia-app.yaml", 'version: "0.1.0"', 'version: "0.0.9"')
    assert any("component papaia-flow 0.0.9 is not 0.1.0" in f for f in cr.scan(repo))


def test_a_manifest_without_a_version_fails(repo: Path) -> None:
    _replace(repo, "deploy/papaia-addon/papaia-app.yaml", "version: 0.1.0\n", "")
    assert cr.scan(repo) == ["deploy/papaia-addon/papaia-app.yaml: no version X.Y.Z"]


def test_the_edition_version_file_is_checked(repo: Path) -> None:
    (repo / "editions/standalone/VERSION").write_text("0.0.1\n", encoding="utf-8")
    assert "editions/standalone/VERSION: 0.0.1 is not 0.1.0" in cr.scan(repo)


def test_a_delivery_with_another_flow_tag_fails(repo: Path) -> None:
    _replace(repo, "editions/standalone/.env.example", "papaia-flow:0.1.0", "papaia-flow:0.0.9")
    assert any(
        "editions/standalone/.env.example: ghcr.io/fidonis/papaia-flow:0.0.9" in f
        for f in cr.scan(repo)
    )


def test_a_changelog_without_the_dated_section_fails(repo: Path) -> None:
    _replace(repo, "CHANGELOG.md", "## [0.1.0] - 2026-11-26", "## [0.1.0]")
    assert "CHANGELOG.md: no single dated section ## [0.1.0] - YYYY-MM-DD" in cr.scan(repo)


def _unreleased_entry(repo: Path, name: str = "deploy/papaia-addon/CHANGELOG.md") -> None:
    _replace(repo, name, "## [Unreleased]\n", "## [Unreleased]\n\n### Fixed\n\n- Later.\n")


def test_unreleased_entries_above_the_dated_section_pass_the_lint_check(repo: Path) -> None:
    # After the release every change adds its entry under [Unreleased]; the
    # check that runs on every commit must not reject that.
    _unreleased_entry(repo)
    _unreleased_entry(repo, "CHANGELOG.md")
    assert cr.scan(repo) == []
    assert cr.main(["--root", str(repo)]) == 0


def test_an_unreleased_section_below_the_dated_section_fails(repo: Path) -> None:
    _replace(
        repo,
        "CHANGELOG.md",
        "## [Unreleased]\n\n## [0.1.0] - 2026-11-26\n\n### Added\n\n- First release.\n",
        "## [0.1.0] - 2026-11-26\n\n### Added\n\n- First release.\n\n## [Unreleased]\n",
    )
    assert cr.scan(repo) == ["CHANGELOG.md: [Unreleased] is not above ## [0.1.0]"]


def test_entries_left_under_unreleased_fail_the_final_check(repo: Path) -> None:
    _unreleased_entry(repo)
    assert cr.scan(repo, final=True) == [
        "deploy/papaia-addon/CHANGELOG.md: entries are left under [Unreleased]"
    ]
    assert cr.main(["--root", str(repo), "--final"]) == 1


def test_the_final_check_passes_an_empty_unreleased_section(repo: Path) -> None:
    assert cr.scan(repo, final=True) == []
    assert cr.main(["--root", str(repo), "--final"]) == 0


def test_only_the_release_job_runs_the_final_check() -> None:
    # The final check belongs to the version tag, never to `make lint`.
    root = Path(cr.__file__).resolve().parent.parent
    makefile = (root / "Makefile").read_text(encoding="utf-8")
    lint = next(line for line in makefile.splitlines() if line.startswith("lint:"))
    assert " check-release " in f"{lint} "
    assert "check-release-final" not in lint
    assert "check_release.py --final" in makefile
    workflow = yaml.safe_load((root / ".github/workflows/images.yml").read_text(encoding="utf-8"))
    release = workflow["jobs"]["release"]
    assert release["if"] == "startsWith(github.ref, 'refs/tags/v')"
    steps = [step.get("run", "") for step in release["steps"]]
    assert any("make check-release-final" in run for run in steps)
    for name, job in workflow["jobs"].items():
        if name != "release":
            assert not any("check-release-final" in s.get("run", "") for s in job["steps"])


def test_a_pre_alpha_readme_fails(repo: Path) -> None:
    _replace(repo, "README.md", "# papaia Flow\n", "# papaia Flow\n\n> Status: pre-alpha.\n")
    assert "README.md: still calls the repository pre-alpha" in cr.scan(repo)


def test_a_readme_without_upgrade_fails(repo: Path) -> None:
    _replace(repo, "README.md", "## Upgrade", "## Later")
    assert "README.md: no section Upgrade" in cr.scan(repo)


def test_an_install_section_without_the_standalone_handbook_fails(repo: Path) -> None:
    text = (repo / "README.md").read_text(encoding="utf-8")
    head, tail = text.split("## Upgrade")
    head = head.replace(", [standalone](editions/standalone/docs/handbuch.md)", "")
    (repo / "README.md").write_text(head + "## Upgrade" + tail, encoding="utf-8")
    assert cr.scan(repo) == [
        "README.md: the section Installation does not link editions/standalone/docs/handbuch.md"
    ]


def test_a_missing_notice_fails(repo: Path) -> None:
    (repo / "NOTICE").unlink()
    assert "NOTICE: missing" in cr.scan(repo)


def test_a_license_list_that_says_nothing_shipped_fails(repo: Path) -> None:
    _replace(
        repo,
        "THIRD_PARTY_LICENSES.md",
        "# Third-party licenses\n",
        "# T\n\nFlow has not shipped yet.\n",
    )
    assert "THIRD_PARTY_LICENSES.md: says that nothing has shipped" in cr.scan(repo)


@pytest.mark.parametrize(
    ("row", "image"),
    [
        ("| `nginx` | 1.31.9-alpine | BSD-2-Clause |\n", "| `nginx` | 1.31.9-alpine |"),
        ("| `prom/prometheus` | 3.16.0 | Apache-2.0 |\n", "| `prom/prometheus` | 3.16.0 |"),
    ],
)
def test_a_pinned_image_missing_from_the_license_list_fails(
    repo: Path, row: str, image: str
) -> None:
    _replace(repo, "THIRD_PARTY_LICENSES.md", row, "")
    assert f"THIRD_PARTY_LICENSES.md: no row {image}" in cr.scan(repo)


def test_an_image_without_the_notice_files_fails(repo: Path) -> None:
    _replace(repo, "deploy/images/flow/Dockerfile", " NOTICE ", " ")
    assert cr.scan(repo) == [
        "deploy/images/flow/Dockerfile: does not copy NOTICE to /usr/share/doc/papaia-flow/"
    ]


def test_a_notice_folder_nobody_can_enter_fails(repo: Path) -> None:
    # An octal mode without x is also the mode of the folder COPY creates.
    _replace(repo, "deploy/images/flow/Dockerfile", "--chmod=a=rX", "--chmod=0444")
    assert cr.scan(repo) == [
        "deploy/images/flow/Dockerfile: COPY --chmod=0444 to /usr/share/doc/papaia-flow/ "
        "leaves the folder without x"
    ]


def test_notice_files_outside_the_build_context_fail(repo: Path) -> None:
    _replace(repo, ".dockerignore", "!NOTICE\n", "")
    assert cr.scan(repo) == [".dockerignore: NOTICE is not in the build context"]


def test_the_core_without_the_edition_skips_its_files(repo: Path) -> None:
    for path in sorted((repo / "editions").rglob("*"), reverse=True):
        path.rmdir() if path.is_dir() else path.unlink()
    (repo / "editions").rmdir()
    _replace(repo, "THIRD_PARTY_LICENSES.md", "| `nginx` | 1.31.9-alpine | BSD-2-Clause |\n", "")
    readme = (repo / "README.md").read_text(encoding="utf-8")
    (repo / "README.md").write_text(
        readme.replace(", [standalone](editions/standalone/docs/handbuch.md)", ""), encoding="utf-8"
    )
    assert cr.scan(repo) == []


def test_cli_reports_and_fails(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (repo / "NOTICE").unlink()
    assert cr.main(["--root", str(repo)]) == 1
    assert "check-release: NOTICE: missing" in capsys.readouterr().err


def test_cli_passes_on_a_consistent_release(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert cr.main(["--root", str(repo)]) == 0
    assert "release 0.1.0 is consistent" in capsys.readouterr().out


def test_this_repository_passes() -> None:
    assert cr.scan(cr.REPO_ROOT) == []
