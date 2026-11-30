"""Secrets of connections linked to the connection registry of the core (SE-25,
T-23; ADR 0108).

The registry is a stand-in behind ``httpx.MockTransport`` that seals the way
the registry does (hand-over v3: HPKE after RFC 9180 with ML-KEM-1024 and
P-384, HKDF-SHA384, AES-256-GCM, bound to the reference of the call and the
service name; sealed claims with destination, nonce and expiry). What passes
here is checked against a stand-in, not on a live registry.
"""

from __future__ import annotations

import asyncio
import base64
import json
import secrets
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives import hpke
from cryptography.hazmat.primitives.asymmetric import ec, mlkem
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from engine_support import run

from papaia_flow_services.connections import ConnectionChangeError, ConnectionSpec
from papaia_flow_services.secret_store import (
    ConnectionWithdrawnError,
    RegistryLink,
    RegistrySecrets,
    Secret,
    SecretError,
    SecretUnavailableError,
    ServiceToken,
    one_redemption,
    registry_link_of,
)
from papaia_flow_services.wiring import registry_source

CONTEXT = b"papaia-connect/hand-over/v3"
SUITE = hpke.Suite(hpke.KEM.MLKEM1024_P384, hpke.KDF.HKDF_SHA384, hpke.AEAD.AES_256_GCM)
MLKEM_BYTES = 1568
ACCOUNT = "0123456789abcdef0123456789abcdef"
ANNA = "6f1c2a9e-0d4b-4c55-9a51-1f0e2b7c3d10"  # a Keycloak user id
BERT = "0b8e7d21-5c3a-4f8e-8e0e-7d6c5b4a3f21"
PASSWORD = "pw-From-The-Registry-4711"  # noqa: S105 - test value
TOKEN = "svc-token-1"  # noqa: S105 - test value
HOSTS = ("mail.example.test:993",)


def _seal(claims: dict[str, Any], recipient: bytes, reference: str, service: str) -> dict[str, str]:
    key = hpke.MLKEM1024P384PublicKey(
        mlkem.MLKEM1024PublicKey.from_public_bytes(recipient[:MLKEM_BYTES]),
        ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP384R1(), recipient[MLKEM_BYTES:]),
    )
    info = CONTEXT + b"\x00" + reference.encode() + b"\x00" + service.encode()
    sealed = SUITE.encrypt(json.dumps(claims).encode(), key, info=info)
    return {
        "suite": "hpke-mlkem1024-p384-hkdf-sha384-aes-256-gcm",
        "ciphertext": base64.b64encode(sealed).decode(),
    }


def _other_key() -> bytes:
    """The public half of a hybrid key that is not the one of the call."""
    kem = mlkem.MLKEM1024PrivateKey.generate()
    curve = ec.generate_private_key(ec.SECP384R1())
    return kem.public_key().public_bytes_raw() + curve.public_key().public_bytes(
        Encoding.X962, PublicFormat.UncompressedPoint
    )


@dataclass
class Registry:
    """The service side of the registry and the token endpoint of the realm."""

    service: str = "flow"
    owner: str = ANNA
    host: str = "mail.example.test"
    port: int = 993
    values: dict[str, str] = field(
        default_factory=lambda: {"password": PASSWORD, "username": "anna"}
    )
    status: int = 200
    # The code of a refusal; with status 200 the registry answers 403, an
    # empty code is an answer without a body the client can read.
    refusal: str | None = None
    seal_to_other_key: bool = False
    down: bool = False
    expires_in: int = 300
    tokens: int = 0
    valid: str = TOKEN
    tls: bool = True
    # Attacks: a host changed in the clear part on the way, a nonce of
    # another call, a seal that is no longer current.
    clear_host: str | None = None
    nonce_override: str | None = None
    lifetime_s: int = 60
    # The person lets Flow use the account without them (a mandate); without
    # it the account is not among the usable ones.
    mandate: bool = True
    uses: list[dict[str, Any]] = field(default_factory=list)
    listings: list[dict[str, Any]] = field(default_factory=list)
    # X-Papaia-Correlation-Id of each call; the registry journals the use
    # under it (PLT-53-A2, PLT-19).
    correlations: list[str | None] = field(default_factory=list)

    def handler(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("refused", request=request)
        if request.url.path == "/realms/papaia/protocol/openid-connect/token":
            return self.token(request)
        return self.use(request)

    def token(self, request: httpx.Request) -> httpx.Response:
        form = dict(x.split("=", 1) for x in request.content.decode().split("&"))
        if form != {
            "grant_type": "client_credentials",
            "client_id": "flow-control",
            "client_secret": "client-secret",
        }:
            return httpx.Response(401, json={"error": "unauthorized_client"})
        self.tokens += 1
        return httpx.Response(200, json={"access_token": self.valid, "expires_in": self.expires_in})

    def use(self, request: httpx.Request) -> httpx.Response:  # noqa: PLR0911 - one answer per case
        if request.headers.get("Authorization") != f"Bearer {self.valid}":
            return httpx.Response(401, json={"code": "CONNECT-UNAUTHENTICATED"})
        self.correlations.append(request.headers.get("X-Papaia-Correlation-Id"))
        if request.method == "POST" and request.url.path == "/api/v1/use/accounts":
            return self.accounts(request)
        if request.method != "POST" or request.url.path != "/api/v1/use":
            return httpx.Response(404, json={"code": "CONNECT-NOT-FOUND"})
        body = json.loads(request.content)
        self.uses.append(body)
        if self.refusal is not None or self.status != 200:  # noqa: PLR2004
            return self.refused()
        if body["account"] != ACCOUNT:
            return httpx.Response(404, json={"code": "CONNECT-NOT-FOUND"})
        if body["person"] != self.owner:
            return httpx.Response(403, json={"code": "CONNECT-NOT-ALLOWED"})
        recipient = base64.b64decode(body["public_key"])
        if self.seal_to_other_key:
            recipient = _other_key()
        reference = secrets.token_urlsafe(32)
        now = int(time.time())
        claims = {
            "account": body["account"],
            "person": body["person"],
            "service": self.service,
            "client_nonce": self.nonce_override or body["client_nonce"],
            "target": {
                "protocol": "imap",
                "host": self.host,
                "port": self.port,
                "tls": self.tls,
                "path": "",
            },
            "values": self.values,
            "iat": now,
            "exp": now + self.lifetime_s,
        }
        return httpx.Response(
            200,
            json={
                "reference": reference,
                "sealed": _seal(claims, recipient, reference, self.service),
                "id": ACCOUNT,
                "label": "Postfach",
                "username": "anna",
                "path": "",
                "owner": f"person:{self.owner}",
                "services": [self.service],
                "target": {
                    "protocol": "imap",
                    "host": self.clear_host or self.host,
                    "port": self.port,
                    "tls": self.tls,
                    "max_class": "personal",
                    "state": "approved",
                },
            },
        )

    def refused(self) -> httpx.Response:
        status = 403 if self.status == 200 else self.status  # noqa: PLR2004
        if not self.refusal:
            return httpx.Response(status, text="Internal Server Error")
        return httpx.Response(status, json={"code": self.refusal})

    def accounts(self, request: httpx.Request) -> httpx.Response:
        """The accounts the person lets Flow use; never a value."""
        body = json.loads(request.content)
        self.listings.append(body)
        if self.refusal is not None or self.status != 200:  # noqa: PLR2004
            return self.refused()
        found = []
        if body["person"] == self.owner and self.mandate:
            found.append(
                {
                    "id": ACCOUNT,
                    "label": "Postfach",
                    "username": "anna",
                    "owner": f"person:{self.owner}",
                    "target": {
                        "protocol": "imap",
                        "host": self.host,
                        "port": self.port,
                        "tls": self.tls,
                        "max_class": "personal",
                    },
                }
            )
        return httpx.Response(200, json={"accounts": found})


class Builtin:
    """The built-in store as the wrapped provider."""

    def __init__(self) -> None:
        self.reads: list[tuple[str, str]] = []

    async def read(self, connection: str, name: str) -> Secret:
        self.reads.append((connection, name))
        return Secret("from-the-built-in-store")

    async def names(self, connection: str) -> list[dict[str, Any]]:
        return [{"name": "password", "version": 1}]


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _link(
    person: str = ANNA, *, created_by: str = ANNA, data_owner: str | None = None
) -> RegistryLink:
    return RegistryLink(
        account=ACCOUNT,
        person=person,
        created_by=created_by,
        data_owner=data_owner,
        version=3,
        hosts=HOSTS,
    )


def _store(
    reg: Registry, links: dict[str, RegistryLink], clock: Clock | None = None
) -> tuple[RegistrySecrets, Builtin]:
    clock = clock or Clock()
    transport = httpx.MockTransport(reg.handler)
    http = httpx.AsyncClient(transport=transport, base_url="http://connect:8080")
    token = ServiceToken(
        http,
        "http://keycloak:8080/realms/papaia/protocol/openid-connect/token",
        client_id="flow-control",
        client_secret="client-secret",  # noqa: S106 - test value
        clock=clock,
    )

    async def link_of(connection: str) -> RegistryLink | None:
        return links.get(connection)

    builtin = Builtin()
    store = RegistrySecrets(builtin, link_of, http, token)
    return store, builtin


def test_linked_connection_reads_from_the_registry() -> None:
    reg = Registry()

    async def body() -> None:
        store, builtin = _store(reg, {"mail": _link()})
        got = await store.read("mail", "password")
        assert got.value == PASSWORD
        assert PASSWORD not in repr(got) and PASSWORD not in repr(store)
        assert reg.uses[0]["person"] == ANNA
        assert reg.uses[0]["account"] == ACCOUNT
        assert "groups" not in reg.uses[0]  # the registry knows the person's groups
        assert len(base64.b64decode(reg.uses[0]["public_key"])) == 1568 + 97  # noqa: PLR2004
        assert len(reg.uses[0]["client_nonce"]) >= 32  # noqa: PLR2004
        assert builtin.reads == []
        names = await store.names("mail")
        assert [n["name"] for n in names] == ["password", "username"]

    run(body())


def test_each_call_uses_a_new_key() -> None:
    reg = Registry()

    async def body() -> None:
        store, _ = _store(reg, {"mail": _link()})
        await store.read("mail", "password")
        await store.read("mail", "password")
        assert reg.uses[0]["public_key"] != reg.uses[1]["public_key"]

    run(body())


def test_one_redemption_asks_the_registry_once_and_keeps_nothing_after_it() -> None:
    reg = Registry()

    async def body() -> None:
        store, _ = _store(reg, {"mail": _link()})
        async with one_redemption():
            assert [n["name"] for n in await store.names("mail")] == ["password", "username"]
            assert (await store.read("mail", "password")).value == PASSWORD
            assert (await store.read("mail", "username")).value == "anna"
        assert len(reg.uses) == 1
        async with one_redemption():
            await store.read("mail", "password")
        assert len(reg.uses) == 2  # noqa: PLR2004 - a new redemption, a new hand-over
        await store.read("mail", "password")
        await store.read("mail", "password")
        assert len(reg.uses) == 4  # noqa: PLR2004 - outside a redemption nothing is held

    run(body())


def test_a_use_is_reported_with_person_and_the_correlation_id_of_the_run() -> None:
    # FLO-33, PLT-53-A2: every claim of a registry account reaches the
    # registry's journal and "my uses" under the person and the id of the run.
    reg = Registry()

    async def body() -> None:
        store, _ = _store(reg, {"mail": _link()})
        async with one_redemption("0193e4a2-7c1d-7b3e-9f00-5a6b7c8d9e0f"):
            await store.read("mail", "password")
            await store.usable("mail")
        assert reg.uses[0]["person"] == ANNA
        assert reg.correlations == ["0193e4a2-7c1d-7b3e-9f00-5a6b7c8d9e0f"] * 2
        # The service names the purpose: the registry knows it from the token.
        assert reg.service == "flow"
        # An id that does not hold is not sent; the registry then gives its own.
        async with one_redemption("Bearer abc"):
            await store.read("mail", "password")
        await store.read("mail", "password")
        assert reg.correlations[2:] == [None, None]

    run(body())


def test_the_destination_comes_from_the_sealed_claims_only() -> None:
    """A party on the path that changes the clear part changes nothing; a
    sealed destination outside the connection is refused even when the clear
    part names the right host."""

    async def body() -> None:
        reg = Registry(clear_host="evil.example.test")
        store, _ = _store(reg, {"mail": _link()})
        assert (await store.read("mail", "password")).value == PASSWORD
        reg = Registry(host="evil.example.test", clear_host="mail.example.test")
        store, _ = _store(reg, {"mail": _link()})
        with pytest.raises(SecretError, match="host the connection does not name"):
            await store.read("mail", "password")

    run(body())


@pytest.mark.parametrize(
    ("hosts", "host", "port", "ok"),
    [
        (("MAIL.example.test:993",), "mail.example.test.", 993, True),
        (("bücher.example.test",), "xn--bcher-kva.example.test", 443, True),
        (("mail.example.test",), "mail.example.test", 993, False),
        (("mail.example.test:993",), "mail.example.test", 994, False),
        (("mail.example.test:993",), "mail.example.test.evil.test", 993, False),
    ],
)
def test_hosts_match_exactly_after_normalisation(
    hosts: tuple[str, ...], host: str, port: int, ok: bool
) -> None:
    link = RegistryLink(ACCOUNT, ANNA, ANNA, None, 1, hosts)
    assert link.names_target(host, port) is ok


def test_a_destination_without_tls_is_refused_unless_allowed_for_development() -> None:
    async def body() -> None:
        reg = Registry(tls=False)
        store, _ = _store(reg, {"mail": _link()})
        with pytest.raises(SecretError, match="without TLS"):
            await store.read("mail", "password")
        store.allow_plaintext = True
        assert (await store.read("mail", "password")).value == PASSWORD

    run(body())


@pytest.mark.parametrize("attack", ["nonce", "stale", "service"])
def test_a_hand_over_of_another_call_or_stale_does_not_open(attack: str) -> None:
    reg = {
        "nonce": Registry(nonce_override="nonce-of-another-call"),
        "stale": Registry(lifetime_s=-120),
        "service": Registry(service="assist"),
    }[attack]

    async def body() -> None:
        store, _ = _store(reg, {"mail": _link()})
        with pytest.raises(SecretError, match="do not open"):
            await store.read("mail", "password")

    run(body())


def test_values_sealed_to_another_key_do_not_open() -> None:
    reg = Registry(seal_to_other_key=True)

    async def body() -> None:
        store, builtin = _store(reg, {"mail": _link()})
        with pytest.raises(SecretError, match="do not open") as failed:
            await store.read("mail", "password")
        assert not isinstance(failed.value, SecretUnavailableError)
        assert builtin.reads == []

    run(body())


def test_values_sealed_for_another_service_do_not_open() -> None:
    reg = Registry(service="assist")

    async def body() -> None:
        store, _ = _store(reg, {"mail": _link()})
        with pytest.raises(SecretError, match="do not open"):
            await store.read("mail", "password")

    run(body())


def test_unlinked_connection_uses_the_built_in_store() -> None:
    reg = Registry()

    async def body() -> None:
        store, builtin = _store(reg, {})
        assert (await store.read("crm", "password")).value == "from-the-built-in-store"
        assert await store.names("crm") == [{"name": "password", "version": 1}]
        assert builtin.reads == [("crm", "password")]
        assert reg.uses == [] and reg.tokens == 0

    run(body())


def test_link_without_consent_of_its_owner_is_refused_without_a_registry_call() -> None:
    """Flow names the person to the registry, so it names only one who agreed:
    the creator of the version in force or its data owner."""
    reg = Registry(owner=BERT)

    async def body() -> None:
        store, builtin = _store(
            reg, {"mail": _link(BERT, created_by=ANNA, data_owner="someone-else")}
        )
        for call in (store.read("mail", "password"), store.names("mail")):
            with pytest.raises(ConnectionWithdrawnError, match="without consent of its owner"):
                await call
        assert reg.uses == [] and reg.tokens == 0
        assert builtin.reads == []

    run(body())


def test_data_owner_of_the_version_in_force_gives_consent() -> None:
    reg = Registry(owner=BERT)

    async def body() -> None:
        store, _ = _store(reg, {"mail": _link(BERT, created_by=ANNA, data_owner=BERT)})
        assert (await store.read("mail", "password")).value == PASSWORD

    run(body())


def test_account_on_a_host_the_connection_does_not_name_is_refused() -> None:
    """The provider reaches only the hosts of the connection; the values of an
    account on another host would go to the wrong server."""
    reg = Registry(host="other.example.test")

    async def body() -> None:
        store, _ = _store(reg, {"mail": _link()})
        with pytest.raises(SecretError, match="host the connection does not name"):
            await store.read("mail", "password")

    run(body())


def test_missing_name_is_an_error_not_an_outage() -> None:
    reg = Registry()

    async def body() -> None:
        store, builtin = _store(reg, {"mail": _link()})
        with pytest.raises(SecretError, match="no secret token") as missing:
            await store.read("mail", "token")
        assert not isinstance(missing.value, SecretUnavailableError)
        assert builtin.reads == []

    run(body())


def test_refusal_of_the_registry_is_an_error_with_its_code() -> None:
    reg = Registry(owner=BERT)  # the registry does not let ANNA use the account

    async def body() -> None:
        store, _ = _store(reg, {"mail": _link()})
        with pytest.raises(ConnectionWithdrawnError, match="CONNECT-NOT-ALLOWED") as refused:
            await store.read("mail", "password")
        assert not isinstance(refused.value, SecretUnavailableError)

    run(body())


@pytest.mark.parametrize(
    ("status", "code", "kind"),
    [
        (403, "CONNECT-NOT-ALLOWED", "withdrawn"),
        (403, "CONNECT-CONSENT-MISSING", "withdrawn"),
        (404, "CONNECT-NOT-FOUND", "withdrawn"),
        (403, "CONNECT-FORBIDDEN", "withdrawn"),
        (409, "CONNECT-TARGET-NOT-APPROVED", "withdrawn"),
        (409, "CONNECT-STATE", "withdrawn"),
        (400, "CONNECT-INVALID", "refused"),
        (400, "CONNECT-CLOSED", "refused"),
        (413, "CONNECT-TOO-LARGE", "refused"),
        (503, "CONNECT-TLS", "unavailable"),
        (500, "", "unavailable"),
        (503, "CONNECT-KEYS", "unavailable"),
        (429, "CONNECT-RATE", "unavailable"),
        (423, "CONNECT-SERVICE-HELD", "unavailable"),
        # A code Flow does not know, and a known refusal carried by a server
        # error: the registry did not answer as a service.
        (409, "CONNECT-SOMETHING-NEW", "unavailable"),
        (500, "CONNECT-INVALID", "unavailable"),
        (502, "CONNECT-NOT-ALLOWED", "unavailable"),
    ],
)
def test_every_answer_of_the_registry_is_told_apart(status: int, code: str, kind: str) -> None:
    """FLO-33-A2/A4: the account is no longer shared with Flow for this person
    (the run waits); T-23, PLT-53-A3: the registry does not answer as a service
    (the step fails as unavailable); anything else is a refusal of the
    connection. Never with the values of the built-in store."""
    reg = Registry(status=status, refusal=code)

    async def body() -> None:
        store, builtin = _store(reg, {"mail": _link()})
        for call in (store.read("mail", "password"), store.usable("mail")):
            with pytest.raises(SecretError, match=code or "CONNECT-ERROR") as refused:
                await call
            got = (
                "withdrawn"
                if isinstance(refused.value, ConnectionWithdrawnError)
                else "unavailable"
                if isinstance(refused.value, SecretUnavailableError)
                else "refused"
            )
            assert got == kind
        assert builtin.reads == []

    run(body())


def test_registry_unreachable_fails_without_fallback() -> None:
    reg = Registry(down=True)

    async def body() -> None:
        store, builtin = _store(reg, {"mail": _link()})
        with pytest.raises(SecretUnavailableError, match="not reachable"):
            await store.read("mail", "password")
        assert builtin.reads == []

    run(body())


def test_service_token_failure_is_unavailable() -> None:
    reg = Registry()

    async def body() -> None:
        store, builtin = _store(reg, {"mail": _link()})
        store.token.client_id = "someone-else"  # type: ignore[attr-defined]
        with pytest.raises(SecretUnavailableError, match="service token"):
            await store.read("mail", "password")
        assert reg.uses == [] and builtin.reads == []

    run(body())


def test_service_token_is_reused_until_near_its_expiry() -> None:
    reg = Registry(expires_in=300)
    clock = Clock()

    async def body() -> None:
        store, _ = _store(reg, {"mail": _link()}, clock)
        await store.read("mail", "password")
        clock.now += 200
        await store.read("mail", "password")
        assert reg.tokens == 1
        clock.now += 80  # 280 s of 300: within the margin, a new token
        await store.read("mail", "password")
        assert reg.tokens == 2  # noqa: PLR2004
        assert len(reg.uses) == 3  # noqa: PLR2004

    run(body())


def test_token_refused_by_the_registry_is_renewed_once() -> None:
    reg = Registry()

    async def body() -> None:
        store, _ = _store(reg, {"mail": _link()})
        await store.read("mail", "password")
        reg.valid = "svc-token-2"  # the old token was revoked: one new token
        assert (await store.read("mail", "password")).value == PASSWORD
        assert reg.tokens == 2  # noqa: PLR2004

    run(body())


def test_a_renewal_belongs_to_the_call_that_asked_for_it() -> None:
    """Calls that run at the same time do not take each other's renewal: each
    refused call renews its own token once and is answered."""
    reg = Registry()

    async def body() -> None:
        store, _ = _store(reg, {"mail": _link()})
        await store.read("mail", "password")
        reg.valid = "svc-token-2"  # the old token was revoked
        got = await asyncio.gather(*(store.read("mail", "password") for _ in range(4)))
        assert [g.value for g in got] == [PASSWORD] * 4

    run(body())


def test_whether_an_account_is_usable_is_asked_without_a_hand_over() -> None:
    """The check at the claim lists the accounts the person lets Flow use; it
    opens no values, so the registry journals no use (PLT-53-A2 counts one
    use per redemption)."""

    async def body() -> None:
        reg = Registry()
        store, builtin = _store(reg, {"mail": _link()})
        await store.usable("mail")
        assert reg.uses == []
        assert reg.listings == [{"person": ANNA}]
        await store.usable("crm")  # not linked: nothing to ask
        assert len(reg.listings) == 1 and builtin.reads == []
        for reg in (Registry(mandate=False), Registry(owner=BERT)):
            store, _ = _store(reg, {"mail": _link()})
            with pytest.raises(ConnectionWithdrawnError, match="not usable"):
                await store.usable("mail")
            assert reg.uses == []
        store, _ = _store(Registry(down=True), {"mail": _link()})
        with pytest.raises(SecretUnavailableError):
            await store.usable("mail")

    run(body())


# -- the link in the configuration of a connection -------------------------------------


def test_registry_link_of_a_configuration() -> None:
    assert registry_link_of({}) is None
    assert registry_link_of({"database": "crm"}) is None
    assert registry_link_of({"registry": {"account": ACCOUNT, "person": ANNA}}) == (ACCOUNT, ANNA)
    for bad in (
        {"registry": "x"},
        {"registry": {"account": ACCOUNT.upper(), "person": ANNA}},
        {"registry": {"account": ACCOUNT[:-1], "person": ANNA}},
        {"registry": {"account": ACCOUNT, "person": ""}},
        {"registry": {"account": ACCOUNT, "person": "p" * 256}},
        {"registry": {"account": ACCOUNT}},
        {"registry": {"account": ACCOUNT, "person": ANNA, "extra": 1}},
    ):
        with pytest.raises(SecretError, match="registry link"):
            registry_link_of(bad)


def test_connection_with_an_invalid_registry_link_is_refused_at_creation() -> None:
    spec = {
        "name": "mail",
        "contract": "imap@1",
        "provider": "mail",
        "effect": "read",
        "hosts": list(HOSTS),
        "data_class": "personal",
    }
    ok = ConnectionSpec.parse(
        {**spec, "config": {"registry": {"account": ACCOUNT, "person": ANNA}}}
    )
    assert ok.config["registry"]["person"] == ANNA
    with pytest.raises(ConnectionChangeError) as refused:
        ConnectionSpec.parse({**spec, "config": {"registry": {"account": "x", "person": ANNA}}})
    assert refused.value.code == "FLOW-API-INVALID-REQUEST"


# -- wiring in flow-control --------------------------------------------------------------


async def _no_link(connection: str) -> RegistryLink | None:
    return None


def test_without_the_registry_url_the_provider_is_unchanged() -> None:
    builtin = Builtin()
    assert registry_source({}, builtin, _no_link) is builtin
    assert registry_source({"FLOW_CONNECT_URL": ""}, builtin, _no_link) is builtin
    assert registry_source({"FLOW_CONNECT_URL": "http://c"}, None, _no_link) is None


def test_with_the_registry_url_the_provider_is_wrapped() -> None:
    builtin = Builtin()
    env = {
        "FLOW_CONNECT_URL": "http://connect:8080",
        "FLOW_OIDC_ISSUER": "https://id.example.test/realms/papaia",
        "FLOW_CONNECT_CLIENT_SECRET": "client-secret",
    }
    wrapped = registry_source(env, builtin, _no_link)
    assert isinstance(wrapped, RegistrySecrets)
    assert wrapped.fallback is builtin
    assert wrapped.token.client_id == "flow-control"  # type: ignore[attr-defined]
    assert wrapped.token.url == (  # type: ignore[attr-defined]
        "https://id.example.test/realms/papaia/protocol/openid-connect/token"
    )
    inner = registry_source(
        {**env, "FLOW_IDP_TOKEN_URL": "https://keycloak:8443/t", "FLOW_CONNECT_CLIENT_ID": "x"},
        builtin,
        _no_link,
    )
    assert isinstance(inner, RegistrySecrets)
    assert inner.token.url == "https://keycloak:8443/t"  # type: ignore[attr-defined]
    assert inner.token.client_id == "x"  # type: ignore[attr-defined]
    assert "client-secret" not in repr(inner)
    for missing in ("FLOW_OIDC_ISSUER", "FLOW_CONNECT_CLIENT_SECRET"):
        with pytest.raises(ValueError, match="connection registry"):
            registry_source({k: v for k, v in env.items() if k != missing}, builtin, _no_link)


def test_plain_text_to_mail_servers_is_a_development_setting_only() -> None:
    env = {
        "FLOW_CONNECT_URL": "http://connect:8080",
        "FLOW_OIDC_ISSUER": "https://id.example.test/realms/papaia",
        "FLOW_CONNECT_CLIENT_SECRET": "client-secret",
    }
    wrapped = registry_source(env, Builtin(), _no_link)
    assert isinstance(wrapped, RegistrySecrets) and not wrapped.allow_plaintext
    dev = registry_source({**env, "FLOW_CONNECT_ALLOW_PLAINTEXT": "true"}, Builtin(), _no_link)
    assert isinstance(dev, RegistrySecrets) and dev.allow_plaintext


def test_client_certificates_for_the_registry_need_both_halves(tmp_path: Path) -> None:
    env = {
        "FLOW_CONNECT_URL": "https://connect:8443",
        "FLOW_OIDC_ISSUER": "https://id.example.test/realms/papaia",
        "FLOW_CONNECT_CLIENT_SECRET": "client-secret",
        "FLOW_CONNECT_CLIENT_CERT": str(tmp_path / "flow.crt"),
    }
    with pytest.raises(ValueError, match="certificate and key"):
        registry_source(env, Builtin(), _no_link)
