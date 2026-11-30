"""Harness helpers: database reset, process management, broker control."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import asyncpg
import httpx

from flowspike import common

HERE = Path(__file__).resolve().parent
SPIKE = HERE.parent
LOGS = SPIKE / "out" / "logs"


async def reset_db() -> None:
    admin = await asyncpg.connect(common.DB_DSN)
    exists = await admin.fetchval("SELECT 1 FROM pg_database WHERE datname = 'target'")
    if not exists:
        await admin.execute("CREATE DATABASE target")
    await admin.execute(
        "DROP TABLE IF EXISTS provider_instances, subscriptions, events, runs, poll_jobs, "
        "action_jobs, artifacts, faults, settings, lease_log CASCADE"
    )
    await admin.execute((HERE / "schema.sql").read_text())
    await admin.close()
    target = await asyncpg.connect(common.TARGET_DSN)
    await target.execute(
        "DROP TABLE IF EXISTS items, orders, flow_idempotency;"
        "CREATE TABLE items (id bigserial PRIMARY KEY, val text, version int NOT NULL DEFAULT 1);"
        "CREATE TABLE orders (id bigserial PRIMARY KEY, ref text UNIQUE, note text);"
        "CREATE TABLE flow_idempotency (key text PRIMARY KEY, response jsonb NOT NULL);"
    )
    await target.close()


class Proc:
    def __init__(self, name: str, module: str, env: dict[str, str] | None = None) -> None:
        self.name = name
        self.module = module
        self.env = env or {}
        self.p: subprocess.Popen[bytes] | None = None

    def start(self) -> Proc:
        LOGS.mkdir(parents=True, exist_ok=True)
        log = (LOGS / f"{self.name}.log").open("ab")
        self.p = subprocess.Popen(  # noqa: S603
            [sys.executable, "-m", self.module], cwd=SPIKE, stdout=log, stderr=log,
            env={**os.environ, **self.env},
        )
        return self

    def kill(self) -> float:
        assert self.p is not None
        t = time.time()
        self.p.send_signal(signal.SIGKILL)
        self.p.wait()
        return t

    def alive(self) -> bool:
        return self.p is not None and self.p.poll() is None

    def stop(self) -> None:
        if self.alive():
            self.kill()


def wait_http(url: str, timeout: float = 15) -> None:
    end = time.time() + timeout
    while time.time() < end:
        try:
            httpx.get(url, timeout=1)
            return
        except httpx.HTTPError:
            time.sleep(0.1)
    raise RuntimeError(f"{url} not up")


def docker(*args: str) -> str:
    return subprocess.run(  # noqa: S603
        ["docker", "compose", "-p", "flow-spike-f", *args], cwd=SPIKE, check=True,
        capture_output=True, text=True,
    ).stdout


def kill_broker() -> float:
    t = time.time()
    docker("kill", "-s", "KILL", "broker")
    return t


def start_broker() -> None:
    docker("up", "-d", "--wait", "broker")


async def q(sql: str, *args: Any) -> list[asyncpg.Record]:
    conn = await asyncpg.connect(common.DB_DSN)
    try:
        return await conn.fetch(sql, *args)
    finally:
        await conn.close()


async def qv(sql: str, *args: Any) -> Any:
    conn = await asyncpg.connect(common.DB_DSN)
    try:
        return await conn.fetchval(sql, *args)
    finally:
        await conn.close()
