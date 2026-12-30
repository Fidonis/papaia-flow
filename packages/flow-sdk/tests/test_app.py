"""SDK: Flow client, buffer, provider side rules."""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric import ec

from papaia_flow_contract_core.context import HEADER, ContextAssertions, ContextVerifier, jwks_keys
from papaia_flow_sdk import (
    ActionFailure,
    Buffer,
    BufferFullError,
    FlowClient,
    SecretRedeemer,
    StaleLeaseError,
    provider_app,
)
from papaia_flow_sdk import client as toolkit
from papaia_flow_sdk.badprovider import MANIFEST


def test_buffer_limits() -> None:
    now = [0.0]
    b = Buffer(max_events=2, max_age_s=10, clock=lambda: now[0])
    b.add({"id": "1"})
    assert not b.full()
    now[0] = 11
    assert b.full()  # oldest event older than 10 s
    with pytest.raises(BufferFullError):
        b.add({"id": "2"})
    b.confirm(1)
    b.add({"id": "2"})
    b.add({"id": "3"})
    assert b.full() and len(b) == 2
    assert b.peek(5) == [{"id": "2"}, {"id": "3"}]


def _flow(handler: Any) -> FlowClient:
    sleeps: list[float] = []

    async def sleep(s: float) -> None:
        sleeps.append(s)

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://flow")
    client = FlowClient(http, "p", "i1", "sha256:" + "0" * 64, sleep=sleep, max_attempts=3)
    client.sleeps = sleeps  # type: ignore[attr-defined]
    return client


def test_client_retries_after_429_without_loss() -> None:
    calls: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/sessions"):
            return httpx.Response(201, json={"token": "t"})
        assert request.headers["authorization"] == "Bearer t"
        calls.append(httpx.Response(200, content=request.content).json())
        if len(calls) == 1:
            return httpx.Response(429, headers={"Retry-After": "3"}, json={"reason": "rate"})
        events = calls[-1]["events"]
        return httpx.Response(
            200, json={"results": [{"id": e["id"], "status": "accepted"} for e in events]}
        )

    async def go() -> None:
        c = _flow(handler)
        with pytest.raises(RuntimeError):
            await c.deliver("s", 1, [])
        await c.open()
        events = [{"id": str(i)} for i in range(250)]
        results = await c.deliver_all("s", 1, events, "p")
        assert len(results) == 250
        assert c.sleeps == [3.0]  # type: ignore[attr-defined]
        # 1 refused + 3 batches; the marker only with the last batch.
        assert [("position" in b, len(b["events"])) for b in calls] == [
            (False, 100),
            (False, 100),
            (False, 100),
            (True, 50),
        ]

    asyncio.run(go())


def test_client_stale_lease_and_give_up() -> None:
    def stale(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/sessions"):
            return httpx.Response(201, json={"token": "t"})
        if request.url.path.endswith("/subscriptions"):
            return httpx.Response(200, json={"revision": "r", "subscriptions": []})
        return httpx.Response(
            200, json={"results": [{"id": "1", "status": "rejected", "reason": "stale_lease"}]}
        )

    def limited(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/sessions"):
            return httpx.Response(201, json={"token": "t"})
        return httpx.Response(429, headers={"Retry-After": "1"})

    async def go() -> None:
        c = _flow(stale)
        await c.open()
        assert (await c.subscriptions(wait_s=1, revision="x"))["revision"] == "r"
        with pytest.raises(StaleLeaseError):
            await c.deliver("s", 1, [{"id": "1"}])
        d = _flow(limited)
        await d.open()
        with pytest.raises(TimeoutError):
            await d.deliver("s", 1, [])

    asyncio.run(go())


def _app(**kw: Any) -> httpx.AsyncClient:
    async def echo(data: Any, call: dict[str, Any]) -> Any:
        if not isinstance(data, dict):
            raise ActionFailure("invalid_input", "object expected")
        if data.get("slow"):
            await asyncio.sleep(5)
        return {"echo": data, "secret_seen": call["connection"]["secrets"]["pw"]}

    app = provider_app(MANIFEST, actions={"echo": echo}, **kw)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://p")


def _call(key: str, data: Any, deadline_s: float = 10) -> dict[str, Any]:
    return {
        "execution_id": "e-" + key,
        "idempotency_key": key,
        "deadline": (dt.datetime.now(dt.UTC) + dt.timedelta(seconds=deadline_s)).isoformat(),
        "input": data,
        "connection": {"config": {}, "secrets": {"pw": "hunter2"}},
    }


def test_provider_app_rules() -> None:
    async def go() -> None:
        async with _app() as http:
            ok = await http.post(
                "/v1/actions/echo", headers={"Idempotency-Key": "k"}, json=_call("k", {"a": 1})
            )
            assert ok.json()["status"] == "succeeded"
            assert "hunter2" not in ok.text
            assert ok.json()["output"]["secret_seen"] == "[redacted]"
            wrong_key = await http.post(
                "/v1/actions/echo", headers={"Idempotency-Key": "x"}, json=_call("k", {})
            )
            assert wrong_key.status_code == 400
            assert (
                await http.post("/v1/actions/echo", headers={"Idempotency-Key": "k"}, content=b"{")
            ).status_code == 400
            assert (await http.post("/v1/actions/nope", json={})).status_code == 404
            late = await http.post(
                "/v1/actions/echo", headers={"Idempotency-Key": "l"}, json=_call("l", {}, -1)
            )
            assert late.json()["error"]["class"] == "retryable"
            nodl = _call("n", {})
            nodl["deadline"] = "2026-01-01T00:00:00"
            bad = await http.post("/v1/actions/echo", headers={"Idempotency-Key": "n"}, json=nodl)
            assert bad.json()["error"]["class"] == "invalid_input"
            slow = await http.post(
                "/v1/actions/echo",
                headers={"Idempotency-Key": "s"},
                json=_call("s", {"slow": True}, 0.2),
            )
            assert slow.json()["error"]["class"] == "unknown_outcome"
            assert (await http.get("/v1/executions/e-k")).json()["status"] == "succeeded"
            assert (await http.post("/v1/executions/e-k:cancel")).status_code == 200
            assert (await http.get("/v1/executions/none")).status_code == 404
            assert (await http.post("/v1/triggers/none:poll", json={})).status_code == 404
            health = (await http.get("/v1/health")).json()
            assert health["status"] == "ok"
            assert (await http.post("/v1/connections:check", json={})).json()[
                "status"
            ] == "succeeded"
            assert (await http.post("/v1/drain")).status_code == 202
            drained = await http.post(
                "/v1/actions/echo", headers={"Idempotency-Key": "d"}, json=_call("d", {})
            )
            assert drained.status_code == 503
            # A known key is still answered while draining.
            assert (
                await http.post(
                    "/v1/actions/echo", headers={"Idempotency-Key": "k"}, json=_call("k", {})
                )
            ).json() == ok.json()

    asyncio.run(go())


def test_provider_app_checks_and_polls() -> None:
    async def failing_check(connection: dict[str, Any]) -> None:
        raise ActionFailure("auth", "bad password hunter2")

    async def unhealthy() -> str:
        return "unavailable"

    async def poll(body: dict[str, Any]) -> dict[str, Any]:
        return {"events": [], "position": None, "more": False, "limit": body["limit"]}

    async def go() -> None:
        async with _app(check=failing_check, health=unhealthy, polls={"items": poll}) as http:
            answer = await http.post(
                "/v1/connections:check",
                json={"connection": {"secrets": {"pw": "hunter2"}}},
            )
            assert answer.json()["error"] == {"class": "auth", "message": "bad password [redacted]"}
            assert (await http.get("/v1/health")).status_code == 503
            page = await http.post("/v1/triggers/items:poll", json={"subscription": "s"})
            assert page.json()["limit"] == 500
            assert (
                await http.post("/v1/triggers/items:poll", json={"limit": 501})
            ).status_code == 400
            assert (await http.post("/v1/triggers/items:poll", json=[1])).status_code == 400

    asyncio.run(go())


def test_provider_app_needs_matching_handlers() -> None:
    with pytest.raises(ValueError, match="handlers"):
        provider_app(MANIFEST)
    with pytest.raises(ValueError, match="manifest"):
        provider_app({"kind": "Provider"})
    with pytest.raises(ValueError, match="error class"):
        ActionFailure("oops")
    assert toolkit.FLOW_PREFIX == "/provider/v1"


# -- context assertion at the provider (SE-06, T-04; ADR 0056) -------------------------


def _signer() -> Any:
    return ContextAssertions(ec.generate_private_key(ec.SECP256R1()), "c1", "urn:flow", "dev")


def _context_app(mode: str, signer: Any) -> httpx.AsyncClient:
    seen: list[Any] = []

    async def echo(data: Any, call: dict[str, Any]) -> Any:
        seen.append(call.get("context"))
        return {"ok": True}

    verifier = ContextVerifier("urn:flow", "provider-x", jwks_keys(signer.jwks()))
    app = provider_app(MANIFEST, actions={"echo": echo}, context=verifier, context_mode=mode)
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://p")
    client.seen = seen  # type: ignore[attr-defined]
    return client


def _headers(key: str, bearer: str | None, assertion: str | None) -> dict[str, str]:
    out = {"Idempotency-Key": key}
    if bearer:
        out["Authorization"] = "Bearer " + bearer
    if assertion:
        out[HEADER] = assertion
    return out


def test_enforce_mode_refuses_missing_swapped_and_replayed_assertions() -> None:
    signer = _signer()

    def assertion(bearer: str) -> str:
        return str(
            signer.issue(
                audience="provider-x",
                subject="s-1",
                workflow="w",
                digest="d",
                scope="tool:x/echo:write",
                bearer=bearer,
            )
        )

    async def go() -> None:
        async with _context_app("enforce", signer) as http:
            good = assertion("tok-a")
            ok = await http.post(
                "/v1/actions/echo", headers=_headers("1", "tok-a", good), json=_call("1", {})
            )
            assert ok.json()["status"] == "succeeded"
            assert http.seen[0]["act"] == {"sub": "flow:w@d"}  # type: ignore[attr-defined]
            for key, bearer, ctx, code in (
                ("2", "tok-a", None, "missing"),
                ("3", "tok-b", assertion("tok-a"), "token_binding"),  # swapped
                ("4", "tok-a", good, "replay"),  # replayed
            ):
                refused = await http.post(
                    "/v1/actions/echo", headers=_headers(key, bearer, ctx), json=_call(key, {})
                )
                assert refused.status_code == 401
                assert refused.json()["error"] == {"class": "auth", "message": code}
            assert len(http.seen) == 1  # type: ignore[attr-defined]

    asyncio.run(go())


def test_log_mode_never_refuses() -> None:
    async def go() -> None:
        async with _context_app("log", _signer()) as http:
            ok = await http.post(
                "/v1/actions/echo", headers=_headers("1", "tok", None), json=_call("1", {})
            )
            assert ok.json()["status"] == "succeeded"

    asyncio.run(go())


def test_forwarded_bearer_reaches_the_handler_and_never_an_answer() -> None:
    """ADR 0075: the MCP bridge acts with the run's token; it is redacted."""

    async def echo(data: Any, call: dict[str, Any]) -> Any:
        return {"token_seen": call["bearer"]}

    async def go() -> None:
        forwarding = provider_app(MANIFEST, actions={"echo": echo}, forward_bearer=True)
        transport = httpx.ASGITransport(app=forwarding)
        async with httpx.AsyncClient(transport=transport, base_url="http://p") as http:
            answer = await http.post(
                "/v1/actions/echo",
                headers={"Idempotency-Key": "b", "Authorization": "Bearer run-token-1"},
                json=_call("b", {}),
            )
            assert answer.json()["output"] == {"token_seen": "[redacted]"}
            assert "run-token-1" not in answer.text

        async def no_bearer(data: Any, call: dict[str, Any]) -> Any:
            return {"has": "bearer" in call}

        plain = provider_app(MANIFEST, actions={"echo": no_bearer})
        transport = httpx.ASGITransport(app=plain)
        async with httpx.AsyncClient(transport=transport, base_url="http://p") as http:
            answer = await http.post(
                "/v1/actions/echo",
                headers={"Idempotency-Key": "c", "Authorization": "Bearer t"},
                json=_call("c", {}),
            )
            assert answer.json()["output"] == {"has": False}

    asyncio.run(go())


@pytest.mark.parametrize("error_class", ["retryable", "rate_limited", "unknown_outcome"])
@pytest.mark.parametrize("nothing_sent", [True, False])
def test_only_an_answer_that_sent_nothing_lets_the_next_attempt_run(
    error_class: str, nothing_sent: bool
) -> None:
    """ADR 0157: every attempt of a step brings the same key. The first answer
    stands for it, unless the handler says that nothing was sent (ADR 0228)."""
    seen: list[str] = []

    async def echo(data: Any, call: dict[str, Any]) -> Any:
        seen.append(call["execution_id"])
        if len(seen) == 1:
            raise ActionFailure(error_class, "not now", nothing_sent=nothing_sent)
        return {"n": len(seen)}

    async def go() -> None:
        app = provider_app(MANIFEST, actions={"echo": echo})
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://p"
        ) as http:
            first, *later = [
                (
                    await http.post(
                        "/v1/actions/echo", headers={"Idempotency-Key": "k"}, json=_call("k", {})
                    )
                ).json()
                for _ in range(3)
            ]
        assert first["error"] == {"class": error_class, "message": "not now"}
        if nothing_sent:
            assert [a.get("output") for a in later] == [{"n": 2}, {"n": 2}]
        else:
            assert later == [first, first]
            assert len(seen) == 1

    asyncio.run(go())


# -- refusals carry a reason code and leave one warning line (FLOW-112) ----------------

REF = "R" * 43


def _with_ref(key: str) -> dict[str, Any]:
    return {**_call(key, {}), "connection": {"name": "c", "secret_ref": REF}}


def _refusal_lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if r.name == "flow.provider" and r.levelno == logging.WARNING
    ]


def test_a_secret_reference_without_a_redeemer_is_refused_with_its_reason(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def go() -> None:
        async with _app() as http:
            answer = await http.post(
                "/v1/actions/echo", headers={"Idempotency-Key": "r"}, json=_with_ref("r")
            )
            assert answer.status_code == 200
            assert answer.json()["error"] == {"class": "auth", "message": "secret_unredeemable"}

    with caplog.at_level(logging.WARNING, logger="flow.provider"):
        asyncio.run(go())
    lines = _refusal_lines(caplog)
    assert lines == ["call refused: action=echo class=auth reason=secret_unredeemable"]
    assert REF not in caplog.text


def test_a_refused_redemption_is_refused_with_its_reason(
    caplog: pytest.LogCaptureFixture,
) -> None:
    def ingress(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, json={"reason": "no_secret"})

    redeemer = SecretRedeemer(
        httpx.AsyncClient(transport=httpx.MockTransport(ingress), base_url="https://ingress"),
        "p",
        ec.generate_private_key(ec.SECP256R1()),
    )
    unreachable = SecretRedeemer(
        httpx.AsyncClient(
            transport=httpx.MockTransport(lambda r: (_ for _ in ()).throw(httpx.ConnectError("x"))),
            base_url="https://ingress",
        ),
        "p",
        ec.generate_private_key(ec.SECP256R1()),
    )

    async def go() -> None:
        async with _app(redeem=redeemer) as http:
            refused = await http.post(
                "/v1/actions/echo", headers={"Idempotency-Key": "a"}, json=_with_ref("a")
            )
            assert refused.json()["error"] == {"class": "auth", "message": "redemption_refused"}
        async with _app(redeem=unreachable) as http:
            down = await http.post(
                "/v1/actions/echo", headers={"Idempotency-Key": "b"}, json=_with_ref("b")
            )
            assert down.json()["error"] == {
                "class": "retryable",
                "message": "redemption_unreachable",
            }

    with caplog.at_level(logging.WARNING, logger="flow.provider"):
        asyncio.run(go())
    assert _refusal_lines(caplog) == [
        "call refused: action=echo class=auth reason=redemption_refused",
        "call refused: action=echo class=retryable reason=redemption_unreachable",
    ]
    assert REF not in caplog.text


def test_every_refusal_of_a_call_leaves_one_warning_without_a_value(
    caplog: pytest.LogCaptureFixture,
) -> None:
    signer = _signer()

    async def denied(data: Any, call: dict[str, Any]) -> Any:
        raise ActionFailure("auth", "password hunter2 was refused")

    async def go() -> None:
        async with _context_app("enforce", signer) as http:
            missing = await http.post(
                "/v1/actions/echo", headers=_headers("1", "tok-a", None), json=_call("1", {})
            )
            assert missing.json()["error"] == {"class": "auth", "message": "missing"}
        app = provider_app(MANIFEST, actions={"echo": denied})
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://p"
        ) as http:
            failed = await http.post(
                "/v1/actions/echo", headers={"Idempotency-Key": "h"}, json=_call("h", {})
            )
            assert failed.json()["error"]["class"] == "auth"

    with caplog.at_level(logging.WARNING, logger="flow.provider"):
        asyncio.run(go())
    assert _refusal_lines(caplog) == [
        "call refused: action=echo class=auth reason=missing",
        "call refused: action=echo class=auth reason=action",
    ]
    assert "hunter2" not in caplog.text
    assert "tok-a" not in caplog.text
