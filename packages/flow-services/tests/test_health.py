"""/healthz and /readyz (review panel item 10)."""

from __future__ import annotations

import asyncio
import datetime as dt
import os
import signal
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn
from starlette.applications import Starlette

from papaia_flow_services.health import (
    DRAIN_DELAY_S,
    ProcessServer,
    ProcessState,
    connect_probe,
    database_probe,
    drain_delay,
    health_routes,
    install_drain,
    probe_app,
    probe_server,
    security_txt,
)


async def _ok() -> None:
    return None


async def _broken() -> None:
    raise RuntimeError("password=secret host=db.internal")


async def _hangs() -> None:
    await asyncio.sleep(10)


def _get(app: Starlette, path: str) -> httpx.Response:
    async def go() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://flow") as http:
            return await http.get(path)

    return asyncio.run(go())


def test_healthz_answers_without_probes_and_token() -> None:
    r = _get(Starlette(routes=health_routes({"database": _broken})), "/healthz")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}
    assert r.headers["cache-control"] == "no-store"


def test_readyz_is_ready_when_every_probe_passes() -> None:
    r = _get(Starlette(routes=health_routes({"database": _ok, "control": _ok})), "/readyz")
    assert r.status_code == 200
    assert r.json() == {"status": "ready", "checks": {"control": "ok", "database": "ok"}}


def test_readyz_names_the_failed_probe_and_nothing_else() -> None:
    app = Starlette(routes=health_routes({"database": _broken, "control": _ok}))
    r = _get(app, "/readyz")
    assert r.status_code == 503
    assert r.json() == {"status": "not_ready", "checks": {"control": "ok", "database": "failed"}}
    assert "secret" not in r.text and "db.internal" not in r.text


def test_readyz_fails_a_probe_that_hangs() -> None:
    app = Starlette(routes=health_routes({"database": _hangs}, timeout_s=0.05))
    r = _get(app, "/readyz")
    assert r.status_code == 503


def test_database_probe_runs_select_one() -> None:
    seen: list[str] = []

    class Con:
        async def fetchval(self, sql: str) -> int:
            seen.append(sql)
            return 1

    class Acquire:
        async def __aenter__(self) -> Con:
            return Con()

        async def __aexit__(self, *exc: Any) -> None:
            return None

    class Pool:
        def acquire(self) -> Acquire:
            return Acquire()

    async def go() -> None:
        await database_probe(Pool())()

    asyncio.run(go())
    assert seen == ["SELECT 1"]


# -- /.well-known/security.txt (RFC 9116; review panel item 5) -------------------------


def _fields(text: str) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for line in text.splitlines():
        if line and not line.startswith("#"):
            name, _, value = line.partition(": ")
            out.setdefault(name, []).append(value)
    return out


def test_shipped_security_txt_is_valid_and_not_expired() -> None:
    r = _get(Starlette(routes=health_routes()), "/.well-known/security.txt")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/plain")
    fields = _fields(r.text)
    assert fields["Contact"] and all(
        c.startswith(("https://", "mailto:")) for c in fields["Contact"]
    )
    assert len(fields["Expires"]) == 1
    expires = dt.datetime.fromisoformat(fields["Expires"][0])
    now = dt.datetime.now(dt.UTC)
    # RFC 9116 2.5.5: less than a year ahead. A failing test means: renew the file.
    assert now < expires <= now + dt.timedelta(days=366)
    assert fields["Policy"][0].endswith("/SECURITY.md")


def test_operator_file_replaces_the_shipped_one(tmp_path: Path) -> None:
    own = tmp_path / "security.txt"
    own.write_text("Contact: mailto:it-security@example.org\nExpires: 2027-01-01T00:00:00Z\n")
    app = Starlette(routes=health_routes(security=security_txt(own)))
    assert "it-security@example.org" in _get(app, "/.well-known/security.txt").text


# -- probe listener of flow-control and flow-ingress (ADR 0110) ------------------------


def test_probe_app_reports_the_role_and_a_standby_is_ready() -> None:
    state = ProcessState(role="standby")
    app = probe_app({"database": _ok}, state)
    r = _get(app, "/readyz")
    assert r.status_code == 200
    assert r.json() == {"status": "ready", "role": "standby", "checks": {"database": "ok"}}
    state.role = "leader"
    assert _get(app, "/readyz").json()["role"] == "leader"
    assert _get(app, "/healthz").status_code == 200


def test_probe_app_is_not_ready_without_the_database() -> None:
    r = _get(probe_app({"database": _broken}, ProcessState(role="standby")), "/readyz")
    assert r.status_code == 503
    assert r.json() == {"status": "not_ready", "role": "standby", "checks": {"database": "failed"}}


def test_probe_app_serves_nothing_else() -> None:
    app = probe_app({"database": _ok}, ProcessState())
    assert _get(app, "/.well-known/security.txt").status_code == 404
    assert _get(app, "/metrics").status_code == 404


def test_probe_server_only_with_a_port_and_on_loopback_by_default() -> None:
    assert probe_server({}, {}, ProcessState()) is None
    server = probe_server({"FLOW_PROBE_PORT": "8447"}, {}, ProcessState())
    assert server is not None
    assert (server.config.host, server.config.port) == ("127.0.0.1", 8447)
    other = probe_server(
        {"FLOW_PROBE_PORT": "9000", "FLOW_PROBE_HOST": "0.0.0.0"},  # noqa: S104 - setting under test
        {},
        ProcessState(),
    )
    assert other is not None
    assert other.config.host == "0.0.0.0"  # noqa: S104


def test_connect_probe_opens_and_closes_one_connection() -> None:
    events: list[str] = []

    class Con:
        async def fetchval(self, sql: str) -> int:
            events.append(sql)
            return 1

        async def close(self) -> None:
            events.append("close")

    async def connect(dsn: str) -> Con:
        events.append(dsn)
        return Con()

    async def go() -> None:
        await connect_probe("postgresql://db/flow", connect)()

    asyncio.run(go())
    assert events == ["postgresql://db/flow", "SELECT 1", "close"]


# -- graceful drain (ADR 0110) ---------------------------------------------------------


def test_a_drain_signal_marks_not_ready_first_and_stops_after_the_delay() -> None:
    async def go() -> None:
        state = ProcessState(role="leader")
        stop = asyncio.Event()
        install_drain(state, stop, 0.2, signals=(signal.SIGUSR1,))
        app = probe_app({"database": _ok}, state)
        os.kill(os.getpid(), signal.SIGUSR1)
        await asyncio.sleep(0.05)
        assert state.draining
        assert not stop.is_set()
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://flow") as http:
            r = await http.get("/readyz")
            assert r.status_code == 503
            assert r.json()["status"] == "draining"
            assert (await http.get("/healthz")).status_code == 200
        await asyncio.wait_for(stop.wait(), 2.0)
        asyncio.get_running_loop().remove_signal_handler(signal.SIGUSR1)

    asyncio.run(go())


def test_a_second_signal_stops_at_once() -> None:
    async def go() -> None:
        state = ProcessState()
        stop = asyncio.Event()
        begin = install_drain(state, stop, 60.0, signals=())
        begin()
        assert state.draining and not stop.is_set()
        begin()
        assert stop.is_set()

    asyncio.run(go())


def test_without_delay_the_stop_follows_the_mark() -> None:
    async def go() -> None:
        state = ProcessState()
        stop = asyncio.Event()
        install_drain(state, stop, 0.0, signals=())()
        assert state.draining and stop.is_set()

    asyncio.run(go())


def test_drain_delay_comes_from_the_environment() -> None:
    assert drain_delay({}) == DRAIN_DELAY_S
    assert drain_delay({"FLOW_DRAIN_DELAY_S": "0"}) == 0.0
    assert drain_delay({"FLOW_DRAIN_DELAY_S": "12.5"}) == 12.5  # noqa: PLR2004
    with pytest.raises(ValueError, match="FLOW_DRAIN_DELAY_S"):
        drain_delay({"FLOW_DRAIN_DELAY_S": "-1"})


def test_the_api_reports_draining_on_its_readyz() -> None:
    state = ProcessState(draining=True)
    app = Starlette(routes=health_routes({"database": _ok}, state=state))
    r = _get(app, "/readyz")
    assert r.status_code == 503
    assert r.json() == {"status": "draining", "checks": {"database": "ok"}}


def test_listeners_leave_the_signals_to_the_process_drain() -> None:
    # uvicorn replaces SIGTERM/SIGINT handlers while it serves; a listener of a
    # Flow process must not, or the drain mark comes after the listener closed.
    async def go() -> None:
        loop = asyncio.get_running_loop()
        state = ProcessState()
        stop = asyncio.Event()
        install_drain(state, stop, 0.3)
        server = ProcessServer(
            uvicorn.Config(
                probe_app({"database": _ok}, state),
                host="127.0.0.1",
                port=0,
                lifespan="off",
                log_level="warning",
            )
        )
        serving = asyncio.create_task(server.serve())
        try:
            while not server.started:  # noqa: ASYNC110 - uvicorn offers no event
                await asyncio.sleep(0.01)
            port = server.servers[0].sockets[0].getsockname()[1]
            os.kill(os.getpid(), signal.SIGTERM)
            await asyncio.sleep(0.05)
            assert state.draining
            assert not server.should_exit
            async with httpx.AsyncClient() as http:
                r = await http.get(f"http://127.0.0.1:{port}/readyz")
            assert r.status_code == 503
            await asyncio.wait_for(stop.wait(), 2.0)
        finally:
            server.should_exit = True
            await serving
            loop.remove_signal_handler(signal.SIGTERM)
            loop.remove_signal_handler(signal.SIGINT)

    asyncio.run(go())
