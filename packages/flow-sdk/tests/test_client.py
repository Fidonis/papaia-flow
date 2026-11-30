"""Flow client of the SDK against the in-memory Flow side: batches within GW-51
and GW-52, delivery from a buffer without loss on 429 (GW-54, GW-56), stale
lease (AR-63), back channel (AR-61), callbacks and artifacts (AR-62)."""

from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path
from typing import Any

import httpx
import pytest

from papaia_flow_contract_core import limits
from papaia_flow_sdk import Buffer, DiskBuffer, EventTooLargeError, FlowClient, StaleLeaseError
from papaia_flow_sdk.client import batches
from papaia_flow_sdk.flow_stub import SUBSCRIPTION, FlowStub


def _event(n: int, size: int = 10) -> dict[str, Any]:
    return {
        "specversion": "1.0",
        "id": f"e-{n}",
        "source": "urn:test",
        "type": "x.test.v1",
        "data": {"v": "x" * size},
    }


async def _client(flow: FlowStub) -> FlowClient:
    async def no_sleep(_s: float) -> None:
        return None

    http = httpx.AsyncClient(transport=httpx.ASGITransport(app=flow.app()), base_url="http://flow")
    client = FlowClient(http, "p", "i1", "sha256:" + "0" * 64, sleep=no_sleep)
    await client.open()
    return client


def test_batches_keep_count_and_byte_limits() -> None:
    small = [_event(i) for i in range(250)]
    assert [len(b) for b in batches(small)] == [100, 100, 50]
    big = [_event(i, 60_000) for i in range(40)]  # ~60 KiB each, within GW-51
    parts = batches(big)
    assert all(sum(len(str(e)) for e in b) < limits.BATCH_MAX_BYTES for b in parts)
    assert sum(len(b) for b in parts) == 40 and len(parts) >= 3
    with pytest.raises(EventTooLargeError, match="artifact"):
        batches([_event(1, limits.ENVELOPE_MAX_BYTES)])


@pytest.mark.parametrize("kind", ["memory", "disk"])
def test_flush_from_the_buffer_loses_nothing_on_429(kind: str, tmp_path: Path) -> None:
    async def go() -> None:
        flow = FlowStub(trigger="t", throttle=2)
        client = await _client(flow)
        client.max_attempts = 2  # the first flush gives up while throttled
        buffer: Buffer | DiskBuffer = (
            Buffer() if kind == "memory" else DiskBuffer(tmp_path / "b.sqlite")
        )
        for i in range(150):
            buffer.add(_event(i))
        with pytest.raises(TimeoutError):
            await client.flush(SUBSCRIPTION, flow.epoch, buffer, "pos-150")
        assert len(buffer) == 150
        results = await client.flush(SUBSCRIPTION, flow.epoch, buffer, "pos-150")
        assert len(results) == 150 and len(buffer) == 0
        assert sorted(flow.accepted) == sorted(f"e-{i}" for i in range(150))

    asyncio.run(go())


def test_stale_lease_keeps_the_buffer() -> None:
    async def go() -> None:
        flow = FlowStub(trigger="t")
        client = await _client(flow)
        buffer = Buffer()
        buffer.add(_event(1))
        old = flow.epoch
        flow.take_over()
        with pytest.raises(StaleLeaseError):
            await client.flush(SUBSCRIPTION, old, buffer)
        assert len(buffer) == 1

    asyncio.run(go())


def test_disk_buffer_survives_a_hard_abort_with_the_same_ids(tmp_path: Path) -> None:
    path = tmp_path / "edge" / "s.sqlite"
    first = DiskBuffer(path)
    for i in range(3):
        first.add(_event(i))
    first.confirm(1)
    # No close: the process is gone; a new process opens the same file.
    second = DiskBuffer(path)
    assert [e["id"] for e in second.peek(10)] == ["e-1", "e-2"]
    second.close()
    first.close()


def test_disk_buffer_limits_of_the_network_edge(tmp_path: Path) -> None:
    now = [1000.0]
    b = DiskBuffer(tmp_path / "b.sqlite", max_events=2, max_age_s=10, clock=lambda: now[0])
    edge = DiskBuffer(tmp_path / "d.sqlite")
    assert (edge.max_events, edge.max_age_s) == (100_000, 24 * 3600)  # GW-56, network edge
    edge.close()
    b.add(_event(1))
    now[0] += 11
    assert b.full()
    with pytest.raises(Exception, match="buffered"):
        b.add(_event(2))
    b.confirm(1)
    b.add(_event(2))
    b.add(_event(3))
    assert b.full() and len(b) == 2
    b.close()


def test_back_channel_jobs_and_answers() -> None:
    async def go() -> None:
        flow = FlowStub()
        job = flow.enqueue("echo", {"input": {"value": 1}})
        client = await _client(flow)
        jobs = await client.fetch_jobs(max_jobs=5, wait_s=0.1)
        assert [j["id"] for j in jobs] == [job]
        await client.answer_job(job, {"status": "succeeded", "output": {"value": 1}})
        assert flow.results[job]["output"] == {"value": 1}

    asyncio.run(go())


def test_session_is_renewed_after_401() -> None:
    async def go() -> None:
        flow = FlowStub()
        client = await _client(flow)
        client.token = "expired"
        assert await client.fetch_jobs() == []
        assert len(flow.sessions) == 2

    asyncio.run(go())


def test_callback_carries_the_one_time_token() -> None:
    async def go() -> None:
        flow = FlowStub()
        client = await _client(flow)
        cb, token = flow.open_callback()
        await client.callback(
            {"url": f"/provider/v1/callbacks/{cb}", "token": token}, {"status": "succeeded"}
        )
        assert flow.callback_answers[cb] == [{"status": "succeeded"}]
        with pytest.raises(httpx.HTTPStatusError):
            await client.callback({"url": f"/provider/v1/callbacks/{cb}", "token": "x"}, {})

    asyncio.run(go())


def test_artifact_upload_and_fetch() -> None:
    async def go() -> None:
        flow = FlowStub(trigger="t")
        client = await _client(flow)
        data = b'{"a":1}\n{"a":2}\n'
        ref = await client.upload_artifact(data, "application/x-ndjson", execution="7:rows")
        assert ref["sha256"] == "sha256:" + hashlib.sha256(data).hexdigest()
        assert ref["size"] == len(data) and ref["media_type"] == "application/x-ndjson"
        assert flow.artifacts[ref["ref"]]["execution"] == "7:rows"
        body, media = await client.fetch_artifact(
            ref["ref"], flow.artifact_token(ref["ref"], "7:rows")
        )
        assert body == data and media.startswith("application/x-ndjson")
        with pytest.raises(httpx.HTTPStatusError):
            await client.fetch_artifact(ref["ref"], flow.artifact_token(ref["ref"], "8:other"))
        by_sub = await client.upload_artifact(b"x", "text/plain", subscription=SUBSCRIPTION)
        assert flow.artifacts[by_sub["ref"]]["subscription"] == SUBSCRIPTION
        with pytest.raises(ValueError, match="one subscription or one execution"):
            await client.upload_artifact(b"x", "text/plain")
        with pytest.raises(ValueError, match="GW-02"):
            await client.upload_artifact(
                b"x" * (limits.ARTIFACT_MAX_BYTES + 1), "text/plain", execution="7:rows"
            )

    asyncio.run(go())
