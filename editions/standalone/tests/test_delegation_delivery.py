"""The grant page and the delegation key of the standalone delivery (FLO-29,
PLT-58; ADR 0137, ADR 0139, ADR 0143, ADR 0172), read without starting anything.

flow-control, the holder, serves the grant page; the edge reaches flow-api
only, which passes the two paths of the page to the holder. The key lies in
a volume of its own that no backup takes; a restore ends every delegation of
the backup before the services start.
"""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path
from types import ModuleType
from typing import Any

import yaml

EDITION = Path(__file__).resolve().parent.parent
COMPOSE: dict[str, Any] = yaml.safe_load((EDITION / "docker-compose.yml").read_text("utf-8"))
SERVICES: dict[str, Any] = COMPOSE["services"]
KEY_VOLUME = "flow-delegation-key"


def _env(service: str) -> dict[str, str]:
    return {str(k): str(v) for k, v in SERVICES[service]["environment"].items()}


def _mounts(service: str, volume: str) -> list[dict[str, Any]]:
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


def _archive() -> ModuleType:
    spec = importlib.util.spec_from_file_location("archive", EDITION / "backup" / "archive.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_key_has_a_volume_of_its_own_seen_by_three_services() -> None:
    assert KEY_VOLUME in COMPOSE["volumes"]
    holders = {s for s in SERVICES if _mounts(s, KEY_VOLUME)}
    assert holders == {"flow-pki-init", "flow-control", "flow-lifecycle"}
    assert not _mounts("flow-db", KEY_VOLUME)
    for service in holders:
        assert not _mounts(service, "flow-pgdata"), service


def test_the_holder_reads_the_key_and_serves_the_grant_page() -> None:
    env = _env("flow-control")
    (mount,) = _mounts("flow-control", KEY_VOLUME)
    assert mount["read_only"] is True
    assert Path(env["FLOW_DELEGATION_KEY_FILE"]).parent == Path(mount["target"])
    port = env["FLOW_DELEGATION_PORT"]
    assert port.isdigit()
    others = {v for k, v in env.items() if k.endswith("_PORT") and k != "FLOW_DELEGATION_PORT"}
    assert port not in others
    assert _env("flow-api")["FLOW_DELEGATION_UPSTREAM"] == f"https://flow-control:{port}"
    assert "flow-commands" in set(SERVICES["flow-api"]["networks"]) & set(
        SERVICES["flow-control"]["networks"]
    )
    # The edge reaches flow-api, never the holder.
    assert "flow-web" not in SERVICES["flow-control"]["networks"]


def test_the_init_makes_the_key_once_for_the_holder_only() -> None:
    (mount,) = _mounts("flow-pki-init", KEY_VOLUME)
    script = (EDITION / "pki" / "pki-init.sh").read_text(encoding="utf-8")
    target = mount["target"]
    assert f"[ ! -s {target}/delegation.key ]" in script
    assert f"chmod 0600 {target}/delegation.key" in script
    assert f"chown -R 10001:10001 {target}" in script


def test_no_backup_takes_the_key() -> None:
    assert KEY_VOLUME not in _archive().VOLUMES
    assert "flow-pgdata" not in _archive().VOLUMES  # the database goes as a dump


def test_the_action_of_a_restore_sees_the_database_and_the_key_only() -> None:
    lifecycle = SERVICES["flow-lifecycle"]
    assert lifecycle["profiles"] == ["actions"]
    assert lifecycle["restart"] == "no"
    assert lifecycle["entrypoint"] == ["flow-lifecycle"]
    assert lifecycle["networks"] == ["flow-data"]
    sources = {
        (e.get("source") if isinstance(e, dict) else str(e).split(":", 1)[0])
        for e in lifecycle.get("volumes", [])
    }
    assert sources == {KEY_VOLUME, "flow-pki"}
    # Of the PKI volume only its own directory with the owner password, read only.
    (pki,) = _mounts("flow-lifecycle", "flow-pki")
    assert pki["read_only"] is True
    assert pki["volume"] == {"subpath": "lifecycle"}
    env = _env("flow-lifecycle")
    (mount,) = _mounts("flow-lifecycle", KEY_VOLUME)
    assert Path(env["FLOW_DELEGATION_KEY_FILE"]).parent == Path(mount["target"])


def test_a_restore_ends_the_delegations_before_the_services_start() -> None:
    flowctl = (EDITION / "flowctl").read_text(encoding="utf-8")
    body = re.search(r"^do_restore\(\) \{.*?^\}", flowctl, re.MULTILINE | re.DOTALL)
    assert body is not None
    text = body[0]
    loaded = text.index("load_database")
    ended = text.index("flow-lifecycle post-restore")
    started = text.index("start_delivery")
    assert loaded < ended < started
    assert "PAPAIA_ERASURE_TRIGGER=restore" in text
