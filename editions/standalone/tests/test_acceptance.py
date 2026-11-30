"""The scripted acceptance SA-01 to SA-13 (``acceptance/sa_run.py``; FLO-17 to FLO-22, FLO-24).

The script drives the real ``flowctl`` of a copy of the delivery against the
recorded container runtime of ``harness.py``. The edge of the test is a TLS
server on loopback with a certificate of a certificate authority made for
the test, and a plain server that redirects http to https; the runtime
reports their ports as the ports flow-edge publishes. The actor of the test
harness is a small program that logs the action it is called with.
"""

from __future__ import annotations

import datetime
import http.server
import importlib.util
import json
import re
import shutil
import socket
import ssl
import subprocess
import sys
import threading
import warnings
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from harness import EDITION, Delivery, age_key_pair, make_delivery

OK, FAILED, USAGE = 0, 1, 2
SCRIPT = EDITION / "acceptance" / "sa_run.py"
COMMIT = "30bfd362a0b1c2d3e4f5a6b7c8d9e0f1a2b3c4d5"
HOST = "flow.example.com"
ALL = [f"SA-{n:02d}" for n in range(1, 14)]
EDGE = "papaia-flow-flow-edge-1"


def _certificates(directory: Path) -> tuple[Path, Path, str]:
    """A certificate authority and a server certificate for HOST: (cert, key, CA pem)."""
    now = datetime.datetime.now(datetime.UTC)
    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Flow CA of the test")])
    ca = (
        x509.CertificateBuilder()
        .subject_name(ca_name)
        .issuer_name(ca_name)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True, content_commitment=False, key_encipherment=False,
                data_encipherment=False, key_agreement=False, key_cert_sign=True,
                crl_sign=True, encipher_only=False, decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), critical=False
        )
        .sign(ca_key, hashes.SHA256())
    )  # fmt: skip
    key = ec.generate_private_key(ec.SECP256R1())
    leaf = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, HOST)]))
        .issuer_name(ca_name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(HOST)]), critical=False)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), False)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), False
        )
        .sign(ca_key, hashes.SHA256())
    )
    cert, key_file = directory / "edge.pem", directory / "edge.key"
    cert.write_bytes(leaf.public_bytes(serialization.Encoding.PEM))
    key_file.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return cert, key_file, ca.public_bytes(serialization.Encoding.PEM).decode()


class _Edge(http.server.BaseHTTPRequestHandler):
    """The edge of the test: 401 for the API without a token, 301 to https on http."""

    redirect_to = ""
    status = 401

    def do_GET(self) -> None:  # noqa: N802 - name given by the base class
        if self.redirect_to:
            self.send_response(301)
            self.send_header("Location", self.redirect_to + self.path)
        else:
            self.send_response(self.status)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *args: Any) -> None:
        return


class _Server(http.server.HTTPServer):
    """Quiet about the connections of the port scan, which close without a request."""

    def handle_error(self, request: Any, client_address: Any) -> None:
        return


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def _serve(server: http.server.HTTPServer) -> None:
    threading.Thread(target=server.serve_forever, daemon=True).start()


@pytest.fixture
def edge(tmp_path: Path) -> Iterator[dict[str, Any]]:
    """A TLS port and an http port on loopback, as the edge publishes them."""
    yield from _edge(tmp_path, weak=False)


@pytest.fixture
def weak_edge(tmp_path: Path) -> Iterator[dict[str, Any]]:
    """An edge that still accepts TLS 1.0 and 1.1, the fault FLO-19-A2 has to find."""
    yield from _edge(tmp_path, weak=True)


def _edge(tmp_path: Path, *, weak: bool) -> Iterator[dict[str, Any]]:
    cert, key, ca = _certificates(tmp_path)
    tls = _Server(("127.0.0.1", 0), _Edge)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    if weak:
        # Security level 0: OpenSSL 3 offers no cipher for TLS 1.0 and 1.1 above it.
        context.set_ciphers("ALL:@SECLEVEL=0")
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            context.minimum_version = ssl.TLSVersion.TLSv1
    else:
        context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(cert, key)
    tls.socket = context.wrap_socket(tls.socket, server_side=True)
    # The ports given to the installation; the runtime of the test does not bind them.
    install, install_http = _free_port(), _free_port()
    redirect = type("Redirect", (_Edge,), {"redirect_to": f"https://{HOST}:{install}"})
    plain = _Server(("127.0.0.1", 0), redirect)
    for server in (tls, plain):
        _serve(server)
    yield {
        "ca": ca, "tls": tls.server_address[1], "http": plain.server_address[1],
        "install": install, "install_http": install_http,
    }  # fmt: skip
    for server in (tls, plain):
        server.shutdown()
        server.server_close()


def _actor(tmp_path: Path, failing: tuple[str, ...] = (), prepare: str = "") -> Path:
    log = tmp_path / "actor.log"
    program = tmp_path / "actor"
    program.write_text(
        "#!/bin/sh\n"
        + prepare
        + f'printf "%s %s\\n" "$1" "$FLOW_SA_URL" >> "{log}"\n'
        + f'case " {" ".join(failing)} " in *" $1 "*) echo "$1 failed"; exit 1;; esac\n'
        + 'echo "$1 done"\n'
    )
    program.chmod(0o755)
    return program


def _acted(tmp_path: Path) -> list[str]:
    log = tmp_path / "actor.log"
    return [line.split()[0] for line in log.read_text().splitlines()] if log.is_file() else []


def _point_edge(delivery: Delivery, edge: dict[str, Any]) -> None:
    """What the runtime reports for flow-edge once it runs: ports and the CA file."""
    delivery.scenario(
        ports={EDGE: f"0.0.0.0:{edge['tls']}->8443/tcp, 0.0.0.0:{edge['http']}->8080/tcp"},
        edge_ca=edge["ca"],
    )


def _sa(
    delivery: Delivery, machine: str, out: Path, *args: str, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - the script under test with fixed arguments
        [sys.executable, str(delivery.home / "acceptance" / "sa_run.py"), machine,
         "--delivery", str(delivery.home), "--out", str(out), "--commit", COMMIT,
         "--mounts", str(out.parent / "no-mounts"), *args],
        env={**delivery.env, **(env or {})}, capture_output=True, text=True, timeout=600,
        check=False,
    )  # fmt: skip


def _edge_args(edge: dict[str, Any]) -> list[str]:
    return [
        "--port", str(edge["install"]), "--http-port", str(edge["install_http"]),
        "--scan-ports", f"{edge['tls']},{edge['http']}",
    ]  # fmt: skip


def _steps(protocol: Path) -> dict[str, dict[str, Any]]:
    record = json.loads(protocol.read_text())
    return {step["step"]: step for step in record["steps"]}


def _base(delivery: Delivery, tmp_path: Path) -> Path:
    """The delivery of the first tagged version, unpacked next to the one under test."""
    base = tmp_path / "base"
    shutil.copytree(delivery.home, base, symlinks=True)
    (base / "VERSION").write_text("0.0.9\n")
    (delivery.home / "upgrade-notes.txt").write_text(
        "# version|Deutsch|English\n"
        "0.1.0|Die Einstellung FLOW_OLD heißt jetzt FLOW_NEW.|FLOW_OLD is now FLOW_NEW.\n"
    )
    return base


def test_first_machine_passes_sa01_to_sa10_and_sa13(
    delivery: Delivery, edge: dict[str, Any], tmp_path: Path
) -> None:
    _point_edge(delivery, edge)
    delivery.fill_volumes()
    _, recipient = age_key_pair(tmp_path)
    # The stock of the base version holds the key material of an installation.
    snapshot = tmp_path / "volumes-of-an-installation"
    shutil.copytree(delivery.volumes, snapshot)
    actor = _actor(
        tmp_path,
        prepare=f'[ "$1" != stock-create ] || [ -d "{delivery.volumes}" ] || '
        f'cp -Rp "{snapshot}" "{delivery.volumes}"\n',
    )
    base = _base(delivery, tmp_path)
    out = tmp_path / "first.json"
    done = _sa(
        delivery, "first", out, *_edge_args(edge), "--actor", str(actor), "--base", str(base),
        "--recipient", recipient, "--handoff", str(tmp_path / "handoff"),
    )  # fmt: skip
    record = json.loads(out.read_text())
    steps = _steps(out)
    failed = {k: v for k, v in steps.items() if v["result"] != "bestanden"}
    assert done.returncode == OK, (failed, done.stdout, done.stderr)
    assert list(steps) == [*ALL[:10], "SA-13"]
    assert record["result"] == "bestanden"
    assert record["commit"] == COMMIT
    assert record["version"] == "0.1.0"
    assert any("@sha256:" in image for image in record["images"])
    checks = {c["check"] for step in steps.values() for c in step["checks"]}
    for named in (
        "FLO-17-A4 Geheimnisdateien 0600", "FLO-19-A1 Port-Scan", "FLO-19-A2 http → https",
        "FLO-19-A2 TLS ≥ 1.2", "FLO-19-A2 TLS 1.1 abgelehnt", "FLO-21-A3 Hinweise vor dem Start",
        "Prüfsummen der Geheimnisdateien unverändert", "FLO-20-A1", "API ohne Token über den Rand",
    ):  # fmt: skip
        assert named in checks
    assert _acted(tmp_path) == [
        "ui", "services", "stock-create", "stock-create", "stock-check",
    ]  # fmt: skip
    assert list((tmp_path / "handoff").glob("flow-backup-*.sha256"))
    # The installation of the run is gone (SA-13), and nothing secret is in the protocol.
    assert not (base / "secrets").exists()
    assert not (delivery.home / "secrets").exists()
    for value in re.findall(r"[0-9a-f]{32,}", (tmp_path / "actor.log").read_text()):
        assert value not in out.read_text()


def test_without_actor_and_base_the_run_fails_and_names_why(
    delivery: Delivery, edge: dict[str, Any], tmp_path: Path
) -> None:
    _point_edge(delivery, edge)
    out = tmp_path / "first.json"
    done = _sa(delivery, "first", out, *_edge_args(edge))
    assert done.returncode == FAILED
    steps = _steps(out)
    assert {k for k, v in steps.items() if v["result"] != "bestanden"} == {
        "SA-06", "SA-08", "SA-09", "SA-10",
    }  # fmt: skip
    assert "Prüfgeschirr fehlt (--actor)" in json.dumps(steps["SA-06"], ensure_ascii=False)
    assert "SA-09" in steps["SA-10"]["detail"]
    assert json.loads(out.read_text())["result"] == "nicht bestanden"


def test_a_machine_that_is_not_clean_stops_at_sa01(
    delivery: Delivery, edge: dict[str, Any], tmp_path: Path
) -> None:
    delivery.scenario(volumes=["papaia_core-data"])
    mounts = tmp_path / "no-mounts"
    mounts.write_text("host /Users/someone virtiofs rw 0 0\n")
    out = tmp_path / "first.json"
    done = _sa(delivery, "first", out, *_edge_args(edge), env={"PAPAIA_ROOT": "/srv/papaia"})
    assert done.returncode == FAILED
    steps = _steps(out)
    detail = steps["SA-01"]["checks"][0]["detail"]
    for part in ("volume papaia_core-data", "variable PAPAIA_ROOT", "mount /Users/someone"):
        assert part in detail
    assert steps["SA-02"]["result"] == "nicht geprüft"
    assert "install" not in json.dumps(delivery.calls())


def test_an_open_port_besides_the_edge_fails_sa03(
    delivery: Delivery, edge: dict[str, Any], tmp_path: Path
) -> None:
    _point_edge(delivery, edge)
    with socket.socket() as extra:
        extra.bind(("127.0.0.1", 0))
        extra.listen()
        port = extra.getsockname()[1]
        args = _edge_args(edge)
        args[-1] += f",{port}"
        out = tmp_path / "first.json"
        _sa(delivery, "first", out, *args)
    sa03 = _steps(out)["SA-03"]
    assert sa03["result"] == "nicht bestanden"
    scan = next(c for c in sa03["checks"] if c["check"] == "FLO-19-A1 Port-Scan")
    assert scan == {
        "check": "FLO-19-A1 Port-Scan",
        "result": "nicht bestanden",
        "detail": str(port),
    }


def test_a_second_published_port_and_a_platform_container_fail_sa03(
    delivery: Delivery, edge: dict[str, Any], tmp_path: Path
) -> None:
    _point_edge(delivery, edge)
    ports = delivery.scenario()["ports"]
    # Once the services run, the runtime also reports these two.
    ports["papaia-flow-flow-db-1"] = "0.0.0.0:5432->5432/tcp"
    delivery.scenario(ports=ports, running=[EDGE, "papaia-flow-flow-db-1", "papaia-core-manager-1"])
    out = tmp_path / "first.json"
    _sa(delivery, "first", out, *_edge_args(edge))
    checks = {c["check"]: c for c in _steps(out)["SA-03"]["checks"]}
    one = checks["genau ein Dienst mit Port (TLS-Rand)"]
    assert one["result"] == "nicht bestanden"
    assert one["detail"] == f"papaia-flow-flow-db-1 {EDGE}"
    platform = checks["kein Container der Plattform"]
    assert platform == {**platform, "result": "nicht bestanden", "detail": "papaia-core-manager-1"}


def test_restore_machine_runs_sa11_with_the_archive_of_sa09(
    delivery: Delivery, edge: dict[str, Any], tmp_path: Path
) -> None:
    _point_edge(delivery, edge)
    delivery.fill_volumes()
    identity, recipient = age_key_pair(tmp_path)
    actor = _actor(tmp_path)
    first = tmp_path / "first.json"
    _sa(
        delivery, "first", first, *_edge_args(edge), "--actor", str(actor),
        "--recipient", recipient, "--handoff", str(tmp_path / "handoff"),
    )  # fmt: skip
    assert _steps(first)["SA-09"]["result"] == "bestanden"
    (archive,) = [
        p for p in (tmp_path / "handoff").iterdir() if not p.name.endswith(".sha256")
    ]  # fmt: skip

    second = make_delivery(tmp_path / "second")
    _point_edge(second, edge)
    out = tmp_path / "second.json"
    done = _sa(
        second, "restore", out, *_edge_args(edge), "--actor", str(actor),
        "--archive", str(archive), "--identity", str(identity),
    )  # fmt: skip
    steps = _steps(out)
    assert done.returncode == OK, (steps, done.stdout, done.stderr)
    assert list(steps) == ["SA-01", "SA-11", "SA-13"]
    assert "stock-finish" in _acted(tmp_path)
    assert any(c["check"] == "Prüfkette verifiziert" for c in steps["SA-11"]["checks"])


def test_external_machine_runs_sa12(
    delivery: Delivery, edge: dict[str, Any], tmp_path: Path
) -> None:
    _point_edge(delivery, edge)
    secret = tmp_path / "check.password"
    secret.write_text("password of the check account, made for the test\n")
    secret.chmod(0o600)
    accounts = tmp_path / "accounts"
    accounts.write_text("".join(f"ops-check-{n}:{secret}\n" for n in (1, 2, 3)))
    accounts.chmod(0o600)
    actor = _actor(tmp_path)
    out = tmp_path / "third.json"
    done = _sa(
        delivery, "external", out, *_edge_args(edge), "--actor", str(actor),
        "--issuer", "https://id.example.org/realms/works",
        "--admin", "7d3f0c1e-1111-4222-8333-444455556666", "--check-accounts", str(accounts),
    )  # fmt: skip
    steps = _steps(out)
    assert done.returncode == OK, (steps, done.stdout, done.stderr)
    assert list(steps) == ["SA-01", "SA-12", "SA-13"]
    assert _acted(tmp_path) == ["role-follows"]
    assert "password of the check account" not in out.read_text()


def test_a_failing_action_of_the_harness_fails_its_step(
    delivery: Delivery, edge: dict[str, Any], tmp_path: Path
) -> None:
    _point_edge(delivery, edge)
    out = tmp_path / "first.json"
    actor = _actor(tmp_path, failing=("services",))
    _sa(delivery, "first", out, *_edge_args(edge), "--actor", str(actor))
    steps = _steps(out)
    assert steps["SA-06"]["result"] == "bestanden"
    assert steps["SA-08"]["result"] == "nicht bestanden"


@pytest.mark.parametrize(
    "case",
    [
        ("unhealthy", "SA-02", "Dienste healthy", EDGE),
        ("smoke", "SA-05", "FLO-20-A1", "example"),
        ("edge-200", "SA-07", "API ohne Token über den Rand", "200"),
    ],
)
def test_the_self_contained_checks_fail_on_their_named_faults(
    delivery: Delivery,
    edge: dict[str, Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    case: tuple[str, str, str, str],
) -> None:
    fault, step, check, detail = case
    _point_edge(delivery, edge)
    if fault == "unhealthy":
        delivery.scenario(status={EDGE: ["running", "Up (unhealthy)"]})
    elif fault == "smoke":
        delivery.scenario(smoke_flow={"example": ["failed", "step did not end"]})
    else:
        monkeypatch.setattr(_Edge, "status", 200)
    out = tmp_path / "first.json"
    done = _sa(delivery, "first", out, *_edge_args(edge), "--actor", str(_actor(tmp_path)))
    assert done.returncode == FAILED
    named = {c["check"]: c for c in _steps(out)[step]["checks"]}
    assert _steps(out)[step]["result"] == "nicht bestanden"
    assert named[check]["result"] == "nicht bestanden"
    assert detail in named[check]["detail"]


def test_an_edge_that_accepts_tls_1_1_fails_sa03(
    delivery: Delivery, weak_edge: dict[str, Any], tmp_path: Path
) -> None:
    _point_edge(delivery, weak_edge)
    out = tmp_path / "first.json"
    done = _sa(delivery, "first", out, *_edge_args(weak_edge), "--actor", str(_actor(tmp_path)))
    assert done.returncode == FAILED
    sa03 = _steps(out)["SA-03"]
    named = {c["check"]: c for c in sa03["checks"]}
    assert sa03["result"] == "nicht bestanden"
    old = named["FLO-19-A2 TLS 1.1 abgelehnt"]
    assert old["result"] == "nicht bestanden"
    # The version the edge agreed to is named.
    assert old["detail"] in ("TLSv1.1", "TLSv1")


def test_old_tls_is_refused_only_by_the_peer(
    edge: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    sa_run = _module()
    assert sa_run.old_tls_refused("127.0.0.1", edge["tls"], HOST)[0] is True

    class NoCiphers:
        """A TLS library that has no cipher for the old versions."""

        def __init__(self, *_: Any) -> None:
            self.check_hostname, self.verify_mode = True, ssl.CERT_REQUIRED

        def set_ciphers(self, ciphers: str) -> None:
            raise ssl.SSLError(1, "[SSL: NO_CIPHERS_AVAILABLE] no ciphers available")

    # A probe that cannot even ask has not seen a refusal: the check fails and names why.
    monkeypatch.setattr(sa_run.ssl, "SSLContext", NoCiphers)
    refused, detail = sa_run.old_tls_refused("127.0.0.1", edge["tls"], HOST)
    assert refused is False
    assert "NO_CIPHERS_AVAILABLE" in detail
    monkeypatch.undo()
    # Nothing listening: no refusal by an edge either.
    refused, detail = sa_run.old_tls_refused("127.0.0.1", _free_port(), HOST)
    assert refused is False
    assert detail


def _machine(sa_run: Any, home: Path, flowctl: str) -> Any:
    """A machine of the script around a delivery whose flowctl is the given shell text."""
    (home / "secrets").mkdir(parents=True, exist_ok=True)
    program = home / "flowctl"
    program.write_text("#!/bin/sh\n" + flowctl)
    program.chmod(0o755)
    args = sa_run.parser().parse_args(
        ["first", "--out", str(home / "p.json"), "--commit", COMMIT, "--delivery", str(home)]
    )
    args.work = str(home)
    return sa_run.Machine(args, home)


def test_sa04_fails_when_the_repeated_install_changes_a_secret(tmp_path: Path) -> None:
    sa_run = _module()
    machine = _machine(sa_run, tmp_path, 'echo rotated > "$(dirname "$0")/secrets/db"\n')
    (tmp_path / "secrets" / "db").write_text("value of the first install\n")
    step = sa_run.Step("SA-04")
    machine.sa04(step)
    named = {c["check"]: c["result"] for c in step.checks}
    assert named["Prüfsummen der Geheimnisdateien unverändert"] == "nicht bestanden"


@pytest.mark.parametrize(("sums", "expected"), [("0" * 64, "nicht bestanden"), (None, None)])
def test_sa09_fails_on_a_wrong_checksum_and_on_a_missing_archive(
    tmp_path: Path, sums: str | None, expected: str | None
) -> None:
    sa_run = _module()
    write = (
        'd="$(dirname "$0")/backups"; mkdir -p "$d"; echo archive > "$d/flow-backup-1.tar"\n'
        f'echo "{sums}  flow-backup-1.tar" > "$d/flow-backup-1.tar.sha256"\n'
        if sums
        else "exit 0\n"
    )
    machine = _machine(sa_run, tmp_path, write)
    handoff = tmp_path / "handoff"
    step = sa_run.Step("SA-09")
    machine.backup(step, handoff)
    named = {c["check"]: c["result"] for c in step.checks}
    if expected:
        assert named["Prüfsumme"] == expected
    else:
        assert named["Archiv"] == "nicht bestanden"
    # Nothing that failed its checksum is handed to the second machine.
    assert not handoff.exists()


def test_sa13_names_what_the_purge_left(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sa_run = _module()
    machine = _machine(sa_run, tmp_path, "exit 0\n")
    monkeypatch.setattr(sa_run, "docker", lambda *_: sa_run.Done(0, "papaia-flow_flow-pgdata\n"))
    step = sa_run.Step("SA-13")
    machine.sa13(step, [tmp_path])
    named = {c["check"]: c for c in step.checks}
    assert named["keine Container, Netze, Volumes"]["result"] == "nicht bestanden"
    assert "papaia-flow_flow-pgdata" in named["keine Container, Netze, Volumes"]["detail"]
    assert named["keine Geheimnisse"]["result"] == "nicht bestanden"


def _module() -> Any:
    spec = importlib.util.spec_from_file_location("sa_run", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # Its dataclasses look their module up while the module loads.
    sys.modules.setdefault("sa_run", module)
    spec.loader.exec_module(module)
    return module


def test_secrets_are_found_in_output_and_in_loose_files(tmp_path: Path) -> None:
    """FLO-17-A4 as the script checks it: values of secrets/ in any text, modes other than 0600."""
    sa_run = _module()
    secrets = tmp_path / "secrets"
    secrets.mkdir()
    (secrets / "secrets.env").write_text(
        "# comment line\nFLOW_DB_PASSWORD=database-password-of-the-test\nSHORT=x\n"
    )
    (secrets / "secrets.env").chmod(0o600)
    values = sa_run.secret_values(tmp_path)
    assert values == ["database-password-of-the-test"]
    assert sa_run.leaked(
        "Adresse: https://flow\nFLOW_DB_PASSWORD database-password-of-the-test", values
    )
    assert not sa_run.leaked("Adresse: https://flow", values)
    assert sa_run.secret_files_private(tmp_path) == []
    (secrets / "secrets.env").chmod(0o640)
    assert sa_run.secret_files_private(tmp_path) == ["secrets/secrets.env"]


def test_incompatible_changes_count_only_when_named_before_the_upgrade_starts(
    tmp_path: Path,
) -> None:
    """FLO-21-A3: each note between the two versions appears before step 1/4."""
    sa_run = _module()
    (tmp_path / "upgrade-notes.txt").write_text(
        "# version|Deutsch|English\n0.0.5|Alt.|Old.\n0.1.0|Neu A.|New A.\n0.2.0|Später.|Later.\n"
    )
    assert sa_run.notes_first("Neu A.\n1/4 Sicherung", tmp_path, "0.0.9", "0.1.0")
    assert not sa_run.notes_first("1/4 Sicherung\nNeu A.", tmp_path, "0.0.9", "0.1.0")
    assert not sa_run.notes_first("1/4 Sicherung", tmp_path, "0.0.9", "0.1.0")


def _record(path: Path, machine: str, results: dict[str, str], commit: str = COMMIT) -> Path:
    steps = [{"step": s, "result": r, "checks": []} for s, r in results.items()]
    record = {"machine": machine, "commit": commit, "version": "0.1.0", "images": [],
              "started": "2026-11-25T08:00:00Z", "steps": steps}  # fmt: skip
    path.write_text(json.dumps(record))
    return path


def _merge(tmp_path: Path, *paths: Path) -> tuple[int, dict[str, Any]]:
    out = tmp_path / "protocol.json"
    done = subprocess.run(  # noqa: S603 - the script under test with fixed arguments
        [sys.executable, str(SCRIPT), "merge", *map(str, paths), "--out", str(out)],
        capture_output=True, text=True, timeout=60, check=False,
    )  # fmt: skip
    return done.returncode, json.loads(out.read_text())


def test_merge_passes_only_when_every_step_passed_on_every_machine(tmp_path: Path) -> None:
    ok = "bestanden"
    first = _record(tmp_path / "a.json", "first", {s: ok for s in [*ALL[:10], "SA-13"]})
    second = _record(tmp_path / "b.json", "restore", {"SA-01": ok, "SA-11": ok, "SA-13": ok})
    third = _record(tmp_path / "c.json", "external", {"SA-01": ok, "SA-12": ok, "SA-13": ok})
    code, merged = _merge(tmp_path, first, second, third)
    assert code == OK
    assert [s["step"] for s in merged["steps"]] == ALL
    assert merged["result"] == ok
    assert merged["machines"] == ["first", "restore", "external"]

    third = _record(tmp_path / "c.json", "external", {"SA-01": ok, "SA-13": ok})
    code, merged = _merge(tmp_path, first, second, third)
    assert code == FAILED
    sa12 = next(s for s in merged["steps"] if s["step"] == "SA-12")
    assert sa12 == {**sa12, "result": "nicht bestanden", "detail": "nicht gelaufen"}

    third = _record(tmp_path / "c.json", "external", {"SA-01": ok, "SA-12": ok, "SA-13": "x"})
    assert _merge(tmp_path, first, second, third)[0] == FAILED
    other = _record(tmp_path / "c.json", "external", {"SA-01": ok, "SA-12": ok}, "abcdef1")
    code, merged = _merge(tmp_path, first, second, other)
    assert code == FAILED
    assert merged["commit"].startswith("uneinheitlich")


@pytest.mark.parametrize("machines", [("first", "restore"), ("first", "first", "external"),
                                      ("first", "restore", "external", "external"),
                                      ("first", "restore", "elsewhere")])  # fmt: skip
def test_merge_takes_exactly_one_protocol_of_each_machine(
    tmp_path: Path, machines: tuple[str, ...]
) -> None:
    ok = "bestanden"
    paths = [
        _record(tmp_path / f"{n}.json", machine, {s: ok for s in ALL})
        for n, machine in enumerate(machines)
    ]
    out = tmp_path / "protocol.json"
    done = subprocess.run(  # noqa: S603 - the script under test with fixed arguments
        [sys.executable, str(SCRIPT), "merge", *map(str, paths), "--out", str(out)],
        capture_output=True, text=True, timeout=60, check=False,
    )  # fmt: skip
    assert done.returncode == USAGE
    assert "first, restore, external" in done.stderr
    assert not out.exists()


def test_merge_fails_when_a_machine_did_not_pass_sa01_and_sa13(tmp_path: Path) -> None:
    ok = "bestanden"
    first = _record(tmp_path / "a.json", "first", {s: ok for s in [*ALL[:10], "SA-13"]})
    second = _record(tmp_path / "b.json", "restore", {"SA-01": ok, "SA-11": ok})
    third = _record(tmp_path / "c.json", "external", {"SA-01": ok, "SA-12": ok, "SA-13": ok})
    code, merged = _merge(tmp_path, first, second, third)
    assert code == FAILED
    sa13 = next(s for s in merged["steps"] if s["step"] == "SA-13")
    assert sa13 == {**sa13, "result": "nicht bestanden", "detail": "nicht gelaufen auf restore"}


@pytest.mark.parametrize(
    "args",
    [
        ["--commit", "not a commit"],
        ["--host", "Flow Example"],
        ["--address", "flow.example.com"],
        ["--scan-ports", "1-70000"],
        ["--actor", "/nonexistent/actor"],
        ["--unknown", "x"],
    ],
)
def test_wrong_calls_are_refused_before_anything_runs(
    delivery: Delivery, tmp_path: Path, args: list[str]
) -> None:
    out = tmp_path / "first.json"
    done = _sa(delivery, "first", out, *args)
    assert done.returncode == USAGE
    # Named by the script itself: the argument, never a value.
    assert "Ungültiger Wert für --" in done.stderr or "unrecognized arguments" in done.stderr
    assert delivery.calls() == []
    assert not out.exists()
