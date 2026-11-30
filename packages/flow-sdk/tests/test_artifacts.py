"""Rows as artifact pages (AR-62, GW-02, ADR 0078): JSON lines, each page within
its limit, bound to the execution, references in the shape ``batch@1`` reads."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest

from papaia_flow_sdk import FlowClient
from papaia_flow_sdk.artifacts import NDJSON, PageWriter, export_rows
from papaia_flow_sdk.flow_stub import FlowStub


async def _client(flow: FlowStub) -> FlowClient:
    http = httpx.AsyncClient(transport=httpx.ASGITransport(app=flow.app()), base_url="http://f")
    client = FlowClient(http, "p", "i1", "sha256:" + "0" * 64)
    await client.open()
    return client


def test_rows_become_pages_within_the_limit() -> None:
    rows = [{"n": i, "text": "äöü" * 10} for i in range(1000)]

    async def go() -> tuple[FlowStub, list[dict[str, Any]], int]:
        flow = FlowStub()
        pages, count = await export_rows(
            await _client(flow), rows, execution="41:export:1", page_max_bytes=8 * 1024
        )
        return flow, pages, count

    flow, pages, count = asyncio.run(go())
    assert count == 1000 and len(pages) > 1
    back: list[Any] = []
    for page in pages:
        assert set(page) == {"ref", "sha256", "size", "media_type"}
        stored = flow.artifacts[page["ref"]]
        assert stored["execution"] == "41:export:1" and stored["media_type"] == NDJSON
        assert page["size"] == len(stored["data"]) <= 8 * 1024
        assert page["sha256"] == stored["sha256"]
        back += [json.loads(x) for x in stored["data"].splitlines()]
    assert back == rows


def test_async_rows_and_the_empty_export() -> None:
    async def gen() -> AsyncIterator[dict[str, int]]:
        for i in range(3):
            yield {"i": i}

    async def go() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        client = await _client(FlowStub())
        some, _ = await export_rows(client, gen(), execution="1:s:1")
        none, n = await export_rows(client, [], execution="1:s:1")
        assert n == 0
        return some, none

    some, none = asyncio.run(go())
    assert len(some) == 1 and none == []


def test_refused_rows_and_settings() -> None:
    async def go() -> None:
        client = await _client(FlowStub())
        with pytest.raises(ValueError, match="object"):
            await export_rows(client, [[1, 2]], execution="1:s:1")
        with pytest.raises(ValueError, match="larger than a page"):
            await export_rows(client, [{"x": "y" * 100}], execution="1:s:1", page_max_bytes=50)
        with pytest.raises(ValueError, match="GW-02"):
            PageWriter(client, "1:s:1", page_max_bytes=26 * 1024 * 1024)
        with pytest.raises(ValueError, match="execution"):
            PageWriter(client, "")

    asyncio.run(go())
