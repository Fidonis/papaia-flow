"""Static checks of the way from the provider ``http`` to a receiver inside
the installation (ADR 0120; no containers needed): the assistant module as a
notification channel."""

from __future__ import annotations

import ipaddress
import json
import re
from pathlib import Path
from typing import Any

import pytest
import yaml

from papaia_flow_services import subnet_base

ROOT = Path(__file__).resolve().parents[2]
ADDON = ROOT / "deploy" / "papaia-addon"
DEV = ROOT / "deploy" / "compose" / "dev"
STACKS: dict[str, dict[str, Any]] = {
    "addon": {
        # Rendered with the default base, as compose and flow-egress do (OPS-22).
        "compose": yaml.safe_load(
            subnet_base.interpolate((ADDON / "docker-compose.yml").read_text(), {})
        ),
        "egress": subnet_base.resolve(
            json.loads((ADDON / "integration" / "papaia-flow" / "egress.json").read_text()),
            {"FLOW_EGRESS_SUBNET_BASE": subnet_base.DEFAULT},
        ),
        "pki": (ADDON / "integration" / "papaia-flow" / "pki-init.sh").read_text(),
    },
    "dev": {
        "compose": yaml.safe_load((DEV / "docker-compose.yml").read_text()),
        "egress": json.loads((DEV / "flow" / "egress.json").read_text()),
        "pki": (DEV / "flow" / "pki-init.sh").read_text(),
    },
}
STACK_NAMES = sorted(STACKS)
PREFIX = {"addon": "PAPAIA_FLOW", "dev": "FLOW_DEV"}
SHARED = {"addon": "app", "dev": "default"}
ENV_EXAMPLE = {
    "addon": (ADDON / ".env.example").read_text(),
    "dev": (DEV / ".env.example").read_text(),
}


def _services(stack: str) -> dict[str, Any]:
    services: dict[str, Any] = STACKS[stack]["compose"]["services"]
    return services


def _nets(stack: str, service: str) -> set[str]:
    return set(_services(stack)[service].get("networks", ()))


def _members(stack: str, network: str) -> set[str]:
    return {name for name in _services(stack) if network in _nets(stack, name)}


@pytest.mark.parametrize("stack", STACK_NAMES)
def test_the_way_inside_is_one_relay_to_one_address(stack: str) -> None:
    compose = STACKS[stack]["compose"]
    prefix = PREFIX[stack]
    relay = _services(stack)["flow-notice-out"]
    assert relay["profiles"] == ["flow-notice"]
    # Bytes to exactly the address the operator names; no key, no file.
    assert relay["command"] == [
        f"TCP-LISTEN:${{{prefix}_NOTICE_PORT:-8080}},fork,reuseaddr",
        f"TCP:${{{prefix}_NOTICE_UPSTREAM:-assist-api:8080}}",
    ]
    assert relay["user"] == "10001:10001"
    for key in ("ports", "volumes", "environment"):
        assert key not in relay, key
    assert _nets(stack, "flow-notice-out") == {SHARED[stack], "flow-notice-out"}
    net = compose["networks"]["flow-notice-out"]
    assert net["internal"] is True
    # Isolated and labelled: the one second network of a provider that
    # flow-doctor accepts (ADR 0199); the relay is the role it allows there.
    for family in ("ipv4", "ipv6"):
        assert net["driver_opts"][f"com.docker.network.bridge.gateway_mode_{family}"] == "isolated"
    assert net["labels"] == {"de.fidonis.flow.network": "notice"}
    assert relay["labels"]["de.fidonis.flow.role"] == "notice-relay"
    # Only the provider that sends signed events is on the other side.
    assert _members(stack, "flow-notice-out") == {"flow-notice-out", "provider-http"}
    alias = relay["networks"]["flow-notice-out"]["aliases"]
    assert alias == [f"${{{prefix}_NOTICE_NAME:-flow-notice-out}}"]
    for name in ("flow-control", "flow-worker", "flow-egress", "flow-ingress"):
        assert "flow-notice-out" not in _nets(stack, name), name


@pytest.mark.parametrize("stack", STACK_NAMES)
def test_the_provider_lists_the_internal_targets_the_operator_names(stack: str) -> None:
    prefix = PREFIX[stack]
    env = _services(stack)["provider-http"]["environment"]
    assert env["FLOW_PROVIDER"] == "http"
    assert env["FLOW_HTTP_INTERNAL_TARGETS"] == f"${{{prefix}_NOTICE_TARGETS:-}}"
    assert env["FLOW_HTTP_INTERNAL_CA"] == f"${{{prefix}_NOTICE_CA:-}}"
    # The signing secret of the channel's connection is redeemed at flow-ingress.
    assert env["FLOW_INGRESS_URL"] == "https://flow-ingress:8443"
    assert env["FLOW_SIGNING_SECRET"] == "/run/flow/signing.secret"
    assert {"flow-worker", "flow-ingress"} <= _members(stack, "flow-p-http")
    for name in ("NOTICE_TARGETS", "NOTICE_CA", "NOTICE_UPSTREAM", "NOTICE_PORT", "NOTICE_NAME"):
        assert re.search(rf"^{prefix}_{name}=", ENV_EXAMPLE[stack], re.M), name


def test_the_addon_provider_reaches_outside_only_through_flow_egress() -> None:
    """ADR 0199: always on, out through flow-egress; the channel keeps the relay."""
    compose = STACKS["addon"]["compose"]
    services = _services("addon")
    provider = services["provider-http"]
    assert "profiles" not in provider
    assert services["flow-notice-out"]["profiles"] == ["flow-notice"]
    assert provider["command"] == ["flow-provider-host"]
    assert "ports" not in provider
    assert _nets("addon", "provider-http") == {"flow-p-http", "flow-notice-out"}
    assert _members("addon", "flow-p-http") == {
        "provider-http",
        "flow-worker",
        "flow-ingress",
        "flow-egress",
        "flow-prometheus",
    }
    listen = STACKS["addon"]["egress"]["providers"]["http"]["listen"]
    egress_at = services["flow-egress"]["networks"]["flow-p-http"]["ipv4_address"]
    assert listen.endswith(".24.10")
    assert egress_at.endswith(".24.10")
    assert provider["environment"]["HTTPS_PROXY"] == f"http://{egress_at}:3128"
    assert provider["environment"]["NO_PROXY"] == "flow-ingress"
    net = compose["networks"]["flow-p-http"]
    assert net["internal"] is True
    assert net["driver_opts"]["com.docker.network.bridge.gateway_mode_ipv4"] == "isolated"
    subnet = ipaddress.ip_network(net["ipam"]["config"][0]["subnet"])
    assert str(subnet) in STACKS["addon"]["egress"]["provider_subnets"]
    sibling = services["provider-link"]
    for key in ("read_only", "cap_drop", "security_opt", "restart", "image"):
        assert provider.get(key) == sibling.get(key), key
    assert (
        provider["environment"]["FLOW_SECURITY_PROFILE"]
        == (sibling["environment"]["FLOW_SECURITY_PROFILE"])
    )
    pki = next(
        v for v in provider["volumes"] if isinstance(v, dict) and v.get("target") == "/run/flow"
    )
    assert pki["read_only"] is True
    assert pki["volume"]["subpath"] == "provider-http"
    script = STACKS["addon"]["pki"]
    assert "issue provider-http provider http" in script
    # A secret of its own towards flow-ingress, never a shared one (SE-91).
    assert 'cp "$PKI/ingress/secrets/http.secret" "$PKI/provider-http/signing.secret"' in script
    assert re.search(r"chmod 0600 .*\$PKI/provider-http/signing\.secret", script, re.S)


def test_the_relay_of_the_addon_is_hardened_like_the_other_relays() -> None:
    services = _services("addon")
    relay, sibling = services["flow-notice-out"], services["flow-link-in"]
    for key in ("read_only", "cap_drop", "security_opt", "user", "image", "deploy", "restart"):
        assert relay[key] == sibling[key], key


def test_the_operations_document_says_what_both_sides_configure() -> None:
    text = (ROOT / "docs" / "operations" / "notifications.md").read_text()
    assert "## Assistant module as a channel" in text
    section = text.split("## Assistant module as a channel", 1)[1].split("\n## ", 1)[0]
    for word in (
        "ASSIST_FLOW_NOTICE_SECRET",
        "ASSIST_FLOW_CONSOLE_URL",
        "FLOW_HTTP_INTERNAL_TARGETS",
        "FLOW_HTTP_INTERNAL_CA",
        "PAPAIA_FLOW_NOTICE_UPSTREAM",
        "--internal-target",
        "signing_secret",
        "flow-notice",
        "signature_refused",
        "FlowNotificationSignatureRefused",
    ):
        assert word in section, word


def test_a_refused_signature_has_an_alert_and_a_runbook() -> None:
    rules = yaml.safe_load(
        (ADDON / "integration" / "papaia-flow" / "prometheus" / "flow-slo.rules.yml").read_text()
    )
    alerts = {
        rule["alert"]: rule
        for group in rules["groups"]
        for rule in group["rules"]
        if "alert" in rule
    }
    rule = alerts["FlowNotificationSignatureRefused"]
    assert "flow_notification_signature_refused" in rule["expr"]
    runbooks = (ROOT / "docs" / "operations" / "runbooks.md").read_text()
    assert "## FlowNotificationSignatureRefused" in runbooks
