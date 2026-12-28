"""A changed document of the knowledge base, end to end (ADR 0197): the
template S5 takes a change event of the ingester, reads the document from
the search server as the service identity of its run, has it summarised and
tells a team.

The links are derived from catalog entries shaped like the ingester's
(`qdrant.ingest`) and the search server's (`qdrant.collections`), exactly as
flow-control derives them (ADR 0136). The event arrives as a structured
CloudEvent with the target-bound signature at Flow's receiver; receiver,
registry, claim, link bridge and worker are Flow's own code. Checked against
stand-ins of the search server, the token source of the installation, the
model gateway and the notification outbox. Needs ``FLOW_TEST_DSN`` except for
the first test."""

from __future__ import annotations

import base64
import copy
import json
import time
from collections.abc import AsyncIterator, Iterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import catalog_support as cs
import httpx
import pytest
from api_support import reset_api, reset_secrets
from cryptography.hazmat.primitives.asymmetric import ec
from engine_support import dsn, require_dsn, run  # noqa: F401
from papaia_kit.catalog import parse_services
from services_support import Rig, rig
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from papaia_flow_contract import link
from papaia_flow_contract.consumer import Consumer
from papaia_flow_contract.context import ContextAssertions
from papaia_flow_contract.ingress import PgIngress
from papaia_flow_contract.registry import Binding
from papaia_flow_contract.signing import sign
from papaia_flow_definition.strict_yaml import load
from papaia_flow_definition.templates import templates
from papaia_flow_definition.walk import iter_steps
from papaia_flow_engine.retry import Outcome
from papaia_flow_interpreter.evaluator import Evaluator
from papaia_flow_release.routes import policy_from
from papaia_flow_services import links, platform_catalog
from papaia_flow_services.capability_approval import hashes
from papaia_flow_services.control import trigger_filter, trigger_signal
from papaia_flow_services.exchange import StepAuth, StepToken
from papaia_flow_services.language_model import Answer
from papaia_flow_services.link_receiver import LinkReceiver
from papaia_flow_services.llm_control import LlmControl
from papaia_flow_services.secret_store import BuiltinSecrets, Keyring
from papaia_flow_services.worker import RemoteWorker, StepResult, llm_executor

SECRET = b"q" * 32
DONE = {"succeeded", "failed", "paused"}
IDENTITY = "svc-flow-knowledge"
AUDIENCE = "mcp-qdrant"
SEARCH = "qdrant_collections"
SOURCE = "urn:papaia:addon:qdrant-ingest"
KEY = ec.generate_private_key(ec.SECP256R1())
SUMMARY = "Travel expenses are paid once a month."
DOCUMENT = "5d0f6c2e-8a41-5b7e-9c3d-1f2a4b6c8e90"
CHUNKS = [
    {"id": DOCUMENT, "payload": {"source": "travel/expenses.md", "chunk_index": 0, "text": "A"}},
    {"id": "7a1e0c55-2b3d-5f60-8e9a-0b1c2d3e4f50", "payload": {"chunk_index": 1, "text": "B"}},
]
# Model routes of the installation: one that takes the class of the
# workflow and one below it (ADR 0155).
ROUTES = {"preset": "midsize"}
CONFIDENTIAL = {"alias": "local-small", "location": "local", "max_class": "confidential"}
INTERNAL = {"alias": "local-small", "location": "local", "max_class": "internal"}

# The payload of the ingester's change events, version 1: ids only.
CHANGE: dict[str, Any] = {
    "type": "object",
    "required": ["job", "collection", "document_id", "content_sha256", "run_id"],
    "additionalProperties": False,
    "properties": {
        "job": {"type": "string", "minLength": 1, "maxLength": 255},
        "collection": {"type": "string", "minLength": 1, "maxLength": 255},
        "document_id": {"type": "string", "minLength": 1, "maxLength": 64},
        "content_sha256": {"type": "string", "maxLength": 64},
        "run_id": {"type": ["string", "null"], "maxLength": 64},
    },
}
COLLECTION = {"type": "string", "minLength": 1, "maxLength": 255}


def _event(name: str) -> dict[str, Any]:
    return {
        "name": name,
        "version": 1,
        "title": {"de": name, "en": name},
        "payload_schema": copy.deepcopy(CHANGE),
        "data_class_max": "internal",
    }


def _read(name: str, properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return cs.operation(
        name,
        "read",
        input_schema={
            "type": "object",
            "additionalProperties": False,
            "required": required,
            "properties": {"collection": COLLECTION, **properties},
        },
        data_class_max="confidential",
    )


# The ingester's own tool server (Fidonis/papaia#868) declares the events.
INGEST = cs.entry(
    "qdrant.ingest",
    provider="core:rag",
    version="1.3.0",
    address="http://qdrant-ingest:8090/mcp",
    audience="mcp-qdrant-ingest",
    identity=["service"],
    operations=[],
    events=[_event("document.added"), _event("document.updated"), _event("document.removed")],
)
COLLECTIONS = cs.entry(
    "qdrant.collections",
    provider="core:rag",
    version="0.7.0",
    address="https://qdrant-mcp-tls:8443/mcp",
    audience=AUDIENCE,
    identity=["person"],
    operations=[
        _read(
            "scroll_collection",
            {
                "limit": {"type": "integer", "minimum": 1, "maximum": 1000},
                "offset": {"type": ["string", "integer", "null"], "maxLength": 255},
                "query_filter": {"type": ["object", "null"]},
                "with_payload": {"type": "boolean"},
            },
            ["collection"],
        ),
        _read(
            "read_document",
            {
                "source": {"type": "string", "minLength": 1, "maxLength": 4096},
                "offset": {"type": "integer", "minimum": 0, "maximum": 1000000},
                "limit": {"type": "integer", "minimum": 1, "maximum": 200},
            },
            ["collection", "source"],
        ),
    ],
    events=[],
)


def _template() -> str:
    text = next(t for t in templates() if t.case == "S5").workflow
    # The installation names the model in its environment (``env``).
    return text.replace("${env.default_model}", "local-small")


def _offered() -> dict[str, links.Found]:
    return dict(platform_catalog.offered(parse_services(cs.services(INGEST, COLLECTIONS))))


def test_the_template_uses_the_types_the_catalog_entries_give() -> None:
    """Trigger and blocks of S5 are named as flow-control derives them from
    the entries of the ingester and the search server; nothing is typed by
    hand that the catalog would name differently."""
    offered = _offered()
    assert set(offered) == {"qdrant-ingest", "qdrant-collections"}
    given = set()
    for name, (_, declared, reason, _) in offered.items():
        assert reason == "" and declared is not None
        for item in declared.get("events", []) + declared.get("actions", []):
            given.add(link.type_name(name, item))
    data = load(_template()).data
    used = {t["type"] for t in data["spec"]["triggers"]}
    used |= {ref.type for ref in iter_steps(data) if "/" in ref.type}
    assert used == {
        "qdrant_ingest/document_added@1",
        "qdrant_ingest/document_updated@1",
        "qdrant_collections/scroll_collection@1",
        "qdrant_collections/read_document@1",
    }
    assert used <= given
    # The workflow carries the highest class the reads declare, no less.
    assert data["spec"]["data_class"] == "confidential"


class SearchServer:
    """Stand-in of the search server: offers its tools, records every call
    and the bearer token it came with."""

    def __init__(self, found: list[dict[str, Any]]) -> None:
        self.found = found
        self.calls: list[dict[str, Any]] = []
        self.bearers: list[str] = []

    def answer(self, name: str) -> dict[str, Any]:
        if name == "scroll_collection":
            return {"results": self.found[:1], "next_offset": None}
        return {"results": CHUNKS, "count": 2, "total_chunks": 2, "next_offset": None}

    async def endpoint(self, request: Request) -> Response:
        if request.method == "DELETE":
            return Response(status_code=204)
        msg = json.loads(await request.body())
        if "id" not in msg:
            return Response(status_code=202)
        result: dict[str, Any] = {}
        if msg["method"] == "tools/list":
            names = ("scroll_collection", "read_document", "upsert_documents")
            result = {
                "tools": [
                    {"name": n, "description": n, "inputSchema": {"type": "object"}} for n in names
                ]
            }
        elif msg["method"] == "tools/call":
            self.calls.append(msg["params"])
            self.bearers.append(request.headers.get("authorization", ""))
            result = {
                "content": [{"type": "text", "text": "done"}],
                "structuredContent": self.answer(msg["params"]["name"]),
            }
        return JSONResponse({"jsonrpc": "2.0", "id": msg["id"], "result": result})

    def client(self) -> httpx.AsyncClient:
        app = Starlette(routes=[Route("/mcp", self.endpoint, methods=["POST", "DELETE"])])
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=app))


@dataclass
class Tokens:
    """Stand-in token source: a token names the identity and the audience."""

    calls: list[tuple[str, ...]] = field(default_factory=list)

    async def for_caller(self, subject_token: str, audience: str, *, subject: str) -> StepToken:
        self.calls.append(("caller", subject, audience))
        return StepToken(f"run-token:{subject}:{audience}", subject, 4e9)

    async def for_service(self, identity: str, audience: str) -> StepToken:
        self.calls.append(("service", identity, audience))
        return StepToken(f"run-token:{identity}:{audience}", identity, 4e9)


class Model:
    """The model behind the gateway: records what it was given."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.classes: list[object] = []

    async def __call__(
        self, config: Mapping[str, Any], cap: int | None, data_class: object
    ) -> Answer:
        self.calls.append(dict(config))
        self.classes.append(data_class)
        return Answer(
            Outcome.OK,
            {"text": SUMMARY, "data": None, "model": config["model"], "usage": {"total_tokens": 9}},
        )


@dataclass
class Outbox:
    """Stand-in of the notification outbox: records the rendered step."""

    calls: list[dict[str, Any]] = field(default_factory=list)

    async def __call__(self, call: dict[str, Any]) -> StepResult:
        self.calls.append({"config": call.get("config"), "data_class": call.get("data_class")})
        return StepResult(Outcome.OK, {"notification": 1, "recipients": 1, "accepted": True})


@dataclass
class World:
    r: Rig
    http: httpx.AsyncClient
    search: SearchServer
    tokens: Tokens
    model: Model
    outbox: Outbox
    consumer: Consumer
    pins: dict[str, str]

    async def subscribe(self, text: str) -> None:
        workflow = self.r.interp.load(text, capabilities=self.pins)
        for trigger, event in (("added", "document_added"), ("updated", "document_updated")):
            await self.r.registry.bind(
                Binding(
                    id=f"{workflow.name}.{trigger}",
                    provider="qdrant_ingest",
                    trigger=event,
                    workflow=workflow.name,
                    folder=workflow.folder,
                    deployment_digest=workflow.digest,
                    config={},
                    source=f"urn:papaia:flow:{workflow.name}:{trigger}",
                )
            )

    async def post(
        self, kind: str, collection: str, msg_id: str, source: str = SOURCE
    ) -> httpx.Response:
        """One delivery as the ingester sends it: a structured CloudEvent,
        signed for its target."""
        body = {
            "specversion": "1.0",
            "id": msg_id,
            "source": source,
            "type": kind,
            "subject": DOCUMENT,
            "time": "2026-12-18T10:15:02.118Z",
            "datacontenttype": "application/json",
            "data": {
                "job": collection,
                "collection": collection,
                "document_id": DOCUMENT,
                "content_sha256": "9b74c9897bac770ffc029102a200c5de",
                "run_id": "0b1e8f2c-5a7d-4d0e-9a51-6f3c2b8e7d14",
            },
        }
        raw = json.dumps(body).encode()
        headers = sign(
            raw, msg_id=msg_id, timestamp=time.time(), secret=SECRET, bound=f"qdrant-ingest/{kind}"
        )
        return await self.http.post(
            f"/links/qdrant-ingest/events/{kind}",
            content=raw,
            headers={**headers, "Content-Type": "application/cloudevents+json"},
        )

    async def one_run(self) -> tuple[int, RemoteWorker]:
        assert await self.consumer.run_once() == 1
        (run_id,) = [r.run_id for r in await self.r.env.layer.runs()]
        worker = await self.r.worker(local={"llm": llm_executor(self.model), "notify": self.outbox})
        return run_id, worker


@pytest.fixture(scope="module")
def evaluator() -> Iterator[Evaluator]:
    require_dsn()
    ev = Evaluator()
    try:
        yield ev
    finally:
        ev.close()


@asynccontextmanager
async def world(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
    resources: dict[str, str],
    *,
    route: dict[str, str] = CONFIDENTIAL,
    found: list[dict[str, Any]] | None = None,
) -> AsyncIterator[World]:
    search = SearchServer(CHUNKS if found is None else found)
    tokens = Tokens()
    auth = StepAuth(
        resources=resources,
        exchange=tokens,
        assertions=ContextAssertions(KEY, "c1", "urn:flow", "default"),
        vault=None,
    )
    async with search.client() as to_search, rig(dsn, tmp_path, evaluator, step_auth=auth) as r:
        await reset_api(dsn)
        await reset_secrets(dsn)
        await r.env.pool.execute("TRUNCATE flow_api.llm_usage, flow_api.llm_evaluations")
        r.protocol.llm = LlmControl(
            r.env.pool, policy_from({**ROUTES, "models": [route]}), environment="dev"
        )
        secrets = BuiltinSecrets(r.env.pool, Keyring({"k1": b"m" * 32}, "k1"))
        offered = _offered()
        version, declared, _, _ = offered["qdrant-collections"]
        assert declared is not None
        bridge = link_bridge_app(version, declared, to_search)
        urls = {SEARCH: await r.provider("qdrant-collections", bridge)}
        registry = links.Links(r.env.pool, r.registry, secrets, endpoint=urls.get)
        assert await registry.scan(None, catalog=offered.items()) == {"proposed": 2}
        for name in ("qdrant-ingest", "qdrant-collections"):
            shown = await links.show(r.env.pool, name)
            assert shown is not None
            await registry.decide(
                name, approve=True, actor="P-rev", reason="checked", digest=shown["decision_digest"]
            )
        await registry.set_secret("qdrant-ingest", base64.b64encode(SECRET).decode(), actor="P-adm")
        r.protocol.link_refusal = registry.refusal
        receiver = LinkReceiver(
            r.env.pool, PgIngress(r.env.pool, b"k" * 32), evaluator, registry.signing_secrets
        )
        consumer = Consumer(
            r.env.pool,
            r.env.layer,
            admit=trigger_filter(r.interp),
            signal=trigger_signal(r.interp),
            identify=r.interp.subscription_identity,
        )
        pins: dict[str, str] = {}
        for name, (v, d, _, _) in offered.items():
            assert d is not None
            pins |= hashes(link.manifest_of(name, v, d))
        transport = httpx.ASGITransport(app=receiver.app())
        async with httpx.AsyncClient(transport=transport, base_url="http://ingress") as http:
            yield World(r, http, search, tokens, Model(), Outbox(), consumer, pins)


def link_bridge_app(version: str, declared: dict[str, Any], http: httpx.AsyncClient) -> Any:
    """The bridge of the search link; the server is reached over https at the
    core's TLS bridge, checked against the platform CA (ADR 0198), so the run
    token never travels in clear text."""
    from papaia_flow_providers import link_bridge  # noqa: PLC0415 - provider package

    return link_bridge.create_app(
        "qdrant-collections",
        version,
        declared,
        http,
        servers={"qdrant-collections": "https://qdrant-mcp-tls:8443/mcp"},
        context_mode="off",
        platform=http,
    )


def test_a_new_document_is_read_as_the_service_identity_and_summarised_for_the_team(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        async with world(dsn, tmp_path, evaluator, {SEARCH: AUDIENCE}) as w:
            await w.subscribe(_template())
            accepted = await w.post("document.added", "handbook", "added-1")
            assert accepted.json()["status"] == "accepted", accepted.text
            run_id, worker = await w.one_run()
            view = await w.r.env.layer.run(run_id)
            # Nobody started the run: it is attributed to the event.
            assert view.started_by in ("", None)
            assert view.input["flowtaint"] == "untrusted"
            assert await w.r.until(worker, run_id, DONE) == "succeeded"
            # Both reads carry a token of the run's service identity for the
            # search server's audience, never a person's.
            assert set(w.tokens.calls) == {("service", IDENTITY, AUDIENCE)}
            assert w.search.bearers == [f"Bearer run-token:{IDENTITY}:{AUDIENCE}"] * 2
            locate, read = w.search.calls
            assert locate == {
                "name": "scroll_collection",
                "arguments": {
                    "collection": "handbook",
                    "query_filter": {"must": [{"has_id": [DOCUMENT]}]},
                    "limit": 1,
                    "with_payload": True,
                },
            }
            source = {"collection": "handbook", "source": "travel/expenses.md", "limit": 12}
            assert read == {"name": "read_document", "arguments": source}
            # The model gets the chunks under the class of the workflow.
            (config,) = w.model.calls
            assert config["input"] == {"chunks": CHUNKS}
            assert w.model.classes == ["confidential"]
            (told,) = w.outbox.calls
            assert told["data_class"] == "confidential"
            assert told["config"]["to"] == {"roles": ["knowledge-editors"]}
            assert told["config"]["text"].endswith(SUMMARY)
            assert "first 2 of 2 parts" in told["config"]["text"]

    run(body())


def test_a_document_of_another_collection_reads_nothing(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        async with world(dsn, tmp_path, evaluator, {SEARCH: AUDIENCE}) as w:
            await w.subscribe(_template())
            await w.post("document.updated", "contracts", "updated-1")
            run_id, worker = await w.one_run()
            assert await w.r.until(worker, run_id, DONE) == "succeeded"
            assert w.search.calls == [] and w.tokens.calls == []
            assert w.model.calls == [] and w.outbox.calls == []

    run(body())


def test_without_a_run_token_nothing_is_read_and_nothing_is_told(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        # No pairing of flow-engine with the search server's audience and no
        # resource entry: there is no token the read could carry.
        async with world(dsn, tmp_path, evaluator, {}) as w:
            await w.subscribe(_template())
            await w.post("document.added", "handbook", "added-2")
            run_id, worker = await w.one_run()
            assert await w.r.until(worker, run_id, DONE) == "failed"
            (step,) = (await w.r.env.layer.run(run_id)).steps
            assert step.error == {
                "class": "permanent",
                "detail": {"class": "link_token", "code": "FLOW-LINK-NO-RUN-TOKEN"},
            }
            assert w.search.calls == [] and w.tokens.calls == []
            assert w.model.calls == [] and w.outbox.calls == []

    run(body())


def test_a_document_the_service_account_cannot_see_fails_the_run(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        async with world(dsn, tmp_path, evaluator, {SEARCH: AUDIENCE}, found=[]) as w:
            await w.subscribe(_template())
            await w.post("document.added", "handbook", "added-3")
            run_id, worker = await w.one_run()
            assert await w.r.until(worker, run_id, DONE) == "failed"
            assert [c["name"] for c in w.search.calls] == ["scroll_collection"]
            assert w.model.calls == [] and w.outbox.calls == []

    run(body())


def test_no_content_goes_to_a_model_route_below_the_class_of_the_workflow(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        async with world(dsn, tmp_path, evaluator, {SEARCH: AUDIENCE}, route=INTERNAL) as w:
            await w.subscribe(_template())
            await w.post("document.added", "handbook", "added-4")
            run_id, worker = await w.one_run()
            assert await w.r.until(worker, run_id, DONE) == "failed"
            error = json.dumps([s.error for s in (await w.r.env.layer.run(run_id)).steps])
            assert "FLOW-LLM-ROUTE-REFUSED" in error or "FLOW-MODEL-CLASS" in error
            assert w.model.calls == [] and w.outbox.calls == []

    run(body())


def test_an_event_with_the_entry_id_as_its_source_starts_nothing(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    """The entry id as source counts only with the type of the platform's event
    contract, ``<entry>/<event>@<version>``; the bare event name is refused."""

    async def body() -> None:
        async with world(dsn, tmp_path, evaluator, {SEARCH: AUDIENCE}) as w:
            await w.subscribe(_template())
            answer = await w.post("document.added", "handbook", "added-5", source="qdrant.ingest")
            assert answer.status_code == 403, answer.text  # noqa: PLR2004
            assert answer.json() == {"reason": "undeclared_event"}
            assert await w.consumer.run_once() == 0
            assert w.search.calls == []

    run(body())
