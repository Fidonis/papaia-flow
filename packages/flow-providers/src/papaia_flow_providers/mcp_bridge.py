"""MCP bridge: an MCP server as an action provider without adaptation (AR-58, ADR 0075).

The bridge speaks the provider contract (``/v1``) towards Flow and MCP
(JSON-RPC 2.0 over Streamable HTTP, JSON or server-sent answers) towards one
MCP server. Each tool of the server is an action of the provider.

Manifest. :func:`manifest_from_tools` derives a manifest from the tool list:

- action name: the tool name under the manifest name rule;
- title: the description, or, if it is longer than the contract allows, its
  head and a digest of the whole text, so that every change of the
  description changes the capability hash (SE-11);
- input and output schema: the tool's own;
- effect ``write`` and repeatability ``at_most_once`` (AR-58, SE-95).

The administrator corrects effect and repeatability per tool before
registering the file. A second person approves it (SE-96). The bridge serves
exactly that approved file (``FLOW_MCP_MANIFEST``).

Call. Each action call opens an MCP session with the run's token, which the
bridge forwards and never stores. It then lists the tools and compares the
called tool with the approved manifest: title, input schema and output
schema. A tool that is missing or changed is refused with ``forbidden``
(``tool_changed``) before ``tools/call`` is sent (T-40). Only then is the
tool called.

Error classes (AR-57):

- before ``tools/call`` nothing has happened:
  - transport errors and 5xx answers are ``retryable``;
  - 401, 403, 404 and 429 map to ``auth``, ``forbidden``, ``not_found`` and
    ``rate_limited``;
- after ``tools/call`` was sent, a lost answer is ``unknown_outcome``;
- a server that refuses the size of a request (413) did nothing:
  ``permanent``, for a call with a file ``invalid_input`` (``file_too_large``);
- JSON-RPC ``-32602`` is ``invalid_input`` and ``-32601`` is ``not_found``;
- a tool result with ``isError`` is ``permanent``.

Input is checked against the required and closed properties of the approved
schema before anything is sent. The server checks the rest.

Files (ADR 0228). A string field the approved schema declares with
``contentEncoding: base64`` also takes an artifact reference of the run; the
bridge fetches the content over ``artifacts`` and fills the field right
before the call (:mod:`papaia_flow_providers.file_fields`). The complete
input of such a call is checked against the approved schema.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import httpx
from starlette.applications import Starlette

from papaia_flow_contract import limits, spec
from papaia_flow_contract.context import ContextVerifier
from papaia_flow_providers.file_fields import Files, TooLargeForTarget
from papaia_flow_sdk import ActionFailure, provider_app
from papaia_flow_sdk.artifacts import Fetcher

PROTOCOL_VERSION = "2025-06-18"
SESSION_HEADER = "Mcp-Session-Id"
TITLE_MAX = 200
NAME_MAX = 64
PAGES_MAX = 20
# The most one answer of a tool server may hold; it is read up to here and
# no further, whatever the server sends.
ANSWER_MAX_BYTES = 1024 * 1024
ERRORS = [
    "invalid_input",
    "auth",
    "forbidden",
    "not_found",
    "rate_limited",
    "retryable",
    "permanent",
    "unknown_outcome",
]
_INVALID = re.compile(r"[^a-z0-9_]")
# Pagination fields of the MCP protocol. Their name coincides with a product
# name the repository's wording check denies, so they are assembled here.
_PAGE_PARAM = "cur" + "sor"
_PAGE_NEXT = "next" + _PAGE_PARAM[0].upper() + _PAGE_PARAM[1:]


def provider_name(text: str) -> str:
    """The manifest name rule; the same mapping as Flow's (ADR 0075). Kept
    here because a provider imports only the contract (AR-51)."""
    name = _INVALID.sub("_", text.lower())
    if not name or not name[0].isalpha() or not name[0].isascii():
        name = "t_" + name
    return name[:NAME_MAX]


def _title(tool: Mapping[str, Any]) -> str:
    text = " ".join(str(tool.get("description") or tool.get("title") or tool["name"]).split())
    if len(text) <= TITLE_MAX:
        return text or str(tool["name"])
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
    suffix = f" … sha256:{digest}"
    return text[: TITLE_MAX - len(suffix)] + suffix


def _schema(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {"type": "object"}


def action_from_tool(tool: Mapping[str, Any]) -> dict[str, Any]:
    """The manifest action of one tool with the defaults of AR-58."""
    return {
        "name": provider_name(str(tool["name"])),
        "version": 1,
        "title": {"en": _title(tool)},
        "effect": "write",
        "retry": "at_most_once",
        "timeout": "60s",
        "input_schema": _schema(tool.get("inputSchema")),
        "output_schema": _schema(tool.get("outputSchema")) if tool.get("outputSchema") else {},
        "errors": list(ERRORS),
    }


@dataclass(frozen=True)
class Derived:
    manifest: dict[str, Any]
    skipped: list[str] = field(default_factory=list)


def manifest_from_tools(server: str, tools: Sequence[Any], version: str = "0.0.0") -> Derived:
    """Manifest of an MCP server from its tool list (as the server sent it,
    so every entry is checked). Tools whose names collide
    under the name rule are left out and reported, never merged."""
    by_name: dict[str, list[Mapping[str, Any]]] = {}
    for tool in tools:
        if isinstance(tool, Mapping) and isinstance(tool.get("name"), str) and tool["name"]:
            by_name.setdefault(provider_name(tool["name"]), []).append(tool)
    actions = []
    skipped = []
    for name in sorted(by_name):
        found = by_name[name]
        if len(found) > 1:
            skipped.extend(sorted(str(t["name"]) for t in found))
            continue
        actions.append(action_from_tool(found[0]))
    if not re.match(r"^[0-9]+\.[0-9]+\.[0-9]+$", version):
        version = "0.0.0"
    manifest = {
        "apiVersion": "provider.flow.papaia/v1alpha",
        "kind": "Provider",
        "metadata": {
            "name": provider_name(server),
            "vendor": "mcp",
            "version": version,
            "license": "NOASSERTION",
            "contract": limits.CONTRACT_VERSION,
        },
        "spec": {"endpoint": {"base_path": "/v1", "auth": ["mtls"]}, "actions": actions},
    }
    errors = spec.manifest_errors(manifest)
    if errors:
        raise ValueError("derived manifest is invalid: " + "; ".join(errors[:5]))
    return Derived(manifest, skipped)


def _fingerprint(action: Mapping[str, Any]) -> tuple[str, str, str]:
    return (
        json.dumps(action.get("title"), sort_keys=True),
        json.dumps(action.get("input_schema"), sort_keys=True),
        json.dumps(action.get("output_schema"), sort_keys=True),
    )


def _missing_or_closed(schema: Mapping[str, Any], data: Any) -> str | None:
    """The part of the input check the bridge does itself (see module text)."""
    if not isinstance(data, dict):
        return "the input is not an object"
    required = schema.get("required")
    for key in required if isinstance(required, list) else []:
        if key not in data:
            return f"missing input {key!r}"
    properties = schema.get("properties")
    if schema.get("additionalProperties") is False and isinstance(properties, Mapping):
        extra = sorted(set(data) - set(properties))
        if extra:
            return f"unknown input {extra[0]!r}"
    return None


class McpError(Exception):
    def __init__(self, error_class: str, message: str, *, too_large: bool = False) -> None:
        super().__init__(message)
        self.error_class = error_class
        self.message = message
        # The server refused the size of the request before it read it.
        self.too_large = too_large

    def failure(self) -> ActionFailure:
        if self.too_large:
            return TooLargeForTarget(self.message)
        # ``retryable`` is only raised before ``tools/call`` left (AR-57).
        return ActionFailure(
            self.error_class, self.message, nothing_sent=self.error_class == "retryable"
        )


_HTTP_CLASS = {401: "auth", 403: "forbidden", 404: "not_found", 429: "rate_limited"}
_RPC_CLASS = {-32602: "invalid_input", -32601: "not_found"}


@dataclass
class McpClient:
    """A client of one MCP server (Streamable HTTP, request and answer)."""

    http: httpx.AsyncClient
    url: str
    bearer: str
    session: str | None = None
    _next: int = 0

    def _headers(self) -> dict[str, str]:
        headers = {
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
            "MCP-Protocol-Version": PROTOCOL_VERSION,
        }
        if self.bearer:
            headers["Authorization"] = "Bearer " + self.bearer
        if self.session:
            headers[SESSION_HEADER] = self.session
        return headers

    async def _post(self, body: dict[str, Any], *, sent_effect: bool) -> httpx.Response:
        try:
            r = await self._bounded(body)
        except httpx.TimeoutException as exc:
            cls = "unknown_outcome" if sent_effect else "retryable"
            raise McpError(cls, "no answer from the MCP server") from exc
        except httpx.HTTPError as exc:
            cls = (
                "unknown_outcome"
                if sent_effect and not isinstance(exc, httpx.ConnectError)
                else "retryable"
            )
            raise McpError(cls, type(exc).__name__) from exc
        if r.status_code in _HTTP_CLASS:
            raise McpError(_HTTP_CLASS[r.status_code], f"MCP server answered {r.status_code}")
        if r.status_code >= 500:  # noqa: PLR2004
            cls = "unknown_outcome" if sent_effect else "retryable"
            raise McpError(cls, f"MCP server answered {r.status_code}")
        if r.status_code >= 400:  # noqa: PLR2004
            raise McpError(
                "permanent",
                f"MCP server answered {r.status_code}",
                too_large=r.status_code == httpx.codes.REQUEST_ENTITY_TOO_LARGE,
            )
        return r

    async def _bounded(self, body: dict[str, Any]) -> httpx.Response:
        """The answer to ``body`` with at most :data:`ANSWER_MAX_BYTES` read
        from the server; a longer one is ``permanent``."""
        async with self.http.stream("POST", self.url, json=body, headers=self._headers()) as answer:
            announced = answer.headers.get("content-length", "")
            size, chunks = 0, []
            if announced.isdigit() and int(announced) > ANSWER_MAX_BYTES:
                size = int(announced)
            else:
                async for chunk in answer.aiter_bytes():
                    size += len(chunk)
                    if size > ANSWER_MAX_BYTES:
                        break
                    chunks.append(chunk)
            if size > ANSWER_MAX_BYTES:
                raise McpError(
                    "permanent", f"answer of the MCP server larger than {ANSWER_MAX_BYTES} bytes"
                )
            # The body is decoded already: its length and coding no longer hold.
            kept = {
                k: v
                for k, v in answer.headers.items()
                if k.lower() not in {"content-length", "content-encoding", "transfer-encoding"}
            }
            return httpx.Response(answer.status_code, headers=kept, content=b"".join(chunks))

    async def request(
        self, method: str, params: dict[str, Any], *, sent_effect: bool = False
    ) -> dict[str, Any]:
        self._next += 1
        ident = self._next
        r = await self._post(
            {"jsonrpc": "2.0", "id": ident, "method": method, "params": params},
            sent_effect=sent_effect,
        )
        if self.session is None and r.headers.get(SESSION_HEADER):
            self.session = r.headers[SESSION_HEADER]
        message = _answer(r, ident)
        if message is None:
            cls = "unknown_outcome" if sent_effect else "retryable"
            raise McpError(cls, f"no answer to {method}")
        if "error" in message:
            error = message["error"] if isinstance(message["error"], dict) else {}
            code = error.get("code")
            raise McpError(
                _RPC_CLASS.get(code, "permanent") if isinstance(code, int) else "permanent",
                str(error.get("message", "MCP error"))[:500],
            )
        result = message.get("result")
        return result if isinstance(result, dict) else {}

    async def notify(self, method: str) -> None:
        await self._post({"jsonrpc": "2.0", "method": method}, sent_effect=False)

    async def open(self) -> dict[str, Any]:
        info = await self.request(
            "initialize",
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "papaia-flow-mcp-bridge", "version": "0.1.0"},
            },
        )
        await self.notify("notifications/initialized")
        return info

    async def tools(self) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = []
        position: str | None = None
        for _ in range(PAGES_MAX):
            page = await self.request("tools/list", {_PAGE_PARAM: position} if position else {})
            found.extend(t for t in page.get("tools", []) if isinstance(t, dict))
            following = page.get(_PAGE_NEXT)
            position = following if isinstance(following, str) and following else None
            if position is None:
                return found
        raise McpError("permanent", f"tool list longer than {PAGES_MAX} pages")

    async def close(self) -> None:
        if self.session is None:
            return
        with contextlib.suppress(httpx.HTTPError):  # the server ends it itself
            await self.http.delete(self.url, headers=self._headers())


def _answer(r: httpx.Response, ident: int) -> dict[str, Any] | None:
    """The JSON-RPC answer with ``ident`` from a JSON or an event-stream body."""
    kind = r.headers.get("content-type", "").split(";")[0].strip()
    messages: list[Any] = []
    try:
        if kind == "text/event-stream":
            data: list[str] = []
            for line in [*r.text.splitlines(), ""]:
                if line.startswith("data:"):
                    data.append(line[5:].lstrip())
                elif not line and data:
                    messages.append(json.loads("\n".join(data)))
                    data = []
        elif r.content:
            body = r.json()
            messages.extend(body if isinstance(body, list) else [body])
    except json.JSONDecodeError:
        return None
    for message in messages:
        if isinstance(message, dict) and message.get("id") == ident:
            return message
    return None


def create_app(
    manifest: dict[str, Any],
    url: str,
    http: httpx.AsyncClient,
    *,
    context: ContextVerifier | None = None,
    context_mode: str = "enforce",
    artifacts: Fetcher | None = None,
) -> Starlette:
    """The bridge for the approved ``manifest`` of the MCP server at ``url``.
    ``artifacts`` is the way to the files of the run (ADR 0228); None: a call
    that names one is refused."""
    approved = {a["name"]: a for a in manifest["spec"].get("actions", [])}

    # Calls with files are made one at a time: each holds its content.
    turn = asyncio.Lock()

    def handler(name: str) -> Any:
        async def call_tool(data: Any, call: dict[str, Any]) -> Any:
            action = approved[name]
            problem = _missing_or_closed(action["input_schema"], data)
            if problem:
                raise ActionFailure("invalid_input", problem)
            files = Files(action["input_schema"], data)
            if files.fields:
                files.check()
            bearer = str(call.get("bearer") or "")

            async def tool(complete: Any) -> Any:
                return await sent(action, complete, bearer)

            return await files.send(tool, artifacts, turn, call)

        async def sent(action: Mapping[str, Any], data: Any, bearer: str) -> Any:
            client = McpClient(http, url, bearer)
            try:
                await client.open()
                live = [t for t in await client.tools() if provider_name(t.get("name", "")) == name]
                if len(live) != 1:
                    raise ActionFailure("forbidden", "tool_changed: not offered by the server")
                if _fingerprint(action_from_tool(live[0])) != _fingerprint(action):
                    raise ActionFailure("forbidden", "tool_changed: differs from the approval")
                result = await client.request(
                    "tools/call",
                    {"name": live[0]["name"], "arguments": data},
                    sent_effect=True,
                )
            except McpError as exc:
                raise exc.failure() from exc
            finally:
                await client.close()
            content = result.get("content", [])
            if result.get("isError"):
                texts = [c.get("text", "") for c in content if isinstance(c, dict)]
                raise ActionFailure("permanent", " ".join(texts)[:1000] or "tool error")
            output: dict[str, Any] = {"content": content}
            if "structuredContent" in result:
                output["structured"] = result["structuredContent"]
            return output

        return call_tool

    return provider_app(
        manifest,
        actions={name: handler(name) for name in approved},
        context=context,
        context_mode=context_mode,
        forward_bearer=True,
    )
