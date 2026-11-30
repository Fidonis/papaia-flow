"""Multi-host DSN and reconnect with jittered backoff (ADR 0110).

The pinned asyncpg tries the hosts of a multi-host DSN in order and accepts
``target_session_attrs``; Flow asks for a writable session when several
hosts are named, so a fail-over of the database moves the processes to the
new primary. Start-up connections retry with jittered backoff until a
deadline (the RTO) instead of exiting at the first refused connection. The
retry is checked against a stand-in connect function; the multi-host DSN
against the test database with an unreachable first host.
"""

from __future__ import annotations

import random

import asyncpg
import pytest
from engine_support import dsn, run  # noqa: F401 - fixture

from papaia_flow_engine import pool


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        ("postgresql://u:p@db:5432/flow", "postgresql://u:p@db:5432/flow"),
        (
            "postgresql://u:p@db1:5432,db2:5432/flow",
            "postgresql://u:p@db1:5432,db2:5432/flow?target_session_attrs=read-write",
        ),
        (
            "postgresql://u:p@db1,db2/flow?sslmode=verify-full",
            "postgresql://u:p@db1,db2/flow?sslmode=verify-full&target_session_attrs=read-write",
        ),
        (
            "postgresql://u:p@/flow?host=db1,db2",
            "postgresql://u:p@/flow?host=db1,db2&target_session_attrs=read-write",
        ),
        # An explicit choice of the operator stays.
        (
            "postgresql://u:p@db1,db2/flow?target_session_attrs=primary",
            "postgresql://u:p@db1,db2/flow?target_session_attrs=primary",
        ),
    ],
)
def test_multi_host_dsn_asks_for_a_writable_session(given: str, expected: str) -> None:
    assert pool.writer_dsn(given) == expected


def test_reconnect_comes_from_the_environment() -> None:
    assert pool.Reconnect.from_env({}) == pool.Reconnect()
    assert pool.Reconnect().deadline_s == 120.0  # noqa: PLR2004 - RTO of class L
    assert pool.Reconnect.from_env({"FLOW_DB_CONNECT_DEADLINE_S": "30"}).deadline_s == 30.0  # noqa: PLR2004
    with pytest.raises(ValueError, match="FLOW_DB_CONNECT_DEADLINE_S"):
        pool.Reconnect.from_env({"FLOW_DB_CONNECT_DEADLINE_S": "0"})


class StandIn:
    """A connect function that fails ``failures`` times, then succeeds."""

    def __init__(self, failures: int, error: BaseException) -> None:
        self.failures = failures
        self.error = error
        self.calls = 0

    async def __call__(self) -> str:
        self.calls += 1
        if self.calls <= self.failures:
            raise self.error
        return "connected"


class Clock:
    def __init__(self) -> None:
        self.now = 0.0
        self.slept: list[float] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


def test_transient_failures_are_retried_with_jittered_backoff() -> None:
    clock = Clock()
    standin = StandIn(4, ConnectionRefusedError())
    reconnect = pool.Reconnect(deadline_s=60.0, base_s=0.5, cap_s=4.0)
    result = run(reconnect.run(standin, sleep=clock.sleep, clock=clock, rng=random.Random(3)))
    assert result == "connected"
    assert standin.calls == 5  # noqa: PLR2004
    for n, wait in enumerate(clock.slept, start=1):
        nominal = min(4.0, 0.5 * 2 ** (n - 1))
        assert nominal / 2 <= wait <= nominal, (n, wait)


@pytest.mark.parametrize(
    "error",
    [
        ConnectionRefusedError(),
        OSError("no route"),
        TimeoutError(),
        asyncpg.exceptions.CannotConnectNowError("starting up"),
        asyncpg.exceptions.TargetServerAttributeNotMatched("read-only"),
    ],
)
def test_each_transient_failure_is_retried(error: BaseException) -> None:
    clock = Clock()
    standin = StandIn(1, error)
    assert run(pool.Reconnect().run(standin, sleep=clock.sleep, clock=clock)) == "connected"


def test_retry_stops_at_the_deadline_with_the_last_error() -> None:
    clock = Clock()
    standin = StandIn(10_000, ConnectionRefusedError("down"))
    reconnect = pool.Reconnect(deadline_s=20.0, base_s=1.0, cap_s=5.0)
    with pytest.raises(ConnectionRefusedError, match="down"):
        run(reconnect.run(standin, sleep=clock.sleep, clock=clock))
    assert clock.now <= 20.0  # noqa: PLR2004
    assert standin.calls > 1


def test_a_refused_login_is_not_retried() -> None:
    clock = Clock()
    standin = StandIn(1, asyncpg.exceptions.InvalidPasswordError("wrong"))
    with pytest.raises(asyncpg.exceptions.InvalidPasswordError):
        run(pool.Reconnect().run(standin, sleep=clock.sleep, clock=clock))
    assert standin.calls == 1
    assert clock.slept == []


def _with_dead_first_host(target: str) -> str:
    head, at, rest = target.rpartition("@")
    return f"{head}{at}127.0.0.1:1,{rest}"


def test_multi_host_dsn_skips_an_unreachable_host(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        multi = _with_dead_first_host(dsn)
        con = await pool.connect(multi)
        try:
            assert await con.fetchval("SELECT NOT pg_is_in_recovery()")
        finally:
            await con.close()
        p = await pool.create_pool(multi, min_size=1, max_size=1)
        try:
            assert await p.fetchval("SELECT 1") == 1
        finally:
            await p.close()

    run(body())
