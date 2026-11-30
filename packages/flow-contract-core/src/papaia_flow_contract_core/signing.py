"""Signed delivery after the Standard Webhooks profile (SE-91 (c), P-17, P-28).

A provider signs every request with a body that it sends to Flow. Headers:

* ``webhook-id``: unique id of the message; a repeated id within
  :data:`REPLAY_S` is a replay (P-28, T-39);
* ``webhook-timestamp``: Unix seconds; outside :data:`WINDOW_S` the message
  is rejected (P-17);
* ``webhook-signature``: space-separated list of ``<version>,<base64>``
  over ``<id>.<timestamp>.<body>``; ``v1`` is HMAC-SHA256 with a shared
  secret of at least 32 bytes, ``v1a`` is ed25519. One valid signature
  suffices, so keys can be rotated.

Providers of trust level ``external`` sign only asymmetrically (``v1a``);
their symmetric signatures are not even tried.

A receiver that serves several targets with one secret binds the target into
the signature (``bound``, used by the receiver of add-on links, ADR 0115):
the signed content is then ``<id>.<timestamp>.<bound>``, one line feed and
the body, so a delivery signed for one target is good for no other.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import secrets
import time
from collections.abc import Callable, Generator, Mapping
from dataclasses import dataclass

import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

WINDOW_S = 300  # P-17
REPLAY_S = 24 * 3600  # P-17: delivery id 24 h
SECRET_MIN_BYTES = 32  # P-17
_REPLAY_PRUNE_AT = 10_000
ID_HEADER = "webhook-id"
TIMESTAMP_HEADER = "webhook-timestamp"
SIGNATURE_HEADER = "webhook-signature"


class SignatureError(ValueError):
    """A delivery without a valid signature; ``reason`` is machine-readable."""

    def __init__(self, reason: str, detail: str) -> None:
        super().__init__(detail)
        self.reason = reason


def public_key_text(key: Ed25519PrivateKey | Ed25519PublicKey) -> str:
    """Raw ed25519 public key in base64, as registered for a provider."""
    public = key.public_key() if isinstance(key, Ed25519PrivateKey) else key
    raw = public.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return base64.b64encode(raw).decode("ascii")


def _public_key(text: str) -> Ed25519PublicKey:
    try:
        return Ed25519PublicKey.from_public_bytes(base64.b64decode(text, validate=True))
    except (binascii.Error, ValueError) as exc:
        raise ValueError("an ed25519 public key is 32 bytes in base64") from exc


@dataclass(frozen=True)
class SigningKeys:
    """Verification keys of one provider."""

    secrets: tuple[bytes, ...] = ()
    public_keys: tuple[str, ...] = ()
    asymmetric_only: bool = False

    def __post_init__(self) -> None:
        if any(len(s) < SECRET_MIN_BYTES for s in self.secrets):
            raise ValueError(f"a signing secret has at least {SECRET_MIN_BYTES} bytes (P-17)")
        for key in self.public_keys:
            _public_key(key)


def _content(msg_id: str, timestamp: str, body: bytes, bound: str | None = None) -> bytes:
    if bound is None:
        return f"{msg_id}.{timestamp}.".encode() + body
    # The line feed cannot be part of a target, so target and body never run
    # into each other.
    return f"{msg_id}.{timestamp}.{bound}\n".encode() + body


def sign(
    body: bytes,
    *,
    msg_id: str,
    timestamp: float,
    secret: bytes | None = None,
    private_key: Ed25519PrivateKey | None = None,
    bound: str | None = None,
) -> dict[str, str]:
    """Headers of a signed delivery, with exactly one of ``secret`` or
    ``private_key``. ``bound`` is the target the delivery is signed for."""
    if (secret is None) == (private_key is None):
        raise ValueError("sign with exactly one of secret or private_key")
    if bound is not None and (not bound or "\n" in bound or "\r" in bound):
        raise ValueError("bound is one line of text")
    ts = str(int(timestamp))
    content = _content(msg_id, ts, body, bound)
    if secret is not None:
        if len(secret) < SECRET_MIN_BYTES:
            raise ValueError(f"a signing secret has at least {SECRET_MIN_BYTES} bytes (P-17)")
        mac = hmac.new(secret, content, hashlib.sha256).digest()
        signature = "v1," + base64.b64encode(mac).decode("ascii")
    else:
        assert private_key is not None  # noqa: S101 - checked above
        signature = "v1a," + base64.b64encode(private_key.sign(content)).decode("ascii")
    return {ID_HEADER: msg_id, TIMESTAMP_HEADER: ts, SIGNATURE_HEADER: signature}


def verify(
    headers: Mapping[str, str],
    body: bytes,
    keys: SigningKeys,
    *,
    now: float,
    bound: str | None = None,
) -> str:
    """Check signature and time window; return the message id.

    The replay check is the caller's (it needs shared state, P-28). With
    ``bound`` only a delivery signed for that target verifies.
    """
    msg_id = headers.get(ID_HEADER)
    ts = headers.get(TIMESTAMP_HEADER)
    signatures = headers.get(SIGNATURE_HEADER)
    if not msg_id or not ts or not signatures:
        raise SignatureError("missing", "webhook-id, webhook-timestamp and webhook-signature")
    try:
        sent = int(ts)
    except ValueError as exc:
        raise SignatureError("timestamp", "timestamp is not an integer") from exc
    if abs(now - sent) > WINDOW_S:
        raise SignatureError("timestamp", f"timestamp outside {WINDOW_S} s")
    content = _content(msg_id, ts, body, bound)
    symmetric_seen = False
    for item in signatures.split():
        version, _, encoded = item.partition(",")
        try:
            raw = base64.b64decode(encoded, validate=True)
        except binascii.Error:
            continue
        symmetric_seen = symmetric_seen or version == "v1"
        if _matches(version, raw, content, keys):
            return msg_id
    if symmetric_seen and keys.asymmetric_only:
        raise SignatureError("signature", "provider must sign asymmetrically (v1a)")
    raise SignatureError("signature", "no valid signature")


def _matches(version: str, raw: bytes, content: bytes, keys: SigningKeys) -> bool:
    if version == "v1" and not keys.asymmetric_only:
        return any(
            hmac.compare_digest(hmac.new(s, content, hashlib.sha256).digest(), raw)
            for s in keys.secrets
        )
    if version == "v1a":
        for text in keys.public_keys:
            try:
                _public_key(text).verify(raw, content)
            except InvalidSignature:
                continue
            return True
    return False


class MemoryReplayStore:
    """Delivery ids seen within :data:`REPLAY_S`, per provider (single process)."""

    def __init__(self) -> None:
        self._seen: dict[tuple[str, str], float] = {}

    def first(self, provider: str, msg_id: str, now: float) -> bool:
        """True the first time ``msg_id`` is seen for ``provider`` within the window."""
        if len(self._seen) > _REPLAY_PRUNE_AT:
            self._seen = {k: t for k, t in self._seen.items() if now - t <= REPLAY_S}
        key = (provider, msg_id)
        seen = self._seen.get(key)
        if seen is not None and now - seen <= REPLAY_S:
            return False
        self._seen[key] = now
        return True


class SigningAuth(httpx.Auth):
    """httpx hook of a provider: signs every request that has a body."""

    requires_request_body = True

    def __init__(
        self,
        *,
        secret: bytes | None = None,
        private_key: Ed25519PrivateKey | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        sign(b"", msg_id="check", timestamp=0, secret=secret, private_key=private_key)
        self.secret = secret
        self.private_key = private_key
        self.clock = clock

    def auth_flow(self, request: httpx.Request) -> Generator[httpx.Request, httpx.Response, None]:
        if request.method in ("POST", "PUT", "PATCH", "DELETE"):
            request.headers.update(
                sign(
                    request.content,
                    msg_id=secrets.token_urlsafe(16),
                    timestamp=self.clock(),
                    secret=self.secret,
                    private_key=self.private_key,
                )
            )
        yield request
