"""Flow certificate authority (SE-91 (a), OP-114, P-35; ADR 0034).

Layout: a root that is kept offline signs three intermediates.

* ``provider``: issues provider certificates, DNS name
  ``<id>.provider.flow.internal`` (identity ``provider/<id>``); name
  constraint ``provider.flow.internal``.
* ``worker``: issues worker certificates, DNS name
  ``<id>.<pool>.worker.flow.internal`` (identity ``worker/<pool>/<id>``);
  name constraint ``worker.flow.internal``.
* ``service``: issues the server certificates of ``flow-control``,
  ``flow-ingress`` and ``flow-edge`` for their host names.

Every listener trusts exactly one intermediate for client certificates, so a
provider certificate is refused on the worker protocol and a worker
certificate at the provider endpoints (B-16, T-67). Leaf certificates live
90 days and are renewed after two thirds (P-35). Private keys go through a
:class:`KeyStore`, never into the database or a restore point.
"""

from __future__ import annotations

import datetime as dt
import ipaddress
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

DOMAIN = "flow.internal"
ROLES = ("provider", "worker", "service")
LEAF_DAYS = 90  # P-35
RENEW_FRACTION = 2 / 3  # P-35
INTERMEDIATE_DAYS = 3 * 365
ROOT_DAYS = 10 * 365
_LABEL = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")


def _label(text: str, what: str) -> str:
    if not _LABEL.match(text):
        raise ValueError(f"{what} {text!r} is not a DNS label (a-z, 0-9, -)")
    return text


def provider_dns(provider_id: str) -> str:
    """DNS name of a provider; ``_`` of a provider name becomes ``-`` (names have no ``-``)."""
    return f"{_label(provider_id.replace('_', '-'), 'provider id')}.provider.{DOMAIN}"


def worker_dns(pool: str, worker_id: str) -> str:
    return f"{_label(worker_id, 'worker id')}.{_label(pool, 'pool')}.worker.{DOMAIN}"


def service_dns(service_id: str) -> str:
    """Client name of a Flow service towards ``flow-control`` (``flow-api``, ADR 0044)."""
    return f"{_label(service_id, 'service id')}.service.{DOMAIN}"


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def _key() -> ec.EllipticCurvePrivateKey:
    return ec.generate_private_key(ec.SECP256R1())


def _pem_key(key: ec.EllipticCurvePrivateKey) -> bytes:
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )


@dataclass(frozen=True)
class Issued:
    """A certificate with its key, both PEM."""

    cert_pem: bytes
    key_pem: bytes

    @property
    def cert(self) -> x509.Certificate:
        return x509.load_pem_x509_certificate(self.cert_pem)

    @property
    def serial(self) -> int:
        return self.cert.serial_number


def needs_renewal(cert_pem: bytes, now: dt.datetime | None = None) -> bool:
    """True once two thirds of the lifetime have passed (P-35)."""
    cert = x509.load_pem_x509_certificate(cert_pem)
    start, end = cert.not_valid_before_utc, cert.not_valid_after_utc
    return (now or _now()) >= start + (end - start) * RENEW_FRACTION


class Authority:
    """One certificate authority: its certificate and private key."""

    def __init__(self, cert: x509.Certificate, key: ec.EllipticCurvePrivateKey) -> None:
        self.cert = cert
        self.key = key

    @property
    def cert_pem(self) -> bytes:
        return self.cert.public_bytes(serialization.Encoding.PEM)

    @property
    def key_pem(self) -> bytes:
        return _pem_key(self.key)

    @classmethod
    def load(cls, cert_pem: bytes, key_pem: bytes) -> Authority:
        key = serialization.load_pem_private_key(key_pem, None)
        if not isinstance(key, ec.EllipticCurvePrivateKey):
            raise ValueError("the CA key must be an EC key")
        return cls(x509.load_pem_x509_certificate(cert_pem), key)

    @classmethod
    def create_root(
        cls, name: str = "papaia Flow root", now: dt.datetime | None = None
    ) -> Authority:
        key = _key()
        subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
        start = now or _now()
        cert = (
            x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(subject)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(start - dt.timedelta(minutes=5))
            .not_valid_after(start + dt.timedelta(days=ROOT_DAYS))
            .add_extension(x509.BasicConstraints(ca=True, path_length=1), critical=True)
            .add_extension(_ca_usage(), critical=True)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), False)
            .sign(key, hashes.SHA256())
        )
        return cls(cert, key)

    def intermediate(self, role: str, now: dt.datetime | None = None) -> Authority:
        if role not in ROLES:
            raise ValueError(f"unknown role {role!r}")
        key = _key()
        start = now or _now()
        builder = (
            x509.CertificateBuilder()
            .subject_name(
                x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, f"papaia Flow {role}")])
            )
            .issuer_name(self.cert.subject)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(start - dt.timedelta(minutes=5))
            .not_valid_after(start + dt.timedelta(days=INTERMEDIATE_DAYS))
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .add_extension(_ca_usage(), critical=True)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), False)
            .add_extension(
                x509.AuthorityKeyIdentifier.from_issuer_public_key(self.key.public_key()), False
            )
        )
        if role != "service":
            builder = builder.add_extension(
                x509.NameConstraints(
                    permitted_subtrees=[x509.DNSName(f"{role}.{DOMAIN}")], excluded_subtrees=None
                ),
                critical=True,
            )
        return Authority(builder.sign(self.key, hashes.SHA256()), key)

    def _leaf(
        self,
        names: list[str],
        usage: list[x509.ObjectIdentifier],
        days: float,
        now: dt.datetime | None,
    ) -> Issued:
        key = _key()
        start = now or _now()
        alt: list[x509.GeneralName] = []
        for name in names:
            try:
                alt.append(x509.IPAddress(ipaddress.ip_address(name)))
            except ValueError:
                alt.append(x509.DNSName(name))
        cert = (
            x509.CertificateBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, names[0])]))
            .issuer_name(self.cert.subject)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(start - dt.timedelta(minutes=5))
            .not_valid_after(start + dt.timedelta(days=days))
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.SubjectAlternativeName(alt), critical=False)
            .add_extension(x509.ExtendedKeyUsage(usage), critical=False)
            .add_extension(
                x509.AuthorityKeyIdentifier.from_issuer_public_key(self.key.public_key()), False
            )
            .sign(self.key, hashes.SHA256())
        )
        return Issued(cert.public_bytes(serialization.Encoding.PEM), _pem_key(key))

    def issue_provider(
        self, provider_id: str, days: float = LEAF_DAYS, now: dt.datetime | None = None
    ) -> Issued:
        return self._leaf(
            [provider_dns(provider_id)],
            [ExtendedKeyUsageOID.CLIENT_AUTH, ExtendedKeyUsageOID.SERVER_AUTH],
            days,
            now,
        )

    def issue_worker(
        self, pool: str, worker_id: str, days: float = LEAF_DAYS, now: dt.datetime | None = None
    ) -> Issued:
        return self._leaf(
            [worker_dns(pool, worker_id)], [ExtendedKeyUsageOID.CLIENT_AUTH], days, now
        )

    def issue_service_client(
        self, service_id: str, days: float = LEAF_DAYS, now: dt.datetime | None = None
    ) -> Issued:
        """Client certificate of a Flow service (issued by the service CA, ADR 0044)."""
        return self._leaf([service_dns(service_id)], [ExtendedKeyUsageOID.CLIENT_AUTH], days, now)

    def issue_server(
        self, names: list[str], days: float = LEAF_DAYS, now: dt.datetime | None = None
    ) -> Issued:
        if not names:
            raise ValueError("a server certificate needs at least one name")
        return self._leaf(names, [ExtendedKeyUsageOID.SERVER_AUTH], days, now)

    def issue_unchecked(self, name: str, days: float = LEAF_DAYS) -> Issued:
        """Leaf for any DNS name (tests of the name constraint only)."""
        return self._leaf([name], [ExtendedKeyUsageOID.CLIENT_AUTH], days, None)


def _name(common_name: str) -> x509.Name:
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)])


def _ca_usage() -> x509.KeyUsage:
    return x509.KeyUsage(
        digital_signature=False,
        content_commitment=False,
        key_encipherment=False,
        data_encipherment=False,
        key_agreement=False,
        key_cert_sign=True,
        crl_sign=True,
        encipher_only=False,
        decipher_only=False,
    )


class KeyStore(Protocol):
    """Where private keys live (``KeyProvider``); never the database."""

    def put(self, name: str, pem: bytes) -> None: ...

    def get(self, name: str) -> bytes: ...


class DirectoryKeyStore:
    """Keys as files with mode 0600 in a directory outside every backup."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory

    def put(self, name: str, pem: bytes) -> None:
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        path = self.directory / _label(name, "key name")
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(pem)

    def get(self, name: str) -> bytes:
        return (self.directory / _label(name, "key name")).read_bytes()


def write_revocations(path: Path, serials: set[int]) -> None:
    """Revocation list as the listeners read it: one hexadecimal serial per line.

    Written atomically, so a listener never reads half a list. The listeners
    keep their last copy, so a revocation holds while ``flow-control`` is
    unreachable (B-16).
    """
    tmp = path.with_suffix(".tmp")
    tmp.write_text("".join(f"{s:X}\n" for s in sorted(serials)), "ascii")
    os.replace(tmp, path)
