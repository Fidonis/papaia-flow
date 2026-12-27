"""flow-api as its process builds it binds the approved connections (SE-23,
FLO-33; ADR 0052 and its addendum).

The API is built by :func:`papaia_flow_services.api_service.build_api`, the
factory of the process, on a pool with the database role of flow-api; its
commands go to an in-process flow-control. Connections are proposed and
decided over the API by distinct persons, as in an installation.

Needs ``FLOW_TEST_DSN`` (``make test-db``).
"""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import asyncpg
import httpx
import pytest
from api_support import RIG_DEPUTY, ApiRig, api_rig, auth, folders_on_demand
from engine_support import dsn, run  # noqa: F401 - fixture
from test_oidc import ISSUER, KEY, jwk

from papaia_flow_engine import pool as engine_pool
from papaia_flow_interpreter.evaluator import Evaluator
from papaia_flow_release.environment import ConnectionBinding, Environment
from papaia_flow_services import api_service
from papaia_flow_services.api import PREFIX, FlowApi
from papaia_flow_services.api_store import api_grants
from papaia_flow_services.commands import LocalControl
from papaia_flow_services.control import load_environment

ROLE = "flow_api_wired"
NAME = "sa-stock-files"
SECRET = "tok-Wired-Secret-0815"  # noqa: S105 - test value
# The connection of the acceptance stock (FLOW-090, SA-09 to SA-11).
STOCK = {
    "name": NAME,
    "contract": "files@1",
    "provider": "files",
    "effect": "write",
    "hosts": ["provider-files"],
    "data_class": "internal",
}
UNKNOWN = "FLOW-REL-UNKNOWN-CONNECTION"


def workflow(name: str, connection: str = NAME) -> str:
    return (
        "apiVersion: flow.papaia/v1beta1\nkind: Workflow\n"
        f"metadata: {{name: {name}, folder: demo}}\n"
        "spec:\n  data_class: internal\n"
        "  run_as: {mode: service, identity: svc-flow-demo}\n"
        "  triggers:\n    - id: start\n      type: manual@1\n"
        "  steps:\n"
        "    - id: write\n      type: files/write_file@1\n"
        f"      connection: {connection}\n"
        '      input: {path: "out/a.txt", text: "hello"}\n'
        "    - id: done\n      type: end@1\n      outcome: succeeded\n"
    )


def _process_env(tmp_path: Path) -> dict[str, str]:
    """Settings of the flow-api process: the installation file names the
    connection ``files`` (as standalone does) and the issuer of the tests."""
    path = tmp_path / "environment.json"
    path.write_text(
        json.dumps(
            {
                "name": "dev",
                "connections": {"files": {"contract": "files@1", "endpoint": "provider-files"}},
            }
        ),
        "utf-8",
    )
    return {
        "FLOW_ENVIRONMENT": str(path),
        "FLOW_OIDC_ISSUER": ISSUER,
        "FLOW_OIDC_JWKS_URL": "https://idp.invalid/certs",
        "FLOW_OIDC_AUDIENCE": "flow",
    }


async def _role(pool: asyncpg.Pool) -> None:
    async with pool.acquire() as con:
        if await con.fetchval("SELECT 1 FROM pg_roles WHERE rolname = $1", ROLE):
            await con.execute(f"DROP OWNED BY {ROLE} CASCADE")
            await con.execute(f"DROP ROLE {ROLE}")
        await con.execute(f"CREATE ROLE {ROLE} NOLOGIN")
        for stmt in api_grants(ROLE):
            await con.execute(stmt)


async def _as_api(con: asyncpg.Connection) -> None:
    await engine_pool.init_connection(con)
    await con.execute(f"SET ROLE {ROLE}")


@dataclass
class Wired:
    owner: ApiRig  # flow-control side (in process) and the owner's pool
    api: FlowApi  # built by the factory of the flow-api process
    http: httpx.AsyncClient
    pool: asyncpg.Pool  # the pool of flow-api (its own role)
    process_env: dict[str, str]

    @property
    def control(self) -> LocalControl:
        control = self.owner.api.control
        assert isinstance(control, LocalControl)
        return control

    async def propose(self, **change: Any) -> dict[str, Any]:
        answer = await self.http.post(
            PREFIX + "/connections",
            json={**STOCK, **change},
            headers=auth("flow-admin", sub="cem", key=str(uuid.uuid4())),
        )
        assert answer.status_code == 201, answer.text  # noqa: PLR2004
        created: dict[str, Any] = answer.json()
        return created

    async def decide(
        self, version: int, *, decision: str = "approve", name: str = NAME
    ) -> dict[str, Any]:
        answer = await self.http.post(
            f"{PREFIX}/connections/{name}/versions/{version}/decision",
            json={"slot": "admin", "decision": decision, "reason": "checked"},
            headers=auth("flow-admin", sub="dora", key=str(uuid.uuid4())),
        )
        assert answer.status_code == 200, answer.text  # noqa: PLR2004
        decided: dict[str, Any] = answer.json()
        return decided

    async def put_secret(self, name: str, value: str, lang: str = "en") -> httpx.Response:
        return await self.http.post(
            f"{PREFIX}/connections/{NAME}/secrets",
            json={"name": name, "value": value},
            headers={
                **auth("flow-admin", sub="cem", key=str(uuid.uuid4())),
                "Accept-Language": lang,
            },
        )

    async def release(self, text: str) -> httpx.Response:
        await self.owner.deputy()
        return await self.http.post(
            PREFIX + "/releases",
            json={"definition": text, "deputy": RIG_DEPUTY},
            headers=auth("flow-author", "flow-admin", sub="cem", key=str(uuid.uuid4())),
        )


def _jwks(_: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json={"keys": [jwk(KEY)]})


@asynccontextmanager
async def wired(dsn: str, tmp_path: Path) -> AsyncIterator[Wired]:  # noqa: F811
    process_env = _process_env(tmp_path)
    base = load_environment(process_env["FLOW_ENVIRONMENT"])
    evaluator = Evaluator()
    try:
        async with api_rig(dsn, base, shipped=("files",)) as owner, AsyncExitStack() as stack:
            await _role(owner.env.pool)
            pool = await asyncpg.create_pool(owner.env.dsn, min_size=1, max_size=4, init=_as_api)
            stack.push_async_callback(pool.close)
            jwks_http = await stack.enter_async_context(
                httpx.AsyncClient(transport=httpx.MockTransport(_jwks))
            )
            api = api_service.build_api(
                process_env,
                pool,
                owner.api.control,
                jwks_http=jwks_http,
                evaluator=evaluator,
                refused=lambda _: None,
            )
            folders_on_demand(api, owner.env.pool)
            http = await stack.enter_async_context(
                httpx.AsyncClient(transport=httpx.ASGITransport(app=api.app()), base_url="http://f")
            )
            yield Wired(owner, api, http, pool, process_env)
            async with owner.env.pool.acquire() as con:
                await con.execute(f"DROP OWNED BY {ROLE} CASCADE")
                await con.execute(f"DROP ROLE {ROLE}")
    finally:
        evaluator.close()


def _issues(answer: httpx.Response) -> list[tuple[str, str]]:
    return [(i["code"], i["path"]) for i in answer.json().get("issues", [])]


def _refused_as_unknown(answer: httpx.Response) -> None:
    assert answer.status_code == 422, answer.text  # noqa: PLR2004
    assert answer.json()["code"] == "FLOW-API-DEFINITION-INVALID"
    assert (UNKNOWN, "/spec/steps/0/connection") in _issues(answer)


def test_a_connection_approved_over_the_api_can_be_released(dsn: str, tmp_path: Path) -> None:  # noqa: F811
    """Defect 12 of FLOW-090: proposed by one person, its slot approved by
    another, a workflow that uses it is released (201)."""

    async def body() -> None:
        async with wired(dsn, tmp_path) as w:
            created = await w.propose()
            assert created["slots"] == ["admin"]
            assert (await w.decide(created["version"]))["state"] == "approved"
            listed = await w.http.get(PREFIX + "/connections", headers=auth("flow-user"))
            assert {"name": NAME, "in_force": 1, "latest": 1, "latest_state": "approved"} in (
                listed.json()["connections"]
            )
            answer = await w.release(workflow("stock"))
            assert answer.status_code == 201, answer.text  # noqa: PLR2004
            assert answer.json()["state"] == "submitted"

    run(body())


def test_a_proposed_or_rejected_connection_stays_unknown(dsn: str, tmp_path: Path) -> None:  # noqa: F811
    async def body() -> None:
        async with wired(dsn, tmp_path) as w:
            proposed = await w.propose()
            _refused_as_unknown(await w.release(workflow("stock-proposed")))
            rejected = await w.decide(proposed["version"], decision="reject")
            assert rejected["state"] == "rejected"
            _refused_as_unknown(await w.release(workflow("stock-rejected")))
            # A rejected proposal of a new version leaves the version in force bound.
            again = await w.propose()
            await w.decide(again["version"])
            later = await w.propose(hosts=["provider-files:8443"])
            await w.decide(later["version"], decision="reject")
            kept = await w.release(workflow("stock-kept"))
            assert kept.status_code == 201, kept.text  # noqa: PLR2004

    run(body())


def test_a_version_that_leaves_force_is_unbound_at_the_next_request(
    dsn: str,  # noqa: F811
    tmp_path: Path,
) -> None:
    """No cache keeps a connection bound: the environment is read per request.
    A version leaves force only through the database (no operation revokes a
    version, ADR 0052); the next release refuses it at once."""

    async def body() -> None:
        async with wired(dsn, tmp_path) as w:
            created = await w.propose()
            await w.decide(created["version"])
            first = await w.release(workflow("stock-before"))
            assert first.status_code == 201, first.text  # noqa: PLR2004
            await w.owner.env.pool.execute(
                "UPDATE flow_api.connections SET state = 'superseded' WHERE name = $1", NAME
            )
            _refused_as_unknown(await w.release(workflow("stock-after")))

    run(body())


def test_api_and_control_bind_the_same_connections(dsn: str, tmp_path: Path) -> None:  # noqa: F811
    """Parity: for one database state flow-api and flow-control bind the same
    connections; an approved connection replaces the installation file's
    entry of the same name in both, a superseded version is replaced by the
    newer one, a proposal binds nothing."""

    async def body() -> None:
        async with wired(dsn, tmp_path) as w:
            first = await w.propose()
            await w.decide(first["version"])
            moved = await w.propose(hosts=["provider-files:8443"])
            await w.decide(moved["version"])
            same = await w.propose(name="files", hosts=["provider-files:9443"])
            await w.decide(same["version"], name="files")
            # The last command builds flow-control's environment of this
            # state, the last request flow-api's.
            await w.propose(name="pending-files")
            await w.http.get(PREFIX + "/connections", headers=auth("flow-user"))
            api_env = w.api.environment
            control_env = w.control.environment

            def shape(e: Environment) -> dict[str, tuple[Any, ...]]:
                return {n: _binding(b) for n, b in e.connections.items()}

            assert shape(api_env) == shape(control_env)
            assert set(api_env.connections) == {"files", NAME}
            assert _binding(api_env.connections[NAME]) == (
                NAME,
                "files@1",
                "files",
                "write",
                "provider-files:8443",
            )
            assert api_env.connections["files"].endpoint == "provider-files:9443"

    run(body())


def _binding(b: ConnectionBinding) -> tuple[Any, ...]:
    return (b.name, b.contract, b.provider, b.effect, b.endpoint)


def test_the_release_answer_names_the_connection_never_its_secret(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def body() -> None:
        async with wired(dsn, tmp_path) as w:
            created = await w.propose()
            # files@1 declares no secret: the value is refused and never echoed (FLOW-112).
            put = await w.put_secret("token", SECRET)
            assert put.status_code == 422, put.text  # noqa: PLR2004
            refused = await w.release(workflow("stock-secret-1"))
            _refused_as_unknown(refused)
            assert NAME in refused.text
            await w.decide(created["version"])
            released = await w.release(workflow("stock-secret-2"))
            assert released.status_code == 201, released.text  # noqa: PLR2004
            for text in (
                put.text,
                refused.text,
                released.text,
                caplog.text,
                repr(w.api.environment),
            ):
                assert SECRET not in text

    with caplog.at_level(logging.DEBUG):
        run(body())


def test_flow_api_without_a_store_refuses_to_start(dsn: str, tmp_path: Path) -> None:  # noqa: F811
    """A regression of the wiring stops the start: the connection tables
    exist, the API has no store."""

    async def body() -> None:
        async with wired(dsn, tmp_path) as w:
            await api_service.require_connections(w.pool, w.api)  # wired: starts
            w.api.connections = None
            with pytest.raises(api_service.WiringError, match="connection"):
                await api_service.require_connections(w.pool, w.api)

    run(body())


NOT_DECLARED = "FLOW-CONNECTION-SECRET-NOT-DECLARED"


def test_a_secret_the_contract_does_not_declare_is_refused(dsn: str, tmp_path: Path) -> None:  # noqa: F811
    """FLOW-112: ``files@1`` declares no secret. A secret for its connection
    is refused with a code and a German text, at ``/secrets`` and in a
    proposal (a secret field or a link to the registry); nothing is stored,
    so a run never carries a reference the provider cannot redeem."""

    async def body() -> None:
        async with wired(dsn, tmp_path) as w:
            created = await w.propose()
            await w.decide(created["version"])
            put = await w.put_secret("token", SECRET, lang="de")
            assert put.status_code == 422, put.text  # noqa: PLR2004
            assert put.json()["code"] == NOT_DECLARED
            assert put.json()["title"].startswith("Der Vertrag der Verbindung sieht kein Geheimnis")
            assert "token" in put.json()["detail"]
            assert SECRET not in put.text
            listed = await w.http.get(
                f"{PREFIX}/connections/{NAME}/secrets", headers=auth("flow-admin", sub="cem")
            )
            assert listed.json()["secrets"] == []
            for change in (
                {"secret": SECRET},
                {"config": {"registry": {"account": "a" * 32, "person": "anna"}}},
            ):
                proposed = await w.http.post(
                    PREFIX + "/connections",
                    json={**STOCK, **change},
                    headers=auth("flow-admin", sub="cem", key=str(uuid.uuid4())),
                )
                assert proposed.status_code == 422, proposed.text  # noqa: PLR2004
                assert proposed.json()["code"] == NOT_DECLARED
                assert SECRET not in proposed.text

    run(body())


def test_a_stored_secret_the_contract_does_not_declare_stops_the_release(
    dsn: str,  # noqa: F811
    tmp_path: Path,
) -> None:
    """A secret stored before FLOW-112 for a contract without secrets is
    reported by the release check, not silently carried into a run."""

    async def body() -> None:
        async with wired(dsn, tmp_path) as w:
            created = await w.propose()
            await w.decide(created["version"])
            assert w.control.secrets is not None
            await w.control.secrets.put(NAME, "token", SECRET, actor="before-the-fix")
            refused = await w.release(workflow("stock-legacy"))
            assert refused.status_code == 422, refused.text  # noqa: PLR2004
            assert refused.json()["code"] == NOT_DECLARED
            assert f"{NAME}: token" in refused.json()["detail"]
            assert SECRET not in refused.text

    run(body())
