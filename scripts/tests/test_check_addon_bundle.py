"""A missing part of the add-on bundle fails the check (FLO-48, FL-44)."""

from __future__ import annotations

import re
import shutil
from collections.abc import Callable
from pathlib import Path

import pytest
import yaml

import check_addon_bundle

SHIPPED = Path(__file__).resolve().parents[2] / "deploy" / "papaia-addon"


@pytest.fixture
def bundle(tmp_path: Path) -> Path:
    target = tmp_path / "papaia-addon"
    shutil.copytree(SHIPPED, target)
    return target


def _edit(path: Path, pattern: str, replacement: str) -> None:
    text = path.read_text(encoding="utf-8")
    changed, count = re.subn(pattern, replacement, text, flags=re.M)
    assert count, f"{pattern} not found in {path.name}"
    path.write_text(changed, encoding="utf-8")


def _remove(relative: str) -> Callable[[Path], None]:
    def change(bundle: Path) -> None:
        target = bundle / relative
        if target.is_dir():
            shutil.rmtree(target)
        else:
            target.unlink()

    return change


def _replace(name: str, pattern: str, replacement: str) -> Callable[[Path], None]:
    return lambda bundle: _edit(bundle / name, pattern, replacement)


def test_the_shipped_bundle_is_complete() -> None:
    assert check_addon_bundle.scan(SHIPPED) == []
    assert check_addon_bundle.main(["--bundle", str(SHIPPED)]) == 0


@pytest.mark.parametrize("name", check_addon_bundle.REQUIRED)
def test_a_missing_required_file_fails(bundle: Path, name: str) -> None:
    (bundle / name).unlink()
    findings = check_addon_bundle.scan(bundle)
    assert any(name in finding for finding in findings), findings
    assert check_addon_bundle.main(["--bundle", str(bundle)]) == 1


@pytest.mark.parametrize(
    ("change", "named"),
    [
        # A file the manifest hands to the platform.
        (_remove("integration/librechat/librechat.yaml"), "integration/librechat/librechat.yaml"),
        # A file and a directory a service mounts.
        (_remove("integration/papaia-flow/egress.json"), "integration/papaia-flow/egress.json"),
        (_remove("integration/papaia-flow/prometheus"), "integration/papaia-flow/prometheus"),
        # The mount names the environment; every allowed value needs its file.
        (
            _remove("integration/papaia-flow/environment-test.json"),
            "integration/papaia-flow/environment-test.json",
        ),
        # The default of a variable that names a directory of the bundle.
        (_remove("integration/papaia-flow/link"), "integration/papaia-flow/link"),
        # A variable of the compose file without a line in .env.example.
        (_replace(".env.example", r"^PAPAIA_FLOW_TENANT=.*\n", ""), "PAPAIA_FLOW_TENANT"),
        # A question of the installer without a line in .env.example.
        (
            _replace(".env.example", r"^#?\s*PAPAIA_FLOW_HOLIDAYS=.*\n", ""),
            "PAPAIA_FLOW_HOLIDAYS",
        ),
        # A value the installer asks for without a question in the manifest.
        (
            _replace(
                ".env.example",
                r"^PAPAIA_FLOW_SECURITY_TXT=.*$",
                "PAPAIA_FLOW_SECURITY_TXT=CHANGE_ME",
            ),
            "PAPAIA_FLOW_SECURITY_TXT",
        ),
        # A component whose image variable no service uses, and the reverse.
        (
            _replace("papaia-app.yaml", r"image_var: PAPAIA_FLOW_LINK_IMAGE", "image_var: OTHER"),
            "PAPAIA_FLOW_LINK_IMAGE",
        ),
        # The manifest names a service the compose file does not start.
        (
            _replace("papaia-app.yaml", r"service: flow-doctor$", "service: flow-checkup"),
            "flow-checkup",
        ),
        (
            _replace("papaia-app.yaml", r"service: flow-module-relay,", "service: flow-relay-2,"),
            "flow-relay-2",
        ),
        # A mount that leaves the bundle.
        (
            _replace(
                "docker-compose.yml",
                r"source: \./integration/papaia-flow/egress\.json",
                "source: ../egress.json",
            ),
            "../egress.json",
        ),
    ],
)
def test_a_missing_part_fails(bundle: Path, change: Callable[[Path], None], named: str) -> None:
    change(bundle)
    findings = check_addon_bundle.scan(bundle)
    assert any(named in finding for finding in findings), findings
    assert check_addon_bundle.main(["--bundle", str(bundle)]) == 1


BASE = r"\$\{PAPAIA_FLOW_SUBNET_BASE:-10\.231\}"


@pytest.mark.parametrize(
    ("change", "named"),
    [
        # A literal address of a private range where the base belongs (OPS-22).
        (
            _replace(
                "docker-compose.yml",
                rf'ipv4_address: "{BASE}\.21\.21"',
                'ipv4_address: "10.231.21.21"',
            ),
            "10.231.21.21",
        ),
        (
            _replace(
                "docker-compose.yml", rf"- subnet: {BASE}\.50\.0/24", "- subnet: 172.20.50.0/24"
            ),
            "172.20.50.0/24",
        ),
        (
            _replace(
                "docker-compose.yml",
                rf"HTTPS_PROXY: http://{BASE}\.61\.10:3128",
                "HTTPS_PROXY: http://192.168.61.10:3128",
            ),
            "192.168.61.10",
        ),
        (
            _replace(
                "integration/papaia-flow/egress.json",
                r'"listen": "\{subnet_base\}\.21\.10"',
                '"listen": "10.231.21.10"',
            ),
            "10.231.21.10",
        ),
        # A reference to the base with another default than the installer's.
        (
            _replace(
                "docker-compose.yml",
                rf"{BASE}\.21\.0/24",
                "${PAPAIA_FLOW_SUBNET_BASE:-10.232}.21.0/24",
            ),
            "PAPAIA_FLOW_SUBNET_BASE",
        ),
        (
            _replace(
                "docker-compose.yml", rf"{BASE}\.22\.0/24", "${PAPAIA_FLOW_SUBNET_BASE}.22.0/24"
            ),
            "PAPAIA_FLOW_SUBNET_BASE",
        ),
        # The installer's question without a default its pattern accepts.
        (
            _replace("papaia-app.yaml", r'default: "10\.231"', 'default: "10.231.0.0/16"'),
            "PAPAIA_FLOW_SUBNET_BASE",
        ),
        (
            _replace("papaia-app.yaml", r"^  PAPAIA_FLOW_SUBNET_BASE:", "  PAPAIA_FLOW_NETS:"),
            "PAPAIA_FLOW_SUBNET_BASE",
        ),
    ],
)
def test_a_literal_private_address_or_a_drifting_base_fails(
    bundle: Path, change: Callable[[Path], None], named: str
) -> None:
    change(bundle)
    findings = check_addon_bundle.scan(bundle)
    assert any(named in finding for finding in findings), findings
    assert check_addon_bundle.main(["--bundle", str(bundle)]) == 1


def test_loopback_and_version_numbers_are_no_private_addresses(bundle: Path) -> None:
    compose = bundle / "docker-compose.yml"
    text = compose.read_text(encoding="utf-8")
    assert "127.0.0.1" in text
    assert "1.8.1.3" in text  # the tag of the link image
    assert check_addon_bundle.scan(bundle) == []


def test_the_report_names_every_missing_part(
    bundle: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (bundle / "README.md").unlink()
    (bundle / "integration" / "papaia-flow" / "egress.json").unlink()
    assert check_addon_bundle.main(["--bundle", str(bundle)]) == 1
    err = capsys.readouterr().err
    assert "README.md" in err
    assert "integration/papaia-flow/egress.json" in err


@pytest.mark.parametrize("name", ["papaia-app.yaml", "docker-compose.yml"])
def test_a_file_that_is_no_mapping_fails_without_a_traceback(bundle: Path, name: str) -> None:
    (bundle / name).write_text("- not\n- a mapping\n", encoding="utf-8")
    findings = check_addon_bundle.scan(bundle)
    assert any(name in finding for finding in findings), findings


def test_a_directory_that_is_no_bundle_fails(tmp_path: Path) -> None:
    assert check_addon_bundle.main(["--bundle", str(tmp_path / "absent")]) == 1


def test_runtime_directories_are_not_parts_of_the_bundle(bundle: Path) -> None:
    """The certificates of the suite are written at run time (`./pki` by default)."""
    assert not (bundle / "pki").exists()
    assert check_addon_bundle.scan(bundle) == []


def _ingress(bundle: Path, **change: object) -> list[str]:
    path = bundle / "papaia-app.yaml"
    manifest = yaml.safe_load(path.read_text(encoding="utf-8"))
    route = next(e for e in manifest["integration"]["nginx"] if e["host_key"] == "flow")
    route.update(change)
    path.write_text(yaml.safe_dump(manifest, allow_unicode=True), encoding="utf-8")
    return check_addon_bundle.scan(bundle)


def test_the_ingress_of_the_core_names_a_service_of_the_bundle(bundle: Path) -> None:
    """FL-31: the host the core's proxy creates reaches a service of the bundle."""
    findings = _ingress(bundle, service="flow-console")
    assert any("integration.nginx" in f and "flow-console" in f for f in findings), findings


def test_the_ingress_service_joins_the_app_network(bundle: Path) -> None:
    findings = _ingress(bundle, service="flow-control")
    assert any("flow-control" in f and "app network" in f for f in findings), findings


def test_the_ingress_port_is_the_way_in_of_the_service(bundle: Path) -> None:
    findings = _ingress(bundle, port=9999)
    assert any("9999" in f for f in findings), findings


def test_an_action_that_reads_a_token_file_is_refused(bundle: Path) -> None:
    """T58: no service of the bundle reads a token from a file of the host."""
    _edit(
        bundle / "docker-compose.yml",
        r"^(\s+)- flow-doctor\n",
        "\\1- flow-doctor\n\\1- --admin-token-file\n\\1- /etc/flow/config/admin-token\n",
    )
    findings = check_addon_bundle.scan(bundle)
    assert any("token" in f and "flow-doctor" in f for f in findings), findings


def test_a_published_port_is_refused(bundle: Path) -> None:
    """FLO-44-A6: no Flow service publishes a port."""
    _edit(bundle / "docker-compose.yml", r"^(  flow-api:\n)", '\\1    ports: ["8444:8444"]\n')
    findings = check_addon_bundle.scan(bundle)
    assert any("flow-api" in f and "port" in f for f in findings), findings


@pytest.mark.parametrize("mode", ["host", "bridge", "container:other", "${NET_MODE:-host}"])
def test_a_network_mode_outside_the_bundle_networks_is_refused(bundle: Path, mode: str) -> None:
    """FLO-44-A6: network_mode host exposes every listener on the host."""
    _edit(bundle / "docker-compose.yml", r"^(  flow-api:\n)", f'\\1    network_mode: "{mode}"\n')
    findings = check_addon_bundle.scan(bundle)
    assert any("flow-api" in f and "network_mode" in f for f in findings), findings


@pytest.mark.parametrize("mode", ["none", "service:flow-db"])
def test_network_mode_none_or_of_a_service_passes(bundle: Path, mode: str) -> None:
    _edit(bundle / "docker-compose.yml", r"^(  flow-api:\n)", f'\\1    network_mode: "{mode}"\n')
    findings = check_addon_bundle.scan(bundle)
    assert not [f for f in findings if "network_mode" in f], findings
