"""Every app under ``apps/`` is held to the gate of the pull request run (FLO-48-A5).

An app is a directory ``apps/<name>`` with a ``package.json`` in it or below
it (a workspace; ``node_modules`` and hidden directories are not read). From
the change that adds it, the repository must carry for it:

* a make target ``<name>-test`` whose recipe runs the unit tests with a line
  coverage threshold of at least :data:`MIN_LINES` percent
  (``--coverage.thresholds.lines=<n>``); every threshold the recipe names
  must reach it, since a later one overrides an earlier one;
* a make target ``<name>-e2e`` whose recipe runs the browser tests
  (``playwright test``);
* jobs of ``.github/workflows/ci.yml`` that run both targets on every change:
  no condition on the job, not allowed to fail, no failure hidden;
* ``.github/workflows/ci.yml`` starting on every pull request: the trigger
  ``pull_request`` without a filter on paths, branches or types.

Comment lines of a recipe do not count.

Without an app the check passes and says so; it never stands in for a test.
Standard library and PyYAML only.

Usage: uv run python scripts/check_ci_surfaces.py [--root DIR]
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
MIN_LINES = 70.0
_TARGET = re.compile(r"^([A-Za-z0-9_-]+):(?!=)")
_THRESHOLD = re.compile(r"--coverage\.thresholds\.lines[= ](\d+(?:\.\d+)?)")
_APP = re.compile(r"[a-z][a-z0-9-]{0,62}")
_FILTERS = ("paths", "paths-ignore", "branches", "branches-ignore", "types")


def apps(root: Path) -> list[str]:
    base = root / "apps"
    if not base.is_dir():
        return []
    return sorted(p.name for p in base.iterdir() if p.is_dir() and _has_package(p))


def _has_package(directory: Path) -> bool:
    for _, dirs, files in os.walk(directory):
        if "package.json" in files:
            return True
        dirs[:] = [d for d in dirs if d != "node_modules" and not d.startswith(".")]
    return False


def recipes(makefile: Path) -> dict[str, str]:
    """Target -> recipe text of the Makefile, without its comment lines."""
    found: dict[str, list[str]] = {}
    current: str | None = None
    lines = makefile.read_text(encoding="utf-8").splitlines() if makefile.is_file() else []
    for line in lines:
        if line.startswith("\t") and current is not None:
            if not line.strip().lstrip("@-+").lstrip().startswith("#"):
                found[current].append(line.strip())
            continue
        match = None if line.startswith(".PHONY") else _TARGET.match(line)
        current = match.group(1) if match else None
        if current is not None:
            found[current] = []
    return {target: "\n".join(body) for target, body in found.items()}


def _on_every_pull_request(workflow: object) -> bool:
    """The workflow starts on a pull request, whatever it changes."""
    if not isinstance(workflow, dict):
        return False
    # YAML 1.1 reads the key `on` as the boolean True.
    on = workflow.get("on", workflow.get(True))
    if isinstance(on, str):
        return on == "pull_request"
    if isinstance(on, list):
        return "pull_request" in on
    if not isinstance(on, dict) or "pull_request" not in on:
        return False
    event = on["pull_request"]
    if event is None:
        return True
    return isinstance(event, dict) and not any(key in event for key in _FILTERS)


def _required_run(workflow: object, command: str) -> bool:
    """A job of the workflow runs ``command`` on every change and may not fail."""
    jobs = workflow.get("jobs") if isinstance(workflow, dict) else None
    for job in (jobs if isinstance(jobs, dict) else {}).values():
        if not isinstance(job, dict) or "if" in job or "continue-on-error" in job:
            continue
        steps = job.get("steps")
        for step in steps if isinstance(steps, list) else []:
            if not isinstance(step, dict) or "if" in step or "continue-on-error" in step:
                continue
            for line in str(step.get("run", "")).splitlines():
                if line.strip() == command:
                    return True
    return False


def scan(root: Path) -> list[str]:
    findings: list[str] = []
    names = apps(root)
    if not names:
        return findings
    targets = recipes(root / "Makefile")
    ci = root / ".github" / "workflows" / "ci.yml"
    try:
        workflow = yaml.safe_load(ci.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError):
        workflow = None
        findings.append(".github/workflows/ci.yml: cannot be read")
    if workflow is not None and not _on_every_pull_request(workflow):
        findings.append(
            ".github/workflows/ci.yml: does not start on every pull request"
            " (pull_request without a filter on paths, branches or types)"
        )
    for name in names:
        if not _APP.fullmatch(name):
            findings.append(f"apps/{name}: the name is not lower-case letters, digits and -")
            continue
        unit, browser = f"{name}-test", f"{name}-e2e"
        if unit not in targets:
            findings.append(f"Makefile: no target {unit} for apps/{name}")
        else:
            thresholds = _THRESHOLD.findall(targets[unit])
            if not thresholds:
                findings.append(f"Makefile: {unit} sets no line coverage threshold")
            findings += [
                f"Makefile: {unit} asks for {value} % of the lines, below 70 %"
                for value in thresholds
                if float(value) < MIN_LINES
            ]
        if browser not in targets:
            findings.append(f"Makefile: no target {browser} for apps/{name}")
        elif "playwright test" not in targets[browser]:
            findings.append(f"Makefile: {browser} does not run the browser tests")
        findings += [
            f".github/workflows/ci.yml: no required job runs `make {target}`"
            for target in (unit, browser)
            if not _required_run(workflow, f"make {target}")
        ]
    return findings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Gate of the apps in the pull request run")
    parser.add_argument("--root", type=Path, default=REPO_ROOT)
    args = parser.parse_args(argv)
    findings = scan(args.root)
    if findings:
        print(
            "An app is not held to the gate of the pull request run (FLO-48-A5):", file=sys.stderr
        )
        print("\n".join(findings), file=sys.stderr)
        return 1
    names = apps(args.root)
    if names:
        print(f"check-ci-surfaces: {', '.join(names)} with unit and browser tests in the run.")
    else:
        print("check-ci-surfaces: no app under apps/; nothing is held to the gate yet.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
