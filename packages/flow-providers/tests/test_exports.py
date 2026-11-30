"""Export mode of ``sql`` ``query`` and ``docs`` ``csv_read`` (A9, ADR 0080):
rows as JSON-lines artifact pages within GW-02, bound to the execution,
answered as the references ``batch@1`` reads. The Flow side is the in-memory
stand-in; the database run is ``packages/flow-services/tests/test_export_pages.py``."""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
from test_docs import _pdf
from test_sql import CONFIG, FakeConn, _connect

from papaia_flow_providers import docs, sql
from papaia_flow_sdk import FlowClient
from papaia_flow_sdk.flow_stub import FlowStub

EXECUTION = "41:fetch:1"


class PortalConn(FakeConn):
    def portal(self, text: str, *values: Any, prefetch: int = 0) -> AsyncIterator[Any]:
        self.log.append(("portal", (text, values, prefetch)))
        rows = self.rows[: values[-1]]

        async def gen() -> AsyncIterator[Any]:
            for row in rows:
                yield row

        return gen()


setattr(PortalConn, sql.PORTAL_METHOD, PortalConn.portal)  # the driver's name


async def _flow() -> tuple[FlowStub, FlowClient]:
    flow = FlowStub()
    http = httpx.AsyncClient(transport=httpx.ASGITransport(app=flow.app()), base_url="http://f")
    client = FlowClient(http, "sql", "sql-1", "sha256:" + "0" * 64)
    await client.open()
    return flow, client


async def _call(app: Any, action: str, data: Any, connection: Any = None) -> dict[str, Any]:
    call = {
        "idempotency_key": "k-" + uuid.uuid4().hex,
        "execution_id": EXECUTION,
        "deadline": (dt.datetime.now(dt.UTC) + dt.timedelta(seconds=30)).isoformat(),
        "input": data,
        "connection": connection or {},
    }
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://p") as http:
        r = await http.post(
            f"/v1/actions/{action}", json=call, headers={"Idempotency-Key": call["idempotency_key"]}
        )
    answer: dict[str, Any] = r.json()
    return answer


def _rows(flow: FlowStub, pages: list[dict[str, Any]], limit: int) -> list[Any]:
    out: list[Any] = []
    for page in pages:
        stored = flow.artifacts[page["ref"]]
        assert stored["execution"] == EXECUTION
        assert stored["media_type"] == "application/x-ndjson" == page["media_type"]
        assert page["size"] == len(stored["data"]) <= limit
        out += [json.loads(line) for line in stored["data"].splitlines()]
    return out


def test_sql_query_exports_pages() -> None:
    rows = [{"id": i, "name": f"n{i}"} for i in range(50)]

    async def go() -> None:
        flow, client = await _flow()
        conn = PortalConn(["public.orders"], rows)
        app = sql.create_app(_connect(conn), artifacts=client, page_max_bytes=200)
        data = {"statement": "SELECT * FROM orders", "export": True, "max_rows": 40}
        answer = await _call(app, "query", data, {"config": CONFIG, "secrets": {"password": "pw"}})
        assert answer["status"] == "succeeded", answer
        out = answer["output"]
        assert out["row_count"] == 40 and out["truncated"] is True and "rows" not in out
        assert len(out["pages"]) >= 5
        assert all(set(p) == {"ref", "sha256", "size", "media_type"} for p in out["pages"])
        assert _rows(flow, out["pages"], 200) == rows[:40]
        assert ("begin", True) in conn.log  # still in a READ ONLY transaction

    asyncio.run(go())


def test_sql_export_refusals() -> None:
    async def go() -> None:
        conn = PortalConn(["public.orders"])
        call_conn = {"config": CONFIG, "secrets": {"password": "pw"}}
        no_channel = sql.create_app(_connect(conn))
        a = await _call(no_channel, "query", {"statement": "SELECT 1", "export": True}, call_conn)
        assert a["error"]["class"] == "permanent"
        _, client = await _flow()
        app = sql.create_app(_connect(conn), artifacts=client)
        b = await _call(
            app, "execute", {"statement": "DELETE FROM orders", "export": True}, call_conn
        )
        assert b["error"]["class"] == "invalid_input"
        c = await _call(
            app,
            "query",
            {"statement": "SELECT 1", "export": True, "max_rows": 2_000_000},
            call_conn,
        )
        assert c["error"]["class"] == "invalid_input"

    asyncio.run(go())


def test_csv_read_exports_pages() -> None:
    text = "id,name\n" + "".join(f"{i},n{i}\n" for i in range(25))

    async def go() -> None:
        flow, client = await _flow()
        app = docs.create_app(artifacts=client, page_max_bytes=100)
        answer = await _call(app, "csv_read", {"text": text, "export": True})
        assert answer["status"] == "succeeded", answer
        out = answer["output"]
        assert out["row_count"] == 25 and out["columns"] == ["id", "name"]
        assert _rows(flow, out["pages"], 100) == [
            {"id": str(i), "name": f"n{i}"} for i in range(25)
        ]
        inline = await _call(app, "csv_read", {"text": text, "export": False})
        assert inline["output"]["row_count"] == 25 and "pages" not in inline["output"]
        no_header = await _call(app, "csv_read", {"text": text, "export": True, "header": False})
        assert no_header["error"]["class"] == "invalid_input"
        odd = await _call(app, "csv_read", {"text": text, "export": "yes"})
        assert odd["error"]["class"] == "invalid_input"
        none = await _call(docs.create_app(), "csv_read", {"text": text, "export": True})
        assert none["error"]["class"] == "permanent"

    asyncio.run(go())


def test_readers_take_an_artifact_of_the_run() -> None:
    # ADR 0096: an attachment uploaded by one step reaches pdf_text of a
    # later step with the input token flow-control adds.
    pdf = _pdf("Rechnung 4711")

    async def go() -> None:
        flow, client = await _flow()
        app = docs.create_app(artifacts=client)
        ref = await client.upload_artifact(pdf, "application/pdf", execution=EXECUTION)
        art = {k: ref[k] for k in ("ref", "sha256", "size", "media_type")}
        token = flow.artifact_token(ref["ref"], "41:text:1", input_of_run=True)
        ok = await _call(app, "pdf_text", {"artifact": {**art, "token": token}})
        assert ok["status"] == "succeeded", ok
        assert "Rechnung 4711" in ok["output"]["pages"][0]
        foreign = flow.artifact_token(ref["ref"], "41:text:1")  # an execution token
        refused = await _call(app, "pdf_text", {"artifact": {**art, "token": foreign}})
        assert refused["error"]["class"] == "permanent"
        changed = {**art, "sha256": "sha256:" + "0" * 64, "token": token}
        assert (await _call(app, "pdf_text", {"artifact": changed}))["error"]["class"] == (
            "permanent"
        )
        assert (await _call(app, "pdf_text", {"artifact": art}))["error"]["class"] == (
            "invalid_input"
        )
        both = {"artifact": {**art, "token": token}, "content": "JVBERg=="}
        assert (await _call(app, "pdf_text", both))["error"]["class"] == "invalid_input"
        alone = await _call(docs.create_app(), "pdf_text", {"artifact": {**art, "token": token}})
        assert alone["error"]["class"] == "permanent"

    asyncio.run(go())
