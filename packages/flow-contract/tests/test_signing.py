"""Signed delivery after the Standard Webhooks profile (SE-91 (c), P-17, P-28, T-39)."""

from __future__ import annotations

import base64
import hashlib
import hmac

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from papaia_flow_contract import signing as sg

BODY = b'{"events": []}'
SECRET = b"s" * 32
NOW = 1_800_000_000.0


def _keys(**kw: object) -> sg.SigningKeys:
    return sg.SigningKeys(**kw)  # type: ignore[arg-type]


def test_symmetric_round_trip() -> None:
    headers = sg.sign(BODY, msg_id="m-1", timestamp=NOW, secret=SECRET)
    assert headers["webhook-id"] == "m-1"
    assert headers["webhook-timestamp"] == str(int(NOW))
    assert headers["webhook-signature"].startswith("v1,")
    assert sg.verify(headers, BODY, _keys(secrets=(SECRET,)), now=NOW) == "m-1"


def test_asymmetric_round_trip_and_key_rotation() -> None:
    old, new = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
    headers = sg.sign(BODY, msg_id="m-2", timestamp=NOW, private_key=new)
    assert headers["webhook-signature"].startswith("v1a,")
    keys = _keys(public_keys=(sg.public_key_text(old), sg.public_key_text(new)))
    assert sg.verify(headers, BODY, keys, now=NOW) == "m-2"


def test_one_of_several_signatures_suffices() -> None:
    key = Ed25519PrivateKey.generate()
    a = sg.sign(BODY, msg_id="m", timestamp=NOW, private_key=key)
    b = sg.sign(BODY, msg_id="m", timestamp=NOW, secret=SECRET)
    headers = {**a, "webhook-signature": f"{b['webhook-signature']} {a['webhook-signature']}"}
    assert sg.verify(headers, BODY, _keys(public_keys=(sg.public_key_text(key),)), now=NOW)


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        (lambda h, b: (h, b + b" "), "signature"),
        (lambda h, b: ({**h, "webhook-id": "other"}, b), "signature"),
        (lambda h, b: ({**h, "webhook-timestamp": str(int(NOW) - 301)}, b), "timestamp"),
        (lambda h, b: ({**h, "webhook-timestamp": str(int(NOW) + 301)}, b), "timestamp"),
        (lambda h, b: ({**h, "webhook-timestamp": "x"}, b), "timestamp"),
        (lambda h, b: ({k: v for k, v in h.items() if k != "webhook-id"}, b), "missing"),
        (lambda h, b: ({**h, "webhook-signature": "v1,!!"}, b), "signature"),
        (lambda h, b: ({**h, "webhook-signature": "v9,abc"}, b), "signature"),
    ],
)
def test_rejections(change: object, reason: str) -> None:
    headers = sg.sign(BODY, msg_id="m", timestamp=NOW, secret=SECRET)
    h, b = change(headers, BODY)  # type: ignore[operator]
    with pytest.raises(sg.SignatureError) as caught:
        sg.verify(h, b, _keys(secrets=(SECRET,)), now=NOW)
    assert caught.value.reason == reason


def test_external_accepts_only_asymmetric() -> None:
    headers = sg.sign(BODY, msg_id="m", timestamp=NOW, secret=SECRET)
    keys = _keys(secrets=(SECRET,), asymmetric_only=True)
    with pytest.raises(sg.SignatureError, match="asymmetric"):
        sg.verify(headers, BODY, keys, now=NOW)


def test_short_secret_is_refused() -> None:
    with pytest.raises(ValueError, match="32"):
        sg.sign(BODY, msg_id="m", timestamp=NOW, secret=b"short")
    with pytest.raises(ValueError, match="32"):
        sg.SigningKeys(secrets=(b"short",))


def test_signing_needs_exactly_one_key() -> None:
    with pytest.raises(ValueError):
        sg.sign(BODY, msg_id="m", timestamp=NOW)


def test_public_key_text_round_trip() -> None:
    key = Ed25519PrivateKey.generate()
    text = sg.public_key_text(key)
    assert len(base64.b64decode(text)) == 32  # noqa: PLR2004
    with pytest.raises(ValueError):
        sg.SigningKeys(public_keys=("not base64!",))


def test_replay_window() -> None:
    seen = sg.MemoryReplayStore()
    assert seen.first("p", "m", NOW) is True
    assert seen.first("p", "m", NOW + 10) is False
    assert seen.first("q", "m", NOW + 10) is True  # per provider
    assert seen.first("p", "m", NOW + sg.REPLAY_S + 1) is True


def test_a_bound_signature_holds_for_its_target_only() -> None:
    """The receiver of add-on links binds what a delivery was signed for
    (ADR 0115): the content is ``<id>.<timestamp>.<bound>``, a line feed and
    the body."""
    headers = sg.sign(BODY, msg_id="m-1", timestamp=NOW, secret=SECRET, bound="archive/doc.added")
    keys = _keys(secrets=(SECRET,))
    assert sg.verify(headers, BODY, keys, now=NOW, bound="archive/doc.added") == "m-1"
    mac = hmac.new(SECRET, f"m-1.{int(NOW)}.archive/doc.added\n".encode() + BODY, hashlib.sha256)
    assert headers["webhook-signature"] == "v1," + base64.b64encode(mac.digest()).decode()
    for other in ("archive/doc.changed", "crm/doc.added", "", None):
        with pytest.raises(sg.SignatureError):
            sg.verify(headers, BODY, keys, now=NOW, bound=other)
    # A name can end where the body begins: the line feed keeps them apart.
    moved = sg.sign(b".x" + BODY, msg_id="m-1", timestamp=NOW, secret=SECRET, bound="a/b")
    with pytest.raises(sg.SignatureError):
        sg.verify(moved, BODY, keys, now=NOW, bound="a/b.x")
    plain = sg.sign(BODY, msg_id="m-1", timestamp=NOW, secret=SECRET)
    with pytest.raises(sg.SignatureError):
        sg.verify(plain, BODY, keys, now=NOW, bound="archive/doc.added")
    with pytest.raises(ValueError, match="bound"):
        sg.sign(BODY, msg_id="m-1", timestamp=NOW, secret=SECRET, bound="a\nb")
