"""The relay for other modules runs whenever Flow runs (ADR 0173, FLO-39, FLO-44).

The catalog entry ``flow.runs`` names ``flow-module-relay:8080``; a module
reaches it on the named, internal network ``${PAPAIA_PROJECT:-papaia}-
papaia-flow-modules``, which it joins through the core key
``networks.join_addons[].network``. The core's own services (the personal
area ``me-web`` and the probe of ``doctor``) reach it on Flow's app network,
which it joins under the same alias (ADR 0203). All must exist in a default install,
without a profile. The add-on compose file is rendered here the way the core
starts it, by ``docker compose config`` without ``COMPOSE_PROFILES``; the
render reads files only and talks to no Docker daemon.

No containers needed.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from functools import cache
from pathlib import Path
from typing import Any

import pytest
import yaml

ADDON = Path(__file__).resolve().parents[1] / "papaia-addon"
MANIFEST = yaml.safe_load((ADDON / "papaia-app.yaml").read_text("utf-8"))
RELAY = "flow-module-relay"
MODULES = "flow-modules"
# Values the compose file requires (`:?`); the render only interpolates them.
REQUIRED = (
    "FLOW_HOST",
    "OIDC_ISSUER",
    "PAPAIA_BACKUP_DIR",
    "PAPAIA_CONFIG_DIR",
    "PAPAIA_FLOW_API_DB_PASSWORD",
    "PAPAIA_FLOW_DB_PASSWORD",
    "PAPAIA_FLOW_INGRESS_DB_PASSWORD",
    "PAPAIA_FLOW_INSTALLATION_ID",
    "PAPAIA_FLOW_TENANT",
    "PAPAIA_MODEL_KEY",
)


@cache
def _render(project: str | None) -> dict[str, Any]:
    """The compose file as Compose renders it without any profile."""
    docker = shutil.which("docker")
    assert docker is not None, "the render needs the docker CLI with the compose plugin"
    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": os.environ.get("HOME", "/nonexistent"),
        **{name: f"render-{name.lower()}" for name in REQUIRED},
    }
    env["OIDC_ISSUER"] = "https://idp.example.org/realms/papaia"
    env["PAPAIA_BACKUP_DIR"] = "/srv/papaia/backup"
    env["PAPAIA_CONFIG_DIR"] = "/srv/papaia/config"
    if project is not None:
        env["PAPAIA_PROJECT"] = project
    done = subprocess.run(  # noqa: S603 - fixed program and arguments
        [
            docker,
            "compose",
            "--project-directory",
            str(ADDON),
            "--env-file",
            os.devnull,
            "-f",
            str(ADDON / "docker-compose.yml"),
            "config",
            "--format",
            "json",
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert "COMPOSE_PROFILES" not in env
    rendered: dict[str, Any] = json.loads(done.stdout)
    return rendered


def _members(compose: dict[str, Any], network: str) -> set[str]:
    return {
        name for name, svc in compose["services"].items() if network in (svc.get("networks") or {})
    }


@pytest.mark.parametrize(
    ("project", "name"),
    [(None, "papaia-papaia-flow-modules"), ("suite-a", "suite-a-papaia-flow-modules")],
)
def test_a_default_install_runs_the_relay_on_the_named_internal_network(
    project: str | None, name: str
) -> None:
    compose = _render(project)
    assert RELAY in compose["services"]
    network = compose["networks"][MODULES]
    assert network["name"] == name
    assert network["internal"] is True
    assert not network.get("external")
    # Flow's members: the relay and the receiver of add-on events (ADR 0204).
    assert _members(compose, MODULES) == {RELAY, "flow-link-in"}


def test_the_relay_reaches_flow_api_only_and_holds_no_key() -> None:
    compose = _render(None)
    relay = compose["services"][RELAY]
    assert set(relay["networks"]) == {"app", "flow-relay", MODULES}
    assert relay["networks"][MODULES]["aliases"] == ["papaia-flow-api"]
    assert relay["networks"]["app"]["aliases"] == ["papaia-flow-api"]
    assert _members(compose, "flow-relay") == {"flow-api", RELAY}
    assert "ports" not in relay
    env = relay["environment"]
    # Without the suite PKI the listener has no TLS files; with it only the
    # paths of the relay's own certificate (ADR 0128). No token, no secret.
    assert env["FLOW_RELAY_CERT"] == ""
    assert env["FLOW_RELAY_KEY"] == ""
    assert env["FLOW_RELAY_UPSTREAM"] == "https://flow-api:8444"
    assert not [k for k in env if any(w in k for w in ("TOKEN", "SECRET", "PASSWORD"))]
    assert [v for v in relay["volumes"] if v["type"] == "volume"] == [
        {
            "type": "volume",
            "source": "flow-pki",
            "target": "/run/flow",
            "read_only": True,
            "volume": {"subpath": "relay"},
        }
    ]


def test_the_catalog_entry_names_the_relay_that_runs() -> None:
    compose = _render(None)
    (offer,) = [e for e in MANIFEST["exposes"] if e["id"] == "flow.runs"]
    service = offer["address"]["service"]
    assert service == RELAY
    assert service in compose["services"]
    assert MODULES in compose["services"][service]["networks"]
    # The network the core attaches me-web to and runs doctor's probe on.
    app = compose["services"][service]["networks"]["app"]
    assert compose["networks"]["app"]["name"] == "papaia-papaia-flow-net"
    # Under kritis the core names the relay by the name its certificate covers.
    (request,) = [s for s in MANIFEST["pki"]["services"] if s["name"] == service]
    assert set(request["server"]["dns"]) <= set(app["aliases"])
    assert (
        str(offer["address"]["port"])
        == compose["services"][service]["environment"]["FLOW_RELAY_PORT"]
    )
