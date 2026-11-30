"""The registered publisher of a provider image and the check of an image
signature against it (SE-96 a, OP-102, T-70; ADR 0100).

A publisher is the image repository a provider comes from and the public
keys that sign its images. It is part of the registration, so it is approved
by a second person like the manifest. A maintenance change (a new image
digest, nothing else changed) is then accepted by one administrator only if
the new image is signed by that publisher.

The signature is the one the template's signing step writes with
``cosign sign --key``: a "simple signing" payload that names the image
repository and the manifest digest of the image, and a signature over the
exact payload bytes. ``cosign download signature <image>@<digest>`` prints
both (``Payload`` and ``Base64Signature``). Accepted keys are ECDSA P-256
(signature over SHA-256, the default of ``cosign generate-key-pair``) and
Ed25519, as PEM ``PUBLIC KEY`` blocks.

Every check fails closed: a payload that is not exactly what is expected, a
key of another type, a signature by a key that is not registered, another
repository or another digest is refused.
"""

from __future__ import annotations

import base64
import binascii
import json
import re
from dataclasses import dataclass
from typing import Any

from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

__all__ = [
    "IMAGE_DIGEST",
    "SIGNATURE_TYPE",
    "Publisher",
    "PublisherError",
    "SignatureRefusedError",
    "verify_image_signature",
]

SIGNATURE_TYPE = "cosign container image signature"
IMAGE_DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
# A repository without tag or digest: registry host (with port) and path.
REPOSITORY = re.compile(
    r"^[a-z0-9]([a-z0-9.-]*[a-z0-9])?(:[0-9]{1,5})?(/[a-z0-9]+([._-][a-z0-9]+)*)+$"
)
REPOSITORY_MAX = 255
KEYS_MAX = 5
KEY_PEM_MAX = 4096
PAYLOAD_MAX_BYTES = 16 * 1024
SIGNATURE_MAX_BYTES = 1024


class PublisherError(ValueError):
    """A publisher that cannot be registered."""


class SignatureRefusedError(ValueError):
    """A signature that does not prove the image comes from the publisher.

    ``reason`` is one of ``malformed`` (not base64, too large, not the
    payload format), ``bad_signature`` (no registered key verifies it),
    ``wrong_image`` (another repository) and ``wrong_digest`` (another
    image)."""

    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason


PublicKey = ec.EllipticCurvePublicKey | Ed25519PublicKey


def _load_key(pem: object) -> PublicKey:
    if not isinstance(pem, str) or len(pem) > KEY_PEM_MAX:
        raise PublisherError("a publisher key is a PEM PUBLIC KEY block of at most 4096 bytes")
    try:
        key = serialization.load_pem_public_key(pem.encode("ascii"))
    except (ValueError, UnicodeEncodeError, UnsupportedAlgorithm) as exc:
        raise PublisherError("a publisher key is not a PEM PUBLIC KEY block") from exc
    if isinstance(key, Ed25519PublicKey):
        return key
    if isinstance(key, ec.EllipticCurvePublicKey) and isinstance(key.curve, ec.SECP256R1):
        return key
    raise PublisherError("a publisher key must be ECDSA P-256 or Ed25519")


@dataclass(frozen=True)
class Publisher:
    """Image repository and signing keys of a provider's publisher."""

    image: str
    keys: tuple[str, ...]

    def __post_init__(self) -> None:
        image: object = self.image  # checked: a parsed request may hold anything
        if not isinstance(image, str) or len(image) > REPOSITORY_MAX or not REPOSITORY.match(image):
            raise PublisherError(
                "publisher image must be a repository without tag or digest,"
                " for example registry.example/acme/meter-provider"
            )
        if not 1 <= len(self.keys) <= KEYS_MAX:
            raise PublisherError(f"a publisher has 1 to {KEYS_MAX} keys")
        for pem in self.keys:
            _load_key(pem)

    @classmethod
    def parse(cls, value: Any) -> Publisher:
        if not isinstance(value, dict) or set(value) != {"image", "keys"}:
            raise PublisherError("publisher is an object with image and keys")
        keys = value["keys"]
        if not isinstance(keys, list) or not all(isinstance(k, str) for k in keys):
            raise PublisherError("publisher keys are a list of PEM blocks")
        return cls(image=value["image"], keys=tuple(keys))

    def to_json(self) -> dict[str, Any]:
        return {"image": self.image, "keys": list(self.keys)}


def _b64(value: object, limit: int) -> bytes:
    if not isinstance(value, str) or len(value) > 2 * limit:
        raise SignatureRefusedError("malformed", "not a base64 string")
    try:
        raw = base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise SignatureRefusedError("malformed", "not base64") from exc
    if not raw or len(raw) > limit:
        raise SignatureRefusedError("malformed", "empty or too large")
    return raw


def _verifies(key: PublicKey, signature: bytes, payload: bytes) -> bool:
    try:
        if isinstance(key, Ed25519PublicKey):
            key.verify(signature, payload)
        else:
            key.verify(signature, payload, ec.ECDSA(hashes.SHA256()))
    except InvalidSignature:
        return False
    return True


def verify_image_signature(
    publisher: Publisher, image_digest: object, payload_b64: object, signature_b64: object
) -> None:
    """Raise :class:`SignatureRefusedError` unless a key of ``publisher``
    signed ``payload`` and the payload names the publisher's repository and
    ``image_digest``."""
    if not isinstance(image_digest, str) or not IMAGE_DIGEST.match(image_digest):
        raise SignatureRefusedError("malformed", "image digest must be sha256:<64 hex>")
    payload = _b64(payload_b64, PAYLOAD_MAX_BYTES)
    signature = _b64(signature_b64, SIGNATURE_MAX_BYTES)
    # The signature is checked over the exact bytes before anything in them
    # is believed.
    if not any(_verifies(_load_key(pem), signature, payload) for pem in publisher.keys):
        raise SignatureRefusedError("bad_signature", "no key of the publisher verifies it")
    try:
        body = json.loads(payload)
        critical = body["critical"]
        kind = critical["type"]
        reference = critical["identity"]["docker-reference"]
        digest = critical["image"]["docker-manifest-digest"]
    except (ValueError, KeyError, TypeError) as exc:
        raise SignatureRefusedError("malformed", "not a simple signing payload") from exc
    if kind != SIGNATURE_TYPE:
        raise SignatureRefusedError("malformed", f"payload type {kind!r}")
    if reference != publisher.image:
        raise SignatureRefusedError("wrong_image", f"signed for {reference!r}")
    if digest != image_digest:
        raise SignatureRefusedError("wrong_digest", f"signed for {digest!r}")
