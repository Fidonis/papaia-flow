"""A file of the run in a file field of an action (ADR 0228): a string field
declared with ``contentEncoding: base64`` takes an artifact reference, and
the link bridge and the MCP bridge fill it right before the call. Checked
against a stand-in tool server, a stand-in REST server and a stand-in of the
artifact channel; the run through flow-control is in
``packages/flow-services/tests/test_file_field_runs.py``."""

from __future__ import annotations

import asyncio
import base64
import copy
import datetime as dt
import hashlib
import json
import logging
import socket
import threading
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any

import httpx
import pytest
import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from papaia_flow_contract import limits
from papaia_flow_providers import file_fields, link_bridge, mcp_bridge
from papaia_flow_sdk import ActionFailure

PDF = b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n1 0 obj\n<< /Type /Catalog >>\nendobj\ninvoice 4711\n%%EOF\n"
JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00" + bytes(range(200))
TOKEN = "fetch-token-of-this-call"
URL = "https://archive-tools/mcp"

# The declaration of the operation in the platform catalog of the archive.
UPLOAD_INPUT: dict[str, Any] = {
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
        "tags": {"type": "array", "items": {"type": "integer", "minimum": 1}},
    },
}


def _action(name: str, schema: dict[str, Any], **extra: Any) -> dict[str, Any]:
    return {
        "name": name,
        "version": 1,
        "title": {"de": name, "en": name},
        "via": "tools",
        "server": "archive-tools",
        "tool": name,
        "identity": "person",
        "audience": "archive",
        "effect": "write",
        "retry": "at_most_once",
        "input_schema": schema,
        "output_schema": {"type": "object"},
        "data_class_max": "personal",
        **extra,
    }


def _rest(name: str, method: str, path: str, schema: dict[str, Any], **extra: Any) -> Any:
    out = _action(name, schema, via="rest", method=method, path=path, operation=name, **extra)
    out["server"] = "archive-api"
    del out["tool"]
    return out


LINK: dict[str, Any] = {
    "api": 1,
    "source": "urn:papaia:addon:archive",
    "actions": [
        _action("upload_document", UPLOAD_INPUT),
        _rest(
            "attach_file",
            "POST",
            "/api/entries/{entry}/files",
            {
                "type": "object",
                "additionalProperties": False,
                "required": ["entry", "file"],
                "properties": {
                    "entry": {"type": "string"},
                    "file": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["content"],
                        "properties": {
                            "content": {"type": "string", "contentEncoding": "base64"},
                            "name": {"type": "string"},
                        },
                    },
                },
            },
            run_fields=["data_class"],
        ),
        _rest(
            "find_same",
            "GET",
            "/api/same",
            {
                "type": "object",
                "properties": {"content": {"type": "string", "contentEncoding": "base64"}},
            },
            effect="read",
            retry="safe",
        ),
    ],
}


def _ref(data: bytes, mark: str = "a", **extra: Any) -> dict[str, Any]:
    """A reference as flow-control hands it over, with its fetch token."""
    return {
        "ref": "art_" + mark * 32,
        "sha256": "sha256:" + hashlib.sha256(data).hexdigest(),
        "size": len(data),
        "media_type": "application/octet-stream",
        "token": TOKEN,
        **extra,
    }


class Channel:
    """Stand-in of the artifact channel to flow-ingress."""

    def __init__(self, *files: bytes, fails: Exception | None = None) -> None:
        self.files = {"art_" + chr(ord("a") + i) * 32: data for i, data in enumerate(files)}
        self.fails = fails
        self.fetched: list[tuple[str, str]] = []

    async def fetch_artifact(self, ref: str, token: str) -> tuple[bytes, str]:
        self.fetched.append((ref, token))
        if self.fails is not None:
            raise self.fails
        if ref not in self.files:
            request = httpx.Request("GET", "https://flow-ingress/")
            raise httpx.HTTPStatusError(
                "gone", request=request, response=httpx.Response(404, request=request)
            )
        return self.files[ref], "application/octet-stream"


class Target:
    """Stand-in tool server and REST server: records what arrives."""

    def __init__(self, schema: dict[str, Any] | None = None) -> None:
        self.schema = schema or UPLOAD_INPUT
        self.calls: list[dict[str, Any]] = []
        self.rest: list[tuple[str, dict[str, Any]]] = []
        self.requests = 0
        # What the target makes of the file field: an error text, an output.
        self.error: Any = None
        self.output: Any = None
        # The largest request the server of the target takes.
        self.body_max: int | None = None

    def _refuses(self, request: Request) -> bool:
        """As servers do: by the announced length, without reading the body."""
        length = int(request.headers.get("content-length", "0"))
        return self.body_max is not None and length > self.body_max

    async def tools(self, request: Request) -> Response:
        self.requests += 1
        if self._refuses(request):
            return Response("Payload Too Large", status_code=413)
        if request.method == "DELETE":
            return Response(status_code=204)
        msg = json.loads(await request.body())
        if "id" not in msg:
            return Response(status_code=202)
        result: dict[str, Any] = {}
        if msg["method"] == "tools/list":
            tool = {"name": "upload_document", "description": "File", "inputSchema": self.schema}
            result = {"tools": [tool]}
        elif msg["method"] == "tools/call":
            arguments = msg["params"]["arguments"]
            self.calls.append(arguments)
            content = str(arguments.get("file_base64"))
            result = {"content": [{"type": "text", "text": "filed"}]}
            if self.error is not None:
                result = {
                    "isError": True,
                    "content": [{"type": "text", "text": self.error(content)}],
                }
            elif self.output is not None:
                result["structuredContent"] = self.output(content)
        return JSONResponse({"jsonrpc": "2.0", "id": msg["id"], "result": result})

    async def api(self, request: Request) -> Response:
        self.requests += 1
        if self._refuses(request):
            return Response("Payload Too Large", status_code=413)
        body = await request.body()
        path = request.scope["raw_path"].decode()
        url = f"https://{request.headers['host']}{path}"
        self.rest.append((url, json.loads(body) if body else {}))
        return JSONResponse({"stored": True})

    def app(self) -> Starlette:
        return Starlette(
            routes=[
                Route("/mcp", self.tools, methods=["POST", "DELETE"]),
                Route("/{rest:path}", self.api, methods=["GET", "POST"]),
            ]
        )

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app()))

    @asynccontextmanager
    async def served(self) -> AsyncIterator[str]:
        """The target on a socket, so a large request meets a real server."""
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        server = uvicorn.Server(uvicorn.Config(self.app(), log_level="warning", lifespan="off"))
        task = asyncio.create_task(server.serve(sockets=[sock]))
        while not server.started:  # noqa: ASYNC110 - the server has no event for it
            await asyncio.sleep(0.01)
        try:
            yield f"http://127.0.0.1:{sock.getsockname()[1]}"
        finally:
            server.should_exit = True
            await task
            sock.close()


BRIDGES = ("link", "mcp")


def _bridge(kind: str, target: Target, http: httpx.AsyncClient, channel: Any) -> Any:
    if kind == "mcp":
        tool = {"name": "upload_document", "description": "File", "inputSchema": target.schema}
        manifest = mcp_bridge.manifest_from_tools("archive", [tool], "1.0.0").manifest
        return mcp_bridge.create_app(manifest, URL, http, context_mode="off", artifacts=channel)
    declaration = copy.deepcopy(LINK)
    declaration["actions"][0]["input_schema"] = target.schema
    return link_bridge.create_app(
        "archive",
        "1.0.0",
        declaration,
        http,
        servers={"archive-tools": URL},
        context_mode="off",
        platform=http,
        artifacts=channel,
    )


async def _post(
    kind: str, action: str, data: Any, target: Target, channel: Any, **extra: Any
) -> dict[str, Any]:
    key = "7:file:0"
    deadline = dt.datetime.now(dt.UTC) + dt.timedelta(seconds=20)
    call = {
        "execution_id": "7:file:1",
        "idempotency_key": key,
        "deadline": deadline.isoformat(),
        "input": data,
        **extra,
    }
    async with (
        target.client() as upstream,
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=_bridge(kind, target, upstream, channel)),
            base_url="http://bridge",
        ) as http,
    ):
        answer = await http.post(
            f"/v1/actions/{action}",
            json=call,
            headers={"Idempotency-Key": key, "Authorization": "Bearer run-token"},
        )
    body: dict[str, Any] = answer.json()
    return body


def _upload(kind: str, data: Any, target: Target, channel: Any) -> dict[str, Any]:
    return asyncio.run(_post(kind, "upload_document", data, target, channel))


@pytest.mark.parametrize("kind", BRIDGES)
@pytest.mark.parametrize(("name", "content"), [("invoice.pdf", PDF), ("photo.jpg", JPEG)])
def test_a_file_of_the_run_fills_the_field_with_its_content(
    kind: str, name: str, content: bytes
) -> None:
    target, channel = Target(), Channel(content)
    answer = _upload(kind, {"file_base64": _ref(content), "filename": name}, target, channel)
    assert answer["status"] == "succeeded", answer
    (arrived,) = target.calls
    assert arrived["filename"] == name
    decoded = base64.b64decode(arrived["file_base64"], validate=True)
    assert hashlib.sha256(decoded).digest() == hashlib.sha256(content).digest()
    # The token opened the artifact at Flow and went nowhere else.
    assert channel.fetched == [("art_" + "a" * 32, TOKEN)]
    assert TOKEN not in json.dumps(arrived) + json.dumps(answer)


@pytest.mark.parametrize("kind", BRIDGES)
def test_base64_text_is_still_taken_without_a_look_at_flow(kind: str) -> None:
    target, channel = Target(), Channel()
    given = {"file_base64": base64.b64encode(PDF).decode(), "filename": "a.pdf"}
    assert _upload(kind, given, target, channel)["status"] == "succeeded"
    assert target.calls == [given]
    assert channel.fetched == []


def test_a_rest_action_takes_the_file_in_a_nested_field_with_path_and_class() -> None:
    target, channel = Target(), Channel(JPEG)
    data = {
        "entry": "e 1",
        "file": {"content": _ref(JPEG), "name": "photo.jpg"},
        "data_class": "personal",
    }
    answer = asyncio.run(
        _post("link", "attach_file", data, target, channel, address="https://archive-api:8443")
    )
    assert answer["status"] == "succeeded", answer
    ((url, body),) = target.rest
    assert url == "https://archive-api:8443/api/entries/e%201/files"
    assert body == {
        "file": {"content": base64.b64encode(JPEG).decode(), "name": "photo.jpg"},
        "data_class": "personal",
    }


def test_a_file_never_goes_into_an_address() -> None:
    """The query of a reading method and a path end in logs of the target."""
    target, channel = Target(), Channel(PDF)
    answer = asyncio.run(
        _post(
            "link", "find_same", {"content": _ref(PDF)}, target, channel, address="https://api:8443"
        )
    )
    assert answer["error"]["class"] == "invalid_input"
    assert (target.requests, channel.fetched) == (0, [])


@pytest.mark.parametrize("kind", BRIDGES)
def test_the_length_of_the_field_bounds_the_file_before_it_is_fetched(kind: str) -> None:
    schema = copy.deepcopy(UPLOAD_INPUT)
    schema["properties"]["file_base64"]["maxLength"] = 4 * 10 + 3  # 30 bytes fit, 31 do not
    target, channel = Target(schema), Channel(b"x" * 30)
    fits = {"file_base64": _ref(b"x" * 30), "filename": "a"}
    assert _upload(kind, fits, target, channel)["status"] == "succeeded"
    target, channel = Target(schema), Channel(b"x" * 31)
    answer = _upload(kind, {"file_base64": _ref(b"x" * 31), "filename": "a"}, target, channel)
    assert answer["error"] == {
        "class": "invalid_input",
        "message": "file_too_large: file_base64: more than 30 bytes",
    }
    assert (target.requests, channel.fetched) == (0, [])


@pytest.mark.parametrize("kind", BRIDGES)
def test_the_limit_of_artifacts_bounds_the_file_before_it_is_fetched(kind: str) -> None:
    target, channel = Target(), Channel(PDF)
    large = _ref(PDF, size=limits.ARTIFACT_MAX_BYTES + 1)
    answer = _upload(kind, {"file_base64": large, "filename": "a"}, target, channel)
    assert answer["error"] == {
        "class": "invalid_input",
        "message": f"file_too_large: file_base64: more than {limits.ARTIFACT_MAX_BYTES} bytes",
    }
    assert (target.requests, channel.fetched) == (0, [])


@pytest.mark.parametrize("kind", BRIDGES)
@pytest.mark.parametrize("size", [None, 1])
def test_a_file_larger_than_it_says_is_refused_after_the_fetch(kind: str, size: Any) -> None:
    schema = copy.deepcopy(UPLOAD_INPUT)
    schema["properties"]["file_base64"]["maxLength"] = 40
    target, channel = Target(schema), Channel(PDF)
    answer = _upload(kind, {"file_base64": _ref(PDF, size=size), "filename": "a"}, target, channel)
    assert answer["error"]["class"] == "invalid_input"
    assert answer["error"]["message"].startswith("file_too_large: file_base64")
    assert target.requests == 0


@pytest.mark.parametrize("kind", BRIDGES)
def test_the_files_of_one_call_share_the_limit_of_an_artifact(kind: str) -> None:
    schema = {
        "type": "object",
        "properties": {
            "files": {"type": "array", "items": {"$ref": "#/$defs/file"}},
        },
        "$defs": {"file": {"allOf": [{"type": "string"}, {"contentEncoding": "base64"}]}},
    }
    target, channel = Target(schema), Channel(PDF, JPEG)
    two = {"files": [_ref(PDF), _ref(JPEG, "b")]}
    assert _upload(kind, two, target, channel)["status"] == "succeeded"
    assert target.calls == [{"files": [base64.b64encode(d).decode() for d in (PDF, JPEG)]}]
    target, channel = Target(schema), Channel(PDF, JPEG)
    half = limits.ARTIFACT_MAX_BYTES // 2 + 1
    both = {"files": [_ref(PDF, size=half), _ref(JPEG, "b", size=half)]}
    answer = _upload(kind, both, target, channel)
    assert answer["error"]["message"].startswith("file_too_large: files/1")
    assert (target.requests, channel.fetched) == (0, [])


@pytest.mark.parametrize("kind", BRIDGES)
def test_another_invalid_field_is_refused_before_the_file_is_fetched(kind: str) -> None:
    target, channel = Target(), Channel(PDF)
    given = {"file_base64": _ref(PDF), "filename": "a.pdf", "tags": ["confidential words"]}
    answer = _upload(kind, given, target, channel)
    assert answer["error"] == {"class": "invalid_input", "message": "tags/0: type"}
    assert (target.requests, channel.fetched) == (0, [])


@pytest.mark.parametrize("kind", BRIDGES)
def test_a_changed_a_vanished_and_an_unreachable_file(kind: str) -> None:
    given = {"file_base64": _ref(PDF), "filename": "a.pdf"}
    for channel, wanted in (
        (Channel(JPEG), "permanent"),  # the content is not what the run references
        (Channel(), "permanent"),
        (Channel(PDF, fails=httpx.ConnectError("down")), "retryable"),
        (None, "permanent"),
    ):
        target = Target()
        answer = _upload(kind, given, target, channel)
        assert answer["error"]["class"] == wanted
        assert answer["error"]["message"].startswith("file_unavailable: file_base64: ")
        assert target.requests == 0


@pytest.mark.parametrize("kind", BRIDGES)
def test_a_reference_flow_did_not_hand_over_is_refused(kind: str) -> None:
    """A step whose claim did not check the artifact brings no token: a test
    run (ADR 0180), a compensation."""
    target, channel = Target(), Channel(PDF)
    reference = _ref(PDF)
    del reference["token"]
    answer = _upload(kind, {"file_base64": reference, "filename": "a.pdf"}, target, channel)
    assert answer["error"] == {
        "class": "invalid_input",
        "message": "file_not_handed_over: file_base64",
    }
    assert (target.requests, channel.fetched) == (0, [])


def test_a_reference_in_any_other_field_is_not_resolved_and_loses_its_token() -> None:
    schema = {
        "type": "object",
        "properties": {"file_base64": {"type": "string"}, "about": {"type": "object"}},
    }
    target, channel = Target(schema), Channel(PDF)
    # A string that is no file field: the declared schema refuses the object.
    answer = _upload("link", {"file_base64": _ref(PDF)}, target, channel)
    assert answer["error"] == {"class": "invalid_input", "message": "file_base64: type"}
    # A field for an object gets the reference as the run holds it.
    for kind in BRIDGES:
        target = Target(schema)
        assert _upload(kind, {"about": _ref(PDF)}, target, channel)["status"] == "succeeded"
        assert target.calls == [{"about": {k: v for k, v in _ref(PDF).items() if k != "token"}}]
    assert channel.fetched == []


@pytest.mark.parametrize("kind", BRIDGES)
def test_neither_content_nor_token_comes_back_or_is_logged(
    kind: str, caplog: pytest.LogCaptureFixture
) -> None:
    big = PDF + bytes(range(256)) * 40
    encoded = base64.b64encode(big).decode()
    given = {"file_base64": _ref(big), "filename": "a.pdf"}
    texts = (
        lambda c: f"invalid arguments: {{'file_base64': '{c}'}}",
        lambda c: f"file_base64: input_value='{c[:21]}...{c[-23:]}', input_type=str",
        lambda c: f"duplicate: line {c[4000:4076]} is known",
    )
    with caplog.at_level(logging.DEBUG):
        for text in texts:
            target, channel = Target(), Channel(big)
            target.error = text
            answer = _upload(kind, given, target, channel)
            message = answer["error"]["message"]
            assert answer["error"]["class"] == "permanent"
            assert file_fields.REMOVED in message
            found = [message[i : i + 8] for i in range(len(message) - 7)]
            assert not [f for f in found if f in encoded], message
        target, channel = Target(), Channel(big)
        target.output = lambda c: {"id": 7, "echo": {"arguments": [c]}}
        answer = _upload(kind, given, target, channel)
        assert answer["output"]["structured"] == {
            "id": 7,
            "echo": {"arguments": [file_fields.REMOVED]},
        }
    assert encoded[:24] not in caplog.text
    assert TOKEN not in caplog.text


@pytest.mark.parametrize("kind", BRIDGES)
def test_a_plain_refusal_of_the_target_stays_readable(kind: str) -> None:
    target, channel = Target(), Channel(PDF)
    target.error = lambda _: "Not consuming a.pdf: It is a duplicate of invoice 4711 (#12)."
    answer = _upload(kind, {"file_base64": _ref(PDF), "filename": "a.pdf"}, target, channel)
    assert answer["error"]["message"] == (
        "Not consuming a.pdf: It is a duplicate of invoice 4711 (#12)."
    )


def test_an_optional_file_field_is_a_file_field_and_an_open_one_is_not() -> None:
    text = {"type": "string", "contentEncoding": "base64"}
    assert file_fields.takes_file(text)
    assert file_fields.takes_file({"anyOf": [text, {"type": "null"}]})
    assert not file_fields.takes_file({"type": "string"})
    assert not file_fields.takes_file({"contentEncoding": "base64"})
    # The target takes an object itself: the reference is its business.
    assert not file_fields.takes_file({"anyOf": [text, {"type": "object"}]})
    # A schema that names itself ends.
    loop = {"$defs": {"a": {"$ref": "#/$defs/a"}}, "$ref": "#/$defs/a"}
    assert not file_fields.takes_file(loop)


def test_files_are_handed_over_one_at_a_time() -> None:
    """A file is held in memory until it is sent: a second one waits, and one
    that cannot start in time is sent back before anything happened."""

    async def go() -> None:
        lock = asyncio.Lock()
        soon = (dt.datetime.now(dt.UTC) + dt.timedelta(seconds=0.2)).isoformat()

        async def sent(_: Any) -> str:
            return "sent"

        async def one() -> Any:
            files = file_fields.Files(UPLOAD_INPUT, {"file_base64": _ref(PDF), "filename": "a"})
            files.check()
            return await files.send(sent, Channel(PDF), lock, {"deadline": soon})

        assert await one() == "sent"
        async with lock:
            with pytest.raises(ActionFailure) as refused:
                await one()
        assert refused.value.error_class == "retryable"
        assert not lock.locked()

    asyncio.run(go())


MIB = 1024 * 1024


@pytest.mark.parametrize("size", [3 * MIB - 4096, 5 * MIB])
def test_a_target_that_takes_no_request_of_this_size_says_so_over_the_wire(size: int) -> None:
    """A tool server may bound its requests (4 MiB in common server
    libraries): the file arrives or the step gets a clear error."""
    target, content = Target(), PDF + bytes(size - len(PDF))
    target.body_max = 4 * MIB
    tool = {"name": "upload_document", "description": "File", "inputSchema": UPLOAD_INPUT}
    manifest = mcp_bridge.manifest_from_tools("archive", [tool], "1.0.0").manifest
    key = "7:file:0"
    call = {
        "execution_id": "7:file:1",
        "idempotency_key": key,
        "deadline": (dt.datetime.now(dt.UTC) + dt.timedelta(seconds=60)).isoformat(),
        "input": {"file_base64": _ref(content), "filename": "a.pdf"},
    }

    async def go() -> dict[str, Any]:
        async with target.served() as base, httpx.AsyncClient(timeout=30) as upstream:
            app = mcp_bridge.create_app(
                manifest,
                base + "/mcp",
                upstream,
                context_mode="off",
                artifacts=Channel(content),
            )
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://bridge"
            ) as http:
                answer = await http.post(
                    "/v1/actions/upload_document", json=call, headers={"Idempotency-Key": key}
                )
        body: dict[str, Any] = answer.json()
        return body

    answer = asyncio.run(go())
    if size < 3 * MIB:
        assert answer["status"] == "succeeded", answer
        assert base64.b64decode(target.calls[0]["file_base64"]) == content
    else:
        assert answer["error"] == {
            "class": "invalid_input",
            "message": "file_too_large: file_base64: the target takes no request of this size",
        }
        assert target.calls == []


@pytest.mark.parametrize("kind", BRIDGES)
def test_a_refused_size_names_the_largest_file(kind: str) -> None:
    text = {"type": "string", "contentEncoding": "base64"}
    target = Target({"type": "object", "properties": {"small": text, "large": text}})
    target.body_max = 4096
    channel = Channel(b"x", b"y" * 9000)
    given: dict[str, Any] = {"small": _ref(b"x"), "large": _ref(b"y" * 9000, "b")}
    answer = _upload(kind, given, target, channel)
    assert answer["error"] == {
        "class": "invalid_input",
        "message": "file_too_large: large: the target takes no request of this size",
    }
    # Without a file the answer of the server keeps its class.
    given = {"small": base64.b64encode(b"z" * 6000).decode()}
    answer = _upload(kind, given, target, channel)
    assert answer["error"]["class"] == "permanent"
    assert "413" in answer["error"]["message"]


def test_a_rest_target_that_takes_no_request_of_this_size() -> None:
    target, channel = Target(), Channel(JPEG * 40)
    target.body_max = 4096
    data = {"entry": "e", "file": {"content": _ref(JPEG * 40)}, "data_class": "personal"}
    answer = asyncio.run(
        _post("link", "attach_file", data, target, channel, address="https://archive-api:8443")
    )
    assert answer["error"] == {
        "class": "invalid_input",
        "message": "file_too_large: file/content: the target takes no request of this size",
    }
    assert target.rest == []


def test_a_call_waits_no_longer_than_its_fetch_token_lives() -> None:
    now = dt.datetime.now(dt.UTC)

    def patience(seconds: float) -> float:
        deadline = (now + dt.timedelta(seconds=seconds)).isoformat()
        return file_fields.patience({"deadline": deadline}, now)

    assert patience(60) == pytest.approx(30)
    assert patience(-5) == 0
    # The token must still be good for the fetch after the wait.
    longest = patience(24 * 3600)
    assert longest == file_fields.WAIT_MAX_S
    assert longest <= limits.ARTIFACT_TOKEN_TTL_S - 60


def test_a_message_is_searched_beside_the_event_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    """The search through 25 MiB takes a second at worst; other calls and the
    health probe go on. The stand-in ends only when the loop runs meanwhile."""
    ran = threading.Event()
    seen: list[bool] = []
    started: list[Callable[[], object]] = []

    def slow(self: file_fields.Files, text: str) -> str:
        started[0]()
        seen.append(ran.wait(5))
        return text

    monkeypatch.setattr(file_fields.Files, "_cleaned_text", slow)
    target = Target()
    target.error = lambda _: "refused"

    async def go() -> dict[str, Any]:
        searching = asyncio.Event()
        loop = asyncio.get_running_loop()
        started.append(lambda: loop.call_soon_threadsafe(searching.set))

        async def others() -> None:
            await searching.wait()
            ran.set()

        beside = asyncio.create_task(others())
        given = {"file_base64": _ref(PDF), "filename": "a.pdf"}
        answer = await _post("link", "upload_document", given, target, Channel(PDF))
        await beside
        return answer

    assert asyncio.run(go())["error"] == {"class": "permanent", "message": "refused"}
    assert seen == [True]


def test_a_message_costs_a_bounded_number_of_searches() -> None:
    """One search per eight characters, however the message is made up."""

    class Content(str):
        searches = 0

        def __contains__(self, piece: object) -> bool:
            Content.searches += 1
            return False

    files = file_fields.Files(UPLOAD_INPUT, {})
    files._contents = [Content("A" * 100)]  # noqa: SLF001
    for text in ("b" * 1024, "abcdefgh " * 113, "".join(chr(97 + i % 26) for i in range(1024))):
        Content.searches = 0
        assert files._cleaned_text(text) == text  # noqa: SLF001
        assert Content.searches <= len(text) // 8 + 1


def test_a_piece_of_fifteen_characters_is_found_wherever_it_stands() -> None:
    files = file_fields.Files(UPLOAD_INPUT, {})
    content = base64.b64encode(bytes(range(256)) * 3).decode()
    files._contents = [content]  # noqa: SLF001
    for start in range(200, 216):
        for before in ("", "x", "valueIs", "abcdefghijk"):
            text = f"at {before}{content[start : start + 15]}"
            assert files._cleaned_text(text) == f"at {file_fields.REMOVED}"  # noqa: SLF001


@pytest.mark.parametrize("kind", BRIDGES)
def test_the_next_attempt_runs_once_flow_answers_again(kind: str) -> None:
    """Every attempt of a step brings the same key (ADR 0157). Nothing was
    sent while the file could not be fetched, so the next attempt files it,
    and a third one gets the answer of the second."""
    target = Target()
    channel = Channel(PDF, fails=httpx.ConnectError("down"))
    given = {"file_base64": _ref(PDF), "filename": "a.pdf"}

    def mend() -> None:
        channel.fails = None

    classes = _attempts(kind, "upload_document", given, target, channel=channel, mend=mend)
    assert classes == ["retryable", None, None]
    assert len(target.calls) == 1


def _attempts(  # noqa: PLR0913 - the parts of one step
    kind: str, action: str, data: Any, target: Target, *, channel: Any, mend: Callable[[], None]
) -> list[str | None]:
    """The error classes of three attempts with one key at one bridge;
    ``mend`` runs after the first."""

    async def go() -> list[str | None]:
        out: list[str | None] = []
        async with (
            target.client() as upstream,
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=_bridge(kind, target, upstream, channel)),
                base_url="http://bridge",
            ) as http,
        ):
            for attempt in range(3):
                deadline = dt.datetime.now(dt.UTC) + dt.timedelta(seconds=20)
                answer = await http.post(
                    f"/v1/actions/{action}",
                    json={
                        "execution_id": f"7:file:{attempt}",
                        "idempotency_key": "7:file:0",
                        "deadline": deadline.isoformat(),
                        "input": data,
                        "address": "https://archive-api:8443",
                    },
                    headers={"Idempotency-Key": "7:file:0", "Authorization": "Bearer run-token"},
                )
                out.append((answer.json().get("error") or {}).get("class"))
                if attempt == 0:
                    mend()
        return out

    return asyncio.run(go())


@pytest.mark.parametrize("kind", BRIDGES)
@pytest.mark.parametrize("action", ["upload_document", "attach_file"])
def test_the_next_attempt_runs_when_the_target_was_not_connected(kind: str, action: str) -> None:
    target, down = Target(), [True]

    def mend() -> None:
        down[0] = False

    plain = target.client

    def client() -> httpx.AsyncClient:
        inner = plain()

        async def refuse(request: httpx.Request) -> None:
            if down[0]:
                raise httpx.ConnectError("refused", request=request)

        inner.event_hooks["request"].append(refuse)
        return inner

    target.client = client  # type: ignore[method-assign]
    text = base64.b64encode(PDF).decode()
    given: dict[str, Any] = {"file_base64": text, "filename": "a.pdf"}
    if action == "attach_file":
        if kind == "mcp":
            pytest.skip("a REST action has only the link bridge")
        given = {"entry": "e", "file": {"content": text}, "data_class": "personal"}
    classes = _attempts(kind, action, given, target, channel=None, mend=mend)
    assert classes == ["retryable", None, None]
    assert len(target.calls) + len(target.rest) == 1
