"""Webhooks in the add-on reach the receiver only through flow-hook-relay,
under a host name of their own (ADR 0207, after ADR 0200).

The core's proxy forwards the host of the host key ``hooks`` to the relay;
the relay shares one network with the receiver and nothing else, and the
receiver has that network and its provider network only.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import yaml

ADDON = Path(__file__).resolve().parents[1] / "papaia-addon"
COMPOSE: dict[str, Any] = yaml.safe_load((ADDON / "docker-compose.yml").read_text())
MANIFEST: dict[str, Any] = yaml.safe_load((ADDON / "papaia-app.yaml").read_text())
EGRESS: dict[str, Any] = json.loads(
    (ADDON / "integration" / "papaia-flow" / "egress.json").read_text()
)
PKI = (ADDON / "integration" / "papaia-flow" / "pki-init.sh").read_text()
BASE = "${PAPAIA_FLOW_SUBNET_BASE:-10.231}"


def _nets(service: str) -> set[str]:
    return set(COMPOSE["services"][service].get("networks") or [])


def _members(network: str) -> set[str]:
    return {name for name in COMPOSE["services"] if network in _nets(name)}


def test_the_receiver_shares_its_way_in_with_the_relay_only() -> None:
    for name in ("provider-webhook", "flow-hook-relay"):
        service = COMPOSE["services"][name]
        assert "ports" not in service
        assert "profiles" not in service
    assert _nets("provider-webhook") == {"flow-p-webhook", "flow-webhook-in"}
    assert _members("flow-webhook-in") == {"flow-hook-relay", "provider-webhook"}
    assert _nets("flow-hook-relay") == {"app", "flow-webhook-in"}
    net = COMPOSE["networks"]["flow-webhook-in"]
    assert net["internal"] is True
    for family in ("ipv4", "ipv6"):
        assert net["driver_opts"][f"com.docker.network.bridge.gateway_mode_{family}"] == "isolated"
    assert net["labels"] == {"de.fidonis.flow.network": "hooks"}
    relay = COMPOSE["services"]["flow-hook-relay"]
    assert relay["labels"]["de.fidonis.flow.role"] == "hook-edge"
    assert _members("flow-p-webhook") == {"provider-webhook", "flow-ingress", "flow-egress"}


def test_the_receiver_reaches_outside_only_through_flow_egress() -> None:
    receiver = COMPOSE["services"]["provider-webhook"]
    env = receiver["environment"]
    egress_at = COMPOSE["services"]["flow-egress"]["networks"]["flow-p-webhook"]["ipv4_address"]
    assert egress_at == f"{BASE}.32.10"
    assert receiver["networks"]["flow-p-webhook"]["ipv4_address"] == f"{BASE}.32.21"
    assert EGRESS["providers"]["webhook"]["listen"] == "{subnet_base}.32.10"
    assert "{subnet_base}.32.0/24" in EGRESS["provider_subnets"]
    assert COMPOSE["networks"]["flow-p-webhook"]["ipam"]["config"][0]["subnet"] == f"{BASE}.32.0/24"
    assert env["HTTPS_PROXY"] == f"http://{egress_at}:3128"
    assert env["NO_PROXY"] == "flow-ingress"
    shipped = COMPOSE["services"]["flow-control"]["environment"]["FLOW_SHIPPED_PROVIDERS"]
    assert "webhook" in [item.strip().split("=")[0] for item in shipped.split(",")]
    assert "for name in soap sql webhook; do" in PKI


def test_the_core_proxy_forwards_the_hooks_host_to_the_relay() -> None:
    entries = {e["host_key"]: e for e in MANIFEST["integration"]["nginx"]}
    hooks = entries["hooks"]
    assert hooks["service"] == "flow-hook-relay"
    assert hooks["port"] == 8080  # noqa: PLR2004
    assert hooks["max_body"] == "1m"
    relay = COMPOSE["services"]["flow-hook-relay"]
    assert relay["command"] == ["flow-hook-relay"]
    env = relay["environment"]
    assert env["FLOW_HOOK_EDGE_PORT"] == "8080"
    assert env["FLOW_HOOK_RELAY_UPSTREAM"] == "http://provider-webhook:8080"
    assert env["FLOW_HOOK_RELAY_CERT"] == "${PAPAIA_PKI_DIR:+/etc/papaia-flow/tls/tls.crt}"
    pki = {s["name"]: s for s in MANIFEST["pki"]["services"]}
    assert pki["flow-hook-relay"]["server"] == {"dns": ["flow-hook-relay"]}


def test_every_issued_provider_directory_is_handed_over() -> None:
    # A certificate issued for a provider is useless until its directory gets
    # the CA files, the owner of the process and the mode of its secret.
    issued = set(re.findall(r'issue "?(provider-[a-z]+)"? provider', PKI))
    issued |= {f"provider-{n}" for n in re.findall(r"for name in ([a-z ]+); do", PKI)[0].split()}
    issued.discard("provider-link")  # handed over in its own block
    ca_loop = re.search(r"for dir in control api ([a-z -]+); do\n    for role", PKI)
    assert ca_loop is not None
    chown = re.search(r'chown -R 10001:10001 "\$PKI/control"(.+?)\nfind', PKI, re.S)
    assert chown is not None
    for directory in sorted(issued):
        assert directory in ca_loop.group(1).split(), directory
        assert f'"$PKI/{directory}"' in chown.group(1), directory
        assert f'"$PKI/{directory}/signing.secret"' in PKI, directory
