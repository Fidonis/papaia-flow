"""The shipped mail, MQTT and SQL providers run against real servers (FLO-48).

The suites ``test_mail_inbox.py``, ``test_mqtt.py``, ``test_sql.py`` and
``test_sql_tls.py`` skip their server tests unless variables name a server.
A job of its own, nightly and on every push to ``releases/**``, starts
throw-away servers pinned by digest, sets every variable the four suites read
and fails when a single test is skipped. Certificates and passwords are made
per run; none lives in the repository.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

import check_no_skips

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "providers.yml"
LIVE = ROOT / "deploy" / "compose" / "providers"
SCRIPT = LIVE / "run.sh"
COMPOSE = LIVE / "docker-compose.yml"
TESTS = ROOT / "packages" / "flow-providers" / "tests"
SUITES = ("test_mail_inbox.py", "test_mqtt.py", "test_sql.py", "test_sql_tls.py")
PINNED = re.compile(r"^[a-z0-9./-]+:[0-9][0-9A-Za-z.-]*@sha256:[0-9a-f]{64}$")
_ENV_READ = re.compile(r"os\.environ(?:\.get\(|\[)\"(FLOW_[A-Z0-9_]+)\"")
_ENV_PATCHED = re.compile(r"monkeypatch\.(?:setenv|delenv)\(\"(FLOW_[A-Z0-9_]+)\"")


def _triggers(workflow: dict[str, Any]) -> dict[str, Any]:
    # YAML 1.1 reads the key `on` as the boolean True.
    on = workflow["on"] if "on" in workflow else workflow[True]  # type: ignore[index]
    assert isinstance(on, dict)
    return on


def _make_recipe(target: str) -> list[str]:
    lines: list[str] = []
    inside = False
    for line in (ROOT / "Makefile").read_text(encoding="utf-8").splitlines():
        if line.startswith("\t") and inside:
            lines.append(line.strip())
            continue
        inside = re.match(rf"^{re.escape(target)}:(?!=)", line) is not None
    return lines


def _variables_of_the_suites() -> set[str]:
    """Every FLOW_ variable a suite reads from the environment itself."""
    names: set[str] = set()
    for suite in SUITES:
        text = (TESTS / suite).read_text(encoding="utf-8")
        names |= set(_ENV_READ.findall(text)) - set(_ENV_PATCHED.findall(text))
    return names


def test_the_suites_read_their_servers_from_the_environment() -> None:
    names = _variables_of_the_suites()
    for gate in ("FLOW_IMAP_TEST", "FLOW_MQTT_TEST", "FLOW_SQL_PROVIDER_DSN", "FLOW_SQL_TLS_TEST"):
        assert gate in names


def test_a_job_runs_the_live_suites_nightly_and_on_release_branches() -> None:
    workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    on = _triggers(workflow)
    assert set(on) == {"schedule", "workflow_dispatch", "push"}
    assert on["push"] == {"branches": ["releases/**"]}
    assert workflow["permissions"] == {"contents": "read"}
    jobs = [
        job
        for job in workflow["jobs"].values()
        if any(step.get("run") == "make test-providers-live" for step in job["steps"])
    ]
    assert len(jobs) == 1
    (job,) = jobs
    # FLO-48-A1: never skipped, never allowed to fail.
    assert "if" not in job
    assert "continue-on-error" not in job
    for step in job["steps"]:
        assert "continue-on-error" not in step
        assert "|| true" not in str(step.get("run", ""))
        if "uses" in step:
            assert re.match(r"^[\w.-]+/[\w.-]+@[0-9a-f]{40}$", step["uses"]), step["uses"]


def test_make_target_runs_the_script() -> None:
    assert _make_recipe("test-providers-live") == ["deploy/compose/providers/run.sh"]


def test_the_script_sets_every_variable_and_runs_the_four_suites() -> None:
    script = SCRIPT.read_text(encoding="utf-8")
    for name in sorted(_variables_of_the_suites()):
        assert re.search(rf"^export\b[^\n]*\b{name}\b", script, re.M), f"{name} is not set"
    for suite in SUITES:
        assert f"packages/flow-providers/tests/{suite}" in script
    assert "scripts/check_no_skips.py" in script
    assert "--junitxml" in script


def test_the_script_cleans_up_and_makes_its_secrets_per_run() -> None:
    script = SCRIPT.read_text(encoding="utf-8")
    assert re.search(r"^trap cleanup EXIT$", script, re.M)
    assert "down -v" in script
    assert "openssl req" in script
    assert "openssl rand" in script


def test_no_key_or_certificate_lives_next_to_the_servers() -> None:
    tracked = subprocess.run(
        ["git", "ls-files", "-co", "--exclude-standard", "--", "deploy/compose/providers"],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.split()
    assert tracked
    for name in tracked:
        assert not name.endswith((".pem", ".key", ".crt", ".csr", ".env", "passwd")), name


def test_servers_are_pinned_by_digest_and_hold_nothing() -> None:
    compose = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))
    assert "volumes" not in compose
    services = compose["services"]
    assert set(services) == {"provider-imap", "provider-mqtt", "provider-db"}
    for name, service in services.items():
        assert PINNED.match(service["image"]), name
        # The script publishes the ports on 127.0.0.1 only.
        assert "ports" not in service, name
        for mount in service.get("volumes", []):
            assert mount["type"] == "bind", name
            assert mount["read_only"] is True, name
            assert mount["source"].startswith(("./", "${FLOW_PROVIDER_LIVE_DIR:?")), name
        for value in (service.get("environment") or {}).values():
            # Passwords come from the environment of the run, never a literal.
            if "PASSWORD" in str(value) or "users=" in str(value):
                assert "${" in str(value), name


def test_the_mail_suite_takes_its_password_from_the_environment() -> None:
    text = (TESTS / "test_mail_inbox.py").read_text(encoding="utf-8")
    assert "inbox-pw" not in text
    assert "FLOW_IMAP_TEST_PASSWORD" in _variables_of_the_suites()


# -- the report check ------------------------------------------------------------------


def _report(tmp_path: Path, *cases: str, skipped: int | None = None) -> Path:
    body = "".join(cases)
    count = sum(c.count("<testcase") for c in cases)
    skips = body.count("<skipped") if skipped is None else skipped
    path = tmp_path / "report.xml"
    path.write_text(
        '<?xml version="1.0" encoding="utf-8"?><testsuites>'
        f'<testsuite name="pytest" tests="{count}" skipped="{skips}" failures="0" errors="0">'
        f"{body}</testsuite></testsuites>",
        encoding="utf-8",
    )
    return path


PASS = '<testcase classname="t" name="a"/>'
SKIP = '<testcase classname="t" name="b"><skipped message="FLOW_MQTT_TEST not set"/></testcase>'


def test_report_with_every_test_run_passes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert check_no_skips.main([str(_report(tmp_path, PASS, PASS))]) == 0
    assert "2 tests, 0 skipped" in capsys.readouterr().out


def test_report_with_a_skip_fails_and_names_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert check_no_skips.main([str(_report(tmp_path, PASS, SKIP))]) == 1
    err = capsys.readouterr().err
    assert "t::b" in err
    assert "FLOW_MQTT_TEST not set" in err


def test_skip_counted_by_the_suite_alone_fails(tmp_path: Path) -> None:
    assert check_no_skips.main([str(_report(tmp_path, PASS, skipped=1))]) == 1


@pytest.mark.parametrize("body", ["", "<testsuites/>", "<other/>", "not xml"])
def test_report_without_tests_fails(tmp_path: Path, body: str) -> None:
    path = tmp_path / "report.xml"
    if body:
        path.write_text(body, encoding="utf-8")
    assert check_no_skips.main([str(path)]) == 1


def test_minimum_count_is_held(tmp_path: Path) -> None:
    report = str(_report(tmp_path, PASS, PASS))
    assert check_no_skips.main([report, "--min-tests", "3"]) == 1
    assert check_no_skips.main([report, "--min-tests", "2"]) == 0
