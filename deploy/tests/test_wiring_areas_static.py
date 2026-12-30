"""Static checks of the deployment wiring of notifications, bundles, links of
add-ons, recovery and limits (ADR 0113 to 0118; no containers needed)."""

from __future__ import annotations

import ipaddress
import json
import re
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml

from papaia_flow_services import doctor, subnet_base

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
OPERATIONS = "\n".join(p.read_text() for p in sorted((ROOT / "docs" / "operations").glob("*.md")))
MANIFEST = yaml.safe_load((ADDON / "papaia-app.yaml").read_text())
RULES = yaml.safe_load(
    (ADDON / "integration" / "papaia-flow" / "prometheus" / "flow-slo.rules.yml").read_text()
)

# Process -> the settings of the five areas it reads.
SETTINGS = {
    "flow-control": {
        "FLOW_CONSOLE_URL",
        "FLOW_PUBLIC_URL",
        "FLOW_NOTIFY_LOCALE",
        "FLOW_NOTIFY_RUN_CAP",
        "FLOW_NOTIFY_IDENTITY",
        "FLOW_NOTIFY_MAIL_CONNECTION",
        "FLOW_NOTIFY_MAIL_MAX_CLASS",
        "FLOW_NOTIFY_WEBHOOK_CONNECTION",
        "FLOW_NOTIFY_WEBHOOK_NAME",
        "FLOW_NOTIFY_WEBHOOK_MAX_CLASS",
        "FLOW_NOTIFY_CONVERSATION_CHANNEL",
        "FLOW_NOTIFY_WORK_CHANNEL",
        "FLOW_NOTIFY_WORKER_POOLS",
        "FLOW_EXPORT_KEY",
        "FLOW_FAILURE_HANDLER",
        "FLOW_FAILURE_HANDLER_BURST",
        "FLOW_FAILURE_HANDLER_WINDOW_S",
        "FLOW_WATCHDOG_OVERDUE_S",
        "FLOW_WATCHDOG_LONG_WAIT_S",
        "FLOW_WATCHDOG_QUEUE_AGE_S",
        "FLOW_WATCHDOG_SCHEDULE_LATE_S",
        "FLOW_LINK_BRIDGES",
        "FLOW_MODEL_TOOLS_WRITE",
        "FLOW_EVALUATION_GATE",
    },
    "flow-api": {
        "FLOW_API_RATE_PER_S",
        "FLOW_API_RATE_BURST",
        "FLOW_API_RATE_ROLES",
        "FLOW_MODEL_TOOLS_WRITE",
        "FLOW_EVALUATION_GATE",
    },
    "flow-worker": {"FLOW_WORKER_NOTIFICATIONS"},
    "flow-ingress": {"FLOW_LINK_PORT"},
    "provider-link": {
        "FLOW_PROVIDER",
        "FLOW_LINK_ADDON",
        "FLOW_LINK_DECLARATION",
        "FLOW_LINK_SERVERS",
        "FLOW_INGRESS_URL",
        "FLOW_SIGNING_SECRET",
    },
}
STACK_NAMES = sorted(STACKS)


def _services(stack: str) -> dict[str, Any]:
    services: dict[str, Any] = STACKS[stack]["compose"]["services"]
    return services


def _nets(stack: str, name: str) -> set[str]:
    return set(_services(stack)[name].get("networks", []))


def _members(stack: str, net: str) -> set[str]:
    return {name for name in _services(stack) if net in _nets(stack, name)}


@pytest.mark.parametrize("stack", STACK_NAMES)
@pytest.mark.parametrize("process", sorted(SETTINGS))
def test_every_setting_of_the_five_areas_reaches_its_process(stack: str, process: str) -> None:
    env = _services(stack)[process]["environment"]
    assert SETTINGS[process] <= set(env), sorted(SETTINGS[process] - set(env))


def test_every_setting_is_described_for_the_operator() -> None:
    for name in sorted(set().union(*SETTINGS.values()) - {"FLOW_PROVIDER"}):
        assert f"`{name}`" in OPERATIONS, name


@pytest.mark.parametrize("stack", STACK_NAMES)
def test_the_worker_hands_notifications_to_the_outbox(stack: str) -> None:
    env = _services(stack)["flow-worker"]["environment"]
    assert env["FLOW_WORKER_NOTIFICATIONS"] == "1"
    # The stand-in of notify@1 would deliver nothing (ADR 0113).
    assert "notify" not in env.get("FLOW_WORKER_STANDINS", "")


@pytest.mark.parametrize("stack", STACK_NAMES)
def test_bundles_are_signed_with_a_key_of_their_own(stack: str) -> None:
    env = _services(stack)["flow-control"]["environment"]
    assert env["FLOW_EXPORT_KEY"] == "/run/flow/export.pem"
    assert env["FLOW_EXPORT_KEY"] != env["FLOW_GOVERNANCE_KEY"]
    pki = STACKS[stack]["pki"]
    assert "export.pem" in pki.split("flow-pki keys", 1)[1]
    assert re.search(r"chmod 0600 .*\$PKI/control/export\.pem", pki, re.S)


def test_the_addon_limits_the_api_and_keeps_mail_texts_internal_by_default() -> None:
    services = _services("addon")
    api = services["flow-api"]["environment"]
    assert api["FLOW_API_RATE_PER_S"] == "${PAPAIA_FLOW_API_RATE_PER_S:-20}"
    assert api["FLOW_API_RATE_BURST"] == "${PAPAIA_FLOW_API_RATE_BURST:-40}"
    control = services["flow-control"]["environment"]
    assert control["FLOW_NOTIFY_MAIL_MAX_CLASS"] == "${PAPAIA_FLOW_NOTIFY_MAIL_MAX_CLASS:-internal}"
    assert control["FLOW_NOTIFY_MAIL_CONNECTION"] == "${PAPAIA_FLOW_NOTIFY_MAIL_CONNECTION:-}"
    assert control["FLOW_PUBLIC_URL"] == "${PAPAIA_FLOW_PUBLIC_URL:-}"


def test_the_addon_keeps_the_webhook_channel_off_and_bounds_handler_runs_by_default() -> None:
    control = _services("addon")["flow-control"]["environment"]
    assert control["FLOW_NOTIFY_WEBHOOK_CONNECTION"] == "${PAPAIA_FLOW_NOTIFY_WEBHOOK_CONNECTION:-}"
    assert control["FLOW_NOTIFY_WEBHOOK_MAX_CLASS"] == (
        "${PAPAIA_FLOW_NOTIFY_WEBHOOK_MAX_CLASS:-internal}"
    )
    assert control["FLOW_FAILURE_HANDLER_BURST"] == "${PAPAIA_FLOW_FAILURE_HANDLER_BURST:-10}"
    assert control["FLOW_FAILURE_HANDLER_WINDOW_S"] == (
        "${PAPAIA_FLOW_FAILURE_HANDLER_WINDOW_S:-600}"
    )


def test_the_http_provider_of_the_dev_stack_can_redeem_the_signing_secret() -> None:
    """A webhook channel signs with the secret of its connection; the provider
    redeems the one-time reference at flow-ingress (ADR 0119)."""
    env = _services("dev")["provider-http"]["environment"]
    assert env["FLOW_INGRESS_URL"] == "https://flow-ingress:8443"
    assert env["FLOW_SERVICE_CA"] == "/run/flow/service-ca.pem"
    assert env["FLOW_SIGNING_SECRET"] == "/run/flow/signing.secret"
    assert "flow-ingress" in _members("dev", "flow-p-http")
    # The second network holds the relay to a receiver inside only (ADR 0120).
    assert _nets("dev", "provider-http") == {"flow-p-http", "flow-notice-out"}
    pki = STACKS["dev"]["pki"]
    # A secret of its own towards flow-ingress, never a shared one (SE-91).
    assert 'cp "$PKI/ingress/secrets/http.secret" "$PKI/provider-http/signing.secret"' in pki
    assert re.search(r"chmod 0600 .*\$PKI/provider-http/signing\.secret", pki, re.S)


def test_the_operator_is_asked_what_only_the_operator_knows() -> None:
    prompts = MANIFEST["env_prompts"]
    for name in ("PAPAIA_FLOW_PUBLIC_URL", "PAPAIA_FLOW_CONSOLE_URL"):
        assert prompts[name]["pattern"].startswith(("^https://", "^(https://")), name
        assert not prompts[name].get("secret"), name


def test_the_delivery_directory_of_the_development_stack_is_read_only() -> None:
    """Stand-alone a delivery brings its files in a directory of its own
    (ADR 0068); in the stack the platform catalog is the source of what other
    add-ons declare (ADR 0136, ``test_platform_catalog_static.py``)."""
    control = _services("dev")["flow-control"]
    assert control["environment"]["FLOW_ADDON_DIR"] == "/etc/flow/addons"
    mounts = [v for v in control["volumes"] if isinstance(v, dict)]
    (mount,) = [v for v in mounts if v.get("target") == "/etc/flow/addons"]
    assert mount["type"] == "bind"
    assert mount["read_only"] is True
    assert "FLOW_ADDON_DIR" not in _services("addon")["flow-control"]["environment"]


@pytest.mark.parametrize("stack", STACK_NAMES)
def test_the_listener_for_events_of_addons_has_one_way_in(stack: str) -> None:
    compose = STACKS[stack]["compose"]
    services = _services(stack)
    assert services["flow-ingress"]["environment"]["FLOW_LINK_PORT"] == "8446"
    net = compose["networks"]["flow-link-ingress"]
    assert net["internal"] is True
    # No name of its own: the core attaches services to the named networks of the relay.
    assert "name" not in net
    assert _members(stack, "flow-link-ingress") == {"flow-ingress", "flow-link-in"}
    relay = services["flow-link-in"]
    # In the add-on the core names the relay as the receiver of add-on events,
    # so it runs whenever Flow runs (ADR 0204); the development stack opts in.
    assert relay.get("profiles") == (None if stack == "addon" else ["flow-links"])
    # The relay is given the address flow-ingress has on this network.
    address = services["flow-ingress"]["networks"]["flow-link-ingress"]["ipv4_address"]
    subnet = ipaddress.ip_network(net["ipam"]["config"][0]["subnet"])
    assert ipaddress.ip_address(address) in subnet
    assert relay["command"] == ["TCP-LISTEN:8446,fork,reuseaddr", f"TCP:{address}:8446"]
    assert relay["user"] == "10001:10001"
    assert "ports" not in relay
    assert "volumes" not in relay
    assert "environment" not in relay
    # In the add-on also the network senders dock onto (ADR 0204).
    expected = 3 if stack == "addon" else 2
    assert len(_nets(stack, "flow-link-in")) == expected


def test_the_relay_of_the_addon_is_hardened_like_the_relay_to_the_identity_provider() -> None:
    services = _services("addon")
    relay, sibling = services["flow-link-in"], services["flow-idp-link"]
    for key in ("read_only", "cap_drop", "security_opt", "user", "image", "deploy", "restart"):
        assert relay[key] == sibling[key], key
    assert _nets("addon", "flow-link-in") == {"app", "flow-link-ingress", "flow-modules"}


@pytest.mark.parametrize("stack", STACK_NAMES)
def test_the_link_bridge_runs_like_a_shipped_provider(stack: str) -> None:
    compose = STACKS[stack]["compose"]
    services = _services(stack)
    bridge = services["provider-link"]
    assert bridge["profiles"] == ["flow-link"]
    assert bridge["command"] == ["flow-provider-host"]
    assert "ports" not in bridge
    env = bridge["environment"]
    assert env["FLOW_PROVIDER"] == "link"
    assert env["FLOW_LINK_DECLARATION"] == "/etc/flow/link/declaration.json"
    assert env["FLOW_INGRESS_URL"] == "https://flow-ingress:8443"
    # One network, internal and isolated, shared with its callers only (B-04).
    assert _nets(stack, "provider-link") == {"flow-p-link"}
    net = compose["networks"]["flow-p-link"]
    assert net["internal"] is True
    assert net["driver_opts"]["com.docker.network.bridge.gateway_mode_ipv4"] == "isolated"
    assert _members(stack, "flow-p-link") == {
        "provider-link",
        "flow-worker",
        "flow-ingress",
        "flow-egress",
    }
    # Its certificate and nothing else of the key volume.
    pki = next(
        v for v in bridge["volumes"] if isinstance(v, dict) and v.get("target") == "/run/flow"
    )
    assert pki["read_only"] is True
    assert pki["volume"]["subpath"] == "provider-link"
    declaration = next(
        v for v in bridge["volumes"] if isinstance(v, dict) and v.get("target") == "/etc/flow/link"
    )
    assert declaration["read_only"] is True
    sibling = services["provider-files"]
    for key in ("read_only", "cap_drop", "security_opt", "restart", "image"):
        assert bridge.get(key) == sibling.get(key), key
    assert bridge["labels"]["de.fidonis.flow.trust"] == "platform"
    assert env.get("FLOW_SECURITY_PROFILE") == sibling["environment"].get("FLOW_SECURITY_PROFILE")


@pytest.mark.parametrize("stack", ["dev", "addon"])
def test_the_link_bridge_can_check_the_context_assertion(stack: str) -> None:
    """Without issuer and keys the bridge refuses to start (ADR 0056)."""
    env = _services(stack)["provider-link"]["environment"]
    control = _services(stack)["flow-control"]["environment"]
    assert env["FLOW_CONTEXT_ISSUER"] == control["FLOW_CONTEXT_ISSUER"]
    assert env["FLOW_CONTEXT_JWKS"] == "/run/flow/context-jwks.json"
    script = {
        "dev": "deploy/compose/dev/flow",
        "addon": "deploy/papaia-addon/integration/papaia-flow",
    }
    text = (ROOT / script[stack] / "pki-init.sh").read_text("utf-8")
    assert 'cp "$PKI/keys/context-jwks.json" "$PKI/provider-link/context-jwks.json"' in text


def test_the_core_finds_the_network_of_the_link_bridge_by_its_name() -> None:
    """ADR 0198, amendments: the core attaches its TLS bridges of the search
    server and of the ingester to this name, and the bridge calls them past
    flow-egress, nothing else; flow-doctor accepts the same two. The subnet is
    not the one of the unnamed network before (<base>.60): Docker would refuse
    the new network while `addon upgrade` still has the old."""
    compose = STACKS["addon"]["compose"]
    net = compose["networks"]["flow-p-link"]
    assert net["name"] == "${PAPAIA_PROJECT:-papaia}-papaia-flow-p-link"
    assert net["ipam"]["config"][0]["subnet"] == "10.231.61.0/24"
    env = _services("addon")["provider-link"]["environment"]
    assert env["NO_PROXY"] == "flow-ingress,qdrant-mcp-tls,qdrant-ingest-tls"
    assert set(env["NO_PROXY"].split(",")) - {"flow-ingress"} == doctor.LINK_CORE_PEERS
    assert "no_proxy" not in env
    # Only the add-on: the development stack has no core.
    assert _services("dev")["provider-link"]["environment"]["NO_PROXY"] == "flow-ingress"


@pytest.mark.parametrize("stack", STACK_NAMES)
def test_the_link_bridge_reaches_flow_ingress_past_the_exit(
    stack: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """flow-egress opens no way to flow-ingress: a redemption of a secret and
    a file of the run (ADR 0228) must not be sent through the proxy."""
    env = _services(stack)["provider-link"]["environment"]
    for name in ("HTTPS_PROXY", "NO_PROXY"):
        monkeypatch.delenv(name.lower(), raising=False)
        monkeypatch.setenv(name, str(env[name]))
    client = httpx.AsyncClient()
    direct = client._transport  # noqa: SLF001 - the route httpx takes
    route = client._transport_for_url  # noqa: SLF001
    assert route(httpx.URL(env["FLOW_INGRESS_URL"])) in (None, direct)
    assert route(httpx.URL("https://crm.example.org/")) is not direct


@pytest.mark.parametrize("stack", STACK_NAMES)
def test_the_link_bridge_goes_out_only_through_flow_egress(stack: str) -> None:
    compose = STACKS[stack]["compose"]
    services = _services(stack)
    entry = STACKS[stack]["egress"]["providers"]["link"]
    subnet = ipaddress.ip_network(compose["networks"]["flow-p-link"]["ipam"]["config"][0]["subnet"])
    assert ipaddress.ip_address(entry["listen"]) in subnet
    assert str(subnet) in STACKS[stack]["egress"]["provider_subnets"]
    assert services["flow-egress"]["networks"]["flow-p-link"]["ipv4_address"] == entry["listen"]
    assert services["provider-link"]["environment"]["HTTPS_PROXY"] == (
        f"http://{entry['listen']}:3128"
    )
    # Targets come from the approved connections of the add-on's provider only.
    assert entry["connect"] == []
    assert entry["forwards"] == []
    assert entry["name_env"] == "FLOW_EGRESS_LINK_PROVIDER"
    assert "FLOW_EGRESS_LINK_PROVIDER" in services["flow-egress"]["environment"]


@pytest.mark.parametrize("stack", STACK_NAMES)
def test_the_link_bridge_gets_a_certificate_and_a_signing_secret_of_its_own(stack: str) -> None:
    pki = STACKS[stack]["pki"]
    assert 'issue provider-link provider "$LINK_PROVIDER"' in pki
    assert '"$PKI/ingress/secrets/$LINK_PROVIDER.secret"' in pki
    assert '"$PKI/provider-link/signing.secret"' in pki
    init = _services(stack)["flow-pki-init"]["environment"]
    assert "FLOW_LINK_ADDON" in init


ALERTS = {
    "FlowRunsStuck": "flow_runs_stuck",
    "FlowSchedulesMissed": "flow_schedules_late",
    "FlowNotificationsFailing": "flow_notification_deliveries",
    "FlowLinkEventsQuarantined": "flow_link_events",
    "FlowQuotaRefusals": "flow_quota_refused_total",
    "FlowApiRateLimited": "flow_api_rate_limited_total",
}


@pytest.mark.parametrize("alert", sorted(ALERTS))
def test_the_new_metrics_have_alerts(alert: str) -> None:
    rules = {r["alert"]: r for g in RULES["groups"] for r in g["rules"] if "alert" in r}
    assert ALERTS[alert] in str(rules[alert]["expr"])
    assert rules[alert]["labels"]["severity"] == "warning"
