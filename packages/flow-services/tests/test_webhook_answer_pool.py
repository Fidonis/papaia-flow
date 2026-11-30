"""Callers held for the answer of their run (ADR 0121) wait on a client of
their own: a full set of waits never takes the connections that deliver
events and keep the leases. Checked against a stand-in of flow-ingress on
the loopback, not on a live system."""

from __future__ import annotations

import asyncio
import socket
import time
from typing import Any

import httpx
import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from papaia_flow_providers import webhook
from papaia_flow_sdk.client import FLOW_PREFIX, FlowClient
from papaia_flow_services import provider_host

# Longer than the pool timeout of httpx (5 s): a request that waits for a
# connection behind the held callers fails instead of being slow.
HELD_S = 7.0


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port: int = s.getsockname()[1]
        return port


def _ingress() -> Starlette:
    async def answers(_request: Request) -> JSONResponse:
        await asyncio.sleep(HELD_S)
        return JSONResponse({"state": "pending"})

    async def events(_request: Request) -> JSONResponse:
        return JSONResponse({"results": [{"status": "accepted"}]})

    async def subscriptions(_request: Request) -> JSONResponse:
        return JSONResponse({"revision": "r1", "subscriptions": []})

    return Starlette(
        routes=[
            Route(FLOW_PREFIX + "/answers", answers),
            Route(FLOW_PREFIX + "/events", events, methods=["POST"]),
            Route(FLOW_PREFIX + "/subscriptions", subscriptions),
        ]
    )


def test_the_pool_of_the_waits_holds_every_wait_the_receiver_allows() -> None:
    limits = provider_host.WAITS_LIMITS
    assert limits.max_connections is not None
    # Every wait the receiver allows has a connection, and some are left
    # for the one new session after a ``401``.
    assert limits.max_connections > webhook.WAITS_TOTAL


def test_deliveries_and_leases_go_on_while_every_wait_is_held() -> None:
    async def body() -> None:
        port = _free_port()
        config = uvicorn.Config(
            _ingress(), port=port, log_level="error", limit_concurrency=1000, lifespan="off"
        )
        server = uvicorn.Server(config)
        task = asyncio.create_task(server.serve())
        while not server.started:  # noqa: ASYNC110 - uvicorn offers no event
            await asyncio.sleep(0.05)
        base = f"http://127.0.0.1:{port}"
        try:
            async with (
                httpx.AsyncClient(base_url=base) as http,
                httpx.AsyncClient(base_url=base, limits=provider_host.WAITS_LIMITS) as waits,
            ):
                client = FlowClient(http, "webhook", "i1", "sha256:x", token="t", answers=waits)
                held: list[asyncio.Task[Any]] = [
                    asyncio.create_task(client.await_answer("S", f"e{n}", HELD_S))
                    for n in range(webhook.WAITS_TOTAL)
                ]
                await asyncio.sleep(1.0)
                started = time.monotonic()
                listing = await client.subscriptions()
                results = await client.deliver("S", 1, [{"id": "x"}])
                assert listing["revision"] == "r1"
                assert results == [{"status": "accepted"}]
                assert time.monotonic() - started < 2.0  # noqa: PLR2004
                states = await asyncio.gather(*held)
                assert {s["state"] for s in states} == {"pending"}
        finally:
            server.should_exit = True
            await task

    asyncio.run(body())
