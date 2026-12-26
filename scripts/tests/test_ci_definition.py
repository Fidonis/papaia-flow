"""The required checks of the pull request run (PLT-38, PLT-40, TS-11).

The pull request run holds only checks that pass without an environment of
their own; the smoke test against the development stack runs at the pairing
level. Secret scan over the history, the kit's word check, the kit's static
suite and the license check over every lock file are part of it.
"""

from __future__ import annotations

import ast
import hashlib
import re
import subprocess
import tomllib
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"
KIT = ROOT / "tools" / "kit"
HEX64 = re.compile(r"^[0-9a-f]{64}$")
# Shared by every runner instance of the host; no temporary file is created in it.
SMOKE_LOCK = "/tmp/papaia-flow-bundle-smoke.lock"  # noqa: S108
FINGERPRINT = re.compile(r"^(?:[0-9a-f]{40}:)?[^:\s]+:[a-z0-9-]+:[0-9]+$")


def _workflow(name: str) -> dict[str, Any]:
    data = yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def _triggers(workflow: dict[str, Any]) -> set[str]:
    # YAML 1.1 reads the key `on` as the boolean True.
    on = workflow["on"] if "on" in workflow else workflow[True]  # type: ignore[index]
    if isinstance(on, str):
        return {on}
    assert isinstance(on, dict)
    return set(on)


def _runs(job: dict[str, Any]) -> list[str]:
    return [str(step["run"]) for step in job.get("steps", []) if "run" in step]


def _make_rules() -> dict[str, tuple[list[str], list[str]]]:
    """Target -> (prerequisites, recipe lines) of the Makefile."""
    rules: dict[str, tuple[list[str], list[str]]] = {}
    current: str | None = None
    for line in (ROOT / "Makefile").read_text(encoding="utf-8").splitlines():
        if line.startswith("\t") and current is not None:
            rules[current][1].append(line.strip())
            continue
        current = None
        match = re.match(r"^([A-Za-z0-9_-]+):(?!=)\s*([^#]*)", line)
        if match and not line.startswith(".PHONY"):
            current = match.group(1)
            rules[current] = (match.group(2).split(), [])
    return rules


def test_pull_request_run_starts_no_development_stack() -> None:
    ci = _workflow("ci.yml")
    assert "pull_request" in _triggers(ci)
    for name, job in ci["jobs"].items():
        for run in _runs(job):
            for target in ("dev-up", "dev-smoke", "dev-reset", "dev-flow-up"):
                assert f"make {target}" not in run, f"job {name} starts the development stack"


def test_development_smoke_runs_at_the_pairing_level() -> None:
    pairing = _workflow("nightly.yml")
    assert _triggers(pairing) <= {"schedule", "workflow_dispatch"}
    jobs = [job for job in pairing["jobs"].values() if "make dev-smoke" in "\n".join(_runs(job))]
    assert len(jobs) == 1
    (job,) = jobs
    runs = "\n".join(_runs(job))
    assert "make dev-up" in runs
    stop = [s for s in job["steps"] if s.get("run") == "make dev-reset"]
    assert stop and stop[0].get("if") == "always()"


def test_smoke_tests_are_deselected_from_the_unit_run() -> None:
    smoke = ast.parse((ROOT / "deploy" / "tests" / "test_dev_smoke.py").read_text())
    marks = [
        node
        for node in ast.walk(smoke)
        if isinstance(node, ast.Attribute)
        and node.attr == "pairing"
        and isinstance(node.value, ast.Attribute)
        and node.value.attr == "mark"
    ]
    assert marks, "test_dev_smoke.py carries no pytest.mark.pairing"
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text())
    markers = pyproject["tool"]["pytest"]["ini_options"]["markers"]
    assert any(m.startswith("pairing:") for m in markers)
    rules = _make_rules()
    assert any('-m "not pairing"' in line for line in rules["test"][1])
    assert any("-m pairing" in line for line in rules["dev-smoke"][1])


def test_secret_scan_reads_the_full_history() -> None:
    ci = _workflow("ci.yml")
    assert HEX64.match(str(ci["env"]["GITLEAKS_SHA256"]))
    assert re.match(r"^\d+\.\d+\.\d+$", str(ci["env"]["GITLEAKS_VERSION"]))
    job = ci["jobs"]["secrets"]
    checkout = job["steps"][0]
    assert checkout["uses"].startswith("actions/checkout@")
    assert checkout["with"]["fetch-depth"] == 0
    assert checkout["with"]["persist-credentials"] is False
    runs = "\n".join(_runs(job))
    assert "sha256sum -c" in runs
    assert "make secrets" in runs
    recipe = "\n".join(_make_rules()["secrets"][1])
    assert "gitleaks" in recipe
    assert "--redact" in recipe
    assert "--config .gitleaks.toml" in recipe


def test_secret_scan_exceptions_are_narrow() -> None:
    config = tomllib.loads((ROOT / ".gitleaks.toml").read_text())
    assert config["extend"] == {"useDefault": True}
    for allow in config.get("allowlists", []):
        assert allow["regexTarget"] == "secret"
        assert allow.get("description")
        assert set(allow) <= {"description", "regexTarget", "regexes"}
        for regex in allow["regexes"]:
            assert regex.startswith("^") and regex.endswith("$"), regex
    reason = False
    for line in (ROOT / ".gitleaksignore").read_text().splitlines():
        if not line.strip():
            reason = False
        elif line.startswith("#"):
            reason = True
        else:
            assert FINGERPRINT.match(line), line
            assert reason, f"{line} has no reason above it"


def test_lint_runs_the_kit_checks() -> None:
    rules = _make_rules()
    lint = rules["lint"][0]
    for target in ("check-words", "check-static", "check-licenses"):
        assert target in lint
    words = rules["check-words"][1]
    assert any("repo words --baseline words-baseline.toml" in line for line in words)
    static = "\n".join(rules["check-static"][1])
    assert "conformance static" in static
    assert "packages/*/src" in static
    assert "editions/standalone/src" in static
    licenses = "\n".join(rules["check-licenses"][1])
    assert "package-lock.json" in licenses
    assert "licenses check --npm-lock" in licenses


def test_lint_checks_the_manifest_against_the_kit() -> None:
    # Manifest conformance of the kit over the add-on manifest (PLT-08, V-09).
    rules = _make_rules()
    assert "check-manifest" in rules["lint"][0]
    recipe = "\n".join(rules["check-manifest"][1])
    assert "conformance manifest deploy/papaia-addon/papaia-app.yaml" in recipe


@pytest.mark.parametrize("name", ["static-exceptions.toml", "license-exceptions.toml"])
def test_exception_lists_exist(name: str) -> None:
    data = tomllib.loads((ROOT / name).read_text())
    assert data["version"] == 1


def test_kit_is_vendored_with_its_hash() -> None:
    lock = tomllib.loads((KIT / "kit.lock").read_text())
    assert re.match(r"^[0-9a-f]{40}$", lock["commit"])
    (entry,) = lock["files"]
    wheel = ROOT / entry["path"]
    assert wheel.parent == KIT
    assert hashlib.sha256(wheel.read_bytes()).hexdigest() == entry["sha256"]
    project = tomllib.loads((KIT / "pyproject.toml").read_text())
    assert f"papaia-kit=={lock['version']}" in project["project"]["dependencies"]
    assert project["tool"]["uv"]["sources"]["papaia-kit"] == {"path": wheel.name}
    uv_lock = (KIT / "uv.lock").read_text()
    assert f"sha256:{entry['sha256']}" in uv_lock


def test_lint_runs_the_catalog_consumer_suite_with_the_reader_of_the_services() -> None:
    """The services read the platform catalog with the locked contract
    package of the product, not with the check tool under tools/kit."""
    rules = _make_rules()
    assert "check-catalog-consumer" in rules["lint"][0]
    recipe = "\n".join(rules["check-catalog-consumer"][1])
    assert "$(UV_RUN) papaia-kit conformance catalog-consumer" in recipe
    assert "tools/kit" not in recipe


def _jobs_running(workflow: dict[str, Any], command: str) -> list[dict[str, Any]]:
    return [job for job in workflow["jobs"].values() if command in "\n".join(_runs(job))]


def test_lint_checks_the_bundle_and_the_gate_of_the_apps() -> None:
    """Bundle completeness and the gate of the apps are part of every run (FLO-48)."""
    rules = _make_rules()
    for target in ("check-bundle", "check-ci-surfaces"):
        assert target in rules["lint"][0]
    assert any("scripts/check_addon_bundle.py" in line for line in rules["check-bundle"][1])
    assert any("scripts/check_ci_surfaces.py" in line for line in rules["check-ci-surfaces"][1])


def test_pull_request_run_builds_the_core_without_the_edition() -> None:
    (job,) = _jobs_running(_workflow("ci.yml"), "make core-isolated")
    assert "if" not in job


def test_pull_request_run_checks_the_standalone_edition_in_a_container() -> None:
    (job,) = _jobs_running(_workflow("ci.yml"), "make standalone-smoke")
    assert "if" not in job
    runs = "\n".join(_runs(job))
    assert "make edition-lint" in runs
    assert "make edition-test" in runs
    rules = _make_rules()
    recipe = "\n".join(rules["standalone-smoke"][1])
    assert "deploy/images/flow/Dockerfile" in recipe
    assert "$(EDITION_DIR)/tests/container-smoke.sh" in recipe


def test_bundle_smoke_against_an_identity_provider_is_a_required_check() -> None:
    """The bundle as shipped next to a real identity provider runs on every pull
    request and every push to a milestone branch (FLO-48-A2, FLO-44-A1), and
    again every night. Runs on one host share the project name, the image tag
    and the subnets of the smoke, so they take turns under one lock."""
    ci = _workflow("ci.yml")
    assert "pull_request" in _triggers(ci)
    on = ci["on"] if "on" in ci else ci[True]  # type: ignore[index]
    assert "releases/**" in on["push"]["branches"]
    for workflow in (ci, _workflow("nightly.yml")):
        (job,) = _jobs_running(workflow, "make addon-smoke")
        assert "if" not in job
        (line,) = [run for run in _runs(job) if "make addon-smoke" in run]
        assert line.startswith("flock --timeout ")
        assert line.endswith(f"{SMOKE_LOCK} make addon-smoke")
    rules = _make_rules()
    assert "deploy/papaia-addon/tests/smoke.sh" in rules["addon-smoke"][1]


def test_the_schedule_starts_the_nightly_run_on_every_milestone_branch() -> None:
    """A schedule fires on the default branch only (FLOW-R6, E2E-R2): one job
    there starts the full nightly workflow on each releases/x.y.z branch; it is
    the only job that may start a workflow, and only on the schedule."""
    nightly = _workflow("nightly.yml")
    assert nightly["permissions"] == {"contents": "read"}
    (job,) = _jobs_running(nightly, "scripts/dispatch_nightly.py")
    assert job["if"] == "github.event_name == 'schedule'"
    assert job["permissions"] == {"actions": "write", "contents": "read"}
    assert "--workflow nightly.yml" in "\n".join(_runs(job))
    for name, other in nightly["jobs"].items():
        if other is not job:
            assert "if" not in other, name
            assert "permissions" not in other, name


@pytest.mark.parametrize(
    "name", ["ci.yml", "images.yml", "nightly.yml", "providers.yml", "upstream.yml"]
)
def test_no_job_may_fail_or_hide_a_failure(name: str) -> None:
    """FLO-48-A1: no job is marked as allowed to fail."""
    for job_name, job in _workflow(name)["jobs"].items():
        assert "continue-on-error" not in job, job_name
        for step in job.get("steps", []):
            assert "continue-on-error" not in step, job_name
            assert "|| true" not in str(step.get("run", "")), job_name


_MKTEMP = re.compile(r"\bmktemp\b([^)|;&\n]*)")


def _mktemp_templates(text: str) -> list[tuple[int, list[str]]]:
    """Line number and the templates of every mktemp call in ``text``."""
    found: list[tuple[int, list[str]]] = []
    for number, line in enumerate(text.splitlines(), start=1):
        if line.lstrip().startswith("#"):
            continue
        for match in _MKTEMP.finditer(line):
            words = [word.strip("\"'") for word in match.group(1).split()]
            found.append((number, [word for word in words if not word.startswith("-")]))
    return found


def _shell_sources() -> list[Path]:
    listed = subprocess.run(
        ["git", "ls-files", "-z", "--", "Makefile", "*.sh", "*.mk", ".github/workflows/*.yml"],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return [ROOT / name for name in listed.split("\0") if name]


def test_mktemp_templates_of_a_line_are_found() -> None:
    text = 'tmp="$$(mktemp -d -t name)"; other="$(mktemp -d)"\n# mktemp -t ignored\n'
    assert _mktemp_templates(text) == [(1, ["name"]), (1, [])]


def test_temporary_names_are_portable() -> None:
    """A template of mktemp ends in XXXXXX: the hosted run has the GNU tool,
    which refuses ``-t name`` (FLO-48-A1); the BSD tool takes both forms."""
    sources = _shell_sources()
    assert ROOT / "Makefile" in sources
    bad = [
        f"{path.relative_to(ROOT)}:{number}: {template}"
        for path in sources
        for number, templates in _mktemp_templates(path.read_text(encoding="utf-8"))
        for template in templates
        if not template.endswith("XXXXXX")
    ]
    assert bad == []


def _scan_job(name: str) -> dict[str, Any]:
    workflow = _workflow(name)
    jobs = [job for job in workflow["jobs"].values() if "make image-scan" in _runs(job)]
    assert jobs, name
    job = jobs[0]
    assert isinstance(job, dict)
    return job


@pytest.mark.parametrize("name", ["images.yml", "nightly.yml"])
def test_the_scan_gate_is_tested_with_seeded_findings_before_the_scan(name: str) -> None:
    """A gate that stopped gating fails the run: the seeded fixable findings
    must fail it and the seeded findings without a fix must pass it."""
    runs = "\n".join(_runs(_scan_job(name)))
    assert "make scan-gate-selftest" in runs
    assert runs.index("make scan-gate-selftest") < runs.index("make image-scan")
    recipe = "\n".join(_make_rules()["scan-gate-selftest"][1])
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
    assert re.search(r"^GATE_FIXTURES := scripts/tests/fixtures/scan$", makefile, re.M)
    assert "$(GATE_FIXTURES)/fixable.json" in recipe
    assert "$(GATE_FIXTURES)/no-fix.json" in recipe


@pytest.mark.parametrize("name", ["images.yml", "nightly.yml"])
def test_the_scan_reports_are_kept_for_90_days(name: str) -> None:
    """The JSON reports, no-fix.txt and the counts are the run's artifact,
    also when the gate fails the run."""
    steps = _scan_job(name)["steps"]
    uploads = [s for s in steps if str(s.get("uses", "")).startswith("actions/upload-artifact@")]
    assert len(uploads) == 1
    (upload,) = uploads
    assert re.match(r"^actions/upload-artifact@[0-9a-f]{40}$", upload["uses"])
    assert upload["if"] == "always()"
    assert upload["with"]["name"].startswith("scan-reports")
    assert upload["with"]["path"] == "dist/images/scan/"
    assert upload["with"]["retention-days"] == 90  # noqa: PLR2004
    runs = [str(s.get("run", "")) for s in steps]
    assert steps.index(upload) > max(i for i, run in enumerate(runs) if "make deps-scan" in run)


SIGN_IN_CHECK = ".github/scripts/check-docker-hub-sign-in.sh"
# What pulls from Docker Hub: a container, a builder or a make target that starts one.
_PULLS = re.compile(
    r"\bdocker (?:run|pull|build|buildx create)\b|\bmake (?:lint|edition-lint|core-isolated"
    r"|test-db|standalone-smoke|addon-smoke|dev-up|test-providers-live"
    r"|image-(?:build|sbom|packages|secrets|scan|push|sign)|deps-scan)(?![\w-])"
)


def _jobs_with_pulls() -> list[tuple[str, str]]:
    return [
        (path.name, name)
        for path in sorted(WORKFLOWS.glob("*.yml"))
        for name, job in _workflow(path.name)["jobs"].items()
        if any(_PULLS.search(run) for run in _runs(job))
    ]


def test_the_jobs_that_pull_from_docker_hub_are_found() -> None:
    assert set(_jobs_with_pulls()) == {
        *(("ci.yml", j) for j in ("lint", "test-db", "core-isolated", "standalone")),
        *(("ci.yml", j) for j in ("bundle-smoke", "shellcheck")),
        *(("images.yml", j) for j in ("images", "release")),
        *(("nightly.yml", j) for j in ("dev-smoke", "bundle-smoke", "image-scan")),
        ("providers.yml", "providers-live"),
    }


@pytest.mark.parametrize(("workflow", "job"), _jobs_with_pulls())
def test_the_sign_in_to_docker_hub_is_checked_before_the_first_pull(
    workflow: str, job: str
) -> None:
    """While Docker Hub refuses the account the hosted runner brings, every
    pull fails; the job then pulls without a sign-in."""
    definition = _workflow(workflow)["jobs"][job]
    runs = _runs(definition)
    assert runs.count(SIGN_IN_CHECK) == 1
    check = runs.index(SIGN_IN_CHECK)
    assert check < min(i for i, run in enumerate(runs) if _PULLS.search(run))
    # A sign-in of the job itself comes later, so the check never removes it.
    assert all(check < i for i, run in enumerate(runs) if "docker login" in run)
    # Service containers are pulled before any step runs.
    assert "services" not in definition


_TOKEN_SERVICE = "unexpected status from GET request to https://auth.docker.io/token?scope=x"


@pytest.mark.parametrize(
    ("answer", "signs_out"),
    [
        ("", False),
        (f"{_TOKEN_SERVICE}: 401 Unauthorized: incorrect username or password", True),
        (
            "unexpected status from POST request to https://auth.docker.io/token: "
            "429 Too Many Requests",
            True,
        ),
        (f"{_TOKEN_SERVICE}: 503 Service Unavailable", False),
        ("dial tcp: lookup registry-1.docker.io: no such host", False),
    ],
)
def test_a_job_signs_out_only_when_docker_hub_refuses_the_sign_in(
    tmp_path: Path, answer: str, signs_out: bool
) -> None:
    """A network error is no refusal, and only the sign-in to Docker Hub goes.
    The builder the image jobs name does not exist yet when the check runs."""
    stand_ins = {
        "docker": 'echo "$*" >> "$CALLS"\n[ "$1" = logout ] && exit 0\n'
        '[ -z "$BUILDX_BUILDER" ] || { echo "ERROR: no builder found" >&2; exit 1; }\n'
        '[ -z "$ANSWER" ] || { echo "$ANSWER" >&2; exit 1; }\n',
        "sleep": ":\n",
    }
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in stand_ins.items():
        (bin_dir / name).write_text(f"#!/bin/sh\n{body}", encoding="utf-8")
        (bin_dir / name).chmod(0o755)
    calls = tmp_path / "calls"
    done = subprocess.run(
        ["bash", str(ROOT / SIGN_IN_CHECK)],
        env={
            "PATH": f"{bin_dir}:/usr/bin:/bin",
            "BUILDX_BUILDER": "flow-release-1-1-images",
            "ANSWER": answer,
            "CALLS": str(calls),
        },
        check=False,
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0, done.stderr
    assert ("logout" in calls.read_text(encoding="utf-8").splitlines()) is signs_out


def test_the_sign_in_check_is_executable() -> None:
    listed = subprocess.run(
        ["git", "ls-files", "--stage", "--", SIGN_IN_CHECK],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    assert listed.startswith("100755 ")
