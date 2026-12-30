"""The action enrol-provider of the add-on bundle (ADR 0231): it sees one
key of the certificate authority, read-only, and one directory of the operator, nothing
else of Flow, and has no network."""

from __future__ import annotations

import re
from pathlib import Path

import yaml

BUNDLE = Path(__file__).resolve().parents[1] / "papaia-addon"
MANIFEST = yaml.safe_load((BUNDLE / "papaia-app.yaml").read_text("utf-8"))
SERVICE = yaml.safe_load((BUNDLE / "docker-compose.yml").read_text("utf-8"))["services"][
    "flow-provider-enrol"
]


def test_the_action_names_the_service_without_arguments() -> None:
    action = MANIFEST["actions"]["enrol-provider"]
    assert action["service"] == "flow-provider-enrol"
    assert action["args"] == []
    assert SERVICE["profiles"] == ["actions"]


def test_it_has_no_network_and_two_capabilities() -> None:
    assert SERVICE["network_mode"] == "none"
    assert "networks" not in SERVICE
    assert SERVICE["cap_drop"] == ["ALL"]
    assert SERVICE["cap_add"] == ["CHOWN", "DAC_OVERRIDE"]
    assert SERVICE["read_only"] is True


def test_it_mounts_what_it_needs_of_the_authority_and_one_directory_to_write() -> None:
    mounts = {m["target"]: m for m in SERVICE["volumes"]}
    # One key, the one of the provider intermediate: never the root key, nor
    # those that issue workers and services.
    volume = {t: m["volume"]["subpath"] for t, m in mounts.items() if m["type"] == "volume"}
    assert volume == {
        "/run/flow-ca/keys/provider-ca": "ca/keys/provider-ca",
        "/run/flow-ca/provider-ca.pem": "ca/provider-ca.pem",
        "/run/flow-ca/worker-ca.pem": "ca/worker-ca.pem",
        "/run/flow-ca/service-ca.pem": "ca/service-ca.pem",
    }
    assert set(mounts) - set(volume) == {
        "/run/flow-providers",
        "/etc/flow/providers/egress.json",
        "/etc/flow/egress.json",
    }
    assert [t for t, m in mounts.items() if not m.get("read_only")] == ["/run/flow-providers"]
    # A missing directory is never made by Docker, for root and open to others.
    assert mounts["/run/flow-providers"]["bind"] == {"create_host_path": False}


def test_the_settings_take_provider_names_and_an_absolute_path() -> None:
    prompts = MANIFEST["env_prompts"]
    names = prompts["PAPAIA_FLOW_ENROL_PROVIDERS"]["pattern"]
    assert all(re.match(names, v) for v in ("", "meter", "meter,my_scale", "meter, gauge"))
    assert not any(re.match(names, v) for v in ("Meter", "../ca", "meter;ls", "meter,"))
    directory = prompts["PAPAIA_FLOW_PROVIDER_DIR"]["pattern"]
    assert re.match(directory, "") and re.match(directory, "/srv/papaia/providers")
    assert not re.match(directory, "providers") and not re.match(directory, "/a:/b")
