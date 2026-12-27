"""OPS-22, PLT-65-A6: every network of the add-on bundle follows one base.

The compose file and the egress configuration are rendered with two bases
(and the default) the way compose and flow-egress render them. Every subnet
lies in the base, every fixed address in its subnet, and every proxy address
a process is given is the address flow-egress listens on in that process's
network. The default renders the layout the bundle always had, so an
installation that never sets the base keeps its addresses.

No containers needed.
"""

from __future__ import annotations

import ipaddress
import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest
import yaml

from papaia_flow_services import egress as flow_egress
from papaia_flow_services import subnet_base

ADDON = Path(__file__).resolve().parents[1] / "papaia-addon"
COMPOSE_TEXT = (ADDON / "docker-compose.yml").read_text("utf-8")
EGRESS = json.loads((ADDON / "integration" / "papaia-flow" / "egress.json").read_text("utf-8"))
MANIFEST = yaml.safe_load((ADDON / "papaia-app.yaml").read_text("utf-8"))
ENV_EXAMPLE = (ADDON / ".env.example").read_text("utf-8")
BASES = ["10.231", "10.242", "172.20", "192.168"]
# The layout before the base became a variable (FLOW-055); it must not move.
# Except flow-p-link, which moved from .60 with its name (ADR 0198, amendment),
# and flow-link-ingress, which got a range later (ADR 0204, addendum).
DEFAULT_LAYOUT = {
    "flow-p-files": "10.231.21.0/24",
    "flow-p-schedule": "10.231.22.0/24",
    "flow-p-link": "10.231.61.0/24",
    "flow-p-http": "10.231.24.0/24",
    "flow-p-soap": "10.231.25.0/24",
    "flow-p-sql": "10.231.27.0/24",
    "flow-p-mail": "10.231.30.0/24",
    "flow-p-docs": "10.231.26.0/24",
    "flow-p-webhook": "10.231.32.0/24",
    "flow-siem-out": "10.231.50.0/24",
    "flow-link-ingress": "10.231.62.0/24",
}
DEFAULT_EGRESS = {
    "flow-p-files": "10.231.21.10",
    "flow-p-mail": "10.231.30.10",
    "flow-p-http": "10.231.24.10",
    "flow-p-soap": "10.231.25.10",
    "flow-p-sql": "10.231.27.10",
    "flow-p-link": "10.231.61.10",
    "flow-p-webhook": "10.231.32.10",
    "flow-siem-out": "10.231.50.10",
}


def _render(base: str | None) -> tuple[dict[str, Any], dict[str, Any]]:
    env = {} if base is None else {subnet_base.VARIABLE: base}
    compose = yaml.safe_load(subnet_base.interpolate(COMPOSE_TEXT, env))
    passed = compose["services"]["flow-egress"]["environment"]
    config = flow_egress.named_providers(
        subnet_base.resolve(EGRESS, passed), {"FLOW_EGRESS_LINK_PROVIDER": "link"}
    )
    return compose, config


def _subnets(compose: dict[str, Any]) -> dict[str, ipaddress.IPv4Network]:
    return {
        name: ipaddress.IPv4Network(cfg["subnet"])
        for name, net in compose["networks"].items()
        for cfg in ((net or {}).get("ipam") or {}).get("config") or []
    }


def _addresses(compose: dict[str, Any], service: str) -> dict[str, str]:
    nets = compose["services"][service].get("networks") or {}
    if isinstance(nets, list):
        return {}
    return {n: v["ipv4_address"] for n, v in nets.items() if v and "ipv4_address" in v}


def test_the_default_keeps_the_layout_of_existing_installations() -> None:
    compose, config = _render(None)
    assert {k: str(v) for k, v in _subnets(compose).items()} == DEFAULT_LAYOUT
    assert _addresses(compose, "flow-egress") == DEFAULT_EGRESS
    assert config["providers"]["files"]["listen"] == "10.231.21.10"
    assert config["channels"]["siem"]["listen"] == "10.231.50.10"


@pytest.mark.parametrize("base", BASES)
def test_every_subnet_and_address_lies_in_the_base(base: str) -> None:
    compose, config = _render(base)
    whole = subnet_base.parse(base)
    subnets = _subnets(compose)
    assert set(subnets) == set(DEFAULT_LAYOUT)
    for name, subnet in subnets.items():
        assert subnet.subnet_of(whole), name
        # The same third octet as the default layout: only the base moves.
        assert (
            subnet.network_address.packed[2]
            == ipaddress.IPv4Network(DEFAULT_LAYOUT[name]).network_address.packed[2]
        )
    for service in compose["services"]:
        for net, address in _addresses(compose, service).items():
            assert ipaddress.IPv4Address(address) in subnets[net], (service, net)
    for subnet in config["provider_subnets"]:
        assert ipaddress.IPv4Network(subnet).subnet_of(whole)


@pytest.mark.parametrize("base", BASES)
def test_egress_listens_where_compose_puts_it(base: str) -> None:
    compose, config = _render(base)
    subnets = _subnets(compose)
    egress_at = _addresses(compose, "flow-egress")
    listeners = [spec["listen"] for spec in config["providers"].values()]
    listeners += [spec["listen"] for spec in config["channels"].values()]
    for listen in listeners:
        nets = [n for n, s in subnets.items() if ipaddress.IPv4Address(listen) in s]
        assert len(nets) == 1, listen
        assert egress_at[nets[0]] == listen
    assert config["channels"]["siem"]["subnet"] == str(subnets["flow-siem-out"])


@pytest.mark.parametrize("base", BASES)
def test_every_proxy_is_flow_egress_in_the_network_of_its_process(base: str) -> None:
    compose, config = _render(base)
    listening = {spec["listen"] for spec in config["providers"].values()}
    listening |= {spec["listen"] for spec in config["channels"].values()}
    egress_at = _addresses(compose, "flow-egress")
    seen = 0
    for name, service in compose["services"].items():
        env = service.get("environment") or {}
        for key in ("HTTPS_PROXY", "FLOW_SIEM_PROXY"):
            if key not in env:
                continue
            seen += 1
            host = urlsplit(str(env[key])).hostname
            nets = set(service.get("networks") or {})
            assert host in {egress_at[n] for n in nets if n in egress_at}, (name, key)
            assert host in listening, (name, key)
    # provider-files, -mail, -http, -soap, -sql, -webhook, -link and flow-control
    assert seen == 8  # noqa: PLR2004


@pytest.mark.parametrize("base", BASES)
def test_the_event_relay_connects_to_the_address_of_flow_ingress(base: str) -> None:
    compose, _ = _render(base)
    address = _addresses(compose, "flow-ingress")["flow-link-ingress"]
    assert address == f"{base}.62.10"
    assert compose["services"]["flow-link-in"]["command"][1] == f"TCP:{address}:8446"


@pytest.mark.parametrize("base", BASES)
def test_no_rule_is_widened(base: str) -> None:
    """The blocked ranges follow the base; there are as many as before."""
    _, config = _render(base)
    _, default = _render(None)
    blocked = {str(n) for n in flow_egress.Egress(config).blocked}
    blocked_default = {str(n) for n in flow_egress.Egress(default).blocked}
    assert len(blocked) == len(blocked_default)
    moved = {n.replace("10.231.", f"{base}.", 1) for n in blocked_default}
    assert blocked == moved
    for spec in config["providers"].values():
        assert spec["connect"] == []
        assert spec["forwards"] == []


def test_flow_egress_receives_the_base_of_the_installation() -> None:
    raw = yaml.safe_load(COMPOSE_TEXT)["services"]["flow-egress"]["environment"]
    assert EGRESS["subnet_base_env"] == "FLOW_EGRESS_SUBNET_BASE"
    assert raw["FLOW_EGRESS_SUBNET_BASE"] == "${PAPAIA_FLOW_SUBNET_BASE:-10.231}"


def test_the_installer_asks_for_a_private_16() -> None:
    prompt = MANIFEST["env_prompts"][subnet_base.VARIABLE]
    assert prompt["type"] == "text"
    assert prompt["default"] == subnet_base.DEFAULT
    assert prompt["pattern"] == subnet_base.PATTERN
    pattern = re.compile(prompt["pattern"])
    for good in ("10.231", "10.0", "172.16", "172.31", "192.168"):
        assert pattern.fullmatch(good), good
    for bad in ("10.231.0.0/16", "8.8", "172.32", "192.169", "10.256", "10.01", "11.0"):
        assert not pattern.fullmatch(bad), bad
    assert re.search(
        rf"^{subnet_base.VARIABLE}={re.escape(subnet_base.DEFAULT)}$", ENV_EXAMPLE, re.M
    )
