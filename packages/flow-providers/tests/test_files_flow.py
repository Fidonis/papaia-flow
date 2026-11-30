"""Files provider as a process against the Flow side on PostgreSQL (FA-36).

Acceptance: trigger, restart after a hard kill, one action, against a
directory. The provider runs as its own process and is killed with SIGKILL.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import os
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import httpx
import pytest
from contract_support import KEY, OneStep, reset_contract
from engine_support import DIGEST, dsn, engine, event_identity, run  # noqa: F401 - fixture

from papaia_flow_contract.consumer import Consumer
from papaia_flow_contract.ingress import PgIngress
from papaia_flow_contract.poller import Poller, PollError
from papaia_flow_contract.registry import Binding, PollJob, Registry
from papaia_flow_providers.files import MANIFEST


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port: int = s.getsockname()[1]
        return port


class Process:
    def __init__(self, root: Path, port: int) -> None:
        self.root = root
        self.port = port
        self.proc: subprocess.Popen[bytes] | None = None

    def start(self) -> None:
        env = {**os.environ, "FLOW_FILES_ROOT": str(self.root), "FLOW_FILES_PORT": str(self.port)}
        self.proc = subprocess.Popen(  # noqa: S603 - fixed interpreter and module
            [sys.executable, "-m", "papaia_flow_providers.files"], env=env
        )
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            try:
                if httpx.get(f"http://127.0.0.1:{self.port}/v1/health", timeout=1).is_success:
                    return
            except httpx.HTTPError:
                time.sleep(0.1)
        raise RuntimeError("provider did not start")

    def kill(self) -> None:
        assert self.proc is not None
        self.proc.send_signal(signal.SIGKILL)
        self.proc.wait(10)


@contextmanager
def provider(root: Path) -> Iterator[Process]:
    p = Process(root, _free_port())
    p.start()
    try:
        yield p
    finally:
        if p.proc is not None and p.proc.poll() is None:
            p.kill()


def _drop(root: Path, *names: str, age_s: float = 30) -> None:
    # Files arrive in order of their names; the provider orders by status
    # change time, then path, so ties keep the name order.
    past = time.time() - age_s
    for i, name in enumerate(names):
        f = root / "in" / name
        f.parent.mkdir(exist_ok=True)
        f.write_text(name)
        os.utime(f, (past + i, past + i))


def test_trigger_and_restart_after_hard_kill(dsn: str, tmp_path: Path) -> None:  # noqa: F811
    _drop(tmp_path, "a.txt", "b.txt", "c.txt")

    async def body(p: Process) -> None:
        async with engine(dsn, planner=OneStep()) as env:
            await reset_contract(dsn)
            registry = Registry(env.pool)
            await registry.register(MANIFEST, endpoint=f"http://127.0.0.1:{p.port}")
            await registry.bind(
                Binding(
                    id="inbox",
                    provider="files",
                    trigger="new_file",
                    workflow="w",
                    folder="f",
                    deployment_digest=DIGEST,
                    config={"directory": "in", "settle_s": 0},
                    source="urn:papaia:files:inbox",
                )
            )
            async with httpx.AsyncClient(timeout=5) as http:
                poller = Poller(PgIngress(env.pool, KEY), http, page_size=2)

                async def poll() -> int:
                    await env.pool.execute(
                        "UPDATE flow_providers.subscriptions SET poll_due = NULL"
                    )
                    (job,) = await registry.claim_poll()
                    return await poller.run(job)

                assert await poll() == 3  # two pages of at most 2
                assert await poll() == 0
                p.kill()
                _drop(tmp_path, "d.txt", "e.txt", age_s=10)
                with pytest.raises((httpx.HTTPError, PollError)):
                    await poll()
                p.start()
                assert await poll() == 2
            ids = [
                r["event_id"]
                for r in await env.pool.fetch(
                    "SELECT event_id FROM flow_providers.events ORDER BY seq"
                )
            ]
            assert [i.split("@")[0] for i in ids] == [f"in/{n}.txt" for n in "abcde"]
            consumer = Consumer(env.pool, env.layer, identify=event_identity)
            assert await consumer.run_once() == 5
            assert (
                await env.pool.fetchval("SELECT count(DISTINCT run_id) FROM flow_providers.events")
                == 5
            )

    with provider(tmp_path) as p:
        run(body(p))


def test_action_is_idempotent_across_a_hard_kill(tmp_path: Path) -> None:
    def call(port: int, key: str, text: str) -> dict[str, object]:
        r = httpx.post(
            f"http://127.0.0.1:{port}/v1/actions/write_file",
            headers={"Idempotency-Key": key},
            json={
                "execution_id": "e-" + key,
                "idempotency_key": key,
                "deadline": (dt.datetime.now(dt.UTC) + dt.timedelta(seconds=10)).isoformat(),
                "input": {"path": "out/report.txt", "text": text},
            },
            timeout=5,
        )
        body: dict[str, object] = r.json()
        return body

    with provider(tmp_path) as p:
        first = call(p.port, "k1", "v1")
        assert first["status"] == "succeeded"
        assert call(p.port, "k1", "v1") == first
        p.kill()
        p.start()
        assert call(p.port, "k1", "v1")["output"] == first["output"]
        clash = call(p.port, "k2", "v2")
        assert clash["error"] == {"class": "conflict", "message": "file exists"}
    assert (tmp_path / "out" / "report.txt").read_text() == "v1"


def test_poller_rejects_bad_pages() -> None:
    pages = iter(
        [
            httpx.Response(500),
            httpx.Response(200, json={"events": "x"}),
            httpx.Response(200, json={"events": [], "position": "p" * 5000}),
        ]
    )

    async def go() -> None:
        transport = httpx.MockTransport(lambda request: next(pages))
        async with httpx.AsyncClient(transport=transport) as http:
            poller = Poller(PgIngress(None, KEY), http)
            job = PollJob("s", "p", "http://p", "t", {}, "urn:s", None, 1)
            for _ in range(3):
                with pytest.raises(PollError):
                    await poller.run(job)
            with pytest.raises(PollError, match="endpoint"):
                await poller.run(PollJob("s", "p", None, "t", {}, "urn:s", None, 1))

    asyncio.run(go())
