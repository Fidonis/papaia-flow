"""Connection secrets reach the bound provider only (SE-93, P-41, OP-85, B-19, T-06; ADR 0053).

The worker carries a one-time reference; the provider redeems it at
flow-ingress, which relays to flow-control; the values come back sealed to
the provider. Needs ``FLOW_TEST_DSN`` (``make test-db``).
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import asyncpg
import httpx
import pytest
from api_support import reset_access, reset_api, reset_secrets
from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from engine_support import dsn, require_dsn, run  # noqa: F401
from interpreter_support import definition
from services_support import Rig, rig
from starlette.applications import Starlette
from starlette.routing import Route
from tls_support import aserve

from papaia_flow_contract import sealing
from papaia_flow_contract import signing as sg
from papaia_flow_contract.app import Security, create_secured_app
from papaia_flow_contract.ingress import PgIngress
from papaia_flow_contract.tls import RequirePeer, Revocations, client_context
from papaia_flow_interpreter.evaluator import Evaluator
from papaia_flow_release.environment import ConnectionBinding
from papaia_flow_sdk import SecretRedeemer, provider_app
from papaia_flow_services.commands import REDEMPTION_PATH, redemption_endpoint
from papaia_flow_services.connections import ConnectionSpec, ConnectionStore, publish_egress_targets
from papaia_flow_services.ingress_service import ControlRelay
from papaia_flow_services.secret_refs import RedemptionRefusedError, SecretReferences
from papaia_flow_services.secret_store import BuiltinSecrets, Keyring

PASSWORD = "Pw-only-the-provider-may-see-7731"  # noqa: S105 - test value
PROVIDER = "sqlx"


@pytest.fixture(scope="module")
def evaluator() -> Iterator[Evaluator]:
    require_dsn()  # skip before the expression helper starts
    ev = Evaluator()
    try:
        yield ev
    finally:
        ev.close()


def _manifest(name: str, secrets: tuple[str, ...] | None = ("password",)) -> dict[str, Any]:
    """A provider whose contract declares the secrets ``secrets`` of its
    connection; None: it declares no connection at all."""
    connection = (
        {}
        if secrets is None
        else {"connection": {"schema": {"type": "object"}, "secrets": list(secrets)}}
    )
    return {
        "apiVersion": "provider.flow.papaia/v1alpha",
        "kind": "Provider",
        "metadata": {
            "name": name,
            "vendor": "fidonis",
            "version": "1.0.0",
            "license": "MIT",
            "contract": "v1alpha",
        },
        "spec": {
            "endpoint": {"base_path": "/v1"},
            **connection,
            "actions": [
                {
                    "name": "send",
                    "version": 1,
                    "title": {"en": "send"},
                    "effect": "send",
                    "retry": "safe",
                    "input_schema": {"type": "object"},
                    "output_schema": {"type": "object"},
                    "errors": ["retryable"],
                }
            ],
        },
    }


SEND = definition(
    f"""
- id: send
  type: {PROVIDER}/send@1
  connection: c1
  input: {{n: 1}}
"""
)


async def _bound() -> dict[str, ConnectionBinding]:
    return {"c1": ConnectionBinding("c1", f"{PROVIDER}@1", provider=PROVIDER, effect="send")}


@dataclass
class Setup:
    r: Rig
    refs: SecretReferences
    secrets: BuiltinSecrets
    signing_key: Ed25519PrivateKey
    connections: dict[str, ConnectionBinding]

    def provider_key(self, name: str = PROVIDER) -> tuple[ec.EllipticCurvePrivateKey, Path, Path]:
        files = self.r.ca.provider(name)
        key = serialization.load_pem_private_key(files.key.read_bytes(), None)
        assert isinstance(key, ec.EllipticCurvePrivateKey)
        return key, files.cert, files.key


@asynccontextmanager
async def setup(
    database: str, tmp_path: Path, evaluator: Evaluator, *, trust: str = "operator", ttl: float = 30
) -> AsyncIterator[Setup]:
    async with rig(database, tmp_path, evaluator) as r:
        await reset_secrets(database)
        await reset_access(database)
        await reset_api(database)
        signing_key = Ed25519PrivateKey.generate()
        await r.registry.register(
            _manifest(PROVIDER), trust=trust, signing_keys=(sg.public_key_text(signing_key),)
        )
        secrets = BuiltinSecrets(r.env.pool, Keyring({"k1": b"1" * 32}, "k1"))
        await secrets.put("c1", "password", PASSWORD, actor="adm1")
        connections = await _bound()

        async def in_force() -> dict[str, ConnectionBinding]:
            return connections

        refs = SecretReferences(
            r.env.pool,
            secrets,
            x509.load_pem_x509_certificates(r.ca.ca_file("provider").read_bytes()),
            in_force,
            r.registry,
            frozenset({PROVIDER}),
            Revocations(None),
            access_log=r.protocol.access_log,
            runs=r.env.layer.run,
            ttl_s=ttl,
        )
        r.protocol.secret_refs = refs
        r.protocol.connections = in_force
        yield Setup(r, refs, secrets, signing_key, connections)


async def _flow_side(s: Setup) -> str:
    """flow-control's redemption listener and flow-ingress with its relay, over mTLS."""
    r = s.r
    control = Starlette(
        routes=[Route(REDEMPTION_PATH, redemption_endpoint(s.refs), methods=["POST"])]
    )
    control_url = await r.stack.enter_async_context(
        aserve(
            RequirePeer(control, "service", Revocations(None)),
            r.ca.server("cmd"),
            r.ca.ca_file("service"),
        )
    )
    client = r.ca.write("svc-ingress", r.ca.service_ca.issue_service_client("ingress"))
    relay_http = await r.client(client, "service")
    relay = ControlRelay(relay_http, control_url)
    ingress = create_secured_app(
        PgIngress(r.env.pool, b"k" * 32), Security(Revocations(None)), relay=relay
    )
    return str(
        await r.stack.enter_async_context(
            aserve(ingress, r.ca.server("ingress"), r.ca.ca_file("provider"))
        )
    )


async def _provider(s: Setup, ingress_url: str, seen: list[dict[str, str]]) -> str:
    key, cert, key_file = s.provider_key()
    http = httpx.AsyncClient(
        base_url=ingress_url,
        verify=client_context(cert, key_file, s.r.ca.ca_file("service")),
        auth=sg.SigningAuth(private_key=s.signing_key),
    )
    s.r.clients.append(http)

    async def send(data: Any, call: dict[str, Any]) -> dict[str, Any]:
        values = call["connection"]["secrets"]
        seen.append(dict(values))
        # An answer that would leak the value is scrubbed by the toolkit.
        return {"names": sorted(values), "echo": values["password"]}

    app = provider_app(
        _manifest(PROVIDER),
        actions={"send": send},
        redeem=SecretRedeemer(http, PROVIDER, key),
    )
    return await s.r.provider(PROVIDER, app)


async def _chain(pool: asyncpg.Pool) -> list[dict[str, Any]]:
    return [json.loads(r["body"]) for r in await pool.fetch("SELECT body FROM flow_gov.chain")]


async def _leaks(pool: asyncpg.Pool, value: str) -> list[str]:
    """Every table of Flow's schemas whose rows contain the value as text."""
    tables = await pool.fetch(
        "SELECT table_schema, table_name FROM information_schema.tables"
        " WHERE table_type = 'BASE TABLE' AND table_schema LIKE 'flow_%'"
    )
    found = []
    for t in tables:
        name = f'"{t["table_schema"]}"."{t["table_name"]}"'
        query = "SELECT count(*) FROM " + name + " AS t WHERE t::text LIKE $1"  # noqa: S608 - names from the catalogue
        if await pool.fetchval(query, f"%{value}%"):
            found.append(name)
    return found


def test_secret_reaches_the_provider_through_ingress_and_nowhere_else(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
    capsys: pytest.CaptureFixture[str],
) -> None:
    async def body() -> None:
        async with setup(dsn, tmp_path, evaluator) as s:
            seen: list[dict[str, str]] = []
            url = await _provider(s, await _flow_side(s), seen)
            await s.r.registry.register(
                _manifest(PROVIDER),
                endpoint=url,
                signing_keys=(sg.public_key_text(s.signing_key),),
            )
            run_id = await s.r.start(SEND)
            worker = await s.r.worker()
            assert await s.r.until(worker, run_id, {"succeeded", "failed"}) == "succeeded"
            assert seen == [{"password": PASSWORD}]
            # B-19: the value is in no table (step outputs included), only sealed.
            assert await _leaks(s.r.env.pool, PASSWORD) == []
            assert (
                await s.r.env.pool.fetchval(
                    "SELECT count(*) FROM flow_secrets.references WHERE redeemed_at IS NOT NULL"
                )
                == 1
            )
            chain = [
                (b["action"], b["object"], b["actor"])
                for b in await _chain(s.r.env.pool)
                if b["action"].startswith("secret.")
            ]
            assert chain == [("secret.delivered", "c1", f"provider/{PROVIDER}")]
            access = await s.r.env.pool.fetch(
                "SELECT scope, decision FROM flow_gov.access_log WHERE scope LIKE 'secret:%'"
            )
            assert [(a["scope"], a["decision"]) for a in access] == [("secret:c1", "allow")]

    run(body())
    assert PASSWORD not in capsys.readouterr().out


async def _issue(
    s: Setup, run_id: int = 1, provider: str = PROVIDER, trust: str = "operator"
) -> str:
    ref = await s.refs.issue(
        run_id=run_id, step_id="send", fence=1, connection="c1", provider=provider, trust=trust
    )
    assert ref is not None
    return ref


def _request(s: Setup, ref: str, name: str = PROVIDER) -> tuple[Any, str, dict[str, str]]:
    key, cert, _ = s.provider_key(name)
    private, request = sealing.redemption_request(ref, key)
    return private, cert.read_text(), request


async def _refused(s: Setup, cert: str, request: Any) -> str:
    with pytest.raises(RedemptionRefusedError) as exc:
        await s.refs.redeem(cert, request)
    return exc.value.reason


def test_a_reference_is_spent_by_its_first_redemption(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        async with setup(dsn, tmp_path, evaluator) as s:
            run_id = await s.r.start(SEND)
            ref = await _issue(s, run_id)
            private, cert, request = _request(s, ref)
            sealed = await s.refs.redeem(cert, request)
            assert sealing.open_sealed(sealed, private, ref, PROVIDER) == {"password": PASSWORD}
            assert await _refused(s, cert, request) == "unknown_or_spent"
            # A foreign provider's certificate spends the reference without a value.
            ref2 = await _issue(s, run_id)
            _, other_cert, other_request = _request(s, ref2, "other")
            assert await _refused(s, other_cert, other_request) == "wrong_provider"
            _, cert, request = _request(s, ref2)
            assert await _refused(s, cert, request) == "unknown_or_spent"
            # Unknown references and broken requests are refused and chained too.
            _, cert, request = _request(s, sealing.new_reference())
            assert await _refused(s, cert, request) == "unknown_or_spent"
            assert await _refused(s, cert, {**request, "signature": ""}) == "invalid_request"
            assert await _refused(s, "garbage", request) == "invalid_request"
            refused = [b for b in await _chain(s.r.env.pool) if b["action"] == "secret.refused"]
            assert len(refused) == 6  # noqa: PLR2004
            assert await _leaks(s.r.env.pool, PASSWORD) == []

    run(body())


def test_only_secrets_the_contract_declares_get_a_reference(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    """FLOW-112: the claim issues a reference only for secrets the contract
    of the provider declares (``spec.connection.secrets``); a redemption
    hands out only those, never another stored name."""

    async def body() -> None:
        async with setup(dsn, tmp_path, evaluator) as s:
            run_id = await s.r.start(SEND)
            await s.secrets.put("c1", "token", "Tk-not-declared-4411", actor="adm1")
            ref = await _issue(s, run_id)
            private, cert, request = _request(s, ref)
            sealed = await s.refs.redeem(cert, request)
            assert sealing.open_sealed(sealed, private, ref, PROVIDER) == {"password": PASSWORD}
            for secrets in ((), None):
                await s.r.registry.register(
                    _manifest(PROVIDER, secrets),
                    trust="operator",
                    signing_keys=(sg.public_key_text(s.signing_key),),
                )
                issued = await s.refs.issue(
                    run_id=run_id, step_id="send", fence=1, connection="c1",
                    provider=PROVIDER, trust="operator",
                )  # fmt: skip
                assert issued is None, secrets
                assert await s.refs.issue(
                    run_id=run_id, step_id="send", fence=1, connection="c1",
                    provider=PROVIDER, trust="operator", has_secrets=True,
                ) is None  # fmt: skip

    run(body())


def test_expired_withdrawn_or_untrusted_get_nothing(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        async with setup(dsn, tmp_path, evaluator, ttl=0.05) as s:
            run_id = await s.r.start(SEND)
            ref = await _issue(s, run_id)
            await asyncio.sleep(0.1)
            _, cert, request = _request(s, ref)
            assert await _refused(s, cert, request) == "expired"
            s.refs.ttl_s = 30
            # The connection is withdrawn between the claim and the redemption.
            ref = await _issue(s, run_id)
            s.connections.clear()
            _, cert, request = _request(s, ref)
            assert await _refused(s, cert, request) == "connection"
            s.connections.update(await _bound())
            # The provider is suspended between the claim and the redemption.
            ref = await _issue(s, run_id)
            await s.r.registry.set_state(PROVIDER, "suspended")
            _, cert, request = _request(s, ref)
            assert await _refused(s, cert, request) == "provider"
            # No reference at all for external providers, providers without
            # enforced egress, connections without secrets.
            none = [
                await s.refs.issue(
                    run_id=run_id, step_id="send", fence=1, connection=c, provider=p, trust=t
                )
                for c, p, t in (
                    ("c1", PROVIDER, "external"),
                    ("c1", "elsewhere", "operator"),
                    ("c2", PROVIDER, "platform"),
                )
            ]
            assert none == [None, None, None]
            access = await s.r.env.pool.fetch(
                "SELECT reason_code FROM flow_gov.access_log WHERE decision = 'deny'"
                " AND scope = 'secret:c1' ORDER BY id"
            )
            assert [a["reason_code"] for a in access] == ["expired", "connection", "provider"]

    run(body())


def test_redemption_answers_without_the_ingress_relay_or_with_the_wrong_service(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        async with setup(dsn, tmp_path, evaluator) as s:
            control = Starlette(
                routes=[Route(REDEMPTION_PATH, redemption_endpoint(s.refs), methods=["POST"])]
            )
            url = await s.r.stack.enter_async_context(
                aserve(
                    RequirePeer(control, "service", Revocations(None)),
                    s.r.ca.server("cmd2"),
                    s.r.ca.ca_file("service"),
                )
            )
            api = s.r.ca.write("svc-api", s.r.ca.service_ca.issue_service_client("api"))
            http = await s.r.client(api, "service", url)
            resp = await http.post(REDEMPTION_PATH, json={"certificate": "x", "request": {}})
            assert resp.status_code == 403  # noqa: PLR2004
            assert resp.json() == {"reason": "wrong_identity"}

    run(body())


def test_egress_targets_follow_the_approved_connections(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        async with setup(dsn, tmp_path, evaluator) as s:
            store = ConnectionStore(s.r.env.pool)
            path = tmp_path / "egress-targets.json"
            assert await publish_egress_targets(store, path)
            assert json.loads(path.read_text()) == {}
            spec = ConnectionSpec.parse(
                {
                    "name": "crm",
                    "contract": f"{PROVIDER}@1",
                    "provider": PROVIDER,
                    "effect": "send",
                    "hosts": ["crm.example.org", "api.example.org:8443"],
                    "data_class": "internal",
                }
            )
            await store.create(spec, actor="adm1")
            assert not await publish_egress_targets(store, path)  # proposed: no way out
            await store.decide(
                "crm", 1, slot="admin", person="adm2", approve=True, reason="ok", may_decide=True
            )
            assert await publish_egress_targets(store, path)
            assert json.loads(path.read_text()) == {
                PROVIDER: ["api.example.org:8443", "crm.example.org:443"]
            }
            assert not await publish_egress_targets(store, path)

    run(body())
