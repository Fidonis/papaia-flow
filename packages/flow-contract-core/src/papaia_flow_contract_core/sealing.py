"""Hand-over of connection secrets to a provider (SE-93, P-41, AR-57, OP-85; ADR 0053).

The worker passes a one-time reference only. The provider redeems it at
flow-ingress over its own mTLS channel; flow-ingress relays the request to
flow-control. Neither the worker nor flow-ingress ever sees a value:

* the provider creates an ephemeral X25519 key per redemption and signs
  ``(reference, public key)`` with the key of its provider certificate
  (ECDSA P-256), so a relay cannot swap the recipient key;
* flow-control checks the certificate itself (issued by the provider CA,
  in its validity, the provider named in its only DNS name), verifies the
  signature and seals the values to the ephemeral key: X25519, HKDF-SHA256
  bound to reference and provider, AES-256-GCM.

A trigger provider with a standing connection (SE-93, ADR 0089) names its
lease instead of a reference it was given: ``lease.<epoch>.<unix time>.<subscription>``,
signed the same way. flow-control answers it only for the provider that
holds the lease of that subscription at that epoch, within 30 s of the time.

Everything here is pure computation; the one-time use, the 30 s window
(P-41) and the binding to execution and connection are kept by flow-control.
"""

from __future__ import annotations

import base64
import binascii
import datetime as dt
import hashlib
import json
import os
import re
import secrets
from collections.abc import Mapping, Sequence
from typing import Any

from cryptography import x509
from cryptography.exceptions import InvalidSignature, InvalidTag
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from papaia_flow_contract_core.pki import DOMAIN

CONTEXT = b"papaia-flow/secret-redemption/v1"
REFERENCE_TTL_S = 30  # P-41
REFERENCE = re.compile(r"^[A-Za-z0-9_-]{43}$")  # 32 random bytes, URL-safe base64
LEASE_REFERENCE = re.compile(r"^lease\.(\d{1,19})\.(\d{1,12})\.([A-Za-z0-9._:-]{1,128})$")
# Key of a provider certificate (``pki`` issues ECDSA P-256 keys).
CertificateKey = ec.EllipticCurvePrivateKey
KEY_BYTES = 32
NONCE_BYTES = 12
SEALED_MAX_BYTES = 64 * 1024


class SealingError(ValueError):
    """A request, certificate or sealed answer that does not hold."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def new_reference() -> str:
    return secrets.token_urlsafe(32)


def lease_reference(subscription: str, epoch: int, now: float) -> str:
    """The reference a trigger provider names for its leased subscription (ADR 0089)."""
    reference = f"lease.{int(epoch)}.{int(now)}.{subscription}"
    if not LEASE_REFERENCE.match(reference):
        raise SealingError("subscription id malformed")
    return reference


def parse_lease_reference(reference: str) -> tuple[str, int, int] | None:
    """(subscription, epoch, unix time) of a lease reference, else None."""
    match = LEASE_REFERENCE.match(reference)
    if match is None:
        return None
    return match.group(3), int(match.group(1)), int(match.group(2))


def reference_hash(reference: str) -> bytes:
    return hashlib.sha256(reference.encode("ascii")).digest()


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def _unb64(value: Any, what: str) -> bytes:
    if not isinstance(value, str):
        raise SealingError(f"{what} missing")
    try:
        return base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError):
        raise SealingError(f"{what} is not base64") from None


def _request_message(reference: str, public_key: bytes) -> bytes:
    return CONTEXT + b"\x00request\x00" + reference.encode("ascii") + b"\x00" + public_key


def redemption_request(
    reference: str, certificate_key: CertificateKey
) -> tuple[X25519PrivateKey, dict[str, str]]:
    """Provider side: an ephemeral key and the signed request body."""
    private = X25519PrivateKey.generate()
    public = private.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    signature = certificate_key.sign(_request_message(reference, public), ec.ECDSA(hashes.SHA256()))
    return private, {
        "reference": reference,
        "public_key": _b64(public),
        "signature": _b64(signature),
    }


def provider_of(
    certificate_pem: str | bytes, issuers: Sequence[x509.Certificate], now: dt.datetime
) -> tuple[str, x509.Certificate]:
    """The provider a certificate names, checked by flow-control itself: it does
    not take the identity the relay reports."""
    data = certificate_pem.encode() if isinstance(certificate_pem, str) else certificate_pem
    try:
        cert = x509.load_pem_x509_certificate(data)
    except ValueError:
        raise SealingError("certificate is not PEM") from None
    if not any(_issued_by(cert, issuer) for issuer in issuers):
        raise SealingError("certificate has another issuer")
    if not cert.not_valid_before_utc <= now < cert.not_valid_after_utc:
        raise SealingError("certificate outside its validity")
    try:
        names = cert.extensions.get_extension_for_class(
            x509.SubjectAlternativeName
        ).value.get_values_for_type(x509.DNSName)
    except x509.ExtensionNotFound:
        names = []
    suffix = ".provider." + DOMAIN
    if len(names) != 1 or not names[0].endswith(suffix) or "." in names[0][: -len(suffix)]:
        raise SealingError("certificate names no provider")
    return names[0][: -len(suffix)].replace("-", "_"), cert


def _issued_by(cert: x509.Certificate, issuer: x509.Certificate) -> bool:
    try:
        cert.verify_directly_issued_by(issuer)
    except (ValueError, TypeError, InvalidSignature):
        return False
    return True


def verify_request(body: Any, cert: x509.Certificate) -> tuple[str, bytes]:
    """Reference and recipient key of a request signed with the certificate's key."""
    if not isinstance(body, dict):
        raise SealingError("request must be an object")
    reference = body.get("reference")
    if not isinstance(reference, str) or not (
        REFERENCE.match(reference) or LEASE_REFERENCE.match(reference)
    ):
        raise SealingError("reference malformed")
    public = _unb64(body.get("public_key"), "public_key")
    if len(public) != KEY_BYTES:
        raise SealingError("public_key must have 32 bytes")
    signature = _unb64(body.get("signature"), "signature")
    key = cert.public_key()
    if not isinstance(key, ec.EllipticCurvePublicKey):
        raise SealingError("certificate key is not an EC key")
    try:
        key.verify(signature, _request_message(reference, public), ec.ECDSA(hashes.SHA256()))
    except InvalidSignature:
        raise SealingError("signature does not verify") from None
    return reference, public


def _aead(
    shared: bytes, ephemeral: bytes, recipient: bytes, reference: str, provider: str
) -> tuple[AESGCM, bytes]:
    bound = reference_hash(reference) + b"\x00" + provider.encode()
    key = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=reference_hash(reference),
        info=CONTEXT + b"\x00seal\x00" + provider.encode() + b"\x00" + ephemeral + recipient,
    ).derive(shared)
    return AESGCM(key), CONTEXT + b"\x00aad\x00" + bound


def seal(
    values: Mapping[str, str], recipient: bytes, reference: str, provider: str
) -> dict[str, str]:
    """flow-control side: the values sealed to the provider's ephemeral key."""
    if len(recipient) != KEY_BYTES:
        raise SealingError("recipient key must have 32 bytes")
    ephemeral = X25519PrivateKey.generate()
    ephemeral_public = ephemeral.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    shared = ephemeral.exchange(X25519PublicKey.from_public_bytes(recipient))
    aead, aad = _aead(shared, ephemeral_public, recipient, reference, provider)
    nonce = os.urandom(NONCE_BYTES)
    plain = json.dumps(dict(values), sort_keys=True).encode()
    return {
        "enc": _b64(ephemeral_public),
        "nonce": _b64(nonce),
        "ciphertext": _b64(aead.encrypt(nonce, plain, aad)),
    }


def load_certificate_key(pem: bytes) -> CertificateKey:
    """The private key of a provider certificate from its PEM file."""
    key = serialization.load_pem_private_key(pem, None)
    if not isinstance(key, ec.EllipticCurvePrivateKey):
        raise SealingError("certificate key is not an EC key")
    return key


def open_sealed(
    sealed: Any, private: X25519PrivateKey, reference: str, provider: str
) -> dict[str, str]:
    """Provider side: the values, only with the ephemeral key of this request."""
    if not isinstance(sealed, dict):
        raise SealingError("sealed answer must be an object")
    ephemeral = _unb64(sealed.get("enc"), "enc")
    nonce = _unb64(sealed.get("nonce"), "nonce")
    ciphertext = _unb64(sealed.get("ciphertext"), "ciphertext")
    if len(ephemeral) != KEY_BYTES or len(nonce) != NONCE_BYTES:
        raise SealingError("sealed answer malformed")
    if len(ciphertext) > SEALED_MAX_BYTES:
        raise SealingError("sealed answer too large")
    recipient = private.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    shared = private.exchange(X25519PublicKey.from_public_bytes(ephemeral))
    aead, aad = _aead(shared, ephemeral, recipient, reference, provider)
    try:
        plain = aead.decrypt(nonce, ciphertext, aad)
    except InvalidTag:
        raise SealingError("sealed answer does not open") from None
    values = json.loads(plain)
    if not isinstance(values, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in values.items()
    ):
        raise SealingError("sealed answer holds no values")
    return values
