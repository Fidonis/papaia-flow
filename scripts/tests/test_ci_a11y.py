"""The CI job `console-a11y` checks the built console in the browser (FLO-13, PLT-75).

It runs `make console-a11y` (axe with the kit's baseline on every page of
ui/pages.yaml in both themes, at rest and with menus and dialogs open, the
keyboard, the focus outline, reflow at 390 and 320 px, 200 % zoom with forced
text spacing, the editor at 1280 x 800 and its sentence at 320 px) on every
push to a milestone branch and on every pull request into one. Its tools come
from the repository (the vendored kit, the locked npm packages); it needs no
secret.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]


def _job() -> dict[str, Any]:
    workflow = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text("utf-8"))
    job = workflow["jobs"]["console-a11y"]
    assert isinstance(job, dict)
    return job


def _recipe(target: str) -> str:
    lines = (ROOT / "Makefile").read_text("utf-8").splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith(f"{target}:"))
    body = []
    for line in lines[start + 1 :]:
        if not line.startswith("\t"):
            break
        body.append(line.strip())
    return lines[start] + "\n" + "\n".join(body)


def test_job_runs_the_suite_on_pull_requests_into_a_milestone_branch() -> None:
    job = _job()
    condition = str(job.get("if", ""))
    assert "github.event_name != 'pull_request'" in condition
    assert "startsWith(github.base_ref, 'releases/')" in condition
    runs = "\n".join(str(step.get("run", "")) for step in job["steps"])
    assert "make console-a11y" in runs
    assert "uv sync --locked" in runs
    assert job.get("timeout-minutes")


def test_job_uses_pinned_actions_and_no_secret() -> None:
    job = _job()
    uses = [str(step.get("uses", "")) for step in job["steps"]]
    assert all(re.fullmatch(r"[a-z0-9-]+/[a-z0-9-]+@[0-9a-f]{40}", u) for u in uses if u)
    assert "secrets." not in json.dumps(job)
    for step in job["steps"]:
        if str(step.get("uses", "")).startswith("actions/checkout@"):
            assert step.get("with", {}).get("persist-credentials") is False


def test_target_builds_the_console_and_installs_the_kit_tools_first() -> None:
    recipe = _recipe("console-a11y")
    assert re.match(r"console-a11y: .*\bdesign-tools\b", recipe)
    assert re.match(r"console-a11y: .*\bconsole-build\b", recipe)
    assert "tsconfig.a11y.json" in recipe
    assert "playwright test --config playwright.a11y.config.ts" in recipe


def test_suite_covers_every_check_of_the_ticket() -> None:
    suite = ROOT / "apps" / "console" / "e2e-a11y"
    specs = {p.name for p in suite.glob("*.spec.ts")}
    wanted = {"pages", "keyboard", "editor", "tasks", "planted"}
    assert {f"{name}.spec.ts" for name in wanted} <= specs
    pages = (suite / "pages.spec.ts").read_text("utf-8")
    for width in ("390", "320", "640"):
        assert f"width: {width}" in pages
    assert "TEXT_SPACING" in pages
    assert "1280" in (suite / "editor.spec.ts").read_text("utf-8")
    assert (suite / "fixtures" / "planted.html").is_file()
