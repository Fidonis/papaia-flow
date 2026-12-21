"""The grant page and the delegation key in the stack (FLO-29, PLT-17, PLT-58;
ADR 0137, ADR 0139, ADR 0160, ADR 0172).

The holder of the delegation key (flow-control) serves the grant page on a
listener of its own; flow-api, the only way in of the core's proxy, passes
exactly its two paths there. The key lies in a volume of its own, mounted
read-only into the holder and never into the database; the sealed material
lies in the database, which every restore point holds. The manifest
declares the delegation, its target and the action that ends every
delegation of a restore point. No containers needed.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
ADDON = ROOT / "deploy" / "papaia-addon"
MANIFEST: dict[str, Any] = yaml.safe_load((ADDON / "papaia-app.yaml").read_text(encoding="utf-8"))
COMPOSE: dict[str, Any] = yaml.safe_load((ADDON / "docker-compose.yml").read_text(encoding="utf-8"))
SERVICES: dict[str, Any] = COMPOSE["services"]
KEY_VOLUME = "flow-delegation-key"
MATERIAL_VOLUME = "flow-pgdata"


def _env(service: str) -> dict[str, str]:
    return {str(k): str(v) for k, v in SERVICES[service]["environment"].items()}


def _volume_mounts(service: str, volume: str) -> list[dict[str, Any]]:
    """The mounts of ``volume`` in ``service``, in the long form."""
    found = []
    for entry in SERVICES[service].get("volumes", []):
        if isinstance(entry, dict):
            if entry.get("source") == volume:
                found.append(entry)
            continue
        parts = str(entry).split(":")
        if parts[0] == volume:
            found.append({"source": parts[0], "target": parts[1], "read_only": parts[2:] == ["ro"]})
    return found


def _networks(service: str) -> set[str]:
    networks = SERVICES[service].get("networks", [])
    return set(networks) if isinstance(networks, list) else set(networks)


def test_the_holder_mounts_the_key_read_only_and_serves_the_grant_page() -> None:
    env = _env("flow-control")
    (mount,) = _volume_mounts("flow-control", KEY_VOLUME)
    assert mount["read_only"] is True
    key_file = Path(env["FLOW_DELEGATION_KEY_FILE"])
    assert key_file.parent == Path(mount["target"])
    port = env["FLOW_DELEGATION_PORT"]
    assert port.isdigit()
    others = {v for k, v in env.items() if k.endswith("_PORT") and k != "FLOW_DELEGATION_PORT"}
    assert port not in others
    # The grant page needs the address persons see; the installer asks for it
    # as an https origin (the holder does not start without it).
    assert env["FLOW_PUBLIC_URL"] == "${PAPAIA_FLOW_PUBLIC_URL:-}"
    assert MANIFEST["env_prompts"]["PAPAIA_FLOW_PUBLIC_URL"]["pattern"] == "^https://[^/]+$"


def test_the_key_never_shares_a_volume_with_the_material() -> None:
    holders = {s for s in SERVICES if _volume_mounts(s, KEY_VOLUME)}
    assert holders == {"flow-pki-init", "flow-control", "flow-post-restore"}
    assert not _volume_mounts("flow-db", KEY_VOLUME)
    for service in holders:
        assert not _volume_mounts(service, MATERIAL_VOLUME), service
    # Only the init and the action of a restore write the key.
    assert _volume_mounts("flow-control", KEY_VOLUME)[0]["read_only"] is True


def test_flow_api_passes_the_grant_page_to_the_holder() -> None:
    port = _env("flow-control")["FLOW_DELEGATION_PORT"]
    assert _env("flow-api")["FLOW_DELEGATION_UPSTREAM"] == f"https://flow-control:{port}"
    # Over a network the two already share; the holder stays off the shared one.
    assert "flow-commands" in _networks("flow-api") & _networks("flow-control")
    assert "app" not in _networks("flow-control")
    # flow-api is the one way in of the core's proxy.
    way_in = next(e for e in MANIFEST["integration"]["nginx"] if e["host_key"] == "flow")
    assert way_in["service"] == "flow-api"
    assert str(way_in["port"]) == _env("flow-api")["FLOW_API_EDGE_PORT"]


def test_the_manifest_declares_the_delegation_and_its_target() -> None:
    declared = [e for e in MANIFEST["exposes"] if "delegation" in e]
    assert len(declared) == 1
    delegation = declared[0]["delegation"]
    assert delegation["purposes"] == ["flow.run"]
    assert delegation["max_idle_days"] <= delegation["max_age_days"] <= 365  # noqa: PLR2004
    (console,) = (e for e in MANIFEST["exposes"] if e["id"] == "flow.console")
    (ui,) = console["ui"]
    assert ui["targets"]["delegation"] == {"pattern": "/delegation"}


def test_the_material_is_backed_up_and_the_key_never() -> None:
    declared = {v["name"]: v for v in MANIFEST["volumes"]}
    assert declared[MATERIAL_VOLUME]["backup"] == "include"
    assert "sealed delegations" in declared[MATERIAL_VOLUME]["reason"]
    assert declared[KEY_VOLUME]["backup"] == "exclude"
    action = MANIFEST["actions"]["post-restore"]
    assert action == {
        "service": "flow-post-restore",
        "args": ["post-restore"],
        "description": action["description"],
    }
    assert "delegations from the restore point end" in action["description"]
