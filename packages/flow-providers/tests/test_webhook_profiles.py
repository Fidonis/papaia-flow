"""Webhook profiles ``oidc`` and ``mtls``, the claim-check of large bodies and
the hand-over of hook secrets by lease (SE-40, AR-62, GW-04, OP-85, P-09;
ADR 0089, ADR 0090; R4).

The ``oidc`` tests send what papaia Studio's gateway egress sends today: one
``POST`` with ``Authorization: Bearer <ES256 JWT>`` (``kid``, keys from the
gateway's JWKS), ``X-Request-Id``, and the body ``{app_id, release_id,
sent_at, data_class, payload}``.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import uuid
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from test_webhook import NOW, PATH, FakeFlow, post, sub

from papaia_flow_contract import answer as answers
from papaia_flow_contract.key_set import JWKS_MAX_BYTES
from papaia_flow_providers import webhook
from papaia_flow_providers import webhook_oidc as oidc

ISSUER = "https://gateway.studio.example"
JWKS_URL = ISSUER + "/.well-known/jwks.json"
AUDIENCE = "egress:workflow/orders-intake"
APP, RELEASE = "orders", "rel-42"
PERSON = "6f1c2d1e-7d1b-4c55-9a51-1f1b0d6f0a11"
EC_KEY = ec.generate_private_key(ec.SECP256R1())
RSA_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _int(value: int, size: int) -> str:
    return _b64(value.to_bytes(size, "big"))


def jwk_ec(key: ec.EllipticCurvePrivateKey, kid: str) -> dict[str, Any]:
    nums = key.public_key().public_numbers()
    return {
        "kty": "EC",
        "crv": "P-256",
        "use": "sig",
        "alg": "ES256",
        "kid": kid,
        "x": _int(nums.x, 32),
        "y": _int(nums.y, 32),
    }


def jwk_rsa(key: rsa.RSAPrivateKey, kid: str) -> dict[str, Any]:
    nums = key.public_key().public_numbers()
    return {"kty": "RSA", "kid": kid, "n": _int(nums.n, 256), "e": _int(nums.e, 3)}


JWKS = {"keys": [jwk_ec(EC_KEY, "gw-1"), jwk_rsa(RSA_KEY, "rsa-1")]}


def token(claims: dict[str, Any] | None = None, **header: Any) -> str:
    """A token as the gateway mints it (``sts.py``), with overrides."""
    base = {
        "iss": ISSUER,
        "aud": AUDIENCE,
        "sub": PERSON,
        "iat": int(NOW),
        "nbf": int(NOW),
        "exp": int(NOW) + 300,
        "jti": uuid.uuid4().hex,
        "act": {"sub": f"app:{APP}@{RELEASE}"},
        "ty_app": APP,
        "ty_ver": RELEASE,
        "ty_tenant": "t1",
        "ty_scope": "egress:workflow",
        "ty_roles": ["staff"],
    }
    body = {k: v for k, v in {**base, **(claims or {})}.items() if v is not None}
    head = {"alg": "ES256", "kid": "gw-1", "typ": "JWT", **header}
    signing = f"{_b64(json.dumps(head).encode())}.{_b64(json.dumps(body).encode())}"
    alg = head["alg"]
    if alg == "ES256":
        r, s = decode_dss_signature(EC_KEY.sign(signing.encode(), ec.ECDSA(hashes.SHA256())))
        sig = r.to_bytes(32, "big") + s.to_bytes(32, "big")
    elif alg == "RS256":
        sig = RSA_KEY.sign(signing.encode(), padding.PKCS1v15(), hashes.SHA256())
    elif alg.startswith("HS"):
        # An attacker signing with the public key as an HMAC secret.
        pem = EC_KEY.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        )
        sig = hmac.new(pem, signing.encode(), hashlib.sha256).digest()
    else:
        sig = b""
    return f"{signing}.{_b64(sig)}"


def envelope(payload: Any = None, **kw: Any) -> bytes:
    """Body of Studio's egress delivery (``egress.py``)."""
    return json.dumps(
        {
            "app_id": APP,
            "release_id": RELEASE,
            "sent_at": "2027-01-15T08:00:00+00:00",
            "data_class": "internal",
            "payload": {"order": 4711} if payload is None else payload,
            **kw,
        }
    ).encode()


def studio_headers(tok: str) -> dict[str, str]:
    return {
        "content-type": "application/json",
        "authorization": f"Bearer {tok}",
        "x-request-id": uuid.uuid4().hex,
    }


HOOK = {
    "path": PATH,
    "profile": "oidc",
    "issuer": ISSUER,
    "audience": AUDIENCE,
    "jwks_url": JWKS_URL,
    "actors": [f"app:{APP}@*"],
}


class Flow(FakeFlow):
    def __init__(self, subs: list[dict[str, Any]], answer: Any = "accepted") -> None:
        super().__init__(subs, answer)
        self.uploads: list[tuple[str, bytes, str]] = []

    async def upload_artifact(
        self, data: bytes, media_type: str, *, subscription: str
    ) -> dict[str, Any]:
        sid = subscription
        self.uploads.append((sid, data, media_type))
        return {
            "ref": "art_" + "a" * 32,
            "size": len(data),
            "sha256": "sha256:" + hashlib.sha256(data).hexdigest(),
            "media_type": media_type,
            "expires_at": "2027-01-15T09:00:00+00:00",
        }


class Keys:
    def __init__(self, jwks: dict[str, Any] = JWKS) -> None:
        self.jwks = jwks
        self.fetched: list[str] = []
        self.fail = False

    async def __call__(self, url: str) -> dict[str, Any]:
        self.fetched.append(url)
        if self.fail:
            raise httpx.ConnectError("down")
        return self.jwks


def oidc_receiver(
    config: dict[str, Any] | None = None, keys: Keys | None = None, flow: Flow | None = None
) -> tuple[Flow, webhook.WebhookReceiver, Keys]:
    flow = flow or Flow([sub(config or HOOK)])
    keys = keys or Keys()
    r = webhook.WebhookReceiver(
        flow, clock=lambda: NOW, jwks=oidc.JwksCache(keys, clock=lambda: NOW)
    )
    asyncio.run(r.refresh())
    return flow, r, keys


# -- oidc: Studio's gateway egress ----------------------------------------------------


def test_studio_delivery_is_accepted_with_verified_caller_apart_from_the_payload() -> None:
    flow, r, keys = oidc_receiver()
    tok = token()
    jti = json.loads(base64.urlsafe_b64decode(tok.split(".")[1] + "=="))["jti"]
    answer = post(r, envelope(), studio_headers(tok))
    assert answer.status_code == 202
    assert answer.json() == {"status": "accepted"}
    ((_, _, (event,)),) = flow.delivered
    # jti is the event id: Flow's duplicate window removes a replayed token.
    assert event["id"] == f"{PATH}/{jti}"
    assert event["data"]["caller"] == {
        "issuer": ISSUER,
        "sub": PERSON,
        "actor": f"app:{APP}@{RELEASE}",
        "app": APP,
        "release": RELEASE,
        "tenant": "t1",
        "data_class": "internal",
    }
    assert event["data"]["body"]["payload"] == {"order": 4711}
    assert keys.fetched == [JWKS_URL]
    # The same token again: the same id, so Flow's duplicate window drops it.
    assert post(r, envelope(), studio_headers(tok)).status_code == 202
    assert flow.delivered[1][2][0]["id"] == event["id"]


def test_rs256_and_inline_keys_and_subject_binding_by_sub() -> None:
    config = {**HOOK, "jwks_url": None, "jwks": JWKS, "actors": [], "subjects": [PERSON]}
    config = {k: v for k, v in config.items() if v is not None}
    flow, r, keys = oidc_receiver(config)
    assert post(r, envelope(), studio_headers(token(alg="RS256", kid="rsa-1"))).status_code == 202
    assert keys.fetched == []
    other = token({"sub": "someone-else"})
    assert post(r, envelope(), studio_headers(other)).status_code == 401


def test_leeway_is_small() -> None:
    _, r, _ = oidc_receiver()
    late = token({"iat": int(NOW) - 320, "nbf": int(NOW) - 320, "exp": int(NOW) - 20})
    assert post(r, envelope(), studio_headers(late)).status_code == 202
    too_late = token({"iat": int(NOW) - 340, "nbf": int(NOW) - 340, "exp": int(NOW) - 40})
    assert post(r, envelope(), studio_headers(too_late)).status_code == 401


def _forged() -> list[tuple[str, dict[str, str]]]:
    t = token()
    head, body, sig = t.split(".")
    other_key = ec.generate_private_key(ec.SECP256R1())
    r_, s_ = decode_dss_signature(
        other_key.sign(f"{head}.{body}".encode(), ec.ECDSA(hashes.SHA256()))
    )
    foreign = f"{head}.{body}.{_b64(r_.to_bytes(32, 'big') + s_.to_bytes(32, 'big'))}"
    plain = studio_headers
    return [
        ("no token", {"content-type": "application/json"}),
        ("basic", {**plain(t), "authorization": "Basic dTpw"}),
        ("alg none", plain(token(alg="none"))),
        ("HS256 with the public key", plain(token(alg="HS256"))),
        ("ES256 key used as RS256", plain(token(alg="RS256", kid="gw-1"))),
        ("unknown kid", plain(token(kid="gw-9"))),
        ("foreign signature", plain(foreign)),
        ("changed claims", plain(f"{head}.{_b64(b'{}')}.{sig}")),
        ("issuer", plain(token({"iss": "https://elsewhere.example"}))),
        ("audience", plain(token({"aud": "egress:workflow/other"}))),
        ("expired", plain(token({"exp": int(NOW) - 31}))),
        ("not yet", plain(token({"nbf": int(NOW) + 31, "iat": int(NOW) + 31}))),
        ("lifetime", plain(token({"exp": int(NOW) + 301}))),
        ("no exp", plain(token({"exp": None}))),
        ("no jti", plain(token({"jti": None}))),
        ("other app", plain(token({"act": {"sub": "app:other@rel-1"}, "ty_app": "other"}))),
        ("garbage", plain("a.b.c")),
    ]


@pytest.mark.parametrize(("case", "headers"), _forged(), ids=[c for c, _ in _forged()])
def test_every_refusal_is_one_answer_without_internals(case: str, headers: dict[str, str]) -> None:
    flow, r, _ = oidc_receiver()
    answer = post(r, envelope(), headers)
    assert answer.status_code == 401, case
    assert answer.json() == {"status": "unauthorized"}
    assert "www-authenticate" not in answer.headers
    assert flow.delivered == []


def test_envelope_must_name_the_app_and_release_of_the_token() -> None:
    flow, r, _ = oidc_receiver()
    for body in (envelope(app_id="other"), envelope(release_id="rel-1")):
        assert post(r, body, studio_headers(token())).status_code == 401
    assert flow.delivered == []


def test_jwks_is_kept_and_refetched_sparingly() -> None:
    now = [NOW]
    keys = Keys({"keys": [jwk_ec(EC_KEY, "gw-1")]})
    cache = oidc.JwksCache(keys, clock=lambda: now[0])
    flow = Flow([sub(HOOK)])
    r = webhook.WebhookReceiver(flow, clock=lambda: now[0], jwks=cache)
    asyncio.run(r.refresh())
    assert post(r, envelope(), studio_headers(token())).status_code == 202
    # An unknown kid fetches again at most every 30 s; in between nobody can
    # tell whether the key is new.
    assert post(r, envelope(), studio_headers(token(kid="gw-2"))).status_code == 503
    assert len(keys.fetched) == 1
    now[0] += 31
    assert post(r, envelope(), studio_headers(token(kid="gw-2"))).status_code == 401
    assert post(r, envelope(), studio_headers(token(kid="gw-2"))).status_code == 503
    assert len(keys.fetched) == 2
    # Rotation: the new key is published; after 30 s it is fetched.
    keys.jwks = {"keys": [jwk_ec(EC_KEY, "gw-1"), jwk_ec(EC_KEY, "gw-2")]}
    now[0] += 31
    assert post(r, envelope(), studio_headers(token(kid="gw-2"))).status_code == 202
    # The gateway unreachable: known keys stay usable.
    keys.fail = True
    now[0] += 301
    fresh = {"iat": int(now[0]), "nbf": int(now[0]), "exp": int(now[0]) + 300}
    assert post(r, envelope(), studio_headers(token(fresh, kid="gw-1"))).status_code == 202


@pytest.mark.parametrize(
    ("change", "match"),
    [
        ({"issuer": "http://gateway"}, "https issuer"),
        ({"audience": ""}, "audience"),
        ({"jwks": JWKS}, "exactly one"),
        ({"jwks_url": "http://gateway/jwks"}, "https"),
        ({"actors": []}, "binds the subject"),
        ({"leeway_s": 300}, "leeway"),
    ],
)
def test_oidc_hooks_that_cannot_be_checked_are_not_served(
    change: dict[str, Any], match: str
) -> None:
    _, r, _ = oidc_receiver({**HOOK, **change})
    assert r.hooks == {}
    assert match in r.errors["sub-1"]


def test_jwks_fetch_is_https_without_redirects_and_bounded() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/moved":
            return httpx.Response(302, headers={"location": "https://elsewhere/jwks"})
        if request.url.path == "/big":
            return httpx.Response(200, content=b"{" + b" " * JWKS_MAX_BYTES + b"}")
        return httpx.Response(200, json=JWKS)

    async def go() -> list[Any]:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            fetch = oidc.http_fetch(http)
            out: list[Any] = [len((await fetch("https://gw/jwks"))["keys"])]
            for url in ("http://gw/jwks", "https://gw/moved", "https://gw/big"):
                try:
                    await fetch(url)
                    out.append("fetched")
                except ValueError:
                    out.append("refused")
            return out

    assert asyncio.run(go()) == [2, "refused", "refused", "refused"]


# -- claim-check ---------------------------------------------------------------------


def test_studio_body_above_the_envelope_goes_by_claim_check() -> None:
    flow, r, _ = oidc_receiver()
    body = envelope(payload={"rows": ["x" * 1000] * 250})  # about 256 KiB as Studio allows
    assert 200 * 1024 < len(body) <= webhook.BODY_LIMIT_BYTES
    assert post(r, body, studio_headers(token())).status_code == 202
    ((sid, data, media),) = flow.uploads
    assert (sid, data, media) == ("sub-1", body, "application/json")
    ((_, _, (event,)),) = flow.delivered
    assert event["flowartifacts"] == "art_" + "a" * 32
    assert "body" not in event["data"]
    assert event["data"]["body_artifact"]["size"] == len(body)
    assert event["data"]["caller"]["data_class"] == "internal"
    assert len(json.dumps(event)) < webhook.BODY_MAX_BYTES


def test_claim_check_only_after_the_signature_and_within_gw04() -> None:
    flow, r, _ = oidc_receiver()
    body = envelope(payload="x" * 100_000)
    assert post(r, body, studio_headers(token({"aud": "nope"}))).status_code == 401
    huge = envelope(payload="x" * webhook.BODY_LIMIT_BYTES)
    assert post(r, huge, studio_headers(token())).status_code == 413
    assert flow.uploads == []
    small = Flow([sub({**HOOK, "max_body_bytes": 60_000})])
    _, r2, _ = oidc_receiver(flow=small)
    assert post(r2, body, studio_headers(token())).status_code == 413
    _, r3, _ = oidc_receiver({**HOOK, "max_body_bytes": webhook.BODY_LIMIT_MAX_BYTES + 1})
    assert "1 MiB" in r3.errors["sub-1"]


def test_a_webhook_body_is_at_most_one_mebibyte() -> None:
    """FLO-56-A1: a body of 1 MiB is taken, one byte more is refused with 413
    and starts nothing; no hook raises the limit."""
    mib = 1024 * 1024
    assert webhook.BODY_LIMIT_BYTES == webhook.BODY_LIMIT_MAX_BYTES == mib
    flow, r, _ = oidc_receiver()
    pad = mib - len(envelope(payload=""))
    exact, over = envelope(payload="x" * pad), envelope(payload="x" * (pad + 1))
    assert (len(exact), len(over)) == (mib, mib + 1)
    assert post(r, exact, studio_headers(token())).status_code == 202
    assert post(r, over, studio_headers(token())).status_code == 413
    assert len(flow.delivered) == 1
    assert [len(data) for _, data, _ in flow.uploads] == [mib]
    # The schema of the subscription says the same as the receiver.
    schema = webhook.MANIFEST["spec"]["triggers"][0]["config_schema"]
    assert schema["properties"]["max_body_bytes"]["maximum"] == mib
    _, raised, _ = oidc_receiver({**HOOK, "max_body_bytes": mib + 1})
    assert "1 MiB" in raised.errors["sub-1"]
    assert post(raised, envelope(), studio_headers(token())).status_code == 404


def test_every_answer_of_the_receiver_carries_the_content_policy() -> None:
    """FLO-56-A6: the strict policy is on accepted and on refused answers."""
    _, r, _ = oidc_receiver()
    accepted = post(r, envelope(), studio_headers(token()))
    refused = post(r, envelope(), {"content-type": "application/json"})
    assert (accepted.status_code, refused.status_code) == (202, 401)
    for resp in (accepted, refused):
        assert resp.headers["content-security-policy"] == answers.CONTENT_POLICY
        assert resp.headers["x-content-type-options"] == "nosniff"


# -- mtls ----------------------------------------------------------------------------

PEER = {
    "cert": {
        "subject": ((("commonName", "erp.example.com"),),),
        "subjectAltName": (("DNS", "erp.example.com"), ("DNS", "erp-2.example.com")),
    },
    "sha256": "ab" * 32,
}


def test_mtls_hook_needs_a_listed_client_certificate() -> None:
    flow = Flow([sub({"path": PATH, "profile": "mtls", "client_names": ["ERP.example.com"]})])
    r = webhook.WebhookReceiver(flow, clock=lambda: NOW)
    asyncio.run(r.refresh())
    body = b'{"a": 1}'
    headers = {"content-type": "application/json"}
    asyncio.run(r.receive(PATH, headers, body, PEER))
    assert flow.delivered[0][2][0]["id"] == f"{PATH}/sha256:" + hashlib.sha256(body).hexdigest()
    for peer in (None, {**PEER, "cert": {"subject": ((("commonName", "other"),),)}}):
        with pytest.raises(webhook.Refused) as refused:
            asyncio.run(r.receive(PATH, headers, body, peer))
        assert refused.value.status == 401
    # The plain listener has no client certificate: 401, never unsigned.
    assert post(r, body, headers).status_code == 401


def test_mtls_pins_and_config_errors() -> None:
    pinned = {"path": PATH, "profile": "mtls", "client_names": ["erp.example.com"]}
    flow = Flow([sub({**pinned, "client_fingerprints": ["cd" * 32]})])
    r = webhook.WebhookReceiver(flow, clock=lambda: NOW)
    asyncio.run(r.refresh())
    with pytest.raises(webhook.Refused):
        asyncio.run(r.receive(PATH, {"content-type": "application/json"}, b"{}", PEER))
    for bad, match in (
        ({"client_names": []}, "client_names"),
        ({"client_fingerprints": ["x"]}, "SHA-256"),
    ):
        r = webhook.WebhookReceiver(Flow([sub({**pinned, **bad})]), clock=lambda: NOW)
        asyncio.run(r.refresh())
        assert match in r.errors["sub-1"]


def test_peer_comes_from_the_verified_tls_extension_only() -> None:
    from starlette.requests import Request  # noqa: PLC0415

    pem = "-----BEGIN CERTIFICATE-----\nMAA=\n-----END CERTIFICATE-----\n"
    tls = {"papaia.peer": PEER["cert"], "client_cert_chain": [pem]}
    scope = {"type": "http", "headers": [], "extensions": {"tls": tls}}
    peer = webhook._peer(Request(scope))
    assert peer is not None
    assert peer["cert"] == PEER["cert"]
    assert peer["sha256"] == hashlib.sha256(bytes([0x30, 0x00])).hexdigest()
    assert webhook._peer(Request({"type": "http", "headers": []})) is None


# -- secrets by lease (ADR 0089) -------------------------------------------------------


class Redeemer:
    def __init__(self) -> None:
        self.asked: list[tuple[str, int]] = []
        self.value = "k" * 32

    async def connection(self, sid: str, epoch: int, clock: Any = None) -> dict[str, Any]:
        self.asked.append((sid, epoch))
        return {"name": "shop", "config": {}, "secrets": {"secret": self.value}}


def test_hmac_secret_comes_by_lease_and_is_renewed_within_a_minute() -> None:
    now = [NOW]
    redeemer = Redeemer()
    source = webhook.lease_secrets(redeemer, clock=lambda: now[0])  # type: ignore[arg-type]
    shop = {**sub({"path": PATH, "profile": "hmac", "header": "x-sig"}), "connection": "shop"}
    flow = Flow([shop])
    r = webhook.WebhookReceiver(flow, secrets=source, clock=lambda: now[0])
    asyncio.run(r.refresh())
    body = b'{"a": 1}'

    def signed(secret: str) -> dict[str, str]:
        mac = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
        return {"content-type": "application/json", "x-sig": mac}

    assert post(r, body, signed("k" * 32)).status_code == 202
    asyncio.run(r.refresh())
    assert redeemer.asked == [("sub-1", 3)]  # kept for this setup
    # Rotated at Flow: the receiver takes it within 60 s (P-09).
    redeemer.value = "n" * 32
    now[0] += webhook.SECRETS_KEEP_S
    asyncio.run(r.refresh())
    assert len(redeemer.asked) == 2
    assert post(r, body, signed("k" * 32)).status_code == 401
    assert post(r, body, signed("n" * 32)).status_code == 202


def test_a_failed_redemption_serves_no_hook() -> None:
    class Down(Redeemer):
        async def connection(self, sid: str, epoch: int, clock: Any = None) -> dict[str, Any]:
            raise httpx.ConnectError("down")

    source = webhook.lease_secrets(Down(), clock=lambda: NOW)  # type: ignore[arg-type]
    shop = {**sub({"path": PATH, "profile": "hmac", "header": "x-sig"}), "connection": "shop"}
    r = webhook.WebhookReceiver(Flow([shop]), secrets=source, clock=lambda: NOW)
    asyncio.run(r.refresh())
    assert r.hooks == {}
    assert "secret not available" in r.errors["sub-1"]
