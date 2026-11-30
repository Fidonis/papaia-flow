"""Built-in secret store and the OpenBao/Vault KV v2 driver (SE-21, SE-22, SE-25,
T-08, T-12, T-23; ADR 0051).

The database tests need ``FLOW_TEST_DSN`` (``make test-db``).
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
from api_support import reset_access, reset_api, reset_governance
from contract_support import reset_contract
from engine_support import dsn, engine, run  # noqa: F401
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from papaia_flow_contract.roles import provision_role
from papaia_flow_engine import pool as engine_pool
from papaia_flow_services.api_store import api_grants
from papaia_flow_services.secret_store import (
    BuiltinSecrets,
    Keyring,
    OpenBaoSecrets,
    Secret,
    SecretError,
    SecretUnavailableError,
    migrate_secrets,
)

K1, K2 = b"1" * 32, b"2" * 32
PASSWORD = "s3cr3t-Value-for-the-test"  # noqa: S105 - test value


async def _reset(dsn: str) -> None:  # noqa: F811
    con = await engine_pool.connect(dsn)
    try:
        await con.execute(
            "DROP SCHEMA IF EXISTS flow_secrets CASCADE;"
            " DROP TABLE IF EXISTS public.flow_secrets_migrations"
        )
        await migrate_secrets(con)
    finally:
        await con.close()


@asynccontextmanager
async def store(dsn: str, keyring: Keyring) -> AsyncIterator[BuiltinSecrets]:  # noqa: F811
    async with engine(dsn) as env:
        await _reset(dsn)
        yield BuiltinSecrets(env.pool, keyring)


# -- keyring --------------------------------------------------------------------------


def test_keyring_checks_keys_and_files(tmp_path: Path) -> None:
    with pytest.raises(SecretError, match="32 bytes"):
        Keyring({"k1": b"short"}, "k1")
    with pytest.raises(SecretError, match="not in the keyring"):
        Keyring({"k1": K1}, "k2")
    with pytest.raises(SecretError, match="key id"):
        Keyring({"K 1": K1}, "K 1")
    path = tmp_path / "k1.key"
    path.write_bytes(K1)
    path.chmod(0o640)
    with pytest.raises(SecretError, match="readable by others"):
        Keyring.load(tmp_path, "k1")
    path.chmod(0o600)
    ring = Keyring.load(tmp_path, "k1")
    assert ring.key("k1") == K1
    assert "1111" not in repr(ring)


def test_secret_never_shows_its_value() -> None:
    secret = Secret(PASSWORD)
    assert PASSWORD not in repr(secret)
    assert PASSWORD not in str(secret)
    assert PASSWORD not in f"{secret!r} {secret}"
    assert secret.value == PASSWORD


# -- built-in store -------------------------------------------------------------------


def test_put_read_and_names_without_values(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with store(dsn, Keyring({"k1": K1}, "k1")) as s:
            meta = await s.put("crm-db", "password", PASSWORD, actor="P-adm")
            assert (meta["version"], meta["name"]) == (1, "password")
            assert PASSWORD not in repr(meta)
            assert (await s.read("crm-db", "password")).value == PASSWORD
            again = await s.put("crm-db", "password", PASSWORD + "2", actor="P-adm")
            assert again["version"] == 2  # noqa: PLR2004
            listed = await s.names("crm-db")
            assert [n["name"] for n in listed] == ["password"]
            assert PASSWORD not in repr(listed)
            # Nothing in the database is the value or the data key in clear.
            raw = await s.pool.fetch(
                "SELECT d.wrapped, v.sealed FROM flow_secrets.data_keys d"
                " JOIN flow_secrets.secret_values v USING (connection)"
            )
            for row in raw:
                assert PASSWORD.encode() not in row["sealed"]
            with pytest.raises(SecretError) as missing:
                await s.read("crm-db", "token")
            assert PASSWORD not in str(missing.value)
            assert await s.delete("crm-db", "password") is True
            assert await s.delete("crm-db", "password") is False
            with pytest.raises(SecretError):
                await s.put("crm-db", "password", "", actor="P-adm")
            with pytest.raises(SecretError, match="secret name"):
                await s.put("crm-db", "Pass word", "x", actor="P-adm")

    run(body())


def test_sealed_value_is_bound_to_its_connection_and_name(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with store(dsn, Keyring({"k1": K1}, "k1")) as s:
            await s.put("a", "password", PASSWORD, actor="x")
            await s.put("b", "password", "other", actor="x")
            await s.put("a", "token", "t", actor="x")
            # Moving a sealed value to another name or connection does not open it.
            await s.pool.execute(
                "UPDATE flow_secrets.secret_values SET (nonce, sealed) ="
                " (SELECT nonce, sealed FROM flow_secrets.secret_values"
                "  WHERE connection = 'a' AND name = 'password')"
                " WHERE connection = 'a' AND name = 'token'"
            )
            with pytest.raises(SecretError, match="does not open"):
                await s.read("a", "token")
            await s.pool.execute(
                "UPDATE flow_secrets.data_keys SET (nonce, wrapped) ="
                " (SELECT nonce, wrapped FROM flow_secrets.data_keys WHERE connection = 'a')"
                " WHERE connection = 'b'"
            )
            with pytest.raises(SecretError, match="does not open"):
                await s.read("b", "password")

    run(body())


def test_master_key_rotation_online_without_interruption(dsn: str) -> None:  # noqa: F811
    """T-12: a second master key, rotation while reads go on, old key retired."""

    async def body() -> None:
        async with store(dsn, Keyring({"k1": K1}, "k1")) as old:
            names = [f"c{i}" for i in range(30)]
            for name in names:
                await old.put(name, "password", f"v-{name}", actor="x")
            new = BuiltinSecrets(old.pool, Keyring({"k1": K1, "k2": K2}, "k2"))
            failures: list[str] = []
            reads = 0
            done = asyncio.Event()

            async def reader() -> None:
                nonlocal reads
                while not done.is_set():
                    for name in names:
                        try:
                            got = await new.read(name, "password")
                            if got.value != f"v-{name}":
                                failures.append(name)
                        except SecretError as exc:  # pragma: no cover - the failure case
                            failures.append(str(exc))
                        reads += 1
                    await asyncio.sleep(0)

            task = asyncio.create_task(reader())
            await asyncio.sleep(0.05)
            rotated = await new.rotate_master()
            await asyncio.sleep(0.05)
            done.set()
            await task
            assert (rotated, failures) == (30, [])
            assert reads > len(names)
            assert await new.kids_in_use() == {"k2"}
            # k1 retired: a keyring without it reads every value.
            retired = BuiltinSecrets(old.pool, Keyring({"k2": K2}, "k2"))
            for name in names:
                assert (await retired.read(name, "password")).value == f"v-{name}"
            assert await retired.rotate_master() == 0

    run(body())


def test_data_key_rotation_seals_values_again(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with store(dsn, Keyring({"k1": K1}, "k1")) as s:
            await s.put("crm", "password", PASSWORD, actor="x")
            await s.put("crm", "user", "flow", actor="x")
            before = await s.pool.fetchval(
                "SELECT wrapped FROM flow_secrets.data_keys WHERE connection = 'crm'"
            )
            assert await s.rotate_data_key("crm") == 2  # noqa: PLR2004
            after = await s.pool.fetchval(
                "SELECT wrapped FROM flow_secrets.data_keys WHERE connection = 'crm'"
            )
            assert before != after
            assert (await s.read("crm", "password")).value == PASSWORD
            assert (await s.read("crm", "user")).value == "flow"

    run(body())


def test_flow_api_role_has_no_privilege_on_secrets(dsn: str) -> None:  # noqa: F811
    """SE-22: the API process cannot read secrets, even by mistake."""

    async def body() -> None:
        async with engine(dsn) as env:
            await reset_contract(dsn)
            await reset_governance(dsn)
            await reset_api(dsn)
            await reset_access(dsn)
            await _reset(dsn)
            async with env.pool.acquire() as con:
                await provision_role(
                    con, "flow_api_secret_check", "pw-long-enough-for-roles", api_grants
                )
                checks = await con.fetchrow(
                    "SELECT has_schema_privilege('flow_api_secret_check', 'flow_secrets', 'USAGE')"
                    " AS schema, has_table_privilege('flow_api_secret_check',"
                    " 'flow_secrets.secret_values', 'SELECT') AS secret_values,"
                    " has_table_privilege('flow_api_secret_check', 'flow_secrets.data_keys',"
                    " 'SELECT') AS data_keys"
                )
            assert dict(checks) == {"schema": False, "secret_values": False, "data_keys": False}

    run(body())


# -- OpenBao / Vault KV v2 ------------------------------------------------------------


def _bao(state: dict[str, Any]) -> Starlette:
    async def login(request: Request) -> JSONResponse:
        body = await request.json()
        state["logins"] += 1
        if body != {"role": "flow-control", "jwt": "workload-jwt"}:
            return JSONResponse({"errors": ["denied"]}, status_code=400)
        token = f"t{state['logins']}"
        state["valid"] = token
        return JSONResponse({"auth": {"client_token": token}})

    async def read(request: Request) -> JSONResponse:
        if request.headers.get("X-Vault-Token") != state["valid"]:
            return JSONResponse({"errors": ["permission denied"]}, status_code=403)
        name = request.path_params["connection"]
        if name not in state["data"]:
            return JSONResponse({"errors": []}, status_code=404)
        return JSONResponse({"data": {"data": state["data"][name], "metadata": {"version": 3}}})

    return Starlette(
        routes=[
            Route("/v1/auth/jwt/login", login, methods=["POST"]),
            Route("/v1/secret/data/flow/{connection}", read),
        ]
    )


def test_openbao_driver_logs_in_with_the_workload_identity(tmp_path: Path) -> None:
    jwt = tmp_path / "token"
    jwt.write_text("workload-jwt\n")
    state: dict[str, Any] = {"logins": 0, "valid": "", "data": {"crm": {"password": PASSWORD}}}

    async def body() -> None:
        transport = httpx.ASGITransport(app=_bao(state))
        async with httpx.AsyncClient(transport=transport, base_url="https://bao") as http:
            bao = OpenBaoSecrets(http, jwt, role="flow-control")
            assert (await bao.read("crm", "password")).value == PASSWORD
            assert (await bao.read("crm", "password")).value == PASSWORD
            assert state["logins"] == 1
            state["valid"] = "expired-elsewhere"  # the token expired: one new login
            assert (await bao.read("crm", "password")).value == PASSWORD
            assert state["logins"] == 2  # noqa: PLR2004
            with pytest.raises(SecretError) as missing:
                await bao.read("crm", "token")
            assert not isinstance(missing.value, SecretUnavailableError)
            with pytest.raises(SecretError):
                await bao.read("none", "password")
            assert PASSWORD not in repr(bao)

    run(body())


def test_openbao_unreachable_fails_without_fallback(tmp_path: Path) -> None:
    """T-23: the store does not answer; the read fails, nothing falls back."""
    jwt = tmp_path / "token"
    jwt.write_text("workload-jwt")

    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    async def body() -> None:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(refuse), base_url="https://bao"
        ) as http:
            with pytest.raises(SecretUnavailableError, match="not reachable"):
                await OpenBaoSecrets(http, jwt, role="flow-control").read("crm", "password")
        missing = OpenBaoSecrets(httpx.AsyncClient(), tmp_path / "none", role="flow-control")
        with pytest.raises(SecretUnavailableError, match="not readable"):
            await missing.read("crm", "password")
        await missing.http.aclose()

    run(body())
