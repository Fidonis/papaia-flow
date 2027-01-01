"""Static checks of the operational routes of both stacks (ADR 0098, ADR 0099).

* The SIEM export of flow-control leaves only through its channel of
  flow-egress, on a network that the two share with nobody else; the
  targets of the channel come from the operator's setting, never from
  flow-control.
* The OTLP export of every process is wired but off until an endpoint is set.
* The outbox of the federated governance events delivers into a volume of
  its own, and the public key is printed by an action without a network.

No containers needed.
"""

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
        "federation": "flow-federation",
    },
    "dev": {
        "compose": yaml.safe_load((DEV / "docker-compose.yml").read_text()),
        "egress": json.loads((DEV / "flow" / "egress.json").read_text()),
        "pki": (DEV / "flow" / "pki-init.sh").read_text(),
        "federation": "flow-dev-federation",
    },
}
MANIFEST = yaml.safe_load((ADDON / "papaia-app.yaml").read_text())
ADDON_ENV = (ADDON / ".env.example").read_text()
SIEM_NET = "flow-siem-out"
SIEM_SUBNET = "10.231.50.0/24"
SIEM_PROXY = "10.231.50.10"
TRACED = (
    "flow-control",
    "flow-api",
    "flow-ingress",
    "flow-worker",
    "flow-poller",
    "provider-files",
    "provider-schedule",
)


def _nets(svc: dict[str, Any]) -> set[str]:
    return {str(n) for n in svc.get("networks", [])}


# -- SIEM route ---------------------------------------------------------------------


@pytest.mark.parametrize("stack", sorted(STACKS))
def test_the_siem_network_joins_only_flow_control_and_flow_egress(stack: str) -> None:
    compose = STACKS[stack]["compose"]
    services = compose["services"]
    net = compose["networks"][SIEM_NET]
    assert net["internal"] is True
    assert net["driver_opts"]["com.docker.network.bridge.gateway_mode_ipv4"] == "isolated"
    assert net["ipam"]["config"][0]["subnet"] == SIEM_SUBNET
    members = {name for name, svc in services.items() if SIEM_NET in _nets(svc)}
    assert members == {"flow-control", "flow-egress"}
    assert services["flow-egress"]["networks"][SIEM_NET] == {"ipv4_address": SIEM_PROXY}
    # flow-control still has no leg outside and none in a provider network (B-04).
    control = _nets(services["flow-control"])
    assert "flow-outside" not in control
    assert not {n for n in control if n.startswith("flow-p-")}


@pytest.mark.parametrize("stack", sorted(STACKS))
def test_the_siem_channel_of_flow_egress_is_bound_to_that_network(stack: str) -> None:
    egress = STACKS[stack]["egress"]
    channel = egress["channels"]["siem"]
    assert channel["listen"] == SIEM_PROXY
    assert channel["subnet"] == SIEM_SUBNET
    assert ipaddress.ip_address(channel["listen"]) in ipaddress.ip_network(channel["subnet"])
    # Targets only from the operator's setting, never a static list here.
    assert channel["targets_env"] == "FLOW_EGRESS_SIEM_TARGET"
    assert "connect" not in channel
    assert "forwards" not in channel
    assert "siem" not in egress["providers"]


@pytest.mark.parametrize("stack", sorted(STACKS))
def test_flow_control_and_flow_egress_read_the_same_siem_target(stack: str) -> None:
    services = STACKS[stack]["compose"]["services"]
    control = services["flow-control"]["environment"]
    egress = services["flow-egress"]["environment"]
    assert control["FLOW_SIEM_TARGET"] == egress["FLOW_EGRESS_SIEM_TARGET"]
    assert control["FLOW_SIEM_TARGET"].startswith("${") and ":-}" in control["FLOW_SIEM_TARGET"]
    assert control["FLOW_SIEM_PROXY"] == f"http://{SIEM_PROXY}:3128"
    # The SIEM export stays next to the directory copy that verify reads.
    assert control["FLOW_SIEM_EXPORT"] == "/var/lib/flow/siem/governance.jsonl"


def test_siem_credentials_are_file_references_in_the_config_directory() -> None:
    env = STACKS["addon"]["compose"]["services"]["flow-control"]["environment"]
    for key in (
        "FLOW_SIEM_CA",
        "FLOW_SIEM_CLIENT_CERT",
        "FLOW_SIEM_CLIENT_KEY",
        "FLOW_SIEM_TOKEN_FILE",
    ):
        found = re.fullmatch(r"\$\{(PAPAIA_FLOW_SIEM_[A-Z_]+):-\}", env[key])
        assert found, key
        assert re.search(rf"^{found[1]}=$", ADDON_ENV, re.M), key
    assert re.search(r"^PAPAIA_FLOW_SIEM_TARGET=$", ADDON_ENV, re.M)
    assert "/etc/flow/config/siem/" in ADDON_ENV


# -- OTLP ---------------------------------------------------------------------------


# The spans of a provider's action are sent by the worker (ADR 0240).
SENDERS = {"flow-control", "flow-worker"}


def test_every_process_can_export_spans_but_is_off_by_default() -> None:
    services = STACKS["addon"]["compose"]["services"]
    # A provider gets no setting of the collector (ADR 0240).
    providers = {name: svc for name, svc in services.items() if name.startswith("provider-")}
    assert len(providers) == 9  # noqa: PLR2004
    for name, svc in providers.items():
        assert not [key for key in svc["environment"] if "OTLP" in key or "OTEL" in key], name
    for name in sorted(set(TRACED) - set(providers)):
        env = services[name]["environment"]
        assert env["FLOW_OTEL_EXPORTER_OTLP_ENDPOINT"] == "${PAPAIA_FLOW_OTLP_ENDPOINT:-}", name
        assert env["FLOW_OTEL_EXPORTER_OTLP_CERTIFICATE"] == "${PAPAIA_FLOW_OTLP_CA:-}", name
        mounts = [v for v in services[name]["volumes"] if isinstance(v, dict)]
        certs = [v for v in mounts if v.get("target") == "/certs"]
        assert certs and certs[0]["read_only"] is True, name
    # The secret lies in the own directory of a service that sends spans, never
    # in /certs, which other modules mount too (ADR 0237).
    named = {
        name: svc["environment"]["FLOW_OTEL_EXPORTER_OTLP_SECRET_FILE"]
        for name, svc in services.items()
        if "FLOW_OTEL_EXPORTER_OTLP_SECRET_FILE" in (svc.get("environment") or {})
    }
    assert named == dict.fromkeys(SENDERS, "/run/flow/otlp.secret")
    # An earlier build wrote it for seven providers too: those files go.
    given = ("files", "http", "mail", "docs", "soap", "sql", "link")
    gone = f"for dir in {' '.join(f'provider-{name}' for name in given)}; do"
    removal = f'{gone}\n    rm -f "$PKI/$dir/otlp.secret"\ndone\n'
    assert removal in STACKS["addon"]["pki"]
    for name in SENDERS:
        mounts = [v for v in services[name]["volumes"] if isinstance(v, dict)]
        (own,) = [v for v in mounts if v.get("target") == "/run/flow"]
        assert own["read_only"] is True, name
        written = f'"$PKI/{own["volume"]["subpath"]}/otlp.secret" 10001:10001 optional'
        assert f"put_secret PAPAIA_FLOW_OTLP_SECRET {written}" in STACKS["addon"]["pki"], name
    # Ratings and deletions have secrets of their own in the directory of
    # flow-control, which no worker and no provider mounts (TEL-08, TEL-11;
    # ADR 0243, ADR 0245).
    for name in ("RATINGS", "DELETIONS"):
        setting, file = f"FLOW_TRACE_{name}_SECRET_FILE", f"{name.lower()}.secret"
        holders = {
            n: svc for n, svc in services.items() if setting in (svc.get("environment") or {})
        }
        assert list(holders) == ["flow-control"]
        assert holders["flow-control"]["environment"][setting] == f"/run/flow/{file}"
        written = f'put_secret PAPAIA_FLOW_{name}_SECRET "$PKI/control/{file}" 10001:10001'
        assert STACKS["addon"]["pki"].count(f"put_secret PAPAIA_FLOW_{name}_SECRET") == 1
        assert f"{written} optional" in STACKS["addon"]["pki"]
        assert re.search(rf"^PAPAIA_FLOW_{name}_SECRET=$", ADDON_ENV, re.M)
    mounting = {
        name
        for name, svc in services.items()
        for v in svc.get("volumes") or ()
        if isinstance(v, dict)
        and v.get("source") == "flow-pki"
        and (v.get("volume") or {}).get("subpath") == "control"
    }
    assert mounting == {"flow-control"}
    assert re.search(r"^PAPAIA_FLOW_OTLP_ENDPOINT=$", ADDON_ENV, re.M)
    assert re.search(r"^PAPAIA_FLOW_OTLP_CA=$", ADDON_ENV, re.M)
    assert re.search(r"^PAPAIA_FLOW_OTLP_SECRET=$", ADDON_ENV, re.M)
    # No collector of Flow's own: the core is to bring it (CORE-P02, ADR 0098).
    assert not [s for s in services.values() if "otel" in str(s.get("image", ""))]


# -- outbox of the federated governance events --------------------------------------


@pytest.mark.parametrize("stack", sorted(STACKS))
def test_the_outbox_delivers_into_a_volume_only_flow_control_writes(stack: str) -> None:
    compose = STACKS[stack]["compose"]
    services = compose["services"]
    volume = STACKS[stack]["federation"]
    env = services["flow-control"]["environment"]
    assert env["FLOW_FEDERATION_DIR"] == "/var/lib/flow/federation"
    assert env["FLOW_INSTALLATION_ID"]
    writers = {
        name
        for name, svc in services.items()
        for v in svc.get("volumes", [])
        if (isinstance(v, str) and v.startswith(f"{volume}:"))
        or (isinstance(v, dict) and v.get("source") == volume and not v.get("read_only"))
    }
    assert writers == {"flow-control", "flow-pki-init"}
    assert f"{volume}:/var/lib/flow/federation" in services["flow-control"]["volumes"]
    assert volume in compose["volumes"]
    # flow-pki-init hands the directory to flow-control's user once.
    pki = STACKS[stack]["pki"]
    assert "/federation" in pki
    assert re.search(r'chown 10001:10001 "\$dir"', pki)


def test_the_bundle_names_the_outbox_volume_for_the_receiver() -> None:
    compose = STACKS["addon"]["compose"]
    assert compose["volumes"]["flow-federation"]["name"] == (
        "${PAPAIA_PROJECT:-papaia}-papaia-flow-federation"
    )
    env = compose["services"]["flow-control"]["environment"]
    assert env["FLOW_INSTALLATION_ID"] == "${PAPAIA_FLOW_INSTALLATION_ID:?set in .env}"
    prompt = MANIFEST["env_prompts"]["PAPAIA_FLOW_INSTALLATION_ID"]
    pattern = prompt["pattern"]
    assert re.match(pattern, "acme-prod")
    assert not re.match(pattern, "Acme Prod")
    assert not re.match(pattern, "flow:acme")  # the id is a part of the event id


def test_the_public_key_is_printed_by_an_action_without_network_or_secret() -> None:
    """The receiver takes the key out of band (governance-events-v1, section 6):
    flow-pki-init writes the public half to a directory of its own, and the
    action prints it without seeing any private key."""
    services = STACKS["addon"]["compose"]["services"]
    action = MANIFEST["actions"]["federation-key"]
    assert action["args"] == []
    svc = services[action["service"]]
    assert svc["profiles"] == ["actions"]
    assert svc["network_mode"] == "none"
    assert svc["entrypoint"] == ["cat"]
    assert svc["command"] == ["/run/flow/governance-event-key.pem"]
    (pki,) = [v for v in svc["volumes"] if isinstance(v, dict) and v.get("source") == "flow-pki"]
    assert pki["read_only"] is True
    assert pki["volume"]["subpath"] == "public"
    assert "environment" not in svc
    script = STACKS["addon"]["pki"]
    assert (
        'flow-federation public-key "$PKI/keys/governance.pem" >'
        ' "$PKI/public/governance-event-key.pem"' in script
    )
