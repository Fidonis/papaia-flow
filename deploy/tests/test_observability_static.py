"""Static checks of metrics, SLO rules and runbooks (OP-27, OP-76, B-24; ADR 0081).

No containers needed. With FLOW_PROMTOOL=1 and docker, promtool of the pinned
image also checks the rules and runs their unit tests.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
ADDON = ROOT / "deploy" / "papaia-addon"
PROM = ADDON / "integration" / "papaia-flow" / "prometheus"
RULES = yaml.safe_load((PROM / "flow-slo.rules.yml").read_text())
CONFIG = yaml.safe_load((PROM / "prometheus.yml").read_text())
RUNBOOKS = (ROOT / "docs" / "operations" / "runbooks.md").read_text()
RUNBOOK_URL = "https://github.com/Fidonis/papaia-flow/blob/main/docs/operations/runbooks.md#"
SCRAPED = {"flow-control", "flow-api", "flow-ingress", "flow-worker", "flow-poller"}
# Shipped provider hosts of the bundle, scraped on their one network (ADR 0098).
PROVIDERS = {
    "provider-files",
    "provider-schedule",
    "provider-mail",
    "provider-docs",
    "provider-http",
    "provider-soap",
    "provider-sql",
}
# The dev stack's other providers run in profiles of their own and are not
# scraped.
STACK_PROVIDERS = {"addon": PROVIDERS, "dev": {"provider-files", "provider-schedule"}}
IMAGE = "prom/prometheus:v3.17.0"
COMPOSES = {
    "addon": yaml.safe_load((ADDON / "docker-compose.yml").read_text()),
    "dev": yaml.safe_load((ROOT / "deploy" / "compose" / "dev" / "docker-compose.yml").read_text()),
}
SOURCES = "\n".join(p.read_text() for p in (ROOT / "packages").glob("*/src/**/*.py") if p.is_file())


def _rules() -> list[dict[str, Any]]:
    return [rule for group in RULES["groups"] for rule in group["rules"]]


def _alerts() -> list[dict[str, Any]]:
    return [rule for rule in _rules() if "alert" in rule]


def _networks(svc: dict[str, Any]) -> set[str]:
    nets = svc.get("networks", [])
    return {str(n) for n in nets}


def test_every_alert_links_to_an_existing_runbook() -> None:
    anchors = {h.lower() for h in re.findall(r"^## (\S+)$", RUNBOOKS, re.M)}
    assert _alerts()
    for alert in _alerts():
        annotations = alert["annotations"]
        assert isinstance(annotations, dict)
        url = annotations["runbook_url"]
        assert url.startswith(RUNBOOK_URL), alert["alert"]
        assert url.removeprefix(RUNBOOK_URL) in anchors, alert["alert"]
        assert annotations["summary"]
        labels = alert["labels"]
        assert isinstance(labels, dict)
        assert labels["severity"] in {"warning", "critical"}


def test_every_slo_of_the_table_has_an_alert() -> None:
    slos = {alert["labels"].get("slo") for alert in _alerts()}
    assert slos >= {
        "availability",
        "trigger_start",
        "schedule",
        "queue_age",
        "no_loss",
        "audit_export",
    }


# ADR 0110: 99.95 % a month is the owner's minimum; the error budget is 0.0005.
BUDGET = "0.0005"
WINDOWS = {
    "fast": [("1h", "5m", "14.4"), ("6h", "30m", "6")],
    "slow": [("1d", "2h", "3"), ("3d", "6h", "1")],
}


def test_availability_alerts_burn_the_budget_of_99_95_percent_over_two_windows() -> None:
    alerts = {a["alert"]: a for a in _alerts()}
    recorded = {str(r["record"]): str(r["expr"]) for r in _rules() if "record" in r}
    for window in {w for pairs in WINDOWS.values() for pair in pairs for w in pair[:2]}:
        expr = recorded[f"flow:http_requests:ratio_5xx_rate{window}"]
        assert "by (service)" in expr, window
        assert 'service=~"flow-api|flow-ingress"' in expr, window
        assert f"[{window}]" in expr, window
    for speed, severity in (("fast", "critical"), ("slow", "warning")):
        name = "FlowErrorBudgetBurn" + speed.capitalize()
        expr = " ".join(str(alerts[name]["expr"]).split())
        assert alerts[name]["labels"] == {"severity": severity, "slo": "availability"}
        for long, short, factor in WINDOWS[speed]:
            assert f"flow:http_requests:ratio_5xx_rate{long} > ({factor} * {BUDGET})" in expr
            assert f"flow:http_requests:ratio_5xx_rate{short} > ({factor} * {BUDGET})" in expr


def test_no_availability_alert_is_weaker_than_the_minimum() -> None:
    text = (PROM / "flow-slo.rules.yml").read_text()
    # Budgets of 99.5 % (0.005) or 99.9 % (0.001) would alert later than 99.95 %.
    assert not re.search(r"\*\s*0\.00[1-5]\)", text)
    assert "FlowIngressErrorBudgetBurn" not in text


def test_rules_use_only_metrics_that_flow_serves() -> None:
    recorded = {str(rule["record"]) for rule in _rules() if "record" in rule}
    used: set[str] = set()
    for rule in _rules():
        used |= set(re.findall(r"\b(flow_[a-z0-9_]+)\b", str(rule["expr"])))
    assert used
    for name in sorted(used):
        base = re.sub(r"_(bucket|count|sum)$", "", name)
        assert f'"{base}"' in SOURCES, name
    for rule in _rules():
        for name in re.findall(r"\b(flow:[a-z0-9_:]+)\b", str(rule["expr"])):
            assert name in recorded, name


def test_metric_labels_cannot_carry_a_person() -> None:
    # The allowed label names of the registry: none names a person or a run.
    found = re.search(r"LABEL_NAMES = frozenset\(\s*\{([^}]*)\}", SOURCES)
    assert found
    names = set(re.findall(r'"([a-z_]+)"', found[1]))
    assert names
    assert not names & {"person", "user", "actor", "subject", "run", "run_id", "email", "input"}


def test_scrape_jobs_cover_every_process_with_a_token_of_its_own() -> None:
    jobs = {job["job_name"]: job for job in CONFIG["scrape_configs"]}
    assert set(jobs) == SCRAPED | PROVIDERS
    tokens = set()
    for name, job in jobs.items():
        (static,) = job["static_configs"]
        assert static["targets"] == [f"{name}:9464"]
        token = job["authorization"]["credentials_file"]
        assert token == f"/run/flow/metrics-{name.removeprefix('flow-')}.token"
        tokens.add(token)
    assert len(tokens) == len(jobs)
    assert CONFIG["rule_files"] == ["/etc/flow-prometheus/flow-slo.rules.yml"]
    for script, providers in (
        (
            ADDON / "integration" / "papaia-flow" / "pki-init.sh",
            "provider-files provider-schedule provider-mail provider-docs"
            " provider-http provider-soap provider-sql",
        ),
        (
            ROOT / "deploy" / "compose" / "dev" / "flow" / "pki-init.sh",
            "provider-files provider-schedule",
        ),
    ):
        text = script.read_text()
        assert f"for dir in control api ingress worker poller {providers}; do" in text
        assert 'cp "$PKI/$dir/metrics.token" "$PKI/prometheus/metrics-$dir.token"' in text


def test_provider_scrapes_follow_no_redirect_and_are_bounded() -> None:
    """A provider answers the scrape itself: it may not send flow-prometheus
    elsewhere with its token, nor flood the store (ADR 0098)."""
    jobs = {job["job_name"]: job for job in CONFIG["scrape_configs"]}
    for name in PROVIDERS:
        job = jobs[name]
        assert job["follow_redirects"] is False, name
        assert job.get("honor_labels", False) is False, name
        assert 0 < job["sample_limit"] <= 5000, name  # noqa: PLR2004
        assert job["label_limit"] > 0, name
        assert job["body_size_limit"], name


@pytest.mark.parametrize("stack", sorted(COMPOSES))
def test_each_metrics_network_joins_one_process_and_prometheus(stack: str) -> None:
    compose = COMPOSES[stack]
    services = compose["services"]
    prom = services["flow-prometheus"]
    # The bundle pins the same version by digest as well (FLO-47).
    assert re.search(re.escape(IMAGE) + r"(@sha256:[0-9a-f]{64}\})?$", prom["image"])
    assert prom["read_only"] is True
    assert prom["user"] == "10001:10001"
    assert "--web.listen-address=127.0.0.1:9090" in prom["command"]
    assert "--storage.tsdb.retention.time=15d" in prom["command"]
    assert "ports" not in prom
    metric_nets = {n for n in compose["networks"] if n.startswith("flow-m-")}
    provider_nets = {f"flow-p-{p.removeprefix('provider-')}" for p in STACK_PROVIDERS[stack]}
    assert _networks(prom) == metric_nets | provider_nets
    assert prom["labels"]["de.fidonis.flow.role"] == "metrics"
    for net in metric_nets:
        assert compose["networks"][net]["internal"] is True
        members = {name for name, svc in services.items() if net in _networks(svc)}
        (owner,) = members - {"flow-prometheus"}
        assert net == "flow-m-" + owner.removeprefix("flow-"), net
    for name in SCRAPED | STACK_PROVIDERS[stack]:
        env = services[name]["environment"]
        assert env["FLOW_METRICS_PORT"] == "9464", name
        assert env["FLOW_METRICS_TOKEN_FILE"] == "/run/flow/metrics.token", name
    for name in SCRAPED:
        assert f"flow-m-{name.removeprefix('flow-')}" in _networks(services[name])


@pytest.mark.parametrize("stack", sorted(COMPOSES))
def test_providers_are_scraped_on_their_one_network(stack: str) -> None:
    # B-04: a provider keeps exactly one network; flow-prometheus joins it
    # instead of giving the provider a metrics network (ADR 0098).
    services = COMPOSES[stack]["services"]
    for name, svc in services.items():
        if name.startswith("provider-"):
            assert not {n for n in _networks(svc) if n.startswith("flow-m-")}, name
    for name in STACK_PROVIDERS[stack]:
        # provider-http also has the relay network of the notification
        # channel (ADR 0120), which no one scrapes.
        (net,) = {n for n in _networks(services[name]) if n != "flow-notice-out"}
        assert net in _networks(services["flow-prometheus"]), name


@pytest.mark.skipif(
    os.environ.get("FLOW_PROMTOOL") != "1" or shutil.which("docker") is None,
    reason="FLOW_PROMTOOL=1 and docker run promtool",
)
def test_promtool_checks_and_unit_tests_pass() -> None:  # pragma: no cover - needs docker
    tests = ROOT / "deploy" / "tests" / "prometheus"
    base = ["docker", "run", "--rm", "-v", f"{PROM}:/cfg:ro", "-v", f"{tests}:/t:ro"]
    for args in (
        ["check", "config", "--syntax-only", "/cfg/prometheus.yml"],
        ["check", "rules", "/cfg/flow-slo.rules.yml"],
        ["test", "rules", "/t/flow-slo.test.yml"],
    ):
        result = subprocess.run(  # noqa: S603 - fixed arguments
            [*base, "--entrypoint", "/bin/promtool", IMAGE, *args],
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stdout + result.stderr
