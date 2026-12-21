"""Webhooks reach the receiver only through the edge, under a host name of
their own (ADR 0200, OP-34).

``flowctl hooks --host NAME`` writes the name and the server of the edge;
under that name only ``/hooks/`` is forwarded. The receiver shares one
network with the edge and nothing else; flow-doctor allows exactly that
second network. Static, and with the recorded runtime of the harness.
"""

from __future__ import annotations

import ipaddress
import json
from pathlib import Path
from typing import Any

import yaml
from harness import Delivery

EDITION = Path(__file__).resolve().parent.parent
COMPOSE: dict[str, Any] = yaml.safe_load((EDITION / "docker-compose.yml").read_text())
EGRESS: dict[str, Any] = json.loads((EDITION / "flow" / "egress.json").read_text())
NGINX = (EDITION / "edge" / "nginx.conf").read_text()
PKI = (EDITION / "pki" / "pki-init.sh").read_text()
OK, USAGE = 0, 2
HOOKS = "hooks.flow.example.com"


def _nets(service: str) -> set[str]:
    nets = COMPOSE["services"][service].get("networks") or []
    return set(nets)


def _members(network: str) -> set[str]:
    return {name for name in COMPOSE["services"] if network in _nets(name)}


def _setting(delivery: Delivery, name: str) -> str | None:
    for line in (delivery.home / "config" / "install.env").read_text().splitlines():
        if line.startswith(f"{name}="):
            return line.split("=", 1)[1]
    return None


def test_the_receiver_shares_its_way_in_with_the_edge_only() -> None:
    receiver = COMPOSE["services"]["provider-webhook"]
    assert "ports" not in receiver
    assert "profiles" not in receiver
    assert _nets("provider-webhook") == {"flow-p-webhook", "flow-webhook-in"}
    assert _members("flow-webhook-in") == {"flow-edge", "provider-webhook"}
    net = COMPOSE["networks"]["flow-webhook-in"]
    assert net["internal"] is True
    for family in ("ipv4", "ipv6"):
        assert net["driver_opts"][f"com.docker.network.bridge.gateway_mode_{family}"] == "isolated"
    assert net["labels"] == {"de.fidonis.flow.network": "hooks"}
    assert COMPOSE["services"]["flow-edge"]["labels"]["de.fidonis.flow.role"] == "hook-edge"
    # Its provider network: Flow's ingress and flow-egress, nothing else.
    assert _members("flow-p-webhook") == {"provider-webhook", "flow-ingress", "flow-egress"}


def test_the_receiver_reaches_outside_only_through_flow_egress() -> None:
    receiver = COMPOSE["services"]["provider-webhook"]
    env = receiver["environment"]
    address = receiver["networks"]["flow-p-webhook"]["ipv4_address"]
    egress_at = COMPOSE["services"]["flow-egress"]["networks"]["flow-p-webhook"]["ipv4_address"]
    assert EGRESS["providers"]["webhook"]["listen"] == egress_at
    assert env["HTTPS_PROXY"] == f"http://{egress_at}:3128"
    assert env["NO_PROXY"] == "flow-ingress"
    subnet = COMPOSE["networks"]["flow-p-webhook"]["ipam"]["config"][0]["subnet"]
    assert subnet in EGRESS["provider_subnets"]
    assert ipaddress.ip_address(address) in ipaddress.ip_network(subnet)
    shipped = COMPOSE["services"]["flow-control"]["environment"]["FLOW_SHIPPED_PROVIDERS"]
    assert "webhook" in [item.strip().split("=")[0] for item in shipped.split(",")]


def test_the_edge_serves_webhooks_only_under_their_name() -> None:
    assert "include /etc/nginx/flow/hooks*.conf;" in NGINX
    assert "limit_req_zone $binary_remote_addr zone=flow_hooks:10m rate=20r/s;" in NGINX
    # The certificate carries the second name when one is set.
    assert 'EDGE_NAMES="${FLOW_PUBLIC_HOST:?}${FLOW_HOOK_HOST:+ $FLOW_HOOK_HOST}"' in PKI
    assert "issue edge.new server $EDGE_NAMES flow-edge" in PKI
    env = COMPOSE["services"]["flow-pki-init"]["environment"]
    assert env["FLOW_HOOK_HOST"] == "${FLOW_HOOK_HOST:-}"


def test_hooks_writes_the_name_and_a_server_for_hooks_only(delivery: Delivery) -> None:
    delivery.install()
    conf = delivery.home / "config" / "edge" / "hooks.conf"
    assert not conf.exists()
    before = len(delivery.calls())
    done = delivery.run("hooks", "--host", HOOKS)
    assert done.code == OK, done.err
    assert _setting(delivery, "FLOW_HOOK_HOST") == HOOKS
    text = conf.read_text()
    assert f"server_name {HOOKS};" in text
    assert "location /hooks/ {" in text
    assert "proxy_pass $receiver;" in text
    assert "set $receiver http://provider-webhook:8080;" in text
    assert "client_max_body_size 1m;" in text
    assert "limit_req zone=flow_hooks" in text
    # Everything else under the name answers 404.
    assert text.split("location / {", 1)[1].split("}", 1)[0].strip() == "return 404;"
    later = delivery.calls()[before:]
    assert any(c[:1] == ["compose"] and "up" in c for c in later)
    assert any(c[:1] == ["compose"] and "restart" in c and "flow-edge" in c for c in later)
    assert f"https://{HOOKS}/hooks/" in done.out
    record = json.loads((delivery.home / "logs" / "operations.jsonl").read_text().splitlines()[-1])
    assert (record["operation"], record["result"]) == ("hooks", "done")
    # Off: the server and the name are gone.
    assert delivery.run("hooks", "--off").code == OK
    assert not conf.exists()
    assert _setting(delivery, "FLOW_HOOK_HOST") == ""


def test_hooks_refuses_the_console_name_and_unclear_arguments(delivery: Delivery) -> None:
    delivery.install()
    before = len(delivery.calls())
    for args in (
        ("hooks",),
        ("hooks", "--host", HOOKS, "--off"),
        ("hooks", "--host", "flow.example.com"),
        ("hooks", "--host", "bad name"),
    ):
        assert delivery.run(*args).code == USAGE, args
    assert delivery.calls()[before:] == []
    assert not (delivery.home / "config" / "edge" / "hooks.conf").exists()
