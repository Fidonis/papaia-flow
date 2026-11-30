"""An app under apps/ is held to the gate of the pull request run (FLO-48-A5)."""

from __future__ import annotations

from pathlib import Path

import pytest

import check_ci_surfaces

MAKEFILE = """\
.PHONY: console-test
console-test: ## Unit tests of the console with the coverage gate
\tcd apps/console && npm ci && npx vitest run --coverage --coverage.thresholds.lines={lines}

.PHONY: console-e2e
console-e2e: ## Browser tests of the console
\tcd apps/console && npm ci && npx playwright test
"""

WORKFLOW = """\
name: CI
on:
  pull_request:
jobs:
  console:
    runs-on: ubuntu-latest
    steps:
      - run: make console-test
      - run: make console-e2e
"""


def _repo(tmp_path: Path, *, makefile: str, workflow: str, app: bool = True) -> Path:
    (tmp_path / "apps").mkdir()
    (tmp_path / "apps" / "README.md").write_text("# apps\n")
    if app:
        (tmp_path / "apps" / "console").mkdir()
        (tmp_path / "apps" / "console" / "package.json").write_text('{"name": "console"}\n')
    (tmp_path / "Makefile").write_text(makefile)
    workflows = tmp_path / ".github" / "workflows"
    workflows.mkdir(parents=True)
    (workflows / "ci.yml").write_text(workflow)
    return tmp_path


def test_a_repository_without_an_app_passes(tmp_path: Path) -> None:
    root = _repo(tmp_path, makefile="", workflow="name: CI\njobs: {}\n", app=False)
    assert check_ci_surfaces.scan(root) == []
    assert check_ci_surfaces.main(["--root", str(root)]) == 0


def test_an_app_with_gate_and_jobs_passes(tmp_path: Path) -> None:
    root = _repo(tmp_path, makefile=MAKEFILE.format(lines=70), workflow=WORKFLOW)
    assert check_ci_surfaces.scan(root) == []


def test_an_app_without_targets_and_jobs_fails(tmp_path: Path) -> None:
    root = _repo(tmp_path, makefile="", workflow="name: CI\njobs: {}\n")
    findings = check_ci_surfaces.scan(root)
    assert any("console-test" in finding for finding in findings), findings
    assert any("console-e2e" in finding for finding in findings), findings
    assert check_ci_surfaces.main(["--root", str(root)]) == 1


@pytest.mark.parametrize("lines", ["69", "0", "69.9"])
def test_a_line_threshold_below_seventy_fails(tmp_path: Path, lines: str) -> None:
    root = _repo(tmp_path, makefile=MAKEFILE.format(lines=lines), workflow=WORKFLOW)
    findings = check_ci_surfaces.scan(root)
    assert any("70" in finding for finding in findings), findings


def test_a_unit_run_without_a_threshold_fails(tmp_path: Path) -> None:
    makefile = MAKEFILE.format(lines=70).replace(" --coverage.thresholds.lines=70", "")
    root = _repo(tmp_path, makefile=makefile, workflow=WORKFLOW)
    assert any("threshold" in finding for finding in check_ci_surfaces.scan(root))


def test_browser_target_without_the_browser_tests_fails(tmp_path: Path) -> None:
    makefile = MAKEFILE.format(lines=70).replace("npx playwright test", "true")
    root = _repo(tmp_path, makefile=makefile, workflow=WORKFLOW)
    assert any("console-e2e" in finding for finding in check_ci_surfaces.scan(root))


@pytest.mark.parametrize(
    "workflow",
    [
        WORKFLOW.replace("      - run: make console-e2e\n", ""),
        WORKFLOW.replace("    runs-on:", "    if: github.event_name == 'push'\n    runs-on:"),
        WORKFLOW.replace("    runs-on:", "    continue-on-error: true\n    runs-on:"),
        WORKFLOW.replace(
            "      - run: make console-test", "      - run: make console-test || true"
        ),
        WORKFLOW.replace(
            "      - run: make console-test",
            "      - continue-on-error: true\n        run: make console-test",
        ),
    ],
)
def test_a_missing_or_optional_job_fails(tmp_path: Path, workflow: str) -> None:
    root = _repo(tmp_path, makefile=MAKEFILE.format(lines=70), workflow=workflow)
    assert check_ci_surfaces.scan(root) != []


def test_a_threshold_in_a_comment_of_the_recipe_does_not_count(tmp_path: Path) -> None:
    makefile = MAKEFILE.format(lines=70).replace(
        " --coverage.thresholds.lines=70",
        "\n\t# npx vitest run --coverage.thresholds.lines=70",
    )
    root = _repo(tmp_path, makefile=makefile, workflow=WORKFLOW)
    assert any("threshold" in finding for finding in check_ci_surfaces.scan(root))


def test_a_later_lower_threshold_fails(tmp_path: Path) -> None:
    makefile = MAKEFILE.format(lines=70).replace(
        "lines=70", "lines=70 --coverage.thresholds.lines=10"
    )
    root = _repo(tmp_path, makefile=makefile, workflow=WORKFLOW)
    assert any("70" in finding for finding in check_ci_surfaces.scan(root))


def test_browser_tests_in_a_comment_of_the_recipe_do_not_count(tmp_path: Path) -> None:
    makefile = MAKEFILE.format(lines=70).replace(
        "cd apps/console && npm ci && npx playwright test", "# npx playwright test\n\ttrue"
    )
    root = _repo(tmp_path, makefile=makefile, workflow=WORKFLOW)
    assert any("console-e2e" in finding for finding in check_ci_surfaces.scan(root))


@pytest.mark.parametrize(
    "trigger",
    [
        "on:\n  push:\n",
        "on:\n  pull_request:\n    paths: [packages/**]\n",
        "on:\n  pull_request:\n    paths-ignore: [apps/**]\n",
        "on:\n  pull_request:\n    branches: [main]\n",
        "on:\n  pull_request:\n    types: [labeled]\n",
    ],
)
def test_a_run_that_does_not_start_on_every_pull_request_fails(
    tmp_path: Path, trigger: str
) -> None:
    workflow = WORKFLOW.replace("on:\n  pull_request:\n", trigger)
    assert workflow != WORKFLOW
    root = _repo(tmp_path, makefile=MAKEFILE.format(lines=70), workflow=workflow)
    findings = check_ci_surfaces.scan(root)
    assert any("every pull request" in finding for finding in findings), findings


def test_an_app_of_a_workspace_is_found(tmp_path: Path) -> None:
    root = _repo(tmp_path, makefile="", workflow=WORKFLOW, app=False)
    nested = root / "apps" / "portal" / "web"
    nested.mkdir(parents=True)
    (nested / "package.json").write_text('{"name": "web"}\n')
    hidden = root / "apps" / "tools" / "node_modules" / "dep"
    hidden.mkdir(parents=True)
    (hidden / "package.json").write_text('{"name": "dep"}\n')
    assert check_ci_surfaces.apps(root) == ["portal"]
    assert any("portal-test" in finding for finding in check_ci_surfaces.scan(root))


def test_this_repository_passes() -> None:
    assert check_ci_surfaces.scan(check_ci_surfaces.REPO_ROOT) == []
