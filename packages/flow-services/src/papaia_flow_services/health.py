"""Liveness, readiness and ``security.txt`` of a Flow process.

``/healthz`` answers ``200`` while the process serves requests; it checks
nothing else, so an orchestrator restarts only a process that hangs.
``/readyz`` runs every readiness probe (for example the database) with a
time limit and answers ``503`` when one fails, so a load balancer stops
sending requests without restarting the process.

Both need no token and give away nothing beyond the names of the probes:
no version, no host name, no error text (review panel item 10).

``/.well-known/security.txt`` (RFC 9116) names where to report a
vulnerability (review panel item 5, OS-67). The shipped file names the
manufacturer; an operator can serve an own file with ``FLOW_SECURITY_TXT``.

Processes without a REST listener of their own (``flow-control``,
``flow-ingress``, whose listeners take client certificates only) serve
``/healthz`` and ``/readyz`` on a plain probe listener (ADR 0110):
``FLOW_PROBE_PORT`` (unset: none) on ``FLOW_PROBE_HOST`` (default
``127.0.0.1``, for the container's own health check). ``/readyz`` reports the
role of the process (``leader`` or ``standby`` for ``flow-control``); a
standby whose database answers is ready, since it takes over without a
restart. A draining process is not ready.

Graceful drain (:func:`install_drain`, ADR 0110): the first ``SIGTERM`` or
``SIGINT`` marks the process draining, so ``/readyz`` answers ``503`` and the
health check or a load balancer stops sending; after ``FLOW_DRAIN_DELAY_S``
the process stops accepting and finishes what is in flight (uvicorn waits
for open requests). A second signal stops at once.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import signal
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Mapping
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import Any

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, Response
from starlette.routing import Route

from papaia_flow_sdk.serving import KEEP_ALIVE_SECONDS

log = logging.getLogger("papaia.flow.health")

Probe = Callable[[], Awaitable[None]]
PROBE_TIMEOUT_S = 2.0
DRAIN_DELAY_S = 5.0
NO_STORE = {"Cache-Control": "no-store"}


async def _run(probe: Probe, timeout_s: float) -> bool:
    try:
        await asyncio.wait_for(probe(), timeout_s)
    except Exception:  # noqa: BLE001 - any failure means not ready; never echoed
        return False
    return True


def security_txt(path: Path | None = None) -> str:
    """The operator's file when given, else the shipped one."""
    if path is not None:
        return path.read_text("utf-8")
    return resources.files("papaia_flow_services").joinpath("security.txt").read_text("utf-8")


@dataclass
class ProcessState:
    """What ``/readyz`` reports beyond its probes: the role of the process
    (None: not reported) and whether it drains before it stops."""

    role: str | None = None
    draining: bool = False


def _probe_routes(
    probes: Mapping[str, Probe] | None, timeout_s: float, state: ProcessState | None
) -> list[Route]:
    checks = dict(probes or {})

    async def healthz(_request: Request) -> Response:
        return JSONResponse({"status": "ok"}, headers=NO_STORE)

    async def readyz(_request: Request) -> Response:
        names = sorted(checks)
        results = await asyncio.gather(*(_run(checks[n], timeout_s) for n in names))
        found = {n: "ok" if ok else "failed" for n, ok in zip(names, results, strict=True)}
        draining = state is not None and state.draining
        ready = all(results) and not draining
        status = "draining" if draining else "ready" if ready else "not_ready"
        body: dict[str, Any] = {"status": status}
        if state is not None and state.role is not None:
            body["role"] = state.role
        body["checks"] = found
        return JSONResponse(body, status_code=200 if ready else 503, headers=NO_STORE)

    return [
        Route("/healthz", healthz, methods=["GET", "HEAD"]),
        Route("/readyz", readyz, methods=["GET", "HEAD"]),
    ]


def health_routes(
    probes: Mapping[str, Probe] | None = None,
    timeout_s: float = PROBE_TIMEOUT_S,
    security: str | None = None,
    state: ProcessState | None = None,
) -> list[Route]:
    security_text = security if security is not None else security_txt()

    async def well_known_security(_request: Request) -> Response:
        return PlainTextResponse(security_text, media_type="text/plain; charset=utf-8")

    return [
        *_probe_routes(probes, timeout_s, state),
        Route("/.well-known/security.txt", well_known_security, methods=["GET", "HEAD"]),
    ]


class ProcessServer(uvicorn.Server):
    """A listener that leaves ``SIGTERM`` and ``SIGINT`` to the process.

    uvicorn replaces both handlers while it serves and closes its listener on
    the first signal; the drain of the process (:func:`install_drain`) must
    mark it not ready first and decides itself when listeners close
    (``should_exit``)."""

    @contextlib.contextmanager
    def capture_signals(self) -> Iterator[None]:
        yield


def drain_delay(env: Mapping[str, str]) -> float:
    text = env.get("FLOW_DRAIN_DELAY_S", "").strip()
    try:
        value = float(text) if text else DRAIN_DELAY_S
    except ValueError:
        raise ValueError(f"FLOW_DRAIN_DELAY_S must be a number, not {text!r}") from None
    if value < 0:
        raise ValueError("FLOW_DRAIN_DELAY_S must not be negative")
    return value


def install_drain(
    state: ProcessState,
    stop: asyncio.Event,
    delay_s: float,
    signals: tuple[signal.Signals, ...] = (signal.SIGTERM, signal.SIGINT),
) -> Callable[[], None]:
    """Signal handlers of the running loop: mark draining, then ``stop``
    after ``delay_s``; a second signal sets ``stop`` at once. Returns the
    handler."""
    loop = asyncio.get_running_loop()

    def begin() -> None:
        if state.draining:
            stop.set()
            return
        state.draining = True
        log.info("draining; stopping in %.1f s", delay_s)
        if delay_s <= 0:
            stop.set()
        else:
            loop.call_later(delay_s, stop.set)

    for sig in signals:
        loop.add_signal_handler(sig, begin)
    return begin


def probe_app(
    probes: Mapping[str, Probe], state: ProcessState, timeout_s: float = PROBE_TIMEOUT_S
) -> Starlette:
    """``/healthz`` and ``/readyz`` only."""
    return Starlette(routes=_probe_routes(probes, timeout_s, state))


def probe_server(
    env: Mapping[str, str], probes: Mapping[str, Probe], state: ProcessState
) -> ProcessServer | None:
    port = env.get("FLOW_PROBE_PORT", "").strip()
    if not port:
        return None
    return ProcessServer(
        uvicorn.Config(
            probe_app(probes, state),
            host=env.get("FLOW_PROBE_HOST", "127.0.0.1"),
            port=int(port),
            lifespan="off",
            log_level="warning",
            access_log=False,
            timeout_keep_alive=KEEP_ALIVE_SECONDS,
        )
    )


@contextlib.asynccontextmanager
async def probes_running(
    env: Mapping[str, str], probes: Mapping[str, Probe], state: ProcessState
) -> AsyncIterator[None]:  # pragma: no cover - process loop
    """The probe listener for the life of the block."""
    server = probe_server(env, probes, state)
    if server is None:
        yield
        return
    task = asyncio.create_task(server.serve())
    try:
        yield
    finally:
        server.should_exit = True
        await task


def database_probe(pool: Any) -> Probe:
    """``SELECT 1`` over the pool of the process (asyncpg)."""

    async def probe() -> None:
        async with pool.acquire() as con:
            await con.fetchval("SELECT 1")

    return probe


def connect_probe(dsn: str, connect: Callable[[str], Awaitable[Any]]) -> Probe:
    """``SELECT 1`` over a connection of its own, for a process whose pool
    does not exist yet (a ``flow-control`` standby)."""

    async def probe() -> None:
        con = await connect(dsn)
        try:
            await con.fetchval("SELECT 1")
        finally:
            await con.close()

    return probe
