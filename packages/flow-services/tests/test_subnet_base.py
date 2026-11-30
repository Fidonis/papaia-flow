"""OPS-22, PLT-65-A6: the networks of the add-on bundle follow one base.

* ``PAPAIA_FLOW_SUBNET_BASE`` names a private /16 by its first two octets;
  anything else is refused;
* the compose file's references to it resolve to the operator's base or to
  the one default;
* flow-egress resolves ``{subnet_base}`` in its configuration from the
  variable its configuration names and refuses to start without a valid
  base, so it never listens on an address of another layout.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from papaia_flow_services import egress, subnet_base


@pytest.mark.parametrize(
    ("text", "network"),
    [
        ("10.231", "10.231.0.0/16"),
        ("10.0", "10.0.0.0/16"),
        ("10.255", "10.255.0.0/16"),
        ("172.16", "172.16.0.0/16"),
        ("172.31", "172.31.0.0/16"),
        ("192.168", "192.168.0.0/16"),
    ],
)
def test_a_private_16_is_a_base(text: str, network: str) -> None:
    assert str(subnet_base.parse(text)) == network


@pytest.mark.parametrize(
    "text",
    [
        "",
        "10",
        "10.231.0",
        "10.231.0.0/16",
        "10.256",
        "10.01",
        "010.231",
        "11.0",
        "8.8",
        "172.15",
        "172.32",
        "192.169",
        "169.254",
        "127.0",
        " 10.231",
        "10.231\n",
        "10.x",
    ],
)
def test_anything_else_is_refused(text: str) -> None:
    with pytest.raises(subnet_base.SubnetBaseError):
        subnet_base.parse(text)


def test_the_pattern_and_the_default_agree() -> None:
    assert subnet_base.parse(subnet_base.DEFAULT) == subnet_base.parse("10.231")


@pytest.mark.parametrize(
    ("env", "expected"),
    [
        ({}, "10.231.21.0/24"),
        ({"PAPAIA_FLOW_SUBNET_BASE": ""}, "10.231.21.0/24"),
        ({"PAPAIA_FLOW_SUBNET_BASE": "172.20"}, "172.20.21.0/24"),
    ],
)
def test_compose_references_resolve_like_compose(env: dict[str, str], expected: str) -> None:
    text = "subnet: ${PAPAIA_FLOW_SUBNET_BASE:-10.231}.21.0/24"
    assert subnet_base.interpolate(text, env) == f"subnet: {expected}"


def test_an_invalid_base_in_the_environment_is_refused() -> None:
    with pytest.raises(subnet_base.SubnetBaseError):
        subnet_base.interpolate(
            "${PAPAIA_FLOW_SUBNET_BASE:-10.231}.21.0/24", {"PAPAIA_FLOW_SUBNET_BASE": "8.8"}
        )


def test_a_reference_without_default_and_without_value_is_refused() -> None:
    with pytest.raises(subnet_base.SubnetBaseError):
        subnet_base.interpolate("${PAPAIA_FLOW_SUBNET_BASE}.21.0/24", {})


def _config() -> dict[str, Any]:
    return {
        "subnet_base_env": "FLOW_EGRESS_SUBNET_BASE",
        "provider_subnets": ["{subnet_base}.21.0/24"],
        "providers": {
            "files": {"listen": "{subnet_base}.21.10", "connect": [], "forwards": []},
        },
        "channels": {
            "siem": {
                "listen": "{subnet_base}.50.10",
                "subnet": "{subnet_base}.50.0/24",
                "targets_env": "FLOW_EGRESS_SIEM_TARGET",
            }
        },
    }


@pytest.mark.parametrize("base", ["10.231", "10.242", "192.168"])
def test_egress_listens_on_the_addresses_of_its_base(base: str) -> None:
    out = subnet_base.resolve(_config(), {"FLOW_EGRESS_SUBNET_BASE": base})
    assert "subnet_base_env" not in out
    assert out["providers"]["files"]["listen"] == f"{base}.21.10"
    assert out["provider_subnets"] == [f"{base}.21.0/24"]
    assert out["channels"]["siem"] == {
        "listen": f"{base}.50.10",
        "subnet": f"{base}.50.0/24",
        "targets_env": "FLOW_EGRESS_SIEM_TARGET",
    }
    # The derived subnets are blocked as targets, as the literal ones were.
    blocked = {str(n) for n in egress.Egress(out).blocked}
    assert {f"{base}.21.0/24", f"{base}.50.0/24"} <= blocked


def test_the_configuration_itself_is_not_changed() -> None:
    config = _config()
    subnet_base.resolve(config, {"FLOW_EGRESS_SUBNET_BASE": "10.242"})
    assert config == _config()


@pytest.mark.parametrize(
    "env",
    [
        {},
        {"FLOW_EGRESS_SUBNET_BASE": ""},
        {"FLOW_EGRESS_SUBNET_BASE": "8.8"},
        {"FLOW_EGRESS_SUBNET_BASE": "10.231.21"},
    ],
)
def test_egress_without_a_valid_base_does_not_start(env: dict[str, str]) -> None:
    with pytest.raises(subnet_base.SubnetBaseError):
        subnet_base.resolve(_config(), env)


def test_a_placeholder_without_its_variable_is_refused() -> None:
    config = _config()
    del config["subnet_base_env"]
    with pytest.raises(subnet_base.SubnetBaseError):
        subnet_base.resolve(config, {"FLOW_EGRESS_SUBNET_BASE": "10.231"})


@pytest.mark.parametrize("name", ["", "lower", "A-B", 7, "X" * 65])
def test_the_variable_name_is_checked(name: object) -> None:
    config = {**_config(), "subnet_base_env": name}
    with pytest.raises(subnet_base.SubnetBaseError):
        subnet_base.resolve(config, {str(name): "10.231"})


def test_a_configuration_without_placeholders_is_used_as_written() -> None:
    config = {"providers": {"files": {"listen": "10.231.21.10"}}}
    assert subnet_base.resolve(config, {}) == config


def test_egress_reads_its_file_with_the_base_of_its_environment(tmp_path: Path) -> None:
    path = tmp_path / "egress.json"
    path.write_text(json.dumps(_config()), "utf-8")
    out = egress.load_config(path, {"FLOW_EGRESS_SUBNET_BASE": "172.20"})
    assert out["providers"]["files"]["listen"] == "172.20.21.10"
    with pytest.raises(subnet_base.SubnetBaseError):
        egress.load_config(path, {})
