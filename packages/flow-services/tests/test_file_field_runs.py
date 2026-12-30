"""A run files an artifact with an action of an add-on (ADR 0228), end to end
through the worker protocol: the archive entry of a platform catalog, the
claim of flow-control, the worker, the link bridge or the MCP bridge, the
artifact channel of flow-ingress and a stand-in tool server that decodes the
field and compares the checksum. Needs ``FLOW_TEST_DSN`` (``make test-db``)."""

from __future__ import annotations

import base64
import binascii
import dataclasses
import hashlib
import json
import logging
import os
from collections.abc import AsyncIterator, Iterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import catalog_support as cs
import httpx
import pytest
from api_support import reset_api
from cryptography.hazmat.primitives.asymmetric import ec
from engine_support import dsn, require_dsn, run  # noqa: F401
from interpreter_support import definition
from papaia_kit.catalog import parse_services
from services_support import Rig, rig
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from papaia_flow_contract import link, spec
from papaia_flow_contract.app import create_app as ingress_app
from papaia_flow_contract.context import ContextAssertions
from papaia_flow_contract.ingress import PgIngress
from papaia_flow_engine.retry import Outcome
from papaia_flow_interpreter.evaluator import Evaluator
from papaia_flow_providers import link_bridge, mcp_bridge
from papaia_flow_release.routes import policy_from
from papaia_flow_sdk import FlowClient
from papaia_flow_services import platform_catalog
from papaia_flow_services.capability_approval import hashes
from papaia_flow_services.exchange import StepAuth, StepToken
from papaia_flow_services.language_model import Answer
from papaia_flow_services.llm_control import LlmControl
from papaia_flow_services.worker import llm_executor

PDF = b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n" + os.urandom(3000) + b"\n%%EOF\n"
JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00" + os.urandom(4000) + b"\xff\xd9"
DONE = {"succeeded", "failed", "paused"}
IDENTITY = "svc-flow-ops"  # the identity of the definitions of the rig
AUDIENCE = "mcp-archive"

UPLOAD = cs.operation(
    "upload_document",
    "write",
    title={"de": "Dokument ablegen", "en": "File a document"},
    resource={"type": "document"},
    data_class_max="personal",
    input_schema={
        "type": "object",
        "additionalProperties": False,
        "required": ["file_base64", "filename"],
        "properties": {
            "file_base64": {
                "type": "string",
                "contentEncoding": "base64",
                "minLength": 4,
                "maxLength": 139810136,
            },
            "filename": {"type": "string", "minLength": 1, "maxLength": 255},
            "title": {"type": "string", "maxLength": 128},
        },
    },
)
FILING = definition(
    """
- id: file
  type: archive_documents/upload_document@1
  input: {file_base64: "${trigger.data.file}", filename: "${trigger.data.name}"}
"""
)
CAUGHT = definition(
    """
- id: attempt
  type: try@1
  steps:
    - id: file
      type: archive_documents/upload_document@1
      input: {file_base64: "${trigger.data.file}", filename: "${trigger.data.name}"}
  catch:
    - id: stop
      type: end@1
      outcome: failed
      message: "caught ${steps.file.error.class}: ${steps.file.error.detail.message}"
"""
)
OVER_MCP = definition(
    """
- id: file
  type: mcp@1
  server: Archive
  tool: upload_document
  input: {file_base64: "${trigger.data.file}", filename: "${trigger.data.name}"}
"""
)


class Archive:
    """Stand-in tool server: decodes the field as the archive does and keeps
    the checksum of what arrived. ``refuse`` makes it echo its arguments."""

    def __init__(self) -> None:
        self.filed: list[dict[str, Any]] = []
        self.bodies: list[bytes] = []
        self.bearers: set[str] = set()
        self.refuse = False
        # The largest request its server takes, as server libraries bound it.
        self.body_max: int | None = None

    def _file(self, arguments: dict[str, Any]) -> dict[str, Any]:
        if self.refuse:
            text = f"refused: {json.dumps(arguments)}"
            return {"isError": True, "content": [{"type": "text", "text": text}]}
        try:
            raw = base64.b64decode(arguments["file_base64"], validate=True)
        except (binascii.Error, TypeError, KeyError):
            text = "file_base64 is not valid base64"
            return {"isError": True, "content": [{"type": "text", "text": text}]}
        self.filed.append(
            {
                "filename": arguments["filename"],
                "sha256": "sha256:" + hashlib.sha256(raw).hexdigest(),
            }
        )
        return {"content": [{"type": "text", "text": "filed"}], "structuredContent": {"task": "t1"}}

    async def endpoint(self, request: Request) -> Response:
        if request.method == "DELETE":
            return Response(status_code=204)
        length = int(request.headers.get("content-length", "0"))
        if self.body_max is not None and length > self.body_max:
            return Response(status_code=413)
        body = await request.body()
        self.bodies.append(body)
        self.bearers.add(request.headers.get("authorization", ""))
        msg = json.loads(body)
        if "id" not in msg:
            return Response(status_code=202)
        result: dict[str, Any] = {}
        if msg["method"] == "tools/list":
            result = {"tools": [TOOL]}
        elif msg["method"] == "tools/call":
            result = self._file(msg["params"]["arguments"])
        return JSONResponse({"jsonrpc": "2.0", "id": msg["id"], "result": result})

    def client(self) -> httpx.AsyncClient:
        app = Starlette(routes=[Route("/mcp", self.endpoint, methods=["POST", "DELETE"])])
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=app))


TOOL = {
    "name": "upload_document",
    "description": "File a document",
    "inputSchema": UPLOAD["input_schema"],
}


@dataclass
class Tokens:
    calls: list[tuple[str, str]] = field(default_factory=list)

    async def for_service(self, identity: str, audience: str) -> StepToken:
        self.calls.append((identity, audience))
        return StepToken(f"run-token:{identity}:{audience}", identity, 4e9)


@pytest.fixture(scope="module")
def evaluator() -> Iterator[Evaluator]:
    require_dsn()
    ev = Evaluator()
    try:
        yield ev
    finally:
        ev.close()


@dataclass
class World:
    r: Rig
    archive: Archive
    pins: dict[str, str]
    fetched: list[str]

    async def artifact(self, ref: str, data: bytes, execution: str) -> dict[str, Any]:
        digest = "sha256:" + hashlib.sha256(data).hexdigest()
        await self.r.env.pool.execute(
            "INSERT INTO flow_providers.artifacts (ref, provider, execution, data, size, sha256,"
            " media_type, expires_at) VALUES ($1, 'archive', $2, $3, $4, $5,"
            " 'application/octet-stream', clock_timestamp() + interval '1 hour')",
            ref,
            execution,
            data,
            len(data),
            digest,
        )
        return {"ref": ref, "sha256": digest, "size": len(data)}

    async def filed(
        self, text: str, data: bytes, mark: str, name: str, **changes: Any
    ) -> tuple[int, str]:
        """A run whose own artifact holds ``data``; its end."""
        ref = "art_" + mark * 32
        given = {
            "ref": ref,
            "sha256": "sha256:" + hashlib.sha256(data).hexdigest(),
            "size": len(data),
            **changes,
        }
        event = {"id": f"e-{mark}", "data": {"file": given, "name": name}}
        run_id = await self.r.start(text, event, capabilities=self.pins)
        await self.artifact(ref, data, f"{run_id}:fetch:1")
        return run_id, await self.r.until(await self.r.worker(), run_id, DONE)

    async def record(self, run_id: int) -> str:
        """Everything the run left behind: the run, its journal, the access log."""
        out = json.dumps(dataclasses.asdict(await self.r.env.layer.run(run_id)), default=str)
        out += json.dumps(await self.r.env.layer.audit(run_id), default=str)
        for table in await self.r.env.pool.fetch(
            "SELECT table_schema, table_name FROM information_schema.tables"
            " WHERE table_schema LIKE 'flow%' AND table_type = 'BASE TABLE'"
            " AND table_name <> 'artifacts'"
        ):
            rows = await self.r.env.pool.fetch(
                f'SELECT t::text AS row FROM "{table["table_schema"]}"."{table["table_name"]}" t'  # noqa: S608 - names of the catalog
            )
            out += "\n".join(str(row["row"]) for row in rows)
        return out


@asynccontextmanager
async def world(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> AsyncIterator[World]:
    archive = Archive()
    auth = StepAuth(
        resources={"archive_documents": AUDIENCE},
        exchange=Tokens(),  # type: ignore[arg-type]
        assertions=ContextAssertions(
            ec.generate_private_key(ec.SECP256R1()), "c1", "urn:flow", "default"
        ),
        vault=None,
    )
    async with archive.client() as upstream, rig(dsn, tmp_path, evaluator, step_auth=auth) as r:
        ingress = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=ingress_app(PgIngress(r.env.pool, b"k" * 32))),
            base_url="https://flow-ingress",
        )
        r.clients.append(ingress)
        fetched: list[str] = []

        async def seen(request: httpx.Request) -> None:
            fetched.append(request.headers["authorization"].removeprefix("Bearer "))

        ingress.event_hooks["request"].append(seen)
        # The declaration flow-control derives from the platform catalog.
        entry = cs.entry("archive.documents", operations=[UPLOAD], audience=AUDIENCE)
        (found,) = [
            f
            for name, f in platform_catalog.offered(parse_services(cs.services(entry)))
            if name == "archive-documents"
        ]
        declaration = found[1]
        assert declaration is not None, found[2]
        linked = link.manifest_of("archive-documents", "1.0.0", declaration)
        served = mcp_bridge.manifest_from_tools("Archive", [TOOL], "1.0.0").manifest

        def channel(manifest: dict[str, Any]) -> FlowClient:
            name = manifest["metadata"]["name"]
            return FlowClient(ingress, name, "i-1", spec.manifest_digest(manifest))

        apps = [
            (
                linked,
                link_bridge.create_app(
                    "archive-documents",
                    "1.0.0",
                    declaration,
                    upstream,
                    servers={"archive-documents": "https://archive-tools/mcp"},
                    context_mode="off",
                    platform=upstream,
                    artifacts=channel(linked),
                ),
            ),
            (
                served,
                mcp_bridge.create_app(
                    served,
                    "https://archive-tools/mcp",
                    upstream,
                    context_mode="off",
                    artifacts=channel(served),
                ),
            ),
        ]
        pins: dict[str, str] = {}
        for manifest, app in apps:
            url = await r.provider(manifest["metadata"]["name"], app)
            await r.registry.register(manifest, endpoint=url, registered_by="alice")
            pins |= hashes(manifest)
        yield World(r, archive, pins, fetched)


@pytest.mark.parametrize("text", [FILING, OVER_MCP], ids=["link", "mcp"])
def test_a_run_files_a_pdf_and_a_photo_from_its_artifacts(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
    text: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def body() -> None:
        async with world(dsn, tmp_path, evaluator) as w:
            for data, mark, name in ((PDF, "a", "invoice.pdf"), (JPEG, "b", "photo.jpg")):
                run_id, state = await w.filed(text, data, mark, name)
                assert state == "succeeded", (await w.r.env.layer.run(run_id)).steps
                assert w.archive.filed[-1] == {
                    "filename": name,
                    "sha256": "sha256:" + hashlib.sha256(data).hexdigest(),
                }
                # The run keeps the reference, never the content or the token.
                encoded = base64.b64encode(data).decode()
                token = w.fetched[-1]
                left = await w.record(run_id) + caplog.text
                assert "art_" + mark * 32 in left
                assert encoded[:24] not in left
                assert encoded[-24:] not in left
                assert token not in left
                assert token.encode() not in b"".join(w.archive.bodies)
            if text is FILING:
                # The target decides over the identity of the run, as before.
                assert w.archive.bearers == {f"Bearer run-token:{IDENTITY}:{AUDIENCE}"}

    with caplog.at_level(logging.DEBUG):
        run(body())


@pytest.mark.parametrize("text", [FILING, OVER_MCP], ids=["link", "mcp"])
def test_an_artifact_of_another_run_is_refused_and_nothing_is_sent(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
    text: str,
) -> None:
    async def body() -> None:
        async with world(dsn, tmp_path, evaluator) as w:
            foreign = await w.artifact("art_" + "f" * 32, PDF, "999999:fetch:1")
            run_id = await w.r.start(
                text,
                {"id": "e-f", "data": {"file": foreign, "name": "a.pdf"}},
                capabilities=w.pins,
            )
            assert await w.r.until(await w.r.worker(), run_id, DONE) == "failed"
            assert (await w.r.env.layer.run(run_id)).steps[0].error == {
                "class": "permanent",
                "detail": {"class": "artifact_not_of_run"},
            }
            assert (w.archive.bodies, w.fetched) == ([], [])

    run(body())


def test_a_file_that_is_too_large_is_caught_by_the_workflow(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        async with world(dsn, tmp_path, evaluator) as w:
            run_id, state = await w.filed(CAUGHT, PDF, "a", "a.pdf", size=26 * 1024 * 1024)
            view = await w.r.env.layer.run(run_id)
            assert state == "failed"
            assert "caught invalid_input: file_too_large: file_base64" in str(view.output)
            assert (w.archive.bodies, w.fetched) == ([], [])

    run(body())


def test_a_large_file_meets_the_bound_of_the_target(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    """Several MiB through flow-ingress, bridge and target; a target that takes
    less gives an error the workflow catches, and nothing is filed."""

    async def body() -> None:
        async with world(dsn, tmp_path, evaluator) as w:
            large = b"%PDF-1.7\n" + os.urandom(6 * 1024 * 1024)
            _, state = await w.filed(FILING, large, "a", "large.pdf")
            assert state == "succeeded"
            assert w.archive.filed == [
                {
                    "filename": "large.pdf",
                    "sha256": "sha256:" + hashlib.sha256(large).hexdigest(),
                }
            ]
            w.archive.body_max = 4 * 1024 * 1024
            run_id, state = await w.filed(CAUGHT, large, "b", "large.pdf")
            assert state == "failed"
            assert (
                "caught invalid_input: file_too_large: file_base64: the target takes no request"
                in str((await w.r.env.layer.run(run_id)).output)
            )
            assert len(w.archive.filed) == 1

    run(body())


def test_a_target_that_echoes_its_arguments_leaves_no_content_in_the_run(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        async with world(dsn, tmp_path, evaluator) as w:
            w.archive.refuse = True
            run_id, state = await w.filed(FILING, PDF, "a", "a.pdf")
            assert state == "failed"
            left = await w.record(run_id)
            assert "refused: " in left
            assert base64.b64encode(PDF).decode()[:16] not in left

    run(body())


def test_a_model_names_only_a_file_of_its_run(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    """ADR 0192: a call a model asks for is a step of its own and passes the
    same check at the claim; a foreign file is refused before anything is
    sent, one of the run is filed."""
    tools = """
- id: work
  type: llm.tools@1
  model: local-small
  prompt: "File it."
  max_rounds: 2
  tools:
    - {name: file, type: mcp@1, effect: read, with: {server: Archive, tool: upload_document}}
"""

    async def body() -> None:
        await reset_api(dsn)
        async with world(dsn, tmp_path, evaluator) as w:
            w.r.protocol.llm = LlmControl(
                w.r.env.pool,
                policy_from(
                    {
                        "preset": "midsize",
                        "models": [
                            {
                                "alias": "local-small",
                                "location": "local",
                                "max_class": "confidential",
                            }
                        ],
                    }
                ),
                environment="dev",
            )
            text = definition(tools, "compliance: {ai_act: minimal}")
            run_id = await w.r.start(text, capabilities=w.pins)
            own = await w.artifact("art_" + "a" * 32, PDF, f"{run_id}:fetch:1")
            foreign = await w.artifact("art_" + "f" * 32, JPEG, "999999:fetch:1")
            rounds: list[Mapping[str, Any]] = []

            async def model(config: Mapping[str, Any], cap: int | None, _: object) -> Answer:
                rounds.append(config)
                if len(rounds) > 1:
                    return Answer(Outcome.OK, {"text": "done", "tool_calls": []})
                calls = [
                    {"id": i, "name": "file", "arguments": {"file_base64": f, "filename": i}}
                    for i, f in (("foreign", foreign), ("own", own))
                ]
                return Answer(Outcome.OK, {"text": "", "tool_calls": calls})

            worker = await w.r.worker(local={"llm.tools": llm_executor(model)})
            assert await w.r.until(worker, run_id, DONE) == "succeeded"
            assert [f["filename"] for f in w.archive.filed] == ["own"]
            (turn,) = rounds[1]["transcript"]
            assert "artifact_not_of_run" in json.dumps(turn["calls"][0]["error"])
            assert len(w.fetched) == 1

    run(body())
