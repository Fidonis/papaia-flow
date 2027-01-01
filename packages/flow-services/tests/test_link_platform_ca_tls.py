"""The link bridge of the host process trusts the platform CA for addresses
inside the installation (ADR 0198, Fidonis/papaia-flow#71).

``FLOW_LINK_PLATFORM_CA`` names the CA bundle of the platform PKI. The
bridge checks an https address of a single service name against it and
against nothing else; a missing, empty or unreadable file (a directory
Docker made for a file that was not there) counts as no CA, and such an
address then gets no call. The handshakes run against a local TLS server
that stands in for the TLS bridge of the search server, under the name
``localhost`` its certificate carries."""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import ssl
from pathlib import Path
from typing import Any

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from papaia_flow_services import provider_host

ADDON = "kb-standin"
ANSWER = json.dumps({"documents": [{"id": "d-1"}]}).encode()


def _name(cn: str) -> x509.Name:
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])


class Ca:
    """A throw-away CA that issues one server certificate for ``localhost``."""

    def __init__(self, root: Path, name: str) -> None:
        now = dt.datetime.now(dt.UTC)
        self.root = root
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.cert = (
            x509.CertificateBuilder()
            .subject_name(_name(name))
            .issuer_name(_name(name))
            .public_key(self.key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - dt.timedelta(minutes=1))
            .not_valid_after(now + dt.timedelta(days=1))
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
            .add_extension(
                x509.KeyUsage(
                    digital_signature=True,
                    content_commitment=False,
                    key_encipherment=False,
                    data_encipherment=False,
                    key_agreement=False,
                    key_cert_sign=True,
                    crl_sign=True,
                    encipher_only=False,
                    decipher_only=False,
                ),
                critical=True,
            )
            .add_extension(
                x509.SubjectKeyIdentifier.from_public_key(self.key.public_key()), critical=False
            )
            .sign(self.key, hashes.SHA256())
        )
        self.bundle = root / f"{name}.crt"
        self.bundle.write_bytes(self.cert.public_bytes(serialization.Encoding.PEM))

    def server(self, name: str = "localhost") -> tuple[Path, Path]:
        now = dt.datetime.now(dt.UTC)
        key = ec.generate_private_key(ec.SECP256R1())
        cert = (
            x509.CertificateBuilder()
            .subject_name(_name(name))
            .issuer_name(self.cert.subject)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - dt.timedelta(minutes=1))
            .not_valid_after(now + dt.timedelta(hours=1))
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .add_extension(
                x509.AuthorityKeyIdentifier.from_issuer_public_key(self.key.public_key()),
                critical=False,
            )
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(name)]), critical=False)
            .sign(self.key, hashes.SHA256())
        )
        cert_file, key_file = self.root / "server.crt", self.root / "server.key"
        cert_file.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        key_file.write_bytes(
            key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
        )
        return cert_file, key_file


async def _server(ca: Ca, name: str = "localhost") -> tuple[asyncio.Server, int, list[bytes]]:
    """A TLS server under ``name``; ``heads`` holds every request head
    that arrived after a completed handshake."""
    cert, key = ca.server(name)
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    context.load_cert_chain(cert, key)
    heads: list[bytes] = []

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            heads.append(await reader.readuntil(b"\r\n\r\n"))
            writer.write(
                b"HTTP/1.1 200 OK\r\ncontent-type: application/json\r\n"
                + f"content-length: {len(ANSWER)}\r\nconnection: close\r\n\r\n".encode()
                + ANSWER
            )
            await writer.drain()
        except (asyncio.IncompleteReadError, ssl.SSLError, ConnectionError):
            pass
        finally:
            writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0, ssl=context)
    port = server.sockets[0].getsockname()[1]
    return server, port, heads


def _declaration(port: int) -> dict[str, Any]:
    return {
        "api": 1,
        "source": f"urn:papaia:addon:{ADDON}",
        "actions": [
            {
                "name": "read_document",
                "version": 1,
                "title": {"de": "Dokument lesen", "en": "Read document"},
                "via": "rest",
                "base_url": f"https://localhost:{port}",
                "method": "GET",
                "path": "/documents",
                "identity": "person",
                "audience": "kb-standin",
                "effect": "read",
                "retry": "safe",
                "input_schema": {"type": "object", "required": ["id"]},
                "output_schema": {"type": "object"},
            }
        ],
    }


def _env(tmp_path: Path, port: int, ca: str | None) -> dict[str, str]:
    approved = tmp_path / "declaration.json"
    approved.write_text(
        json.dumps({"version": "1.0.0", "declaration": _declaration(port)}), "utf-8"
    )
    env = {
        "FLOW_LINK_ADDON": ADDON,
        "FLOW_LINK_DECLARATION": str(approved),
        "FLOW_CONTEXT_MODE": "off",
    }
    if ca is not None:
        env[provider_host.LINK_PLATFORM_CA_ENV] = ca
    return env


async def _read(app: Any) -> dict[str, Any]:
    deadline = dt.datetime.now(dt.UTC) + dt.timedelta(seconds=20)
    call = {
        "execution_id": "x-1",
        "idempotency_key": "k-1",
        "deadline": deadline.isoformat(),
        "input": {"id": "d-1"},
    }
    headers = {"Idempotency-Key": "k-1", "Authorization": "Bearer run-token"}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://bridge"
    ) as http:
        answer = await http.post("/v1/actions/read_document", json=call, headers=headers)
    body: dict[str, Any] = answer.json()
    return body


def _run(tmp_path: Path, served_by: Ca, trusted: str | None) -> tuple[dict[str, Any], list[bytes]]:
    async def go() -> tuple[dict[str, Any], list[bytes]]:
        server, port, heads = await _server(served_by)
        async with server:
            answer = await _read(provider_host.link_app(_env(tmp_path, port, trusted)))
        return answer, heads

    return asyncio.run(go())


@pytest.fixture(autouse=True)
def _no_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.delenv(name, raising=False)


def test_the_bridge_reads_inside_with_the_token_over_the_platform_ca(tmp_path: Path) -> None:
    platform = Ca(tmp_path, "platform-ca")
    answer, heads = _run(tmp_path, platform, str(platform.bundle))
    assert answer["status"] == "succeeded", answer
    assert answer["output"]["body"] == {"documents": [{"id": "d-1"}]}
    (head,) = heads
    assert head.startswith(b"GET /documents?id=d-1 ")
    assert b"authorization: bearer run-token" in head.lower()


def test_a_certificate_of_another_ca_ends_the_step_before_the_token_is_sent(
    tmp_path: Path,
) -> None:
    platform = Ca(tmp_path, "platform-ca")
    other = Ca(tmp_path, "other-ca")
    answer, heads = _run(tmp_path, other, str(platform.bundle))
    assert answer["error"]["class"] == "permanent"
    assert answer["error"]["message"].startswith("tls:")
    assert "localhost" in answer["error"]["message"]
    # The handshake failed: no request head, no token reached the server.
    assert heads == []


def test_without_the_setting_the_step_fails_with_a_tls_error_and_sends_nothing(
    tmp_path: Path,
) -> None:
    platform = Ca(tmp_path, "platform-ca")
    answer, heads = _run(tmp_path, platform, None)
    assert answer["error"]["class"] == "permanent"
    assert answer["error"]["message"].startswith("tls:")
    assert "FLOW_LINK_PLATFORM_CA" in answer["error"]["message"]
    assert heads == []


# A port nothing listens on: a call through this proxy never arrives.
DEAD_PROXY = "http://127.0.0.1:9"


def test_no_proxy_sends_the_call_inside_past_the_proxy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR 0198, amendment: HTTPS_PROXY stays set for every other address;
    NO_PROXY names the service inside, which the bridge calls directly."""
    monkeypatch.setenv("HTTPS_PROXY", DEAD_PROXY)
    monkeypatch.setenv("NO_PROXY", "localhost")
    platform = Ca(tmp_path, "platform-ca")
    answer, heads = _run(tmp_path, platform, str(platform.bundle))
    assert answer["status"] == "succeeded", answer
    assert len(heads) == 1


def test_without_no_proxy_the_call_inside_goes_to_the_proxy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HTTPS_PROXY", DEAD_PROXY)
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    platform = Ca(tmp_path, "platform-ca")
    answer, heads = _run(tmp_path, platform, str(platform.bundle))
    assert answer["status"] != "succeeded"
    assert heads == []


def test_the_platform_client_skips_the_proxy_for_the_services_of_the_bundle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The value of the add-on (NO_PROXY with flow-ingress and the core's two
    TLS bridges) leaves every other address with the proxy."""
    monkeypatch.setenv("HTTPS_PROXY", DEAD_PROXY)
    monkeypatch.setenv("NO_PROXY", "flow-ingress,qdrant-mcp-tls,qdrant-ingest-tls")
    platform = Ca(tmp_path, "platform-ca")
    context = provider_host.platform_context(
        {provider_host.LINK_PLATFORM_CA_ENV: str(platform.bundle)}
    )
    assert context is not None
    client = httpx.AsyncClient(verify=context)
    for host in ("qdrant-mcp-tls", "qdrant-ingest-tls"):
        direct = client._transport_for_url(httpx.URL(f"https://{host}:8443/mcp"))  # noqa: SLF001
        assert direct is client._transport, host  # noqa: SLF001
    proxied = client._transport_for_url(httpx.URL("https://other-service:8443/mcp"))  # noqa: SLF001
    assert proxied is not client._transport  # noqa: SLF001
    asyncio.run(client.aclose())


def test_the_client_inside_trusts_the_platform_ca_and_nothing_else(tmp_path: Path) -> None:
    platform = Ca(tmp_path, "platform-ca")
    env = {provider_host.LINK_PLATFORM_CA_ENV: str(platform.bundle)}
    context = provider_host.platform_context(env)
    assert context is not None
    assert len(context.get_ca_certs()) == 1
    assert context.check_hostname is True
    assert context.verify_mode == ssl.CERT_REQUIRED


BROKEN = b"-----BEGIN CERTIFICATE-----\nnot a certificate\n-----END CERTIFICATE-----\n"


@pytest.mark.parametrize(
    "kind", ["unset", "empty setting", "missing", "directory", "empty", "broken"]
)
def test_a_file_without_a_ca_certificate_counts_as_no_ca(tmp_path: Path, kind: str) -> None:
    target = tmp_path / "ca-bundle.crt"
    if kind == "directory":
        target.mkdir()
    elif kind == "empty":
        target.write_bytes(b"")
    elif kind == "broken":
        target.write_bytes(BROKEN)
    env: dict[str, str] = {}
    if kind == "empty setting":
        env[provider_host.LINK_PLATFORM_CA_ENV] = ""
    elif kind != "unset":
        env[provider_host.LINK_PLATFORM_CA_ENV] = str(target)
    assert provider_host.platform_context(env) is None


def test_a_broken_file_sends_nothing_either(tmp_path: Path) -> None:
    platform = Ca(tmp_path, "platform-ca")
    broken = tmp_path / "broken.crt"
    broken.write_bytes(b"")
    answer, heads = _run(tmp_path, platform, str(broken))
    assert answer["error"]["class"] == "permanent"
    assert answer["error"]["message"].startswith("tls:")
    assert heads == []


def test_the_bridge_reads_its_audience_from_the_declaration() -> None:
    settings = {"FLOW_CONTEXT_ISSUER": "urn:papaia:flow:t", "FLOW_CONTEXT_JWKS": "/run/jwks"}
    one = {"actions": [{"audience": "mcp-qdrant"}, {"audience": "mcp-qdrant"}]}
    assert provider_host.link_context(settings, one)["FLOW_CONTEXT_AUDIENCE"] == "mcp-qdrant"
    fixed = {**settings, "FLOW_CONTEXT_AUDIENCE": "own"}
    assert provider_host.link_context(fixed, one) == fixed
    # No audience, no run token: nothing to verify.
    assert provider_host.link_context(settings, {"actions": [{}]})["FLOW_CONTEXT_MODE"] == "off"
    two = {"actions": [{"audience": "a"}, {"audience": "b"}]}
    with pytest.raises(SystemExit, match="several audiences: a, b"):
        provider_host.link_context(settings, two)


def test_the_bridge_does_not_start_without_the_keys_of_the_assertion(tmp_path: Path) -> None:
    env = _env(tmp_path, 1, None)
    del env["FLOW_CONTEXT_MODE"]
    declaration = json.loads(Path(env["FLOW_LINK_DECLARATION"]).read_text("utf-8"))
    for action in declaration["declaration"]["actions"]:
        action["audience"] = "mcp-qdrant"
    Path(env["FLOW_LINK_DECLARATION"]).write_text(json.dumps(declaration), "utf-8")
    with pytest.raises(SystemExit, match="FLOW_CONTEXT_ISSUER, FLOW_CONTEXT_JWKS"):
        provider_host.link_app(env)
