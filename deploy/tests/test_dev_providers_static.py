"""Static checks of the M4 providers in the dev stack (OP-86, T-06, no containers).

Each provider of M4 runs in its own profile ``flow-<id>``, has exactly one
internal network without a route out, shares it only with flow-egress and the
Flow roles that call it, reaches the outside only through flow-egress and has
its own certificate from flow-pki-init.
"""

from __future__ import annotations

import ipaddress
import json
from pathlib import Path

import pytest
import yaml

DEV = Path(__file__).resolve().parents[1] / "compose" / "dev"
COMPOSE = yaml.safe_load((DEV / "docker-compose.yml").read_text())
SERVICES = COMPOSE["services"]
NETWORKS = COMPOSE["networks"]
EGRESS = json.loads((DEV / "flow" / "egress.json").read_text())
PKI_INIT = (DEV / "flow" / "pki-init.sh").read_text()

# Provider id -> the Flow roles that share its network.
M4 = {
    # flow-ingress: the provider redeems secret references there (ADR 0119).
    "http": {"flow-worker", "flow-ingress"},
    "soap": {"flow-worker"},
    "docs": {"flow-worker"},
    "sql-pg": {"flow-worker"},
    "mail": {"flow-worker", "flow-poller"},
    "webhook": {"flow-ingress"},
    "modbus": {"flow-worker", "flow-poller"},
    "mqtt": {"flow-worker", "flow-ingress"},
}
# Provider -> the one further network it has besides its own: the inbound
# one of webhook (OP-05, OP-34), and the relay to a receiver of notifications
# inside the installation of http (ADR 0120).
INBOUND = {"webhook": {"flow-webhook-in"}, "http": {"flow-notice-out"}}
# Service suffix -> provider id where they differ: provider-sql is the R3 stand-in.
PROVIDER_OF = {"sql-pg": "sql"}
# Providers without any outside target have no leg of flow-egress at all.
NO_EGRESS = {"docs"}


def _nets(name: str) -> set[str]:
    nets = SERVICES[name].get("networks", [])
    return set(nets) if isinstance(nets, (list, dict)) else set()


@pytest.mark.parametrize("provider", sorted(M4))
def test_provider_has_its_own_profile_and_network(provider: str) -> None:
    svc = SERVICES[f"provider-{provider}"]
    pid = PROVIDER_OF.get(provider, provider)
    assert svc["profiles"] == [f"flow-{pid}"]
    assert svc["environment"]["FLOW_PROVIDER"] == pid
    net = f"flow-p-{provider}"
    assert _nets(f"provider-{provider}") - INBOUND.get(provider, set()) == {net}
    assert NETWORKS[net]["internal"] is True
    assert NETWORKS[net]["driver_opts"]["com.docker.network.bridge.gateway_mode_ipv4"] == "isolated"
    members = {n for n in SERVICES if net in _nets(n)}
    egress = set() if provider in NO_EGRESS else {"flow-egress"}
    assert members == {f"provider-{provider}", *egress, *M4[provider]}
    assert svc["labels"]["de.fidonis.flow.trust"] == "platform"


@pytest.mark.parametrize("provider", sorted(set(M4) - NO_EGRESS))
def test_provider_goes_out_only_through_flow_egress(provider: str) -> None:
    net = f"flow-p-{provider}"
    subnet = ipaddress.ip_network(NETWORKS[net]["ipam"]["config"][0]["subnet"])
    entry = EGRESS["providers"][provider]
    listen = ipaddress.ip_address(entry["listen"])
    assert listen in subnet
    assert str(subnet) in EGRESS["provider_subnets"]
    assert SERVICES["flow-egress"]["networks"][net]["ipv4_address"] == entry["listen"]
    proxy = SERVICES[f"provider-{provider}"]["environment"].get("HTTPS_PROXY")
    assert proxy is None or proxy == f"http://{entry['listen']}:3128"
    # Targets come only from approved connections (T-06): nothing fixed here.
    assert entry["connect"] == []


@pytest.mark.parametrize("provider", sorted(M4))
def test_provider_gets_its_own_certificate(provider: str) -> None:
    line = next(x for x in PKI_INIT.splitlines() if x.startswith("M4_PROVIDERS="))
    assert provider in line.split("=", 1)[1].strip('"').split()
    volumes = SERVICES[f"provider-{provider}"]["volumes"]
    pki = next(v for v in volumes if isinstance(v, dict) and v.get("source") == "flow-dev-pki")
    assert pki["read_only"] is True
    assert pki["volume"]["subpath"] == f"provider-{provider}"


def test_no_provider_publishes_a_port() -> None:
    for name in SERVICES:
        if name.startswith("provider-") and name != "provider-webhook":
            assert "ports" not in SERVICES[name], name


def test_webhook_receiver_is_reachable_only_on_loopback() -> None:
    svc = SERVICES["provider-webhook"]
    assert svc["ports"] == ["127.0.0.1:${FLOW_DEV_WEBHOOK_PORT:-58090}:8080"]
    inbound = NETWORKS["flow-webhook-in"]
    assert inbound["driver_opts"]["com.docker.network.bridge.enable_ip_masquerade"] == "false"
    assert {n for n in SERVICES if "flow-webhook-in" in _nets(n)} == {"provider-webhook"}
    env = svc["environment"]
    assert env["FLOW_SIGNING_SECRET"] == "/run/flow/signing.secret"
    assert "webhook.secret" in PKI_INIT


@pytest.mark.parametrize("provider", sorted(NO_EGRESS))
def test_provider_without_targets_has_no_way_out(provider: str) -> None:
    assert provider not in EGRESS["providers"]
    assert "HTTPS_PROXY" not in SERVICES[f"provider-{provider}"]["environment"]
    assert f"flow-p-{provider}" not in _nets("flow-egress")


# Provider (egress key) -> (demonstration service, its network, profile, forward port).
DEMOS: dict[str, tuple[str, str, list[tuple[str, int]]]] = {
    "sql-pg": ("flow-sql-demo", "flow-sql", [("sql-demo-db", 15432)]),
    "mail": ("flow-mail-demo", "flow-mail", [("mail-demo", 2525), ("imap-demo", 1143)]),
    "modbus": ("flow-modbus-demo", "flow-modbus", [("modbus-demo", 1502)]),
    "mqtt": ("flow-mqtt-demo", "flow-mqtt", [("mqtt-demo", 11883)]),
}


@pytest.mark.parametrize("provider", sorted(DEMOS))
def test_raw_protocol_targets_only_through_a_forward(provider: str) -> None:
    net, profile, demos = DEMOS[provider]
    forwards = EGRESS["providers"][provider]["forwards"]
    assert [f["listen_port"] for f in forwards] == [port for _, port in demos]
    for (service, _), forward in zip(demos, forwards, strict=True):
        demo = SERVICES[service]
        assert demo["profiles"] == [profile]
        assert "ports" not in demo
        assert forward["host"] == demo["networks"][net]["ipv4_address"]
    assert {n for n in SERVICES if net in _nets(n)} == {s for s, _ in demos} | {"flow-egress"}
    assert NETWORKS[net]["internal"] is True
    assert (
        str(ipaddress.ip_network(NETWORKS[net]["ipam"]["config"][0]["subnet"]))
        not in (EGRESS["provider_subnets"])
    )
    assert "HTTPS_PROXY" not in SERVICES[f"provider-{provider}"]["environment"]


def test_sql_demo_database_password_comes_from_the_env_file() -> None:
    assert SERVICES["sql-demo-db"]["environment"]["POSTGRES_PASSWORD"].startswith("${")


def test_plaintext_mail_is_a_dev_only_switch() -> None:
    env = SERVICES["provider-mail"]["environment"]
    assert env["FLOW_MAIL_ALLOW_PLAINTEXT"] == "1"


def test_plaintext_mail_never_reaches_a_delivered_stack() -> None:
    paths = list((DEV.parents[1] / "papaia-addon").rglob("*.y*ml"))
    assert paths
    for path in paths:
        assert "FLOW_MAIL_ALLOW_PLAINTEXT" not in path.read_text(), path


def test_imap_demo_password_comes_from_the_env_file() -> None:
    opts = SERVICES["imap-demo"]["environment"]["GREENMAIL_OPTS"]
    assert "${FLOW_DEV_IMAP_DEMO_PASSWORD:?" in opts
