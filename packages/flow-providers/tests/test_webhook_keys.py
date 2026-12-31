"""The keys of the senders of ``oidc`` hooks: when they are read, how long
they hold and that one sender's issuer holds up no other (ADR 0090)."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from test_webhook import NOW, post, sub
from test_webhook_profiles import (
    EC_KEY,
    HOOK,
    JWKS_URL,
    Flow,
    envelope,
    jwk_ec,
    studio_headers,
    token,
)

from papaia_flow_contract.key_set import JWKS_MAX_BYTES, KeysUnavailableError, Pace
from papaia_flow_providers import webhook
from papaia_flow_providers import webhook_oidc as oidc

PACE = oidc.JWKS_PACE
OTHER_URL = "https://other.example/jwks"


class Senders:
    """Answers the addresses of the keys; ``gate`` holds back those of a URL."""

    def __init__(self, *kids: str) -> None:
        self.now = 1000.0
        self.sets: dict[str, Any] = {
            url: {"keys": [jwk_ec(EC_KEY, k) for k in kids]} for url in (JWKS_URL, OTHER_URL)
        }
        self.away: set[str] = set()
        self.gate: dict[str, asyncio.Event] = {}
        self.fetched: list[str] = []
        self.cache = oidc.JwksCache(self, clock=lambda: self.now)

    async def __call__(self, url: str) -> Any:
        self.fetched.append(url)
        if url in self.gate:
            await self.gate[url].wait()
        if url in self.away:
            raise httpx.ConnectError("away")
        return self.sets[url]

    async def knows(self, kid: str, url: str = JWKS_URL) -> bool:
        return await self.cache.key(url, kid) is not None


async def _settle() -> None:
    for _ in range(20):
        await asyncio.sleep(0)


def test_two_deliveries_at_once_with_a_new_key_are_both_taken() -> None:
    async def body() -> None:
        s = Senders("a")
        assert await s.knows("a")
        s.sets[JWKS_URL] = {"keys": [jwk_ec(EC_KEY, "a"), jwk_ec(EC_KEY, "b")]}
        s.now += PACE.pause
        s.gate[JWKS_URL] = asyncio.Event()
        both = [asyncio.create_task(s.knows("b")) for _ in range(2)]
        await _settle()
        s.gate[JWKS_URL].set()
        assert await asyncio.gather(*both) == [True, True]
        assert len(s.fetched) == 2

    asyncio.run(body())


def test_a_withdrawn_key_is_dropped_also_beside_a_malformed_entry() -> None:
    async def body() -> None:
        s = Senders("a", "b")
        assert await s.knows("a")
        bad: list[Any] = [
            {"kty": "EC", "crv": "P-256", "kid": "bad", "x": None, "y": 1},
            {"kty": "RSA", "kid": "bad", "e": "AQAB", "n": "?"},
            {"kty": "EC", "crv": "P-256", "kid": ["bad"], "x": "AA", "y": "AA"},
            "no object",
        ]
        s.sets[JWKS_URL] = {"keys": [*bad, jwk_ec(EC_KEY, "b")]}
        s.now += PACE.max_age
        assert not await s.knows("a")
        assert await s.knows("b")

    asyncio.run(body())


def test_a_withdrawn_key_holds_for_a_limited_time_while_the_address_is_away() -> None:
    async def body() -> None:
        s = Senders("a")
        assert await s.knows("a")
        s.sets[JWKS_URL] = {"keys": []}  # withdrawn, but nobody can read that
        s.away.add(JWKS_URL)
        start = s.now
        s.now = start + PACE.limit - 1
        assert await s.knows("a")
        s.now = start + PACE.limit
        with pytest.raises(KeysUnavailableError):
            await s.cache.key(JWKS_URL, "a")
        s.away.clear()
        s.now += PACE.pause
        assert not await s.knows("a")

    asyncio.run(body())


@pytest.mark.parametrize("known", [True, False])
def test_many_deliveries_while_the_address_is_away_cause_few_fetches(known: bool) -> None:
    async def body() -> None:
        s = Senders("a")
        if known:
            assert await s.knows("a")
        s.away.add(JWKS_URL)
        s.now += PACE.max_age
        s.fetched.clear()
        for n in range(200):  # 100 seconds
            if known:
                assert await s.knows("a")
            for kid in ("a", f"made-up-{n}")[known:]:
                with pytest.raises(KeysUnavailableError):
                    await s.cache.key(JWKS_URL, kid)
            s.now += 0.5
        assert len(s.fetched) == 4

    asyncio.run(body())


def test_an_unknown_key_is_a_refusal_only_after_a_fetch_that_succeeded() -> None:
    async def body() -> None:
        s = Senders("a")
        assert not await s.knows("new")  # the first fetch was for this one
        with pytest.raises(KeysUnavailableError):  # the pause runs
            await s.cache.key(JWKS_URL, "new")
        s.now += PACE.pause
        s.away.add(JWKS_URL)
        with pytest.raises(KeysUnavailableError):  # the fetch failed
            await s.cache.key(JWKS_URL, "new")
        assert await s.knows("a")
        s.away.clear()
        s.now += PACE.pause
        s.gate[JWKS_URL] = asyncio.Event()
        both = [asyncio.create_task(s.knows("new")) for _ in range(2)]
        await _settle()
        s.gate[JWKS_URL].set()
        assert await asyncio.gather(*both) == [False, False]
        s.sets[JWKS_URL] = {"keys": [jwk_ec(EC_KEY, "new")]}
        s.now += PACE.pause
        assert await s.knows("new")

    asyncio.run(body())


def test_the_log_says_why_in_the_words_of_flow_only(caplog: pytest.LogCaptureFixture) -> None:
    answers = {
        "answered 404": httpx.Response(404, text="sent by them"),
        "packed": httpx.Response(200, headers={"content-encoding": "br"}, content=b"x"),
        "too large": httpx.Response(200, content=b" " * (JWKS_MAX_BYTES + 1)),
        "no object": httpx.Response(200, json=["sent by them"]),
        "no list 'keys'": httpx.Response(200, json={"sent by them": 1}),
        "JSONDecodeError": httpx.Response(200, text="sent by them"),
    }

    async def body(answer: httpx.Response) -> None:
        transport = httpx.MockTransport(lambda _: answer)
        async with httpx.AsyncClient(transport=transport) as http:
            with pytest.raises(KeysUnavailableError):
                await oidc.JwksCache(oidc.http_fetch(http)).key(JWKS_URL, "a")

    for why, answer in answers.items():
        caplog.clear()
        asyncio.run(body(answer))
        assert caplog.messages[0].endswith(f"not fetched: {why}")
        assert "sent by them" not in caplog.text


def test_an_issuer_that_hangs_holds_up_no_other_and_only_so_many() -> None:
    async def body() -> None:
        s = Senders("a")
        s.gate[JWKS_URL] = asyncio.Event()
        held = [asyncio.create_task(s.knows("a")) for _ in range(PACE.waiting or 0)]
        await _settle()
        with pytest.raises(KeysUnavailableError, match="too many"):
            await asyncio.wait_for(s.cache.key(JWKS_URL, "a"), 0.5)
        assert await asyncio.wait_for(s.knows("a", OTHER_URL), 0.5)
        s.gate[JWKS_URL].set()
        assert all(await asyncio.gather(*held))

    asyncio.run(body())


def test_a_fetch_that_never_ends_is_given_up(monkeypatch: pytest.MonkeyPatch) -> None:
    async def body() -> None:
        monkeypatch.setattr(oidc, "JWKS_PACE", Pace(**{**vars(PACE), "timeout": 0.05}))
        s = Senders("a")
        s.gate[JWKS_URL] = asyncio.Event()
        with pytest.raises(KeysUnavailableError):
            await asyncio.wait_for(s.cache.key(JWKS_URL, "a"), 2.0)

    asyncio.run(body())


def test_a_set_has_bounds() -> None:
    many = [jwk_ec(EC_KEY, f"k{n}") for n in range(oidc.JWKS_MAX_KEYS + 1)]
    with pytest.raises(ValueError, match="more than"):
        oidc.jwks_keys({"keys": many})
    huge = {"kty": "RSA", "kid": "huge", "e": "AQAB", "n": "_" * 4000}
    assert oidc.jwks_keys({"keys": [huge]}) == {}


def test_the_keys_of_a_hook_that_is_gone_are_forgotten() -> None:
    async def body() -> None:
        s = Senders("gw-1")
        flow = Flow([sub(HOOK)])
        r = webhook.WebhookReceiver(flow, clock=lambda: NOW, jwks=s.cache)
        await r.refresh()
        assert await s.knows("gw-1")
        await s.knows("gw-1", OTHER_URL)
        await r.refresh()
        s.fetched.clear()
        await s.knows("gw-1")
        await s.knows("gw-1", OTHER_URL)
        assert s.fetched == [OTHER_URL]

    asyncio.run(body())


def test_a_delivery_nobody_can_judge_gets_503_and_a_wrong_one_401() -> None:
    s = Senders("gw-1")
    s.away.add(JWKS_URL)
    flow = Flow([sub(HOOK)])
    r = webhook.WebhookReceiver(flow, clock=lambda: NOW, jwks=s.cache)
    asyncio.run(r.refresh())
    answer = post(r, envelope(), studio_headers(token()))
    assert (answer.status_code, answer.headers["retry-after"]) == (503, "30")
    assert flow.delivered == []
    s.away.clear()
    s.now += PACE.pause
    assert post(r, envelope(), studio_headers(token())).status_code == 202
    other = ec.generate_private_key(ec.SECP256R1())
    s.sets[JWKS_URL] = {"keys": [jwk_ec(other, "gw-1")]}
    s.now += PACE.max_age
    assert post(r, envelope(), studio_headers(token())).status_code == 401
