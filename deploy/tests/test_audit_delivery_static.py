"""The delivery of Flow's audit rows to the core's papaia-audit in the bundle
(FLO-52, PLT-19; ADR 0132). No containers needed.

The bundle runs in the stack only and fixes ``PAPAIA_MODE=suite``. flow-control
reaches the ingest of papaia-audit through a link container on an internal
network of its own, with TLS end to end, and presents the audit client
certificate the core issues for the source papaia-flow. flow-pki-init reads
the core's folder of that source, read-only, and copies the three files for
flow-control; without them the add-on starts all the same.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import yaml
from papaia_kit.audit.transport import INGEST_URL

from papaia_flow_services import platform_audit

ADDON = Path(__file__).resolve().parents[1] / "papaia-addon"
MANIFEST = yaml.safe_load((ADDON / "papaia-app.yaml").read_text(encoding="utf-8"))
COMPOSE_TEXT = (ADDON / "docker-compose.yml").read_text(encoding="utf-8")
COMPOSE = yaml.safe_load(COMPOSE_TEXT)
SERVICES = COMPOSE["services"]
SCRIPT = ADDON / "integration" / "papaia-flow" / "pki-init.sh"
PKI_INIT = SCRIPT.read_text(encoding="utf-8")
CLIENT_FOLDER = "${PAPAIA_CONFIG_DIR:?set in .env}/infra/audit/clients/papaia-flow"


def _networks(service: str) -> set[str]:
    nets = SERVICES[service].get("networks", [])
    return set(nets if isinstance(nets, list) else nets.keys())


def _sources(service: dict[str, Any]) -> list[str]:
    """The host side of every mount, in the long and the short form."""
    return [
        str(mount["source"]) if isinstance(mount, dict) else str(mount).split(":", 1)[0]
        for mount in service.get("volumes") or []
    ]


def test_the_bundle_fixes_the_mode_of_the_stack() -> None:
    """The core sets no PAPAIA_MODE; the bundle is for the stack only, so every
    Flow process runs as part of the platform, as papaia Studio does."""
    assert COMPOSE["x-mode"] == {"PAPAIA_MODE": "suite"}
    assert "${PAPAIA_MODE" not in COMPOSE_TEXT
    modes = {
        name: service["environment"]["PAPAIA_MODE"]
        for name, service in SERVICES.items()
        if "PAPAIA_MODE" in service.get("environment", {})
    }
    assert set(modes.values()) == {"suite"}
    # Every process that writes audit rows, and flow-control, which delivers them.
    assert {"flow-control", "flow-api", "flow-ingress", "flow-worker", "flow-lifecycle"} <= set(
        modes
    )
    # No line of the example offers the mode as a setting, not even commented out.
    example = (ADDON / ".env.example").read_text(encoding="utf-8")
    assert not re.search(r"^#?\s*PAPAIA_MODE=", example, re.M)


def test_papaia_audit_is_reached_only_through_its_link() -> None:
    """flow-control stays off the shared network (ADR 0055): the link answers
    under the name papaia-audit on an internal network of its own and passes
    TCP only, so TLS runs from flow-control to papaia-audit."""
    assert "papaia-audit" in MANIFEST["networks"]["attach"]
    link = SERVICES["flow-audit-link"]
    assert link["command"] == ["TCP-LISTEN:8443,fork,reuseaddr", "TCP:papaia-audit:8443"]
    assert link["user"] == "10001:10001"
    assert link["image"] == SERVICES["flow-prefs-link"]["image"]
    assert _networks("flow-audit-link") == {"app", "flow-audit"}
    assert link["networks"]["flow-audit"]["aliases"] == ["papaia-audit"]
    assert COMPOSE["networks"]["flow-audit"]["internal"] is True
    members = {name for name in SERVICES if "flow-audit" in _networks(name)}
    assert members == {"flow-audit-link", "flow-control"}
    assert "app" not in _networks("flow-control")
    # The default address of the kit is the link's name and port.
    parts = urlsplit(INGEST_URL)
    assert (parts.scheme, parts.hostname, parts.port) == ("https", "papaia-audit", 8443)
    assert SERVICES["flow-control"]["environment"]["PAPAIA_AUDIT_INGEST_URL"] == (
        "${PAPAIA_AUDIT_INGEST_URL:-}"
    )


def test_only_flow_pki_init_reads_the_core_folder_of_the_source() -> None:
    """The folder of papaia-flow alone, read-only, never the folder of every
    source; created when missing, so the add-on starts without a certificate.
    No capability is added: the DAC_OVERRIDE flow-pki-init holds for the
    core's other key files reads a key of root or of the core's account."""
    init = SERVICES["flow-pki-init"]
    mounts = [m for m in init["volumes"] if isinstance(m, dict) and m["source"] == CLIENT_FOLDER]
    assert mounts == [
        {
            "type": "bind",
            "source": CLIENT_FOLDER,
            "target": "/audit-client",
            "read_only": True,
            "bind": {"create_host_path": True},
        }
    ]
    assert init["user"] == "0:0"
    assert init["cap_drop"] == ["ALL"]
    assert init["cap_add"] == ["CHOWN", "DAC_OVERRIDE", "FOWNER"]
    assert init["network_mode"] == "none"
    for name, service in SERVICES.items():
        for source in _sources(service):
            if "infra/audit" in source:
                assert (name, source) == ("flow-pki-init", CLIENT_FOLDER)


def test_flow_control_reads_its_copy_of_the_folder() -> None:
    env = SERVICES["flow-control"]["environment"]
    assert env[platform_audit.AUDIT_CLIENT_ENV] == "/run/flow/audit"
    control = [
        m
        for m in SERVICES["flow-control"]["volumes"]
        if isinstance(m, dict) and m.get("target") == "/run/flow"
    ]
    assert control == [
        {
            "type": "volume",
            "source": "flow-pki",
            "target": "/run/flow",
            "read_only": True,
            "volume": {"subpath": "control"},
        }
    ]
    # Copied on every start; a missing certificate never stops flow-pki-init.
    assert 'if ! copy_audit_client /audit-client "$PKI/control/audit" 10001:10001; then' in PKI_INIT


def _copy(source: Path, target: Path) -> subprocess.CompletedProcess[str]:
    """The function of pki-init.sh that copies the folder, run on its own."""
    owner = f"{os.getuid()}:{os.getgid()}"
    return subprocess.run(  # noqa: S603 - fixed arguments of the test
        [
            "/bin/sh",
            "-c",
            f'. "{SCRIPT}" && copy_audit_client "$1" "$2" "$3"',
            "sh",
            str(source),
            str(target),
            owner,
        ],
        env={"PATH": "/usr/bin:/bin", "PKI_INIT_LIB": "1"},
        capture_output=True,
        text=True,
        check=False,
    )


def _core_folder(folder: Path, generation: str) -> None:
    folder.mkdir(mode=0o700, exist_ok=True)
    for name in platform_audit.AUDIT_CLIENT_FILES:
        (folder / name).unlink(missing_ok=True)
        (folder / name).write_text(f"{name} {generation}\n", encoding="ascii")
    (folder / "client.key").chmod(0o600)


def test_the_copy_holds_all_three_files_or_none(tmp_path: Path) -> None:
    source, control = tmp_path / "papaia-flow", tmp_path / "control"
    control.mkdir()
    target = control / "audit"
    _core_folder(source, "1")
    done = _copy(source, target)
    assert done.returncode == 0, done.stderr
    assert sorted(p.name for p in control.iterdir()) == ["audit"]
    modes = {p.name: oct(p.stat().st_mode & 0o777) for p in target.iterdir()}
    assert modes == {"ca.crt": "0o644", "client.crt": "0o644", "client.key": "0o600"}
    assert oct(target.stat().st_mode & 0o777) == "0o700"
    assert (target / "client.key").read_text(encoding="ascii") == "client.key 1\n"
    # A new certificate of the core replaces the copy as a whole.
    _core_folder(source, "2")
    assert _copy(source, target).returncode == 0
    assert {p.read_text(encoding="ascii") for p in target.iterdir()} == {
        "ca.crt 2\n",
        "client.crt 2\n",
        "client.key 2\n",
    }
    # A missing file leaves no copy: the previous certificate no longer counts.
    (source / "client.key").unlink()
    assert _copy(source, target).returncode == 1
    assert sorted(p.name for p in control.iterdir()) == []
    # A link is never followed, and an empty folder (Docker made it) gives none.
    _core_folder(source, "3")
    assert _copy(source, target).returncode == 0
    (source / "client.crt").unlink()
    (source / "client.crt").symlink_to(source / "ca.crt")
    assert _copy(source, target).returncode == 1
    assert not target.exists()
    empty = tmp_path / "empty"
    empty.mkdir()
    assert _copy(empty, target).returncode == 1
    assert not target.exists()


def test_the_install_notes_name_the_certificate_until_the_core_issues_it() -> None:
    notes = " ".join(MANIFEST["install_notes"])
    assert "papaia-ctl audit cert papaia-flow" in notes
    assert "papaia-ctl addon start papaia-flow" in notes
    assert "FlowAuditOutboxBehind" in notes
