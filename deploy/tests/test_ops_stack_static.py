"""Backup, restore and upgrade of Flow in the stack (FL-43; FLO-50-A4,
ISB-P05, RE-06; ADR 0160).

The list of what a backup must take is part of the manifest, not only of the
documentation, and equals the volumes of the compose project. The reserved
module actions of a restore name a service that runs only on demand, with
the databases and nothing else. No containers needed.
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
DECLARED = {v["name"]: v for v in MANIFEST.get("volumes", [])}

# FLO-50-A4: database, keyring of the secret store, certificate authority,
# file store and outbox of the federation.
MUST_BACK_UP = {
    "flow-pgdata": "database",
    "flow-pki": "keyring",
    "flow-files": "file store",
    "flow-federation": "federation",
}
NEVER_BACKED_UP = {"flow-delegation-key", "papaia-erasure", "flow-journal", "flow-status"}


def _mounts(service: str) -> list[str]:
    """Volume names a service mounts (short or long syntax)."""
    out: list[str] = []
    for entry in SERVICES[service].get("volumes", []):
        source = entry.get("source") if isinstance(entry, dict) else entry.split(":", 1)[0]
        if isinstance(source, str) and source in COMPOSE["volumes"]:
            out.append(source)
    return out


def test_the_manifest_declares_every_volume_of_the_compose_project() -> None:
    assert MANIFEST["requires"]["addon_api"] == [32]
    assert set(DECLARED) == set(COMPOSE["volumes"])
    for name, entry in DECLARED.items():
        assert set(entry) == {"name", "backup", "reason"}, name
        assert entry["backup"] in ("include", "exclude"), name
        assert 0 < len(entry["reason"]) <= 200, name


def test_the_backup_holds_what_flow_needs_after_a_restore() -> None:
    for name, what in MUST_BACK_UP.items():
        assert DECLARED[name]["backup"] == "include", name
        assert what in DECLARED[name]["reason"], name
    # The certificate authority lies in flow-pki next to the keyring.
    assert "certificate authority" in DECLARED["flow-pki"]["reason"]


def test_the_delegation_key_and_the_local_journal_never_go_into_a_backup() -> None:
    for name in NEVER_BACKED_UP:
        assert DECLARED[name]["backup"] == "exclude", name
    assert DECLARED["flow-delegation-key"]["reason"] == (
        "Vollmachten gelten nach Wiederherstellung nicht"
    )


def test_only_the_holder_the_restore_action_and_the_init_see_the_delegation_key() -> None:
    holders = {s for s in SERVICES if "flow-delegation-key" in _mounts(s)}
    assert holders == {"flow-pki-init", "flow-control", "flow-post-restore"}


def test_the_reserved_actions_run_their_services_on_demand() -> None:
    actions = MANIFEST["actions"]
    assert actions["erasure-replay"]["service"] == "flow-lifecycle"
    assert actions["erasure-replay"]["args"] == ["erasure-replay"]
    assert actions["post-restore"]["service"] == "flow-post-restore"
    assert actions["post-restore"]["args"] == ["post-restore"]
    # The journal service runs on its own as well (ADR 0182); the action runs
    # in a container of its own of the same service.
    journal = SERVICES["flow-lifecycle"]
    assert journal["entrypoint"] == ["flow-lifecycle"]
    assert journal["command"] == ["journal"]
    assert "profiles" not in journal
    restore = SERVICES["flow-post-restore"]
    assert restore["profiles"] == ["actions"]
    assert restore["restart"] == "no"
    assert restore["entrypoint"] == ["flow-lifecycle"]
    # It tells by the endpoint whether traces can leave (ADR 0241).
    endpoint = restore["environment"]["FLOW_OTEL_EXPORTER_OTLP_ENDPOINT"]
    assert endpoint == "${PAPAIA_FLOW_OTLP_ENDPOINT:-}"
    for service in (journal, restore):
        # The database and the keys, nothing of the outside.
        assert service["networks"] == ["flow-data"]
        assert set(service["depends_on"]) == {"flow-pki-init", "flow-db"}
        assert "ports" not in service


def test_the_journal_service_and_the_replay_share_target_local_copy_and_key() -> None:
    """flow-control holds none of them: it reaches the journal service over the
    socket (ADR 0182); the bundle mounts nothing of the backup target."""
    journal = SERVICES["flow-lifecycle"]["environment"]
    assert journal["FLOW_ERASURE_KEY_FILE"] == "/run/flow/erasure-hmac"
    assert journal["FLOW_ERASURE_TARGET_DIR"] == "/var/lib/papaia-backup/erasure-journal"
    assert journal["FLOW_ERASURE_LOCAL_DIR"] == "/var/lib/flow/erasure"
    assert "papaia-erasure" in _mounts("flow-lifecycle")
    control = SERVICES["flow-control"]["environment"]
    assert control["FLOW_ERASURE_SOCKET"] == journal["FLOW_ERASURE_SOCKET"]
    for name in ("FLOW_ERASURE_KEY_FILE", "FLOW_ERASURE_TARGET_DIR", "FLOW_ERASURE_LOCAL_DIR"):
        assert name not in control, name
    assert "papaia-erasure" not in _mounts("flow-control")
    assert "PAPAIA_BACKUP_DIR" not in MANIFEST["env_prompts"]
    env_example = (ADDON / ".env.example").read_text(encoding="utf-8")
    assert "PAPAIA_BACKUP_DIR" not in env_example


def test_the_lifecycle_action_sees_only_the_installation_key_of_the_pki() -> None:
    """Least privilege: no master key of the secret store, no IdP key, no
    password of another role and no signing key in flow-lifecycle."""
    pki = [
        m
        for m in SERVICES["flow-lifecycle"]["volumes"]
        if isinstance(m, dict) and m.get("source") == "flow-pki"
    ]
    assert len(pki) == 1
    assert pki[0]["volume"] == {"subpath": "lifecycle"}
    assert pki[0]["read_only"] is True
    assert SERVICES["flow-lifecycle"]["environment"]["FLOW_ERASURE_KEY_FILE"] == (
        "/run/flow/erasure-hmac"
    )
    script = (ADDON / "integration" / "papaia-flow" / "pki-init.sh").read_text(encoding="utf-8")
    written = {
        line.split('"$PKI/lifecycle/', 1)[1].split('"', 1)[0]
        for line in script.splitlines()
        if '"$PKI/lifecycle/' in line and not line.lstrip().startswith("#")
    }
    # Its database password (the owner role, as before) is a file since
    # FLOW-073 (FLO-53-A1); the CA bundle of the suite PKI is public (ADR
    # 0182); still no key of another service.
    assert written == {"erasure-hmac", "db.password", "ca.crt"}


def test_the_volumes_that_never_go_into_a_backup_keep_the_name_of_compose() -> None:
    """The core's backup resolves a volume of the add-on as
    ``<project>_<key>`` and recognises a key volume found by the project
    label by the suffix ``_<key>`` (contract generation 13). An explicit
    ``name:`` would hide both from that check and put the delegation key
    into a backup, so these two keep the name Compose gives them."""
    for name in NEVER_BACKED_UP:
        assert COMPOSE["volumes"][name] is None, name
