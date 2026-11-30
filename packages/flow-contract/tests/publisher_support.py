"""Image signatures as the template's signing step writes them (ADR 0100)."""

from __future__ import annotations

import base64
import json

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519

from papaia_flow_contract.publisher import SIGNATURE_TYPE

IMAGE = "registry.example/acme/meter-provider"
DIGEST = "sha256:" + "a" * 64
OTHER_DIGEST = "sha256:" + "b" * 64

PrivateKey = ec.EllipticCurvePrivateKey | ed25519.Ed25519PrivateKey


def pem(key: PrivateKey) -> str:
    return (
        key.public_key()
        .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        .decode("ascii")
    )


def payload(image: str = IMAGE, digest: str = DIGEST, kind: str = SIGNATURE_TYPE) -> bytes:
    body = {
        "critical": {
            "identity": {"docker-reference": image},
            "image": {"docker-manifest-digest": digest},
            "type": kind,
        },
        "optional": None,
    }
    return json.dumps(body).encode("utf-8")


def sign(key: PrivateKey, data: bytes) -> tuple[str, str]:
    if isinstance(key, ed25519.Ed25519PrivateKey):
        sig = key.sign(data)
    else:
        sig = key.sign(data, ec.ECDSA(hashes.SHA256()))
    return base64.b64encode(data).decode(), base64.b64encode(sig).decode()
