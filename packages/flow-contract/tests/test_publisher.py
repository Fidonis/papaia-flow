"""SE-96 a, T-70: an image signature is checked against the registered
publisher; everything that is not exactly right is refused (ADR 0100)."""

from __future__ import annotations

import base64
import json
from typing import Any

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, rsa
from publisher_support import DIGEST, IMAGE, OTHER_DIGEST, PrivateKey, payload, pem, sign

from papaia_flow_contract.publisher import (
    SIGNATURE_TYPE,
    Publisher,
    PublisherError,
    SignatureRefusedError,
    verify_image_signature,
)


@pytest.fixture(scope="module")
def ec_key() -> ec.EllipticCurvePrivateKey:
    return ec.generate_private_key(ec.SECP256R1())


@pytest.mark.parametrize("kind", ["ecdsa", "ed25519"])
def test_a_signature_of_the_publisher_is_accepted(kind: str) -> None:
    key: PrivateKey = (
        ec.generate_private_key(ec.SECP256R1())
        if kind == "ecdsa"
        else ed25519.Ed25519PrivateKey.generate()
    )
    publisher = Publisher(IMAGE, (pem(key),))
    verify_image_signature(publisher, DIGEST, *sign(key, payload()))


def test_any_registered_key_may_sign(ec_key: ec.EllipticCurvePrivateKey) -> None:
    rotated = ec.generate_private_key(ec.SECP256R1())
    publisher = Publisher(IMAGE, (pem(rotated), pem(ec_key)))
    verify_image_signature(publisher, DIGEST, *sign(ec_key, payload()))


def refusal(publisher: Publisher, digest: str, signed: tuple[Any, Any]) -> str:
    with pytest.raises(SignatureRefusedError) as info:
        verify_image_signature(publisher, digest, *signed)
    return info.value.reason


def test_a_key_that_is_not_registered_is_refused(ec_key: ec.EllipticCurvePrivateKey) -> None:
    stranger = ec.generate_private_key(ec.SECP256R1())
    publisher = Publisher(IMAGE, (pem(ec_key),))
    assert refusal(publisher, DIGEST, sign(stranger, payload())) == "bad_signature"


def test_a_changed_payload_is_refused(ec_key: ec.EllipticCurvePrivateKey) -> None:
    publisher = Publisher(IMAGE, (pem(ec_key),))
    _, sig = sign(ec_key, payload())
    forged = base64.b64encode(payload(digest=OTHER_DIGEST)).decode()
    assert refusal(publisher, OTHER_DIGEST, (forged, sig)) == "bad_signature"


def test_another_image_or_repository_is_refused(ec_key: ec.EllipticCurvePrivateKey) -> None:
    publisher = Publisher(IMAGE, (pem(ec_key),))
    # A valid signature of the publisher for another image of theirs.
    assert refusal(publisher, DIGEST, sign(ec_key, payload(digest=OTHER_DIGEST))) == (
        "wrong_digest"
    )
    assert refusal(publisher, DIGEST, sign(ec_key, payload(image=IMAGE + "-b"))) == "wrong_image"


@pytest.mark.parametrize(
    "data",
    [
        b"not json",
        b"{}",
        json.dumps({"critical": {"type": SIGNATURE_TYPE}}).encode(),
        payload(kind="something else"),
    ],
)
def test_a_payload_of_another_format_is_refused(
    ec_key: ec.EllipticCurvePrivateKey, data: bytes
) -> None:
    publisher = Publisher(IMAGE, (pem(ec_key),))
    assert refusal(publisher, DIGEST, sign(ec_key, data)) == "malformed"


@pytest.mark.parametrize(
    ("digest", "signed"),
    [
        ("sha256:short", ("e30=", "AA==")),
        ("latest", ("e30=", "AA==")),
        (DIGEST, ("not base64!", "AA==")),
        (DIGEST, ("e30=", "")),
        (DIGEST, (None, "AA==")),
        (DIGEST, ("A" * 40000, "AA==")),
    ],
)
def test_malformed_input_is_refused(
    ec_key: ec.EllipticCurvePrivateKey, digest: str, signed: tuple[Any, Any]
) -> None:
    publisher = Publisher(IMAGE, (pem(ec_key),))
    assert refusal(publisher, digest, signed) == "malformed"


def test_publisher_keys_and_repository_are_checked(ec_key: ec.EllipticCurvePrivateKey) -> None:
    rsa_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    rsa_pem = (
        rsa_key.public_key()
        .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        .decode()
    )
    p384 = ec.generate_private_key(ec.SECP384R1())
    for keys in [(), (rsa_pem,), (pem(p384),), ("not a key",), (pem(ec_key),) * 6]:
        with pytest.raises(PublisherError):
            Publisher(IMAGE, keys)
    for image in [IMAGE + ":1.0", IMAGE + "@" + DIGEST, "meter-provider", "HTTP://x/y", ""]:
        with pytest.raises(PublisherError):
            Publisher(image, (pem(ec_key),))
    for value in [
        None,
        {"image": IMAGE},
        {"image": IMAGE, "keys": "x"},
        {"image": IMAGE, "keys": [pem(ec_key)], "extra": 1},
    ]:
        with pytest.raises(PublisherError):
            Publisher.parse(value)
    parsed = Publisher.parse({"image": "localhost:5000/acme/p", "keys": [pem(ec_key)]})
    assert Publisher.parse(parsed.to_json()) == parsed
