"""The files of the delivery, read without starting anything (FLO-17, FLO-20-A4)."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import yaml

EDITION = Path(__file__).resolve().parent.parent
COMPOSE = EDITION / "docker-compose.yml"
# Parts of other papaia modules a standalone installation never starts or names.
PLATFORM_PARTS = ("librechat", "papaia-manager", "papaia-studio", "papaia-me", "papaia-assist")
ONE_SHOT = {
    "flow-db-init",
    "flow-pki-init",
    "flow-idp-init",
    "flow-idp-setup",
    "flow-backup-pack",
    "flow-backup-unpack",
    "flow-edge-cert",
    "flow-lifecycle",
}


def _compose() -> dict[str, Any]:
    data: dict[str, Any] = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))
    return data


def _delivery_text() -> dict[str, str]:
    """Every shipped file with its text; tests and build metadata are no part of it."""
    skip = {"tests", "src", "config", "secrets", "logs", "backups", "__pycache__"}
    found = {}
    for path in EDITION.rglob("*"):
        parts = path.relative_to(EDITION).parts
        # Caches and environments of the tools are no part of the delivery.
        if any(part.startswith(".") and part != ".env.example" for part in parts):
            continue
        if path.is_file() and not skip & set(parts):
            if path.name in ("uv.lock", "pyproject.toml"):
                continue
            found[path.relative_to(EDITION).as_posix()] = path.read_text(encoding="utf-8")
    return found


def test_only_the_edge_publishes_a_port() -> None:
    services = _compose()["services"]
    publishing = {name for name, service in services.items() if service.get("ports")}
    assert publishing == {"flow-edge"}
    ports = services["flow-edge"]["ports"]
    assert len(ports) == 1
    assert "${FLOW_HTTPS_PORT:-443}" in str(ports[0])


def test_every_service_is_hardened_and_labelled() -> None:
    for name, service in _compose()["services"].items():
        assert service["read_only"] is True, name
        assert service["cap_drop"] == ["ALL"], name
        assert "no-new-privileges:true" in service["security_opt"], name
        assert service["labels"]["de.fidonis.module"] == "papaia-flow", name
        assert "build" not in service, name


def test_every_network_but_the_way_out_is_internal() -> None:
    networks = _compose()["networks"]
    open_networks = {name for name, net in networks.items() if not (net or {}).get("internal")}
    # flow-front carries the published port of the edge; flow-outside is the
    # way out of flow-egress.
    assert open_networks == {"flow-front", "flow-outside"}
    services = _compose()["services"]
    on_outside = {n for n, s in services.items() if "flow-outside" in _networks(s)}
    assert on_outside == {"flow-egress"}
    assert {n for n, s in services.items() if "flow-front" in _networks(s)} == {"flow-edge"}


def _networks(service: dict[str, Any]) -> set[str]:
    declared = service.get("networks") or []
    return set(declared)


def test_no_part_of_the_platform_is_started_or_required() -> None:
    compose = _compose()
    text = COMPOSE.read_text(encoding="utf-8").lower()
    for part in PLATFORM_PARTS:
        assert part not in text, part
    assert "PAPAIA_CONFIG_DIR" not in COMPOSE.read_text(encoding="utf-8")
    for name, network in compose["networks"].items():
        assert not (network or {}).get("external"), name
    for name, service in compose["services"].items():
        if "papaia-flow:" in service["image"]:
            assert service["environment"]["PAPAIA_MODE"] == "standalone", name


def test_long_running_services_restart_and_one_shots_do_not() -> None:
    for name, service in _compose()["services"].items():
        expected = "no" if name in ONE_SHOT else "unless-stopped"
        assert service["restart"] == expected, name


def test_the_smoke_test_knows_every_long_running_service() -> None:
    services = _compose()["services"]
    running = {
        name for name, s in services.items() if name not in ONE_SHOT and not s.get("profiles")
    }
    flowctl = (EDITION / "flowctl").read_text(encoding="utf-8")
    listed = re.search(r'^SERVICES="([^"]+)"$', flowctl, re.MULTILINE)
    assert listed is not None
    assert set(listed[1].split()) == running
    # The bundled identity provider runs only in its identity mode.
    bundled = {
        name
        for name, s in services.items()
        if name not in ONE_SHOT and s.get("profiles") == ["idp-bundled"]
    }
    listed = re.search(r'^readonly BUNDLED_SERVICES="([^"]+)"$', flowctl, re.MULTILINE)
    assert listed is not None
    assert set(listed[1].split()) == bundled == {"flow-idp"}


def test_the_version_of_the_delivery_is_the_tag_of_the_flow_image() -> None:
    version = (EDITION / "VERSION").read_text(encoding="utf-8").strip()
    image = _compose()["services"]["flow-control"]["image"]
    assert f"ghcr.io/fidonis/papaia-flow:{version}@sha256:" in image


def test_no_development_stand_in_switch_is_shipped() -> None:
    """FLO-20-A4: no switch that accepts a stand-in or weakens a check."""
    switch = re.compile(
        r"ACCEPT_STANDIN|STANDIN|ALLOW_PLAINTEXT|INSECURE|start-dev|--import-realm"
        r"|direct.?access|DEV_MODE|SKIP_VERIFY|verify\s*=\s*False",
        re.IGNORECASE,
    )
    for name, text in _delivery_text().items():
        assert not switch.search(text), name


def test_the_example_holds_no_secret_and_names_every_setting_of_the_installer() -> None:
    example = (EDITION / ".env.example").read_text(encoding="utf-8")
    assert "PASSWORD" not in example
    for setting in (
        "FLOW_PROJECT",
        "FLOW_PUBLIC_HOST",
        "FLOW_HTTPS_PORT",
        "FLOW_OIDC_ISSUER",
        "FLOW_INSTALLATION_ID",
    ):
        assert re.search(rf"^{setting}=", example, re.MULTILINE), setting


def test_secrets_reach_the_compose_file_by_variable_only() -> None:
    text = COMPOSE.read_text(encoding="utf-8")
    for line in text.splitlines():
        if "PASSWORD" in line and ":" in line and not line.lstrip().startswith("#"):
            value = line.split(":", 1)[1]
            if "PASSWORD" in line.split(":", 1)[0] and value.strip():
                assert "${" in value or value.strip().startswith("/"), line


def test_the_manual_names_the_size_of_the_machine_and_the_commands() -> None:
    manual = (EDITION / "docs" / "handbuch.md").read_text(encoding="utf-8")
    assert "4 vCPU" in manual and "8 GB" in manual
    for command in (
        "./flowctl install",
        "./flowctl smoke",
        "./flowctl model-gateway --url",
        "./flowctl backup",
        "./flowctl restore",
        "./flowctl upgrade --version=",
        "./flowctl uninstall --purge",
    ):
        assert command in manual, command


def test_the_backup_containers_have_no_network_and_read_what_they_back_up() -> None:
    services = _compose()["services"]
    for name in ("flow-backup-pack", "flow-backup-unpack"):
        assert services[name]["network_mode"] == "none", name
        assert services[name]["profiles"] == ["actions"], name
        assert "depends_on" not in services[name], name
    for volume in services["flow-backup-pack"]["volumes"]:
        assert volume["read_only"] is True, volume
    # The database is dumped by its own server, never read as files.
    for name in ("flow-backup-pack", "flow-backup-unpack"):
        assert "flow-pgdata" not in str(services[name]["volumes"]), name


def test_the_first_delivery_names_no_incompatible_change() -> None:
    notes = (EDITION / "upgrade-notes.txt").read_text(encoding="utf-8")
    lines = [line for line in notes.splitlines() if line and not line.startswith("#")]
    version = (EDITION / "VERSION").read_text(encoding="utf-8").strip()
    for line in lines:
        assert re.fullmatch(r"\d+\.\d+\.\d+\|[^|]+\|[^|]+", line), line
        assert line.split("|")[0] != version or version != "0.1.0", line


# -- the model gateway the operator enters (FLO-24-A3) ------------------------------------

MODEL_NET = "10.231.23"


def test_the_key_of_the_model_gateway_reaches_the_worker_read_only() -> None:
    services = _compose()["services"]
    mounts = [m for m in services["flow-pki-init"]["volumes"] if isinstance(m, dict)]
    gateway = [m for m in mounts if m.get("source") == "./secrets/model-gateway"]
    assert gateway == [
        {
            "type": "bind",
            "source": "./secrets/model-gateway",
            "target": "/model-gateway",
            "read_only": True,
        }
    ]
    # No other service mounts the secrets of the installation.
    for name, service in services.items():
        if name == "flow-pki-init":
            continue
        for mount in service.get("volumes", []):
            source = mount.get("source", "") if isinstance(mount, dict) else mount.split(":")[0]
            assert not str(source).startswith(("./secrets", "secrets")), (name, mount)
    worker = services["flow-worker"]["environment"]
    assert worker["FLOW_LLM_GATEWAY_URL"] == "${FLOW_LLM_GATEWAY_URL-}"
    assert worker["FLOW_LLM_GATEWAY_KEY_FILE"] == "${FLOW_LLM_GATEWAY_KEY_FILE-}"
    assert worker["FLOW_LLM_GATEWAY_CA_FILE"] == "${FLOW_LLM_GATEWAY_CA_FILE-}"
    assert worker["FLOW_LLM_GATEWAY_PROXY"] == "${FLOW_LLM_GATEWAY_PROXY-}"
    script = (EDITION / "pki" / "pki-init.sh").read_text(encoding="utf-8")
    assert "/model-gateway/key" in script
    assert '"$PKI/worker/model-gateway.key"' in script


def test_the_check_and_the_status_know_the_entered_gateway() -> None:
    services = _compose()["services"]
    for name in ("flow-control", "flow-api"):
        env = services[name]["environment"]
        for setting in (
            "FLOW_LLM_GATEWAY_URL",
            "FLOW_LLM_GATEWAY_KEY_FILE",
            "FLOW_LLM_GATEWAY_MODELS",
        ):
            assert env[setting] == "${" + setting + "-}", (name, setting)
    assert services["flow-api"]["environment"]["FLOW_LLM_GATEWAY_PROXY"] == (
        "${FLOW_LLM_GATEWAY_PROXY-}"
    )


def test_every_provider_network_is_internal_with_an_isolated_gateway() -> None:
    networks = _compose()["networks"]
    providers = sorted(name for name in networks if name.startswith("flow-p-"))
    assert "flow-p-schedule" in providers
    for name in providers:
        net = networks[name]
        assert net["internal"] is True, name
        for family in ("ipv4", "ipv6"):
            opt = f"com.docker.network.bridge.gateway_mode_{family}"
            assert net.get("driver_opts", {}).get(opt) == "isolated", (name, family)


def test_an_outside_gateway_is_reached_through_its_own_channel_only() -> None:
    data = _compose()
    network = data["networks"]["flow-model"]
    assert network["internal"] is True
    assert network["ipam"]["config"] == [{"subnet": f"{MODEL_NET}.0/24"}]
    assert network["driver_opts"]["com.docker.network.bridge.gateway_mode_ipv4"] == "isolated"
    on_it = {name for name, s in data["services"].items() if "flow-model" in s.get("networks", [])}
    assert on_it == {"flow-worker", "flow-api", "flow-egress"}
    assert data["services"]["flow-egress"]["networks"]["flow-model"] == {
        "ipv4_address": f"{MODEL_NET}.10"
    }
    assert data["services"]["flow-egress"]["environment"]["FLOW_MODEL_TARGET"] == (
        "${FLOW_MODEL_TARGET-}"
    )
    egress = json.loads((EDITION / "flow" / "egress.json").read_text(encoding="utf-8"))
    assert egress["channels"]["model"] == {
        "listen": f"{MODEL_NET}.10",
        "subnet": f"{MODEL_NET}.0/24",
        "targets_env": "FLOW_MODEL_TARGET",
    }
    flowctl = (EDITION / "flowctl").read_text(encoding="utf-8")
    assert f"readonly MODEL_PROXY=http://{MODEL_NET}.10:3128" in flowctl


def test_the_example_names_the_settings_of_the_model_gateway_empty() -> None:
    example = (EDITION / ".env.example").read_text(encoding="utf-8")
    for setting in (
        "FLOW_LLM_GATEWAY_URL",
        "FLOW_LLM_GATEWAY_KEY_FILE",
        "FLOW_LLM_GATEWAY_CA_FILE",
        "FLOW_LLM_GATEWAY_MODELS",
        "FLOW_LLM_GATEWAY_PROXY",
        "FLOW_LLM_GATEWAY_PROFILE",
        "FLOW_MODEL_TARGET",
    ):
        assert re.search(rf"^{setting}=$", example, re.MULTILINE), setting
