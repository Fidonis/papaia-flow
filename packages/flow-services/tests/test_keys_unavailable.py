"""What Flow answers while it knows no signing key of the issuer: 503 with
``Retry-After``, not "not signed in"."""

from __future__ import annotations

import asyncio
import dataclasses
from pathlib import Path

import httpx
import pytest
from api_support import api_rig, auth, verifier
from engine_support import dsn, run  # noqa: F401 - fixture
from test_console import rig

from papaia_flow_services.broker import SubjectVault
from papaia_flow_services.oidc import Jwks
from papaia_flow_services.problems import ApiError
from papaia_flow_services.secret_store import Keyring

CODE = "FLOW-API-KEYS-UNAVAILABLE"


def _away(_: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("away")


def _nobody() -> Jwks:
    return Jwks("https://idp/keys", httpx.AsyncClient(transport=httpx.MockTransport(_away)))


def test_the_api_answers_503_and_when_to_come_back(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            r.api.verifier = dataclasses.replace(verifier(), keys=_nobody())
            headers = auth("flow-admin")
            for answer in (
                await r.http.get("/api/v1/runs", headers=headers),
                await r.http.get("/api/v1/me/settings", headers=headers),
                await r.http.post("/mcp/use", json={}, headers=headers),
            ):
                assert answer.status_code == 503, answer.text
                assert answer.headers["retry-after"] == "5"
                assert "www-authenticate" not in answer.headers
                assert CODE in answer.text

    run(body())


def test_a_run_of_a_person_is_not_refused_for_the_token() -> None:
    async def body() -> None:
        nobody = dataclasses.replace(verifier(), keys=_nobody())
        vault = SubjectVault(None, Keyring({"k1": b"m" * 32}, "k1"), nobody)
        token = auth("flow-user")["Authorization"].removeprefix("Bearer ")
        with pytest.raises(ApiError) as refused:
            await vault.check(token, "P-1")
        assert (refused.value.code, refused.value.status) == (CODE, 503)

    asyncio.run(body())


def test_the_sign_in_of_the_console_fails_with_503(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def nothing(_: Jwks) -> dict[str, object]:
        raise httpx.ConnectError("away")

    monkeypatch.setattr(Jwks, "_fetch", nothing)

    async def body() -> None:
        async with rig(tmp_path) as r:
            assert (await r.sign_in()).status_code == 503

    asyncio.run(body())
