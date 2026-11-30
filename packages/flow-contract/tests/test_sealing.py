"""Secret hand-over to a provider (SE-93, P-41, B-19; ADR 0053): the request is
signed with the key of the provider certificate, the answer is sealed to an
ephemeral key of the provider, so the relay (flow-ingress) never sees a value."""

from __future__ import annotations

import base64
import datetime as dt
import secrets
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from tls_support import Pki

from papaia_flow_contract import sealing as sl


def _issued(pki: Pki, name: str) -> tuple[ec.EllipticCurvePrivateKey, str]:
    files = pki.provider(name)
    key = serialization.load_pem_private_key(files.key.read_bytes(), None)
    assert isinstance(key, ec.EllipticCurvePrivateKey)
    return key, files.cert.read_text()


def _issuers(pki: Pki) -> list[x509.Certificate]:
    return x509.load_pem_x509_certificates(pki.ca_file("provider").read_bytes())


def _now() -> dt.datetime:
    """The time of the check: the issued certificates start five minutes
    before their issue, so a time taken at import fails a test that runs
    later than that on a busy runner."""
    return dt.datetime.now(dt.UTC)


def test_round_trip_only_for_the_holder_of_the_ephemeral_key(tmp_path: Path) -> None:
    pki = Pki.create(tmp_path)
    key, pem = _issued(pki, "sqlx")
    ref = sl.new_reference()
    private, request = sl.redemption_request(ref, key)
    provider, cert = sl.provider_of(pem, _issuers(pki), _now())
    assert provider == "sqlx"
    reference, public = sl.verify_request(request, cert)
    assert reference == ref
    sealed = sl.seal({"password": "s3cr3t"}, public, ref, provider)
    assert "s3cr3t" not in str(sealed)
    assert sl.open_sealed(sealed, private, ref, "sqlx") == {"password": "s3cr3t"}
    # Another key, another reference or another provider does not open it.
    other, _ = sl.redemption_request(ref, key)
    for args in ((other, ref, "sqlx"), (private, sl.new_reference(), "sqlx"), (private, ref, "x")):
        with pytest.raises(sl.SealingError):
            sl.open_sealed(sealed, *args)


def test_the_relay_cannot_swap_the_recipient_key(tmp_path: Path) -> None:
    pki = Pki.create(tmp_path)
    key, pem = _issued(pki, "sqlx")
    ref = sl.new_reference()
    _, request = sl.redemption_request(ref, key)
    _, cert = sl.provider_of(pem, _issuers(pki), _now())
    mallory = base64.b64encode(secrets.token_bytes(32)).decode()
    for changed in (
        {**request, "public_key": mallory},
        {**request, "reference": sl.new_reference()},
        {**request, "signature": base64.b64encode(b"x" * 64).decode()},
    ):
        with pytest.raises(sl.SealingError):
            sl.verify_request(changed, cert)
    # A request signed by another provider's key does not verify either.
    _, foreign = sl.redemption_request(ref, _issued(pki, "other")[0])
    with pytest.raises(sl.SealingError):
        sl.verify_request(foreign, cert)


@pytest.mark.parametrize(
    "body",
    [None, [], {}, {"reference": "short", "public_key": "", "signature": ""}],
)
def test_malformed_requests_are_refused(tmp_path: Path, body: object) -> None:
    pki = Pki.create(tmp_path)
    _, cert = sl.provider_of(_issued(pki, "sqlx")[1], _issuers(pki), _now())
    with pytest.raises(sl.SealingError):
        sl.verify_request(body, cert)


def test_only_provider_certificates_of_the_flow_ca_in_their_validity(tmp_path: Path) -> None:
    pki = Pki.create(tmp_path)
    foreign = Pki.create(tmp_path / "foreign")
    with pytest.raises(sl.SealingError, match="issuer"):
        sl.provider_of(_issued(foreign, "sqlx")[1], _issuers(pki), _now())
    worker = pki.worker("default", "w1").cert.read_text()
    with pytest.raises(sl.SealingError):
        sl.provider_of(worker, _issuers(pki), _now())
    with pytest.raises(sl.SealingError, match="validity"):
        sl.provider_of(_issued(pki, "sqlx")[1], _issuers(pki), _now() + dt.timedelta(days=400))
    with pytest.raises(sl.SealingError):
        sl.provider_of("not a certificate", _issuers(pki), _now())


def test_reference_hash_is_stable_and_references_are_long() -> None:
    ref = sl.new_reference()
    assert sl.REFERENCE.match(ref)
    assert sl.reference_hash(ref) == sl.reference_hash(ref)
    assert len(sl.reference_hash(ref)) == 32  # noqa: PLR2004
    with pytest.raises(sl.SealingError):
        sl.seal({"a": "b"}, b"short", ref, "p")
