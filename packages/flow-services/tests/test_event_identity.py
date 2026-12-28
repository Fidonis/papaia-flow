"""Identity of runs started by an event of an add-on (ADR 0123): a document
added in the archive becomes a page in the wiki, end to end.

The archive's event names the document only, so the shipped template S4
reads it in the archive as the run's service identity: the archive's tool
server gets a run token of that identity for its own audience, the wiki its
own key from the step's connection, and neither sees the other's. Without a
run token for the archive the step is refused before anything is sent.

Checked against stand-ins of the archive's tool server, the wiki's tool
server, the token source of the installation and the one-time secret
reference of the connection. Needs ``FLOW_TEST_DSN``."""

from __future__ import annotations

import base64
import json
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pytest
from api_support import reset_api, reset_secrets
from cryptography.hazmat.primitives.asymmetric import ec
from engine_support import dsn, require_dsn, run  # noqa: F401
from link_support import write_addon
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
from papaia_flow_definition.templates import templates
from papaia_flow_definition.validator import validate_text
from papaia_flow_interpreter.evaluator import Evaluator
from papaia_flow_providers import link_bridge
from papaia_flow_release.environment import ConnectionBinding
from papaia_flow_services import links
from papaia_flow_services.capability_approval import hashes
from papaia_flow_services.control import trigger_filter, trigger_signal
from papaia_flow_services.exchange import StepAuth, StepToken
from papaia_flow_services.link_receiver import LinkReceiver
from papaia_flow_services.secret_store import BuiltinSecrets, Keyring
from papaia_flow_services.worker import RemoteWorker

SECRET = b"p" * 32
DONE = {"succeeded", "failed", "paused"}
WIKI_KEY = "wiki-token-of-the-account"
IDENTITY = "svc-flow-events"
AUDIENCE = "mcp-paperless"
KEY = ec.generate_private_key(ec.SECP256R1())

# The event data as the archive add-on declares it (paperless, document.added
# version 1): metadata only, never the text of the document.
EVENT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["document_id"],
    "additionalProperties": False,
    "properties": {
        "document_id": {"type": "integer"},
        "title": {"type": "string", "maxLength": 512},
        "added": {"type": "string", "maxLength": 64},
        "owner": {"type": "string", "maxLength": 150},
        "correspondent": {"type": "string", "maxLength": 128},
        "document_type": {"type": "string", "maxLength": 128},
        "tags": {
            "type": "array",
            "maxItems": 50,
            "items": {"type": "string", "minLength": 1, "maxLength": 128},
        },
        "link": {
            "type": "string",
            "maxLength": 2048,
            "pattern": r"^(https?://[A-Za-z0-9.-]{1,253}(?::[0-9]{1,5})?(?:/[A-Za-z0-9._~-]+)*"
            r"/documents/([0-9]{1,19})/)?$",
        },
    },
}
OPTIONAL = {"title": "''", "added": "''", "owner": "''", "correspondent": "''"}
OPTIONAL |= {"document_type": "''", "tags": "[]", "link": "''"}
PAPERLESS: dict[str, Any] = {
    "api": 1,
    "source": "urn:papaia:addon:paperless",
    "events": [
        {
            "name": "document.added",
            "version": 1,
            "title": {"de": "Dokument hinzugefügt", "en": "Document added"},
            "delivery": "webhook",
            "auth": "hmac",
            "format": "plain",
            "map": {
                "id": 'string(input.body.document_id) + ":added"',
                "subject": "string(input.body.document_id)",
                "data": {"document_id": "input.body.document_id"}
                | {k: f"has(input.body.{k}) ? input.body.{k} : {v}" for k, v in OPTIONAL.items()},
            },
            "data_schema": EVENT_SCHEMA,
            "data_class_hint": "personal",
        }
    ],
    "actions": [
        {
            "name": "get_document",
            "version": 1,
            "title": {"de": "Dokument lesen", "en": "Read document"},
            "via": "tools",
            "server": "paperless-mcp",
            "tool": "get_document",
            "identity": "person",
            "audience": AUDIENCE,
            "effect": "read",
            "retry": "safe",
            "input_schema": {
                "type": "object",
                "required": ["id"],
                "additionalProperties": False,
                "properties": {"id": {"type": "integer"}},
            },
            "output_schema": {"type": "object"},
            "data_class_max": "personal",
            "timeout": "30s",
        }
    ],
}
MEDIAWIKI: dict[str, Any] = {
    "api": 1,
    "source": "urn:papaia:addon:mediawiki",
    "actions": [
        {
            "name": "create_page",
            "version": 1,
            "title": {"de": "Wiki-Seite anlegen", "en": "Create wiki page"},
            "via": "tools",
            "server": "mediawiki-flow",
            "tool": "create-page",
            "identity": "service",
            "secret": "wiki_token",
            "effect": "write",
            "retry": "at_most_once",
            "input_schema": {
                "type": "object",
                "required": ["title", "source"],
                "additionalProperties": False,
                "properties": {
                    "title": {"type": "string", "minLength": 1, "maxLength": 255},
                    "source": {"type": "string", "maxLength": 200000},
                    "comment": {"type": "string", "maxLength": 500},
                },
            },
            "output_schema": {"type": "object"},
            "data_class_max": "internal",
            "timeout": "30s",
        }
    ],
}
# What the archive's signing relay forwards for a document tagged for the wiki.
RELAYED = {
    "document_id": 88,
    "title": "Offer 2026-114 [[Example]] </nowiki>",
    "added": "2026-11-20T10:11:12+01:00",
    "owner": "anna",
    "correspondent": "Example GmbH",
    "document_type": "Offer",
    "tags": ["wiki"],
    "link": "https://docs.example.com/documents/88/",
}
# A workflow that has to read the document: the read runs as the service
# identity of the run, the page is written by the wiki account.
READING = f"""\
apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata: {{name: archive-read-then-page, folder: office}}
spec:
  data_class: internal
  run_as: {{mode: service, identity: {IDENTITY}}}
  triggers:
    - {{id: added, type: paperless/document_added@1}}
  steps:
    - id: read
      type: paperless/get_document@1
      input: {{id: "${{trigger.data.document_id}}"}}
    - id: page
      type: mediawiki/create_page@1
      connection: wiki
      input:
        title: "Archive ${{string(trigger.data.document_id)}}"
        source: "Pages: ${{string(steps.read.output.structured.page_count)}}"
"""


def _template() -> str:
    """S4 against the stand-in add-on `paperless`."""
    text = next(t for t in templates() if t.case == "S4").workflow
    return text.replace("paperless_documents/", "paperless/")


# The values the installation sets on S4: the wiki tag is number 7 in the
# archive, which answers at docs.example.com.
S4_SETTINGS = {"page_prefix": "Archive", "wiki_tag": 7, "archive_url": "https://docs.example.com"}


async def _s4_settings(*_: Any, **__: Any) -> dict[str, Any]:
    return dict(S4_SETTINGS)


class ToolServer:
    """Stand-in tool server: offers ``tools``, records every call and the
    bearer token it came with, answers with ``answer``."""

    def __init__(self, tools: tuple[str, ...], answer: dict[str, Any]) -> None:
        self.tools = tools
        self.answer = answer
        self.calls: list[dict[str, Any]] = []
        self.bearers: list[str] = []

    async def endpoint(self, request: Request) -> Response:
        if request.method == "DELETE":
            return Response(status_code=204)
        msg = json.loads(await request.body())
        if "id" not in msg:
            return Response(status_code=202)
        result: dict[str, Any] = {}
        if msg["method"] == "tools/list":
            result = {
                "tools": [
                    {"name": n, "description": n, "inputSchema": {"type": "object"}}
                    for n in self.tools
                ]
            }
        elif msg["method"] == "tools/call":
            self.calls.append(msg["params"])
            self.bearers.append(request.headers.get("authorization", ""))
            result = {
                "content": [{"type": "text", "text": "done"}],
                "structuredContent": self.answer,
            }
        return JSONResponse({"jsonrpc": "2.0", "id": msg["id"], "result": result})

    def client(self) -> httpx.AsyncClient:
        app = Starlette(routes=[Route("/mcp", self.endpoint, methods=["POST", "DELETE"])])
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=app))


@dataclass
class Tokens:
    """Stand-in token source of the installation: a token names the identity
    and the audience it was obtained for."""

    calls: list[tuple[str, ...]] = field(default_factory=list)

    async def for_caller(self, subject_token: str, audience: str, *, subject: str) -> StepToken:
        self.calls.append(("caller", subject, audience))
        return StepToken(f"run-token:{subject}:{audience}", subject, 4e9)

    async def for_service(self, identity: str, audience: str) -> StepToken:
        self.calls.append(("service", identity, audience))
        return StepToken(f"run-token:{identity}:{audience}", identity, 4e9)


class _References:
    """Stand-in of the one-time secret references of a connection (SE-93)."""

    async def issue(self, **_: Any) -> str:
        return "ref-wiki"


async def _redeem(reference: str) -> dict[str, str]:
    assert reference == "ref-wiki"  # noqa: S101
    return {"wiki_token": WIKI_KEY}


@dataclass
class World:
    r: Rig
    http: httpx.AsyncClient
    archive: ToolServer
    wiki: ToolServer
    tokens: Tokens
    consumer: Consumer
    pins: dict[str, str]

    async def subscribe(self, text: str) -> None:
        workflow = self.r.interp.load(text, capabilities=self.pins)
        await self.r.registry.bind(
            Binding(
                id=f"{workflow.name}.added",
                provider="paperless",
                trigger="document_added",
                workflow=workflow.name,
                folder=workflow.folder,
                deployment_digest=workflow.digest,
                config={},
                source=f"urn:papaia:flow:{workflow.name}:added",
            )
        )

    async def post(self, body: dict[str, Any], msg_id: str) -> httpx.Response:
        raw = json.dumps(body, ensure_ascii=False).encode()
        headers = sign(
            raw,
            msg_id=msg_id,
            timestamp=time.time(),
            secret=SECRET,
            bound="paperless/document.added",
        )
        return await self.http.post(
            "/links/paperless/events/document.added",
            content=raw,
            headers={**headers, "Content-Type": "application/json"},
        )

    async def finished(self, worker: RemoteWorker, run_id: int) -> str:
        return await self.r.until(worker, run_id, DONE)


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
) -> AsyncIterator[World]:
    archive = ToolServer(("get_document", "delete_document"), {"id": 88, "page_count": 3})
    wiki = ToolServer(("create-page", "get-page"), {"title": "created"})
    tokens = Tokens()
    auth = StepAuth(
        resources=resources,
        exchange=tokens,
        assertions=ContextAssertions(KEY, "c1", "urn:flow", "default"),
        vault=None,
    )
    async with (
        archive.client() as to_archive,
        wiki.client() as to_wiki,
        rig(dsn, tmp_path, evaluator, step_auth=auth) as r,
    ):
        await reset_api(dsn)
        await reset_secrets(dsn)
        secrets = BuiltinSecrets(r.env.pool, Keyring({"k1": b"m" * 32}, "k1"))
        # The archive's tool server is served over https: the bridge never
        # sends a run token in clear text.
        archive_bridge = link_bridge.create_app(
            "paperless",
            "2.1.0",
            PAPERLESS,
            to_archive,
            servers={"paperless-mcp": "https://paperless-mcp/mcp"},
            context_mode="off",
            # A service inside the installation: checked against the platform CA (ADR 0198).
            platform=to_archive,
        )
        wiki_bridge = link_bridge.create_app(
            "mediawiki",
            "1.1.0",
            MEDIAWIKI,
            to_wiki,
            servers={"mediawiki-flow": "https://mediawiki-flow/mcp"},
            redeem=_redeem,
            context_mode="off",
            platform=to_wiki,
        )
        urls = {
            "paperless": await r.provider("paperless", archive_bridge),
            "mediawiki": await r.provider("mediawiki", wiki_bridge),
        }
        registry = links.Links(r.env.pool, r.registry, secrets, endpoint=urls.get)
        addons = tmp_path / "addons"
        write_addon(addons, "paperless", PAPERLESS, version="2.1.0")
        write_addon(addons, "mediawiki", MEDIAWIKI, version="1.1.0")
        assert await registry.scan(addons) == {"proposed": 2}
        for addon in ("paperless", "mediawiki"):
            shown = await links.show(r.env.pool, addon)
            assert shown is not None
            await registry.decide(
                addon,
                approve=True,
                actor="P-rev",
                reason="checked",
                digest=shown["decision_digest"],
            )
        await registry.set_secret("paperless", base64.b64encode(SECRET).decode(), actor="P-adm")

        async def connections() -> dict[str, ConnectionBinding]:
            return {"wiki": ConnectionBinding("wiki", "mediawiki@1")}

        r.protocol.connections = connections
        r.protocol.secret_refs = _References()  # type: ignore[assignment]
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
        pins = hashes(link.manifest_of("paperless", "2.1.0", PAPERLESS)) | hashes(
            link.manifest_of("mediawiki", "1.1.0", MEDIAWIKI)
        )
        transport = httpx.ASGITransport(app=receiver.app())
        async with httpx.AsyncClient(transport=transport, base_url="http://ingress") as http:
            yield World(r, http, archive, wiki, tokens, consumer, pins)


def test_a_caller_run_is_never_started_by_an_event_of_an_add_on() -> None:
    text = READING.replace(f"{{mode: service, identity: {IDENTITY}}}", "{mode: caller}")
    codes = {i.code for i in validate_text(text).issues}
    assert "FLOW-EVENT-NO-SA" in codes


def test_a_document_tagged_for_the_wiki_becomes_a_page_read_as_the_service_identity(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        async with world(dsn, tmp_path, evaluator, {"paperless": AUDIENCE}) as w:
            # The document as the archive's tool server gives it: numbers for
            # owner, type and tags.
            w.archive.answer = {
                "id": 88,
                "title": "Offer 2026-114 [[Example]] </nowiki>",
                "added": "2026-11-20T10:11:12+01:00",
                "owner": 5,
                "document_type": 2,
                "tags": [7, 12],
                "content": "the text of the document",
            }
            w.r.interp.settings = _s4_settings
            await w.subscribe(_template())
            accepted = await w.post({"document_id": 88}, "paperless-document-added-88")
            assert accepted.json()["status"] == "accepted", accepted.text
            assert await w.consumer.run_once() == 1
            (page_run,) = [r.run_id for r in await w.r.env.layer.runs()]
            view = await w.r.env.layer.run(page_run)
            # Nobody started the run: it is attributed to the event.
            assert view.started_by in ("", None)
            assert view.input["source"] == "urn:papaia:flow:archive-page-in-wiki:added"
            assert view.input["id"] == "88:added"
            assert view.input["flowtaint"] == "untrusted"
            worker = await w.r.worker()
            assert await w.finished(worker, page_run) == "succeeded"
            # One read in the archive, as the service identity of the run.
            assert w.tokens.calls == [("service", IDENTITY, AUDIENCE)]
            assert w.archive.calls == [{"name": "get_document", "arguments": {"id": 88}}]
            assert w.archive.bearers == [f"Bearer run-token:{IDENTITY}:{AUDIENCE}"]
            (call,) = w.wiki.calls
            assert w.wiki.bearers == [f"Bearer {WIKI_KEY}"]
            assert call["name"] == "create-page"
            page = call["arguments"]
            assert page["title"] == "Archive 88"
            # A reference to the document, never its text; untrusted text
            # cannot leave its markup-free span (title, date).
            assert "[https://docs.example.com/documents/88/ Open in the archive]" in page["source"]
            assert "<nowiki>Offer 2026-114 [[Example]] &lt;/nowiki&gt;</nowiki>" in page["source"]
            assert page["source"].count("<nowiki>") == page["source"].count("</nowiki>") == 2  # noqa: PLR2004
            assert "the text of the document" not in json.dumps(call)

    run(body())


def test_the_event_fills_what_the_relay_left_out() -> None:
    """The map of the add-on gives every optional field a value of its type."""
    ev = Evaluator()
    try:
        roots = {
            "input": {"body": {"document_id": 5}, "headers": {}},
            "now": "2026-11-20T00:00:00+00:00",
        }
        data = {k: ev.evaluate(v, roots) for k, v in PAPERLESS["events"][0]["map"]["data"].items()}
    finally:
        ev.close()
    assert data == {
        "document_id": 5,
        "title": "",
        "added": "",
        "owner": "",
        "correspondent": "",
        "document_type": "",
        "tags": [],
        "link": "",
    }
    assert link.schema_problem(EVENT_SCHEMA, data) is None


def test_a_read_runs_as_the_service_identity_and_the_page_as_the_wiki_account(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        async with world(dsn, tmp_path, evaluator, {"paperless": AUDIENCE}) as w:
            await w.subscribe(READING)
            await w.post(RELAYED, "paperless-document-added-88")
            assert await w.consumer.run_once() == 1
            (run_id,) = [r.run_id for r in await w.r.env.layer.runs()]
            worker = await w.r.worker()
            assert await w.finished(worker, run_id) == "succeeded"
            # One run, two identities, each call with its own credential.
            assert w.tokens.calls == [("service", IDENTITY, AUDIENCE)]
            assert w.archive.calls == [{"name": "get_document", "arguments": {"id": 88}}]
            assert w.archive.bearers == [f"Bearer run-token:{IDENTITY}:{AUDIENCE}"]
            assert w.wiki.bearers == [f"Bearer {WIKI_KEY}"]
            assert w.wiki.calls[0]["arguments"]["source"] == "Pages: 3"

    run(body())


def test_a_read_without_a_run_token_for_the_archive_is_refused_before_it_is_sent(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        # The installation does not list the archive as a resource of run
        # tokens: there is no token the read could carry.
        async with world(dsn, tmp_path, evaluator, {}) as w:
            await w.subscribe(READING)
            await w.post(RELAYED, "paperless-document-added-88")
            assert await w.consumer.run_once() == 1
            (run_id,) = [r.run_id for r in await w.r.env.layer.runs()]
            worker = await w.r.worker()
            assert await w.finished(worker, run_id) == "failed"
            (step,) = (await w.r.env.layer.run(run_id)).steps
            assert step.error == {
                "class": "permanent",
                "detail": {"class": "link_token", "code": "FLOW-LINK-NO-RUN-TOKEN"},
            }
            assert w.archive.calls == []
            assert w.wiki.calls == []
            assert w.tokens.calls == []

    run(body())
