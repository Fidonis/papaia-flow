"""The signing keys of the issuer (:class:`papaia_flow_services.oidc.Jwks`):
requests that arrive during a fetch wait for it, and tokens with an unknown
``kid`` cause no storm of fetches."""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Callable
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric import ec

from papaia_flow_services import oidc
from papaia_flow_services.oidc import Jwks


def _jwk(kid: str) -> dict[str, Any]:
    n = ec.generate_private_key(ec.SECP256R1()).public_key().public_numbers()
    x, y = (_b64(v.to_bytes(32, "big")) for v in (n.x, n.y))
    return {"kty": "EC", "crv": "P-256", "kid": kid, "use": "sig", "x": x, "y": y}


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


class Issuer:
    """Answers the JWKS address; ``open`` holds an answer back."""

    def __init__(self, *kids: str) -> None:
        self.keys = [_jwk(k) for k in kids]
        self.fetches = 0
        self.fail: Callable[[], httpx.Response] | None = None
        self.open = asyncio.Event()
        self.open.set()
        self.now = 1000.0
        self.http = httpx.AsyncClient(transport=httpx.MockTransport(self.answer))
        self.jwks = Jwks("https://idp/keys", self.http, clock=lambda: self.now)

    async def answer(self, _: httpx.Request) -> httpx.Response:
        self.fetches += 1
        await self.open.wait()
        if self.fail is not None:
            return self.fail()
        return httpx.Response(200, json={"keys": self.keys})


def _unreachable() -> httpx.Response:
    raise httpx.ConnectError("no answer")


async def _asked(issuer: Issuer, *kids: str) -> list[bool]:
    """Whether each of ``kids`` was found, all asked while one fetch runs."""
    issuer.open.clear()
    tasks = [asyncio.create_task(issuer.jwks(k)) for k in kids]
    await asyncio.sleep(0.01)
    issuer.open.set()
    return [k is not None for k in await asyncio.gather(*tasks)]


def test_requests_during_the_first_fetch_wait_for_it() -> None:
    async def body() -> None:
        issuer = Issuer("a")
        assert await _asked(issuer, "a", "a", "a") == [True, True, True]
        assert issuer.fetches == 1

    asyncio.run(body())


def test_requests_during_the_fetch_after_a_key_change_wait_for_it() -> None:
    async def body() -> None:
        issuer = Issuer("a")
        assert await issuer.jwks("a") is not None
        issuer.keys, issuer.now = [_jwk("a"), _jwk("b")], issuer.now + 3600
        assert await _asked(issuer, "b", "b", "a") == [True, True, True]
        assert issuer.fetches == 2

    asyncio.run(body())


def test_a_known_key_never_waits() -> None:
    async def body() -> None:
        issuer = Issuer("a")
        await issuer.jwks("a")
        issuer.now += 3600
        issuer.open.clear()
        waits = asyncio.create_task(issuer.jwks("made-up"))
        await asyncio.sleep(0.01)
        assert await asyncio.wait_for(issuer.jwks("a"), 0.5) is not None
        issuer.open.set()
        assert await waits is None

    asyncio.run(body())


def test_made_up_kids_cause_no_storm_and_block_a_key_change_only_shortly() -> None:
    async def body() -> None:
        issuer = Issuer("a")
        await issuer.jwks("a")
        issuer.now += 3600
        for n in range(200):
            assert await issuer.jwks(f"made-up-{n}") is None
        assert issuer.fetches == 2
        # The issuer changes its keys right after such a fetch.
        issuer.keys = [_jwk("a"), _jwk("b")]
        issuer.now += 5.0
        assert await issuer.jwks("b") is not None
        assert issuer.fetches == 3

    asyncio.run(body())


@pytest.mark.parametrize(
    "fail",
    [
        _unreachable,
        lambda: httpx.Response(503),
        lambda: httpx.Response(200, text="<html>"),
        lambda: httpx.Response(200, json=[]),
        lambda: httpx.Response(200, json={"keys": None}),
        lambda: httpx.Response(200, json={"keys": []}),
    ],
)
def test_a_failed_fetch_is_no_refusal_and_is_tried_again_soon(
    fail: Callable[[], httpx.Response],
) -> None:
    async def body() -> None:
        issuer = Issuer("a")
        issuer.fail = fail
        # Without any key nobody can say that a token is not valid.
        for _ in range(3):
            with pytest.raises(httpx.HTTPError):
                await issuer.jwks("a")
        assert issuer.fetches == 1
        issuer.fail, issuer.now = None, issuer.now + 1.0
        assert await issuer.jwks("a") is not None

    asyncio.run(body())


def test_a_failed_fetch_keeps_the_keys_that_are_known() -> None:
    async def body() -> None:
        issuer = Issuer("a")
        await issuer.jwks("a")
        issuer.now += 3600
        issuer.fail = _unreachable
        assert await issuer.jwks("b") is None
        assert await issuer.jwks("a") is not None

    asyncio.run(body())


def test_an_issuer_that_hangs_holds_requests_for_a_limited_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def body() -> None:
        issuer = Issuer("a")
        issuer.open.clear()
        monkeypatch.setattr(oidc, "JWKS_TIMEOUT_S", 0.05)
        asked = [asyncio.wait_for(issuer.jwks("a"), 2.0) for _ in range(3)]
        found = await asyncio.gather(*asked, return_exceptions=True)
        assert all(isinstance(e, httpx.HTTPError) for e in found)
        assert issuer.fetches == 1

    asyncio.run(body())


def test_a_request_that_is_given_up_does_not_end_the_fetch_for_the_others() -> None:
    async def body() -> None:
        issuer = Issuer("a")
        issuer.open.clear()
        first = asyncio.create_task(issuer.jwks("a"))
        await asyncio.sleep(0.01)
        second = asyncio.create_task(issuer.jwks("a"))
        await asyncio.sleep(0.01)
        first.cancel()
        await asyncio.sleep(0.01)
        issuer.open.set()
        assert await second is not None
        assert issuer.fetches == 1

    asyncio.run(body())
