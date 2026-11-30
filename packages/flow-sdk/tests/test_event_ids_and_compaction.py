"""Event ids (AR-64) and compaction at the source (AR-35, F10)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import httpx
import pytest

from papaia_flow_sdk import DiskBuffer, FlowClient, event_ids
from papaia_flow_sdk.compaction import Compactor, FilterError, interval_s
from papaia_flow_sdk.flow_stub import SUBSCRIPTION, FlowStub


def test_source_identity_and_position_are_stable() -> None:
    assert event_ids.from_source("in/a.csv", 1700000000, 42) == "in/a.csv/1700000000/42"
    assert event_ids.from_position(1234) == "1234"
    long = event_ids.from_source("x" * 600)
    assert len(long) == event_ids.ID_MAX_CHARS and long == event_ids.from_source("x" * 600)
    assert long != event_ids.from_source("x" * 599 + "y")
    with pytest.raises(event_ids.EventIdError):
        event_ids.from_source("path", None)


def test_payload_field_and_content_hash() -> None:
    by_field = event_ids.strategy({"event_id": "payload_field", "event_id_field": "order.no"})
    assert by_field("t", {"order": {"no": 4711}}) == "4711"
    with pytest.raises(event_ids.EventIdError):
        by_field("t", {"order": {}})
    with pytest.raises(event_ids.EventIdError):
        event_ids.strategy({"event_id": "payload_field"})
    hashed = event_ids.strategy({"event_id": "content_hash"})
    assert hashed("a/b", {"x": 1, "y": 2}) == hashed("a/b", {"y": 2, "x": 1})
    assert hashed("a/b", {"x": 1}) != hashed("a/c", {"x": 1})
    assert event_ids.content_hash("t", b"raw") == event_ids.content_hash("t", b"raw")
    with pytest.raises(event_ids.EventIdError):
        event_ids.strategy({"event_id": "random"})


def test_assigned_ids_are_new_per_receipt() -> None:
    assign = event_ids.strategy({})
    assert assign("t", {"x": 1}) != assign("t", {"x": 1})


def test_assigned_id_is_repeated_from_the_disk_buffer_after_a_hard_abort(tmp_path: Path) -> None:
    """AR-64 acceptance: a repeat from the buffer after a hard abort carries
    the same id, and Flow counts it as a duplicate, not as a new event."""
    path = tmp_path / "s.sqlite"
    receipt = {
        "specversion": "1.0",
        "id": event_ids.assigned(),
        "source": "urn:edge",
        "type": "x.edge.v1",
        "data": {"v": 1},
    }
    # Process 1: buffered, then the source is acknowledged; delivered, but the
    # process dies before it can drop the event from the buffer.
    DiskBuffer(path).add(receipt)

    async def go() -> None:
        flow = FlowStub(trigger="t")
        http = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=flow.app()), base_url="http://flow"
        )
        client = FlowClient(http, "p", "i1", "sha256:" + "0" * 64)
        await client.open()
        await client.deliver(SUBSCRIPTION, flow.epoch, DiskBuffer(path).peek(1))
        # Process 2 repeats from the buffer.
        again = DiskBuffer(path)
        results = await client.flush(SUBSCRIPTION, flow.epoch, again)
        assert results == [{"id": receipt["id"], "status": "duplicate"}]
        assert list(flow.accepted) == [receipt["id"]] and len(again) == 0

    asyncio.run(go())


def _compactor(config: dict[str, Any], path: str | None = None) -> tuple[Compactor, list[float]]:
    now = [0.0]
    return Compactor.from_config(config, path, clock=lambda: now[0]), now


def test_change_only_and_deadband() -> None:
    c, _ = _compactor({"change_only": True}, "v")
    assert [c.admit("k", {"v": v}) for v in [1, 1, 2, 2, 1]] == [True, False, True, False, True]
    assert c.admit("other", {"v": 1})  # state per key
    d, _ = _compactor({"deadband": 0.5}, "v")
    assert [d.admit("k", {"v": v}) for v in [10, 10.4, 10.6, 10.2, 11.2]] == [
        True,
        False,
        True,
        False,
        True,
    ]


def test_threshold_and_min_interval() -> None:
    c, _ = _compactor({"threshold": {"op": "gt", "value": 80}}, "temp")
    assert [c.admit("k", {"temp": t}) for t in [70, 81, 90, "hot"]] == [False, True, True, False]
    s, now = _compactor({"min_interval": "10s"})
    assert s.admit("k", 1)
    now[0] = 5
    assert not s.admit("k", 2)
    now[0] = 10
    assert s.admit("k", 3)
    assert interval_s("500ms") == 0.5 and interval_s("5m") == 300 and interval_s("1h") == 3600


def test_filter_configuration_is_checked() -> None:
    for bad in (
        {"window": 1},
        {"threshold": {"op": "eq", "value": 1}},
        {"deadband": -1},
        {"min_interval": "soon"},
    ):
        with pytest.raises(FilterError):
            Compactor.from_config(bad)
