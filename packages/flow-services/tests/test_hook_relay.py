"""The way in for senders' webhooks in the add-on (ADR 0207)."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx
import pytest

from papaia_flow_services import edge, security_profile
from papaia_flow_services.hook_relay import BURST, MAX_BODY, RATE_PER_S, HookRelay, tls_of

UPSTREAM = "http://provider-webhook:8080"
HOOK = "/hooks/orders-shop-1"
ACCEPTED, UNAUTHORIZED, NOT_FOUND, TOO_LARGE = 202, 401, 404, 413
TOO_MANY, UNAVAILABLE = 429, 503


class Receiver:
    """The webhook receiver as the relay sees it: records what arrives."""

    def __init__(self, status: int = ACCEPTED) -> None:
        self.seen: list[httpx.Request] = []
        self.status = status

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(request)
        return httpx.Response(
            self.status,
            json={"status": "accepted"},
            headers={"x-answer": "yes", "server": "uvicorn", "connection": "keep-alive"},
        )


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def calls(
    handler: Any, requests: list[tuple[str, str, dict[str, Any]]], relay_limits: Any = None
) -> list[httpx.Response]:
    """Send ``requests`` through one relay in front of ``handler``."""

    async def run() -> list[httpx.Response]:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as inner:
            relay = HookRelay(UPSTREAM, inner)
            if relay_limits is not None:
                relay.limits = relay_limits
            transport = httpx.ASGITransport(app=relay.app())
            async with httpx.AsyncClient(transport=transport, base_url="http://relay") as client:
                return [await client.request(m, p, **kw) for m, p, kw in requests]

    return asyncio.run(run())


def call(receiver: Receiver, method: str, path: str, **kwargs: Any) -> httpx.Response:
    return calls(receiver.handle, [(method, path, kwargs)])[0]


def test_a_hook_passes_with_body_query_and_headers() -> None:
    receiver = Receiver()
    answer = call(
        receiver,
        "POST",
        HOOK + "?token=a&x=1",
        content=b'{"order": 7}',
        headers={"content-type": "application/json", "x-signature": "sha256=ab", "te": "x"},
    )
    assert answer.status_code == ACCEPTED
    assert answer.json() == {"status": "accepted"}
    assert answer.headers["x-answer"] == "yes"
    assert answer.headers.get("server") != "uvicorn"
    (seen,) = receiver.seen
    assert str(seen.url) == UPSTREAM + HOOK + "?token=a&x=1"
    assert seen.content == b'{"order": 7}'
    assert seen.headers["x-signature"] == "sha256=ab"
    assert "te" not in seen.headers


def test_the_answer_of_the_receiver_passes_unchanged() -> None:
    answer = call(Receiver(UNAUTHORIZED), "POST", HOOK, content=b"{}")
    assert answer.status_code == UNAUTHORIZED


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", "/hooks/short"),
        ("POST", "/hooks/Orders-Shop-1"),
        ("POST", "/hooks/orders-shop-1/more"),
        ("GET", HOOK),
        ("POST", "/healthz"),
        ("GET", "/api/v1/runs"),
        ("POST", "/"),
    ],
)
def test_nothing_else_is_forwarded(method: str, path: str) -> None:
    receiver = Receiver()
    assert call(receiver, method, path).status_code == NOT_FOUND
    assert receiver.seen == []


def test_a_large_body_is_refused_unread() -> None:
    receiver = Receiver()
    answer = call(receiver, "POST", HOOK, content=b"x" * (MAX_BODY + 1))
    assert answer.status_code == TOO_LARGE
    assert receiver.seen == []


def test_a_sender_above_the_rate_waits() -> None:
    receiver = Receiver()
    clock = Clock()
    limits = edge.AuthLimiter(rate=RATE_PER_S, burst=BURST, clock=clock)
    # The core's proxy appends the sender; what the sender wrote comes first.
    one = {"content": b"{}", "headers": {"x-forwarded-for": "198.51.100.1, 203.0.113.7"}}
    other = {"content": b"{}", "headers": {"x-forwarded-for": "203.0.113.8"}}
    answers = calls(
        receiver.handle,
        [("POST", HOOK, one)] * (BURST + 1) + [("POST", HOOK, other)],
        limits,
    )
    assert [a.status_code for a in answers[:BURST]] == [ACCEPTED] * BURST
    assert answers[BURST].status_code == TOO_MANY
    assert answers[BURST].headers["retry-after"] == "1"
    assert answers[BURST + 1].status_code == ACCEPTED
    clock.now = 1.0
    later = calls(receiver.handle, [("POST", HOOK, one)], limits)
    assert later[0].status_code == ACCEPTED
    assert len(receiver.seen) == BURST + 2


def test_an_unreachable_receiver_asks_to_retry() -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    (answer,) = calls(down, [("POST", HOOK, {"content": b"{}"})])
    assert answer.status_code == UNAVAILABLE
    assert answer.headers["retry-after"] == "30"


def test_tls_only_under_kritis() -> None:
    env = {"FLOW_HOOK_RELAY_CERT": "/c.pem", "FLOW_HOOK_RELAY_KEY": "/k.pem"}
    assert tls_of(env) == (None, None)
    assert tls_of(env | {"FLOW_SECURITY_PROFILE": "kritis"}) == ("/c.pem", "/k.pem")


def test_kritis_refuses_the_relay_without_tls() -> None:
    env = {"FLOW_SECURITY_PROFILE": "kritis", "FLOW_HOOK_RELAY_UPSTREAM": UPSTREAM}
    with pytest.raises(security_profile.ProfileError, match="FLOW_HOOK_RELAY_CERT"):
        security_profile.enforce(env)
    security_profile.enforce(
        {**env, "FLOW_HOOK_RELAY_CERT": "/c.pem", "FLOW_HOOK_RELAY_KEY": "/k.pem"}
    )
