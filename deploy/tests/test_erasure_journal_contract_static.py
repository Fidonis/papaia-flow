"""The bundle keeps the core's contract of the erasure journals (core 1.10.0,
"Each module reaches its own journal alone"; ADR 0182).

The core creates ``<add-on>.jsonl`` at its backup target and binds that one
file into the writer services of the add-on: the services of the reserved
actions ``erasure-replay`` and ``person-erase`` and the service behind its
``exposes`` entry of kind ``me``. Its compatibility gate refuses an add-on
whose own compose file mounts ``PAPAIA_BACKUP_DIR`` or anything under
``erasure-journal``, even with ``--force``. :func:`_backup_target_mounts`
follows the rule of the core's check of the compose file.
"""

from __future__ import annotations

from pathlib import Path, PurePosixPath
from typing import Any

import yaml

from papaia_flow_services import erasure_journal

ADDON = Path(__file__).resolve().parents[1] / "papaia-addon"
MANIFEST = yaml.safe_load((ADDON / "papaia-app.yaml").read_text(encoding="utf-8"))
COMPOSE = yaml.safe_load((ADDON / "docker-compose.yml").read_text(encoding="utf-8"))
SERVICES: dict[str, Any] = COMPOSE["services"]
WRITER_ACTIONS = ("erasure-replay", "person-erase")
SOCKET = "/run/flow-journal/journal.sock"


def _short_source(volume: str) -> str | None:
    depth = 0
    for index, char in enumerate(volume):
        if char == "{" and volume[index - 1 : index] == "$":
            depth += 1
        elif char == "}" and depth:
            depth -= 1
        elif char == ":" and not depth:
            return volume[:index]
    return None


def _touches_target(source: str) -> bool:
    return "PAPAIA_BACKUP_DIR" in source or "erasure-journal" in PurePosixPath(source).parts


def _backup_target_mounts(compose: dict[str, Any]) -> list[str]:
    problems = []
    for name, service in compose["services"].items():
        for volume in service.get("volumes") or []:
            source = _short_source(volume) if isinstance(volume, str) else volume.get("source")
            if isinstance(source, str) and _touches_target(source):
                problems.append(f"service '{name}' mounts {source}")
    for name, volume in (compose.get("volumes") or {}).items():
        device = ((volume or {}).get("driver_opts") or {}).get("device")
        if isinstance(device, str) and _touches_target(device):
            problems.append(f"volume '{name}' binds {device}")
    return problems


def _writer_services(manifest: dict[str, Any]) -> set[str]:
    found = {
        manifest["actions"][action]["service"]
        for action in WRITER_ACTIONS
        if action in manifest.get("actions", {})
    }
    for entry in manifest.get("exposes") or []:
        if entry.get("kind") == "me":
            found.add(entry["address"]["service"])
    return found


def _mounts(service: str) -> list[str]:
    out = []
    for volume in SERVICES[service].get("volumes") or []:
        source = volume.split(":", 1)[0] if isinstance(volume, str) else volume.get("source")
        out.append(str(source))
    return out


def test_the_bundle_mounts_nothing_of_the_backup_target() -> None:
    assert _backup_target_mounts(COMPOSE) == []
    assert "PAPAIA_BACKUP_DIR" not in (ADDON / "docker-compose.yml").read_text(encoding="utf-8")


def test_the_rule_finds_the_mounts_the_core_refuses() -> None:
    refused = {
        "services": {
            "a": {"volumes": ["${PAPAIA_BACKUP_DIR:?x}/erasure-journal:/j"]},
            "b": {"volumes": [{"type": "bind", "source": "/srv/backup/erasure-journal/x.jsonl"}]},
        },
        "volumes": {"c": {"driver_opts": {"device": "${PAPAIA_BACKUP_DIR}"}}},
    }
    assert len(_backup_target_mounts(refused)) == 3  # noqa: PLR2004


def test_the_journal_is_named_after_the_add_on() -> None:
    assert erasure_journal.MODULE == MANIFEST["name"] == "papaia-flow"


def test_the_writer_services_are_the_journal_service_and_flow_api() -> None:
    """flow-lifecycle writes; flow-api (the `me` entry) gets the file and
    writes nothing; flow-control is no writer service."""
    assert _writer_services(MANIFEST) == {"flow-lifecycle", "flow-api"}
    assert "person-erase" not in MANIFEST["actions"]
    assert "FLOW_ERASURE_KEY_FILE" not in (SERVICES["flow-api"].get("environment") or {})


def test_papaia_ctl_reads_that_the_replay_knows_the_local_copy() -> None:
    """The core reads the label from this file at the service of the action, and
    runs the way out while the replay is still due."""
    service = MANIFEST["actions"]["erasure-replay"]["service"]
    assert SERVICES[service]["labels"]["de.fidonis.erasure.local-copy"] == "1"
    assert "extends" not in SERVICES[service]
    way_out = MANIFEST["actions"]["journal-set-aside"]
    assert (way_out["service"], way_out["args"]) == (service, ["journal-set-aside"])
    assert set(SERVICES[service]["depends_on"]) == {"flow-pki-init", "flow-db"}


def test_the_journal_service_runs_as_the_account_of_the_core_without_a_network() -> None:
    journal = SERVICES["flow-lifecycle"]
    assert journal["user"] == "${PAPAIA_FLOW_JOURNAL_UID:-1000}:10001"
    assert journal["command"] == ["journal"]
    assert journal["read_only"] is True
    assert journal["cap_drop"] == ["ALL"]
    assert "cap_add" not in journal
    # Only the database, for the replay of a restore.
    assert journal["networks"] == ["flow-data"]
    env = journal["environment"]
    assert env["FLOW_ERASURE_SOCKET"] == SOCKET
    assert env["FLOW_ERASURE_TARGET_DIR"] == "/var/lib/papaia-backup/erasure-journal"
    assert sorted(_mounts("flow-lifecycle")) == ["flow-journal", "flow-pki", "papaia-erasure"]
    assert "journal.sock" in " ".join(journal["healthcheck"]["test"])


def test_flow_control_reaches_the_journal_through_the_socket_only() -> None:
    control = SERVICES["flow-control"]
    assert control["environment"]["FLOW_ERASURE_SOCKET"] == SOCKET
    assert "flow-journal" in _mounts("flow-control")
    assert "papaia-erasure" not in _mounts("flow-control")
    assert control["depends_on"]["flow-lifecycle"] == {"condition": "service_healthy"}
    holders = {name for name in SERVICES if "flow-journal" in _mounts(name)}
    assert holders == {"flow-pki-init", "flow-control", "flow-lifecycle"}


def test_flow_pki_init_hands_the_journal_to_the_account_of_the_core() -> None:
    init = SERVICES["flow-pki-init"]
    assert init["environment"]["FLOW_JOURNAL_UID"] == "${PAPAIA_FLOW_JOURNAL_UID:-1000}"
    # The installer copies the core's UID into the add-on's .env.
    prompt = MANIFEST["env_prompts"]["PAPAIA_FLOW_JOURNAL_UID"]
    assert prompt["default_from_core"] == "UID"
    script = (ADDON / "integration" / "papaia-flow" / "pki-init.sh").read_text(encoding="utf-8")
    assert 'JOURNAL_OWNER="$JOURNAL_UID:10001"' in script
    assert 'chown -R "$JOURNAL_OWNER" /erasure' in script
    assert 'chown "$JOURNAL_OWNER" /journal' in script
    assert "chmod 0750 /journal" in script
    # flow-control no longer keeps a copy of the installation key.
    assert 'rm -f "$PKI/control/erasure-hmac"' in script
    assert 'cp /erasure-hmac "$PKI/control' not in script
