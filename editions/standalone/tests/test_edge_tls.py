"""TLS edge of the standalone delivery: ports, redirect, certificate (FLO-19).

The tests marked "live" run the edge as the delivery runs it (its image, its
configuration, not root, read-only) next to two stand-ins for flow-api and
the bundled identity provider, in both identity modes, and ask it from the
host. They need Docker and run when FLOW_EDGE_TEST=1 (``make edge-test``).
FLOW_EDGE_TEST_NAME names the containers and the network (a prefix),
FLOW_EDGE_TEST_PORT the published port on 127.0.0.1 and
FLOW_EDGE_TEST_SUBNET the subnet of the network; every one is optional.
"""

from __future__ import annotations

import datetime
import http.client
import json
import os
import re
import secrets
import socket
import ssl
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from harness import Delivery

OK, FAILED, USAGE, REFUSED = 0, 1, 2, 3
EDITION = Path(__file__).resolve().parent.parent
HTTP_OVERLAY = "edge/http-port.compose.yml"


def _free_port() -> str:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return str(probe.getsockname()[1])


def _compose(name: str = "docker-compose.yml") -> dict[str, Any]:
    data: dict[str, Any] = yaml.safe_load((EDITION / name).read_text(encoding="utf-8"))
    return data


def _installed(delivery: Delivery, *more: str) -> str:
    port = _free_port()
    done = delivery.run("install", "--host", "flow.example.com", "--port", port, *more)
    assert done.code == OK, done.err
    return port


def _pair(delivery: Delivery) -> None:
    tls = delivery.home / "config" / "tls"
    (tls / "tls.crt").write_text("-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----\n")
    (tls / "tls.key").write_text("-----BEGIN PRIVATE KEY-----\nMIIB\n-----END PRIVATE KEY-----\n")


# --- FLO-19-A1: only the ports of the edge --------------------------------------


def test_only_the_edge_publishes_ports_and_only_https_and_the_redirect() -> None:
    for name in ("docker-compose.yml", HTTP_OVERLAY):
        services = _compose(name)["services"]
        assert {n for n, s in services.items() if s.get("ports")} == {"flow-edge"}, name
    https = _compose()["services"]["flow-edge"]["ports"]
    http = _compose(HTTP_OVERLAY)["services"]["flow-edge"]["ports"]
    assert [str(p).rsplit(":", 1)[1] for p in https + http] == ["8443", "8080"]
    # The overlay adds the port and nothing else.
    assert _compose(HTTP_OVERLAY) == {"services": {"flow-edge": {"ports": http}}}


def test_database_api_and_provider_administration_stay_behind_the_edge() -> None:
    compose = _compose()
    for name in ("flow-db", "flow-api", "flow-control", "flow-idp", "flow-ingress"):
        service = compose["services"][name]
        assert "ports" not in service and "network_mode" not in service, name
        assert "flow-front" not in service["networks"], name
    conf = (EDITION / "edge" / "idp-bundled.conf").read_text(encoding="utf-8")
    assert "location /idp/realms/flow/" in conf
    assert "/idp/admin" not in conf.replace("(/idp/admin/)", "") and "master" not in conf
    external = (EDITION / "edge" / "idp-external.conf").read_text(encoding="utf-8")
    assert "proxy_pass" not in external


def _locations(name: str) -> list[tuple[str, str]]:
    """Every location of a configuration file of the edge: (match, body)."""
    text = (EDITION / "edge" / name).read_text(encoding="utf-8")
    text = re.sub(r"#[^\n]*", "", text)
    return [
        (m[1].strip(), m[2].strip())
        for m in re.finditer(r"\blocation\s+([^{]+?)\s*\{([^{}]*)\}", text)
    ]


def test_under_idp_only_the_public_realm_paths_are_forwarded() -> None:
    # An allow-list: the edge closes /idp/ as a whole; only the bundled way
    # opens the realm of Flow and the resources of its sign-in pages again
    # (the longer prefix wins). No regular expression may take a path back.
    edge = [(m, b) for m, b in _locations("nginx.conf") if "/idp" in m]
    assert edge == [("/idp/", "return 404;")]
    assert all(not m.startswith("~") for m, _ in _locations("nginx.conf"))
    bundled = _locations("idp-bundled.conf")
    assert [m for m, _ in bundled] == ["/idp/realms/flow/", "/idp/resources/"]
    for _, body in bundled:
        assert "proxy_pass https://flow-idp:8443;" in body
    assert _locations("idp-external.conf") == []
    # The block that closes /idp/ comes from the edge itself, not from the
    # file of a way, so no way can leave it out.
    conf = (EDITION / "edge" / "nginx.conf").read_text(encoding="utf-8")
    assert conf.index("location /idp/ {") < conf.index("include /etc/nginx/idp.conf;")


def test_the_smoke_test_asks_the_edge_for_an_unknown_path_under_idp(
    delivery: Delivery,
) -> None:
    _installed(delivery)
    before = len(delivery.calls())
    done = delivery.run("smoke")
    assert done.code == OK, done.out + done.err
    asked = {
        (call[i], call[i + 1])
        for call in delivery.calls()[before:]
        if "exec" in call
        for i, word in enumerate(call[:-1])
        if word.startswith("https://flow-edge:8443/")
    }
    unknown = {(u, c) for u, c in asked if u.startswith("https://flow-edge:8443/idp/")}
    assert ("https://flow-edge:8443/idp/admin/", "404") in unknown
    assert (
        "https://flow-edge:8443/idp/realms/master/.well-known/openid-configuration",
        "404",
    ) in unknown
    others = {
        u for u, c in unknown if c == "404" and "/idp/admin/" not in u and "/realms/" not in u
    }
    assert others, "no probe of an unknown path under /idp/"


# --- FLO-19-A2: http is redirected, TLS 1.2 at least ------------------------------


def test_the_edge_speaks_tls_1_2_and_1_3_only_and_redirects_http() -> None:
    conf = (EDITION / "edge" / "nginx.conf").read_text(encoding="utf-8")
    assert re.findall(r"^\s*ssl_protocols ([^;]+);", conf, re.MULTILINE) == ["TLSv1.2 TLSv1.3"]
    redirect = re.search(r"server \{\s*listen 8080;(.*?)\n    \}", conf, re.DOTALL)
    assert redirect is not None
    assert "include /etc/nginx/flow/redirect.conf;" in redirect[1]
    assert "proxy_pass" not in redirect[1]
    assert "ssl_certificate /run/tls/active/tls.crt;" in conf
    assert "ssl_certificate_key /run/tls/active/tls.key;" in conf


def test_the_redirect_names_the_public_address_of_the_installation(delivery: Delivery) -> None:
    port = _installed(delivery)
    text = (delivery.home / "config" / "edge" / "redirect.conf").read_text()
    assert text.strip() == f"return 301 https://flow.example.com:{port}$request_uri;"


def test_port_80_belongs_to_an_installation_on_port_443(delivery: Delivery) -> None:
    # The recorded runtime says the edge of this installation holds the ports.
    delivery.scenario(edge=["papaia-flow-flow-edge-1"])
    (delivery.home / "config").mkdir()
    (delivery.home / "config" / "installed").write_text("state=installing\n")
    assert delivery.run("install", "--host", "flow.example.com").code == OK
    settings = (delivery.home / "config" / "install.env").read_text()
    assert "FLOW_HTTP_PORT=80\n" in settings
    assert all(f[-1].endswith(HTTP_OVERLAY) for f in delivery.flags("-f"))
    text = (delivery.home / "config" / "edge" / "redirect.conf").read_text()
    assert text.strip() == "return 301 https://flow.example.com$request_uri;"


def test_another_https_port_publishes_http_only_on_request(delivery: Delivery) -> None:
    _installed(delivery)
    assert "FLOW_HTTP_PORT=0\n" in (delivery.home / "config" / "install.env").read_text()
    assert not any(HTTP_OVERLAY in f for files in delivery.flags("-f") for f in files)


def test_a_taken_http_port_stops_the_install_before_any_change(delivery: Delivery) -> None:
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen(1)
        http = str(taken.getsockname()[1])
        done = delivery.run(
            "install", "--host", "flow.example.com", "--port", _free_port(), "--http-port", http
        )
    assert done.code == REFUSED
    assert f"Port {http}" in done.err
    assert not (delivery.home / "config").exists()
    bad = delivery.run("install", "--host", "flow.example.com", "--http-port", "70000")
    assert bad.code == USAGE


# --- FLO-19-A3: the certificate of the operator ------------------------------------


def test_edge_reload_serves_the_certificate_of_the_operator(delivery: Delivery) -> None:
    _installed(delivery)
    _pair(delivery)
    before = len(delivery.calls())
    done = delivery.run("edge-reload")
    assert done.code == OK, done.err
    calls = delivery.calls()[before:]
    verbs = [[a for a in call if a in ("up", "run", "down", "exec")][:1] for call in calls]
    # The pair is checked and installed, then the edge reads it again:
    # nothing is stopped, removed or installed again.
    assert [v for v in verbs if v] == [["run"], ["exec"]]
    assert "flow-edge-cert" in calls[0]
    assert calls[-1][-4:] == ["flow-edge", "nginx", "-s", "reload"]
    assert "Betreibers" in done.out


def test_a_pair_that_does_not_fit_keeps_the_served_certificate(delivery: Delivery) -> None:
    _installed(delivery)
    _pair(delivery)
    delivery.scenario(run_failing=["flow-edge-cert"])
    before = len(delivery.calls())
    done = delivery.run("edge-reload")
    assert done.code == FAILED
    assert "bisherige Zertifikat" in done.err
    assert not any("exec" in call for call in delivery.calls()[before:])


def test_half_a_pair_is_refused_before_anything_runs(delivery: Delivery) -> None:
    _installed(delivery)
    (delivery.home / "config" / "tls" / "tls.crt").write_text("x")
    before = len(delivery.calls())
    done = delivery.run("edge-reload")
    assert done.code == REFUSED
    assert "tls.key" in done.err
    assert delivery.calls()[before:] == []


def test_without_a_pair_the_edge_returns_to_the_own_certificate(delivery: Delivery) -> None:
    _installed(delivery)
    done = delivery.run("edge-reload")
    assert done.code == OK, done.err
    assert "eigenen Zertifizierungsstelle" in done.out


def test_edge_reload_needs_an_installation(delivery: Delivery) -> None:
    done = delivery.run("edge-reload")
    assert done.code == REFUSED
    assert delivery.verbs() == []
    assert delivery.run("edge-reload", "--now").code == USAGE


def test_purge_removes_the_key_of_the_operator(delivery: Delivery) -> None:
    _installed(delivery)
    _pair(delivery)
    assert delivery.run("uninstall", "--purge").code == OK
    assert not (delivery.home / "config" / "tls").exists()


def test_the_key_of_the_operator_reaches_only_the_one_shot_that_installs_it() -> None:
    compose = _compose()
    mounting = {
        name
        for name, service in compose["services"].items()
        if "./config/tls" in json.dumps(service.get("volumes", []))
    }
    assert mounting == {"flow-edge-cert"}
    action = compose["services"]["flow-edge-cert"]
    assert action["network_mode"] == "none" and action["profiles"] == ["actions"]
    assert action["restart"] == "no"


# --- the way to an external issuer ------------------------------------------------


def test_the_way_to_an_external_issuer_is_a_channel_of_flow_egress() -> None:
    compose = _compose()
    network = compose["networks"]["flow-issuer"]
    assert network["internal"] is True
    subnet = network["ipam"]["config"][0]["subnet"]
    members = {n for n, s in compose["services"].items() if "flow-issuer" in s.get("networks", [])}
    assert members == {"flow-api", "flow-control", "flow-egress"}
    channel = json.loads((EDITION / "flow" / "egress.json").read_text())["channels"]["issuer"]
    assert channel["subnet"] == subnet
    assert channel["targets_env"] == "FLOW_ISSUER_TARGET"
    egress = compose["services"]["flow-egress"]
    assert egress["networks"]["flow-issuer"]["ipv4_address"] == channel["listen"]
    assert "FLOW_ISSUER_TARGET" in egress["environment"]
    for name in ("flow-api", "flow-control"):
        environment = compose["services"][name]["environment"]
        assert environment["HTTPS_PROXY"] == "${FLOW_ISSUER_PROXY-}", name
        for inside in ("flow-control", "flow-api", "flow-idp", "flow-edge"):
            assert inside in environment["NO_PROXY"].split(","), (name, inside)


def test_the_bundled_provider_is_a_profile_and_no_service_requires_it() -> None:
    services = _compose()["services"]
    bundled = {n for n, s in services.items() if "idp-bundled" in s.get("profiles", [])}
    assert bundled == {"flow-idp", "flow-idp-init", "flow-db-init"}
    assert services["flow-idp-setup"]["profiles"] == ["actions"]
    for name, service in services.items():
        if name in bundled or name == "flow-idp-setup":
            continue
        for needed, how in (service.get("depends_on") or {}).items():
            if needed in bundled:
                assert how.get("required") is False, (name, needed)


# --- live: the edge as the delivery runs it ----------------------------------------

LIVE = os.environ.get("FLOW_EDGE_TEST") == "1"
live = pytest.mark.skipif(not LIVE, reason="FLOW_EDGE_TEST not set")

# Stand-ins of the upstreams. flow-api answers a page without a session with a
# redirect to the sign-in, as it does in the delivery: a path the edge sends
# to it by mistake shows as 302, not as 404.
API_CONF = """
pid /tmp/nginx.pid;
events {}
http {
    access_log off;
    server {
        listen 8444 ssl;
        ssl_certificate /stub/tls.crt;
        ssl_certificate_key /stub/tls.key;
        location = /api/v1/openapi.json { return 200 '{"openapi": "3.1.0"}'; }
        location / { return 302 https://$http_host/auth/login; }
    }
}
"""
IDP_CONF = """
pid /tmp/nginx.pid;
events {}
http {
    access_log off;
    server {
        listen 8443 ssl;
        ssl_certificate /stub/tls.crt;
        ssl_certificate_key /stub/tls.key;
        location / { return 200 'flow-idp $uri'; }
    }
}
"""


def _edge_image() -> str:
    image = str(_compose()["services"]["flow-edge"]["image"])
    found = re.fullmatch(r"\$\{PAPAIA_FLOW_EDGE_IMAGE:-(.+)\}", image)
    assert found is not None, image
    return found[1]


def _certificates(where: Path) -> None:
    """A CA of the test and a pair each for the edge, flow-api and flow-idp."""
    now = datetime.datetime.now(datetime.UTC)

    def name(text: str) -> x509.Name:
        return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, text)])

    def pem(cert: x509.Certificate) -> bytes:
        return cert.public_bytes(serialization.Encoding.PEM)

    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca = (
        x509.CertificateBuilder()
        .subject_name(name("edge test ca"))
        .issuer_name(name("edge test ca"))
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(hours=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.KeyUsage(False, False, False, False, False, True, True, False, False),
            critical=True,
        )
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), False)
        .sign(ca_key, hashes.SHA256())
    )
    (where / "ca.pem").write_bytes(pem(ca))
    for host in ("edge", "flow-api", "flow-idp"):
        key = ec.generate_private_key(ec.SECP256R1())
        alt: list[x509.GeneralName] = [x509.DNSName(host)]
        if host == "edge":
            alt = [x509.DNSName("localhost")]
        cert = (
            x509.CertificateBuilder()
            .subject_name(name(host))
            .issuer_name(ca.subject)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(minutes=5))
            .not_valid_after(now + datetime.timedelta(hours=1))
            .add_extension(x509.SubjectAlternativeName(alt), critical=False)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), False)
            .add_extension(
                x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), False
            )
            .sign(ca_key, hashes.SHA256())
        )
        folder = where / host
        folder.mkdir()
        (folder / "tls.crt").write_bytes(pem(cert) + pem(ca))
        (folder / "tls.key").write_bytes(
            key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
        )


def _docker(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - fixed program, arguments of the test
        ["docker", *args],  # noqa: S607 - docker of the PATH
        capture_output=True,
        text=True,
        timeout=120,
        check=check,
    )


def _readable(where: Path) -> None:
    # The edge runs as 101 and the stand-ins as root of their own: the test
    # material (no secret) is readable for every user of the containers.
    for path in [where, *where.rglob("*")]:
        path.chmod(0o755 if path.is_dir() else 0o644)


class Edge:
    """The running edge of one identity mode, asked from the host."""

    def __init__(self, port: int, ca: Path) -> None:
        self.port = port
        self.context = ssl.create_default_context(cafile=str(ca))

    def status(self, path: str) -> tuple[int, str]:
        connection = http.client.HTTPSConnection(
            "localhost", self.port, context=self.context, timeout=10
        )
        try:
            connection.request("GET", path, headers={"Host": f"localhost:{self.port}"})
            answer = connection.getresponse()
            return answer.status, answer.read(4096).decode("utf-8", "replace")
        finally:
            connection.close()

    def wait(self) -> None:
        deadline = time.monotonic() + 30
        while True:
            try:
                self.status("/api/v1/openapi.json")
                return
            except (OSError, http.client.HTTPException):
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.5)


@pytest.fixture(params=["bundled", "external"])
def edge(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[tuple[str, Edge]]:
    if not LIVE:
        pytest.skip("FLOW_EDGE_TEST not set")
    mode: str = request.param
    prefix = os.environ.get("FLOW_EDGE_TEST_NAME") or f"flow-edge-test-{secrets.token_hex(4)}"
    port = int(os.environ.get("FLOW_EDGE_TEST_PORT") or _free_port())
    image = _edge_image()
    work = tmp_path / "edge"
    work.mkdir()
    _certificates(work)
    tls = work / "run-tls"
    (tls / "active").mkdir(parents=True)
    (tls / "upstream-ca.pem").write_bytes((work / "ca.pem").read_bytes())
    for part in ("tls.crt", "tls.key"):
        (tls / "active" / part).write_bytes((work / "edge" / part).read_bytes())
    (work / "flow").mkdir()
    (work / "flow" / "redirect.conf").write_text("return 301 https://localhost$request_uri;\n")
    (work / "api.conf").write_text(API_CONF)
    (work / "idp.conf").write_text(IDP_CONF)
    _readable(work)
    idp = "idp-bundled.conf" if mode == "bundled" else "idp-external.conf"
    network = f"{prefix}-net"
    names = [f"{prefix}-edge", f"{prefix}-api", f"{prefix}-idp"]
    subnet = os.environ.get("FLOW_EDGE_TEST_SUBNET")
    _docker("network", "create", *(["--subnet", subnet] if subnet else []), network)
    try:
        for name, alias, conf, pair in (
            (names[1], "flow-api", "api.conf", "flow-api"),
            (names[2], "flow-idp", "idp.conf", "flow-idp"),
        ):
            _docker(
                "run", "-d", "--name", name, "--network", network, "--network-alias", alias,
                "--memory", "64m",
                "-v", f"{work / conf}:/etc/nginx/nginx.conf:ro",
                "-v", f"{work / pair}:/stub:ro",
                image,
            )  # fmt: skip
        _docker(
            "run", "-d", "--name", names[0], "--network", network,
            "--user", "101:101", "--read-only", "--tmpfs", "/tmp:mode=1777",  # noqa: S108 - in the container
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges:true", "--memory", "128m",
            "-p", f"127.0.0.1:{port}:8443",
            "-v", f"{tls}:/run/tls:ro",
            "-v", f"{EDITION / 'edge' / 'nginx.conf'}:/etc/nginx/nginx.conf:ro",
            "-v", f"{EDITION / 'edge' / idp}:/etc/nginx/idp.conf:ro",
            "-v", f"{work / 'flow'}:/etc/nginx/flow:ro",
            image,
        )  # fmt: skip
        running = Edge(port, work / "ca.pem")
        try:
            running.wait()
        except (OSError, http.client.HTTPException) as error:
            logs = _docker("logs", names[0], check=False)
            pytest.fail(f"the edge did not answer ({error!r}): {logs.stdout}{logs.stderr}")
        yield mode, running
    finally:
        _docker("rm", "-f", "-v", *names, check=False)
        _docker("network", "rm", network, check=False)


CLOSED = [
    "/idp/admin/",
    "/idp/admin/master/console/",
    "/idp/realms/master/.well-known/openid-configuration",
    "/idp/realms/master/protocol/openid-connect/token",
    "/idp/x",
    "/idp/",
]


@live
def test_live_edge_answers_404_for_every_non_public_idp_path(edge: tuple[str, Edge]) -> None:
    mode, running = edge
    for path in CLOSED:
        assert running.status(path)[0] == 404, (mode, path)
    realm = "/idp/realms/flow/.well-known/openid-configuration"
    resource = "/idp/resources/abc/login/flow/css/login.css"
    if mode == "bundled":
        assert running.status(realm) == (200, f"flow-idp {realm}")
        assert running.status(resource) == (200, f"flow-idp {resource}")
    else:
        # The external way forwards nothing under /idp/.
        assert running.status(realm)[0] == 404
        assert running.status(resource)[0] == 404
    assert running.status("/api/v1/openapi.json") == (200, '{"openapi": "3.1.0"}')
    # The console still reaches flow-api; probes stay closed.
    assert running.status("/workflows")[0] == 302
    assert running.status("/readyz")[0] == 404
