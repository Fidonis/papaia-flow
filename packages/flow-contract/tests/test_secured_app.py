"""The Flow side behind mTLS and signed delivery (SE-91, B-16, T-37, T-39, T-64, T-67).

Needs ``FLOW_TEST_DSN`` (``make test-db``).
"""

from __future__ import annotations

import datetime as dt
import json
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path

import httpx
from contract_support import ContractEnv, contract, manifest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from engine_support import dsn, run  # noqa: F401
from tls_support import Pki, aserve

from papaia_flow_contract import pki as pk
from papaia_flow_contract import signing as sg
from papaia_flow_contract.actions import PgActions
from papaia_flow_contract.app import PREFIX, Security, create_secured_app
from papaia_flow_contract.spec import manifest_digest
from papaia_flow_contract.tls import Revocations

SECRET = b"x" * 32


@dataclass
class Rig:
    c: ContractEnv
    ca: Pki
    url: str
    keys: dict[str, Ed25519PrivateKey]
    revoked: Path

    def client(
        self, provider: str, *, sign: str = "v1a", cert: str | None = None
    ) -> httpx.AsyncClient:
        auth: httpx.Auth | None = None
        if sign == "v1a":
            auth = sg.SigningAuth(private_key=self.keys[provider])
        elif sign == "v1":
            auth = sg.SigningAuth(secret=SECRET)
        files = self.ca.provider(cert or provider)
        return httpx.AsyncClient(base_url=self.url, verify=self.ca.client_ssl(files), auth=auth)

    async def session(self, http: httpx.AsyncClient, provider: str) -> httpx.Response:
        return await http.post(
            PREFIX + "/sessions",
            json={
                "provider": provider,
                "instance": "i1",
                "manifest_digest": manifest_digest(manifest(provider)),
                "contract": ["v1alpha"],
            },
        )


@asynccontextmanager
async def rig(database: str, tmp_path: Path) -> AsyncIterator[Rig]:
    async with contract(database) as c:
        ca = Pki.create(tmp_path)
        keys = {"demo": Ed25519PrivateKey.generate(), "ext": Ed25519PrivateKey.generate()}
        await c.registry.register(
            manifest("demo"), signing_keys=(sg.public_key_text(keys["demo"]),)
        )
        await c.registry.register(
            manifest("ext"), trust="external", signing_keys=(sg.public_key_text(keys["ext"]),)
        )
        revoked = tmp_path / "revoked.txt"
        pk.write_revocations(revoked, set())
        security = Security(Revocations(revoked, check_s=0), secrets_of=lambda _p: [SECRET])
        app = create_secured_app(c.ingress, security)
        async with aserve(app, ca.server(), ca.ca_file("provider")) as url:
            yield Rig(c, ca, url, keys, revoked)


def test_signed_session_and_delivery(dsn: str, tmp_path: Path) -> None:  # noqa: F811
    async def body() -> None:
        async with rig(dsn, tmp_path) as r, r.client("demo") as http:
            await r.c.bind()
            opened = await r.session(http, "demo")
            assert opened.status_code == 201, opened.text
            auth = {"Authorization": "Bearer " + opened.json()["token"]}
            assert (await http.get(PREFIX + "/subscriptions", headers=auth)).status_code == 200
            async with r.client("demo", sign="v1") as symmetric:
                again = await r.session(symmetric, "demo")  # operator: v1 allowed
                assert again.status_code == 201, again.text

    run(body())


def test_unsigned_replayed_and_late_deliveries_are_refused(dsn: str, tmp_path: Path) -> None:  # noqa: F811
    async def body() -> None:
        async with rig(dsn, tmp_path) as r, r.client("demo", sign="none") as http:
            unsigned = await r.session(http, "demo")
            assert (unsigned.status_code, unsigned.json()["detail"]) == (401, "missing")
            payload = json.dumps(
                {
                    "provider": "demo",
                    "instance": "i1",
                    "manifest_digest": manifest_digest(manifest("demo")),
                    "contract": ["v1alpha"],
                }
            ).encode()
            headers = sg.sign(
                payload, msg_id="m-1", timestamp=time.time(), private_key=r.keys["demo"]
            )
            first = await http.post(PREFIX + "/sessions", content=payload, headers=headers)
            assert first.status_code == 201
            replay = await http.post(PREFIX + "/sessions", content=payload, headers=headers)
            assert (replay.status_code, replay.json()["reason"]) == (409, "replayed_delivery")
            late = sg.sign(
                payload, msg_id="m-2", timestamp=time.time() - 600, private_key=r.keys["demo"]
            )
            old = await http.post(PREFIX + "/sessions", content=payload, headers=late)
            assert (old.status_code, old.json()["detail"]) == (401, "timestamp")

    run(body())


def test_external_provider_must_sign_asymmetrically(dsn: str, tmp_path: Path) -> None:  # noqa: F811
    async def body() -> None:
        async with rig(dsn, tmp_path) as r:
            async with r.client("ext", sign="v1") as http:
                response = await r.session(http, "ext")
                assert (response.status_code, response.json()["reason"]) == (
                    401,
                    "invalid_signature",
                )
            async with r.client("ext") as http:
                assert (await r.session(http, "ext")).status_code == 201

    run(body())


def test_identity_of_the_certificate_binds_session_and_callback(dsn: str, tmp_path: Path) -> None:  # noqa: F811
    async def body() -> None:
        async with rig(dsn, tmp_path) as r:
            # Certificate of demo, but a session for ext (T-37 / T-67).
            async with r.client("demo") as http:
                other = await r.session(http, "ext")
                assert (other.status_code, other.json()["reason"]) == (403, "wrong_identity")
                token = (await r.session(http, "demo")).json()["token"]
            async with r.client("ext") as http:
                stolen = await http.get(
                    PREFIX + "/subscriptions", headers={"Authorization": "Bearer " + token}
                )
                assert (stolen.status_code, stolen.json()["reason"]) == (403, "wrong_identity")
            actions = PgActions(r.c.env.pool)
            deadline = dt.datetime.now(dt.UTC) + dt.timedelta(minutes=1)
            cb, cb_token = await actions.open_callback("demo", run_id=1, fence=1, deadline=deadline)
            auth = {"Authorization": "Bearer " + cb_token}
            async with r.client("ext") as http:
                wrong = await http.post(
                    PREFIX + f"/callbacks/{cb}", json={"status": "succeeded"}, headers=auth
                )
                assert (wrong.status_code, wrong.json()["reason"]) == (403, "wrong_provider")
            async with r.client("demo") as http:
                ok = await http.post(
                    PREFIX + f"/callbacks/{cb}", json={"status": "succeeded"}, headers=auth
                )
                assert ok.status_code == 204

    run(body())


def test_unregistered_and_revoked_certificates_are_refused(dsn: str, tmp_path: Path) -> None:  # noqa: F811
    async def body() -> None:
        async with rig(dsn, tmp_path) as r:
            r.keys["ghost"] = Ed25519PrivateKey.generate()
            async with r.client("ghost") as http:
                ghost = await r.session(http, "ghost")
                assert (ghost.status_code, ghost.json()["reason"]) == (403, "unknown_provider")
            async with r.client("demo") as http:
                assert (await r.session(http, "demo")).status_code == 201
                serial = pk.Issued((r.ca.directory / "p-demo.pem").read_bytes(), b"").serial
                pk.write_revocations(r.revoked, {serial})
                revoked = await http.get(PREFIX + "/subscriptions")
                assert (revoked.status_code, revoked.json()["reason"]) == (
                    403,
                    "certificate_revoked",
                )

    run(body())
