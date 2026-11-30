"""The model gateway over TLS (ADR 0111).

``FLOW_LLM_GATEWAY_CA_FILE`` names the trust anchor of an https gateway,
``FLOW_LLM_GATEWAY_CLIENT_CERT`` and ``FLOW_LLM_GATEWAY_CLIENT_KEY`` the
client certificate for a gateway that asks for mutual TLS. A wrong setting
refuses the start and names the variable. Under ``kritis`` the gateway is
reached with TLS 1.3 only. The handshake tests run against a local TLS
server that stands in for the gateway, not against the platform's gateway.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import ssl
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from papaia_flow_engine.retry import Outcome
from papaia_flow_services.language_model import Gateway
from papaia_flow_services.wiring import GatewayTlsError, gateway_client, gateway_verify

CONFIG = {"model": "local-small", "system": "Classify.", "input": {"text": "Offer"}}


def _name(cn: str) -> x509.Name:
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])


def _write_key(key: ec.EllipticCurvePrivateKey, path: Path) -> None:
    path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )


class Pki:
    """A throw-away CA with one server and one client certificate."""

    def __init__(self, root: Path, name: str = "test-ca") -> None:
        now = dt.datetime.now(dt.UTC)
        self.root = root
        self.key = ec.generate_private_key(ec.SECP384R1())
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
            .sign(self.key, hashes.SHA384())
        )
        self.ca_file = root / f"{name}.pem"
        self.ca_file.write_bytes(self.cert.public_bytes(serialization.Encoding.PEM))

    def leaf(self, stem: str, *, server: bool) -> tuple[Path, Path]:
        now = dt.datetime.now(dt.UTC)
        key = ec.generate_private_key(ec.SECP384R1())
        usage = ExtendedKeyUsageOID.SERVER_AUTH if server else ExtendedKeyUsageOID.CLIENT_AUTH
        builder = (
            x509.CertificateBuilder()
            .subject_name(_name(stem))
            .issuer_name(self.cert.subject)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - dt.timedelta(minutes=1))
            .not_valid_after(now + dt.timedelta(hours=1))
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.ExtendedKeyUsage([usage]), critical=False)
            .add_extension(
                x509.AuthorityKeyIdentifier.from_issuer_public_key(self.key.public_key()),
                critical=False,
            )
        )
        if server:
            builder = builder.add_extension(
                x509.SubjectAlternativeName([x509.DNSName("localhost")]), critical=False
            )
        cert = builder.sign(self.key, hashes.SHA384())
        cert_file, key_file = self.root / f"{stem}.pem", self.root / f"{stem}.key"
        cert_file.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        _write_key(key, key_file)
        return cert_file, key_file


ANSWER = json.dumps(
    {
        "choices": [{"message": {"content": "fine"}}],
        "usage": {"prompt_tokens": 3, "completion_tokens": 1, "total_tokens": 4},
    }
).encode()


async def _gateway_server(
    pki: Pki, *, require_client: bool, maximum: ssl.TLSVersion | None = None
) -> tuple[asyncio.Server, int, list[dict[str, object]]]:
    cert, key = pki.leaf("gateway", server=True)
    ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    ctx.load_cert_chain(cert, key)
    if maximum is not None:
        ctx.maximum_version = maximum
    if require_client:
        ctx.verify_mode = ssl.CERT_REQUIRED
        ctx.load_verify_locations(pki.ca_file)
    peers: list[dict[str, object]] = []

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            head = await reader.readuntil(b"\r\n\r\n")
            length = next(
                (
                    int(line.split(b":", 1)[1])
                    for line in head.split(b"\r\n")
                    if line.lower().startswith(b"content-length:")
                ),
                0,
            )
            await reader.readexactly(length)
            peer = writer.get_extra_info("peercert") or {}
            peers.append(dict(peer))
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

    server = await asyncio.start_server(handle, "127.0.0.1", 0, ssl=ctx)
    port = server.sockets[0].getsockname()[1]
    return server, port, peers


def _env(port: int, **extra: str) -> dict[str, str]:
    return {"FLOW_LLM_GATEWAY_URL": f"https://localhost:{port}/v1", **extra}


async def _call(env: dict[str, str]) -> Outcome:
    async with gateway_client(env) as http:
        answer = await Gateway(http, "k-flow").complete(CONFIG, 10, "internal")
    return answer.outcome


def test_standard_without_tls_settings_changes_nothing() -> None:
    assert gateway_verify({}) is True
    assert gateway_verify({"FLOW_LLM_GATEWAY_URL": "http://gateway:4000/v1"}) is True


def test_https_gateway_is_verified_against_the_named_ca(tmp_path: Path) -> None:
    pki = Pki(tmp_path)

    async def go() -> tuple[Outcome, Outcome]:
        server, port, _ = await _gateway_server(pki, require_client=False)
        async with server:
            trusted = await _call(_env(port, FLOW_LLM_GATEWAY_CA_FILE=str(pki.ca_file)))
            other = Pki(tmp_path, "other-ca")
            foreign = await _call(_env(port, FLOW_LLM_GATEWAY_CA_FILE=str(other.ca_file)))
        return trusted, foreign

    trusted, foreign = asyncio.run(go())
    assert trusted is Outcome.OK
    # A gateway whose certificate the named CA did not sign is never sent to.
    assert foreign is Outcome.NOT_SENT


def test_a_gateway_that_asks_for_mutual_tls_gets_the_client_certificate(tmp_path: Path) -> None:
    pki = Pki(tmp_path)
    cert, key = pki.leaf("flow-worker", server=False)

    async def go() -> tuple[Outcome, Outcome, list[dict[str, object]]]:
        server, port, peers = await _gateway_server(pki, require_client=True)
        async with server:
            with_cert = await _call(
                _env(
                    port,
                    FLOW_LLM_GATEWAY_CA_FILE=str(pki.ca_file),
                    FLOW_LLM_GATEWAY_CLIENT_CERT=str(cert),
                    FLOW_LLM_GATEWAY_CLIENT_KEY=str(key),
                )
            )
            without = await _call(_env(port, FLOW_LLM_GATEWAY_CA_FILE=str(pki.ca_file)))
        return with_cert, without, peers

    with_cert, without, peers = asyncio.run(go())
    assert with_cert is Outcome.OK
    assert without is not Outcome.OK
    [peer] = peers
    assert peer["subject"] == ((("commonName", "flow-worker"),),)


def test_kritis_reaches_the_gateway_with_tls_1_3_only(tmp_path: Path) -> None:
    pki = Pki(tmp_path)
    ca = str(pki.ca_file)
    ctx = gateway_verify(_env(1, FLOW_LLM_GATEWAY_CA_FILE=ca, FLOW_SECURITY_PROFILE="kritis"))
    assert isinstance(ctx, ssl.SSLContext)
    assert ctx.minimum_version is ssl.TLSVersion.TLSv1_3
    standard = gateway_verify(_env(1, FLOW_LLM_GATEWAY_CA_FILE=ca))
    assert isinstance(standard, ssl.SSLContext)
    assert standard.minimum_version is ssl.TLSVersion.TLSv1_2

    async def go() -> Outcome:
        server, port, _ = await _gateway_server(
            pki, require_client=False, maximum=ssl.TLSVersion.TLSv1_2
        )
        async with server:
            return await _call(
                _env(port, FLOW_LLM_GATEWAY_CA_FILE=ca, FLOW_SECURITY_PROFILE="kritis")
            )

    assert asyncio.run(go()) is Outcome.NOT_SENT


@pytest.mark.parametrize(
    ("settings", "named"),
    [
        (
            {"FLOW_LLM_GATEWAY_URL": "http://gateway:4000/v1", "FLOW_LLM_GATEWAY_CA_FILE": "x"},
            "FLOW_LLM_GATEWAY_CA_FILE",
        ),
        (
            {"FLOW_LLM_GATEWAY_URL": "https://gateway/v1", "FLOW_LLM_GATEWAY_CLIENT_CERT": "c"},
            "FLOW_LLM_GATEWAY_CLIENT_KEY",
        ),
        (
            {"FLOW_LLM_GATEWAY_URL": "https://gateway/v1", "FLOW_LLM_GATEWAY_CLIENT_KEY": "k"},
            "FLOW_LLM_GATEWAY_CLIENT_CERT",
        ),
        (
            {"FLOW_LLM_GATEWAY_URL": "https://gateway/v1", "FLOW_LLM_GATEWAY_CA_FILE": "/no/ca"},
            "FLOW_LLM_GATEWAY_CA_FILE",
        ),
        (
            {
                "FLOW_LLM_GATEWAY_URL": "https://gateway/v1",
                "FLOW_LLM_GATEWAY_CLIENT_CERT": "/no/cert.pem",
                "FLOW_LLM_GATEWAY_CLIENT_KEY": "/no/cert.key",
            },
            "FLOW_LLM_GATEWAY_CLIENT_CERT",
        ),
    ],
)
def test_a_wrong_setting_refuses_the_start_and_names_it(
    settings: dict[str, str], named: str
) -> None:
    with pytest.raises(GatewayTlsError, match=named):
        gateway_verify(settings)


def test_the_error_never_shows_the_content_of_a_file(tmp_path: Path) -> None:
    not_a_ca = tmp_path / "ca.pem"
    not_a_ca.write_text("secret-looking-content")
    with pytest.raises(GatewayTlsError) as exc:
        gateway_verify(_env(1, FLOW_LLM_GATEWAY_CA_FILE=str(not_a_ca)))
    assert "secret-looking-content" not in str(exc.value)
