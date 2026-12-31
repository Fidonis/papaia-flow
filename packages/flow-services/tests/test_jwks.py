"""The signing keys of the issuer (:class:`papaia_flow_services.oidc.Jwks`):
requests that arrive during a fetch wait for it, and tokens with an unknown
``kid`` cause no storm of fetches."""

from __future__ import annotations

import asyncio
import base64
import gzip
from collections.abc import Callable
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric import ec

from papaia_flow_contract_core.key_set import JWKS_MAX_BYTES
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


_PACKED = gzip.compress(b'{"keys": []}')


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
        issuer.keys, issuer.now = [_jwk("a"), _jwk("b")], issuer.now + 300
        assert await _asked(issuer, "b", "b", "a") == [True, True, True]
        assert issuer.fetches == 2

    asyncio.run(body())


def test_a_known_key_never_waits() -> None:
    async def body() -> None:
        issuer = Issuer("a")
        await issuer.jwks("a")
        issuer.now += 300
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
        issuer.now += 300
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
        lambda: httpx.Response(200, json={}),
        lambda: httpx.Response(200, text="[" * 60_000),
        lambda: httpx.Response(200, text=" " * JWKS_MAX_BYTES + '{"keys": []}'),
        lambda: httpx.Response(302, headers={"location": "https://elsewhere/keys"}),
        lambda: httpx.Response(200, headers={"content-encoding": "gzip"}, content=_PACKED),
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
        issuer.now += 300
        issuer.fail = _unreachable
        assert await issuer.jwks("b") is None
        assert await issuer.jwks("a") is not None

    asyncio.run(body())


def test_an_issuer_that_hangs_holds_requests_for_a_limited_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def body() -> None:
        monkeypatch.setattr(oidc, "JWKS_TIMEOUT_S", 0.05)
        issuer = Issuer("a")
        issuer.open.clear()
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


# -- keys the issuer no longer names -------------------------------------------------------


@pytest.mark.parametrize(
    "keys",
    [
        [],
        [{"kty": "EC", "kid": "a", "crv": "P-256", "x": "?", "y": "?"}],
        [{"kty": "oct", "kid": "a", "k": "AA"}, "no object"],
        [{**_jwk("a"), "use": "enc"}],
    ],
    ids=["empty", "malformed", "other kinds", "other use"],
)
def test_an_issuer_that_names_no_usable_key_has_none(keys: list[Any]) -> None:
    async def body() -> None:
        issuer = Issuer("a")
        await issuer.jwks("a")
        issuer.keys = keys
        issuer.now += oidc.JWKS_MAX_AGE_S
        assert await issuer.jwks("a") is None
        issuer.keys = [_jwk("a")]
        issuer.now += oidc.JWKS_REFRESH_S
        assert await issuer.jwks("a") is not None

    asyncio.run(body())


@pytest.mark.parametrize("answer", [{}, [], {"keys": None}, {"keys": {"a": 1}}])
def test_an_answer_that_is_no_key_set_changes_no_key(answer: Any) -> None:
    async def body() -> None:
        issuer = Issuer("a")
        await issuer.jwks("a")
        issuer.fail = lambda: httpx.Response(200, json=answer)
        issuer.now += oidc.JWKS_MAX_AGE_S
        assert await issuer.jwks("a") is not None

    asyncio.run(body())


async def _settle() -> None:
    """Let a fetch beside the requests end."""
    for _ in range(20):
        await asyncio.sleep(0)


def test_the_keys_are_read_again_beside_the_requests() -> None:
    async def body() -> None:
        issuer = Issuer("a")
        await issuer.jwks("a")
        issuer.now += oidc.JWKS_MAX_AGE_S - oidc.JWKS_EARLY_S - 1
        assert await issuer.jwks("a") is not None
        assert issuer.fetches == 1
        issuer.now += 1
        issuer.open.clear()  # the issuer is slow: nobody waits for it
        for _ in range(5):
            assert await asyncio.wait_for(issuer.jwks("a"), 0.5) is not None
        await _settle()
        assert issuer.fetches == 2
        issuer.open.set()
        await _settle()
        issuer.now += oidc.JWKS_REFRESH_S
        await issuer.jwks("a")
        await _settle()
        assert issuer.fetches == 2

    asyncio.run(body())


def test_a_key_the_issuer_no_longer_names_is_dropped_with_the_next_fetch() -> None:
    async def body() -> None:
        issuer = Issuer("a", "b")
        await issuer.jwks("a")
        issuer.keys = [k for k in issuer.keys if k["kid"] != "a"]
        issuer.now += oidc.JWKS_MAX_AGE_S - oidc.JWKS_EARLY_S
        await issuer.jwks("b")  # any request starts the fetch
        await _settle()
        assert await issuer.jwks("a") is None
        assert await issuer.jwks("b") is not None

    asyncio.run(body())


@pytest.mark.parametrize("idle", [oidc.JWKS_MAX_AGE_S, 1800.0, 86400.0])
def test_a_dropped_key_is_not_taken_for_the_first_request_after_a_quiet_time(idle: float) -> None:
    async def body() -> None:
        issuer = Issuer("a", "b")
        await issuer.jwks("a")
        issuer.keys = [k for k in issuer.keys if k["kid"] != "a"]
        issuer.now += idle
        assert await _asked(issuer, "a", "a", "b") == [False, False, True]
        assert issuer.fetches == 2

    asyncio.run(body())


def test_while_the_issuer_is_away_known_keys_hold_for_an_hour_and_nobody_waits() -> None:
    async def body() -> None:
        issuer = Issuer("a")
        await issuer.jwks("a")
        issuer.fail = _unreachable
        issuer.now += oidc.JWKS_MAX_AGE_S
        assert await issuer.jwks("a") is not None  # one request saw the failure
        issuer.open.clear()  # from here on the issuer hangs
        issuer.now += oidc.JWKS_REFRESH_S
        for _ in range(5):
            assert await asyncio.wait_for(issuer.jwks("a"), 0.5) is not None
        issuer.open.set()
        await _settle()
        issuer.now = 1000.0 + oidc.JWKS_LIMIT_S - 1
        assert await issuer.jwks("a") is not None
        await _settle()
        issuer.now += oidc.JWKS_REFRESH_S
        for kid in ("a", "made-up"):
            with pytest.raises(httpx.HTTPError):
                await issuer.jwks(kid)

    asyncio.run(body())


def test_a_failure_of_long_ago_does_not_let_a_dropped_key_through() -> None:
    async def body() -> None:
        issuer = Issuer("a", "b")
        await issuer.jwks("a")
        issuer.now += 300
        issuer.fail = _unreachable
        assert await issuer.jwks("made-up") is None
        issuer.fail = None
        issuer.keys = [k for k in issuer.keys if k["kid"] != "a"]
        issuer.now += 1500
        assert await issuer.jwks("a") is None

    asyncio.run(body())


def test_the_issuer_that_is_back_ends_the_outage_at_once() -> None:
    async def body() -> None:
        issuer = Issuer("a")
        await issuer.jwks("a")
        issuer.fail = _unreachable
        issuer.now += 2 * oidc.JWKS_LIMIT_S
        with pytest.raises(httpx.HTTPError):
            await issuer.jwks("a")
        issuer.fail, issuer.now = None, issuer.now + oidc.JWKS_RETRY_S
        assert await issuer.jwks("a") is not None

    asyncio.run(body())


def test_an_unknown_kid_is_no_key_also_while_the_pause_runs() -> None:
    async def body() -> None:
        issuer = Issuer("a")
        assert await issuer.jwks("made-up") is None
        assert await issuer.jwks("made-up") is None
        issuer.fail = _unreachable
        issuer.now += oidc.JWKS_REFRESH_S
        assert await issuer.jwks("made-up") is None
        assert issuer.fetches == 2

    asyncio.run(body())


def test_an_outage_causes_few_fetches() -> None:
    async def body() -> None:
        issuer = Issuer("a")
        await issuer.jwks("a")
        issuer.fail = _unreachable
        issuer.now += oidc.JWKS_MAX_AGE_S
        for _ in range(100):
            assert await issuer.jwks("a") is not None
            await _settle()
        assert issuer.fetches == 2

    asyncio.run(body())
