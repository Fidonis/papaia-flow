"""Shipped provider ``http``: calls of an HTTP API through an approved connection.

The connection names the target (``base_url``) and how to sign in. The step
names only the method, a path below the base URL, the query, its own headers
and the body (SE-33: the host never comes from the step or from an imported
document). The connection's secret reaches the provider per call (ADR 0053)
and never appears in an answer.

Three actions with honest effect classes (SE-95):

* ``get`` (``read``, ``safe``): ``GET`` without a body;
* ``request`` (``send``, ``at_most_once``): ``POST``, ``PUT``, ``PATCH`` or
  ``DELETE``. The idempotency key of the call goes along as the
  ``Idempotency-Key`` header, so an API that supports it can deduplicate.
  A transport error after the request may have left the provider is
  ``unknown_outcome`` (the run goes to review), never a silent repeat;
* ``event`` (``send``, ``at_most_once``): ``POST`` of one event as a
  CloudEvents 1.0 envelope (structured mode), signed in the Standard
  Webhooks style with the connection's secret ``signing_secret``. The
  ``webhook-id`` is the id of the event, so the receiver can tell a repeat
  (ADR 0119). Only this action may go to an address inside the installation,
  and only to one that the call of flow-control names for an approved
  notification channel and that the settings of this process list
  (:mod:`papaia_flow_providers.internal_target`, ADR 0120).

With ``as_artifact``, ``get`` and ``request`` hand the answer's body to Flow
as an artifact of the call's execution (ADR 0096) instead of decoding it:
a PDF, an image or a large export, up to the size of an artifact (GW-04)
rather than :data:`outbound.ANSWER_MAX_BYTES`.

:func:`openapi_operations` turns an OpenAPI 3 document into step templates
(method, path, parameters, body schema). It ignores the document's
``servers``: the target is always the connection's.
"""

from __future__ import annotations

import base64
import binascii
import json
import os
import time
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
import uvicorn
from starlette.applications import Starlette

from papaia_flow_contract import limits, signing
from papaia_flow_providers import outbound
from papaia_flow_providers.form_texts import with_texts
from papaia_flow_providers.internal_target import InternalTargets, is_clear_text
from papaia_flow_sdk import ActionFailure, provider_app
from papaia_flow_sdk.artifacts import Uploader
from papaia_flow_sdk.serving import KEEP_ALIVE_SECONDS

WRITE_METHODS = ("POST", "PUT", "PATCH", "DELETE")
EVENT_REQUIRED = ("id", "type", "source", "data")
EVENT_FIELDS = (*EVENT_REQUIRED, "time", "subject", "path")
EVENT_MEDIA_TYPE = "application/cloudevents+json"
OPENAPI_METHODS = ("get", "post", "put", "patch", "delete")

_INPUT_PROPERTIES: dict[str, Any] = {
    "path": {"type": "string"},
    "query": {"type": "object", "additionalProperties": {"type": "string"}},
    "headers": {"type": "object", "additionalProperties": {"type": "string"}},
    "as_artifact": {"type": "boolean"},
}
_ARTIFACT: dict[str, Any] = {
    "type": "object",
    "required": ["ref", "sha256", "size", "media_type"],
    "properties": {
        "ref": {"type": "string"},
        "sha256": {"type": "string"},
        "size": {"type": "integer"},
        "media_type": {"type": "string"},
    },
}
_OUTPUT: dict[str, Any] = {
    "type": "object",
    "required": ["status"],
    "properties": {
        "status": {"type": "integer"},
        "content_type": {"type": "string"},
        "json": {},
        "text": {"type": "string"},
        "artifact": _ARTIFACT,
    },
}
_ERRORS = [
    "invalid_input",
    "auth",
    "forbidden",
    "not_found",
    "conflict",
    "rate_limited",
    "retryable",
    "permanent",
]

MANIFEST: dict[str, Any] = {
    "apiVersion": "provider.flow.papaia/v1alpha",
    "kind": "Provider",
    "metadata": {
        "name": "http",
        "vendor": "fidonis",
        "version": "0.1.0",
        "license": "MIT",
        "contract": "v1alpha",
    },
    "spec": {
        "endpoint": {"base_path": "/v1", "auth": ["mtls"]},
        "connection": {
            "schema": {
                "type": "object",
                "required": ["base_url"],
                "properties": {
                    "base_url": {"type": "string"},
                    "auth": {"enum": ["none", "bearer", "basic", "header"]},
                    "header_name": {"type": "string"},
                },
            },
            # The credentials of ``auth`` (outbound.credentials) and the key
            # of signed events (ADR 0053, ADR 0119).
            "secrets": ["token", "username", "password", "api_key", "signing_secret"],
        },
        "actions": [
            {
                "name": "get",
                "version": 1,
                "title": {"en": "Read from an API", "de": "Aus einer API lesen"},
                "effect": "read",
                "retry": "safe",
                "timeout": "30s",
                "input_schema": {"type": "object", "properties": _INPUT_PROPERTIES},
                "output_schema": _OUTPUT,
                "errors": _ERRORS,
            },
            {
                "name": "request",
                "version": 1,
                "title": {"en": "Send to an API", "de": "An eine API senden"},
                "effect": "send",
                "retry": "at_most_once",
                "timeout": "30s",
                "input_schema": {
                    "type": "object",
                    "required": ["method"],
                    "properties": {
                        **_INPUT_PROPERTIES,
                        "method": {"enum": list(WRITE_METHODS)},
                        "json": {},
                        "text": {"type": "string"},
                    },
                },
                "output_schema": _OUTPUT,
                "errors": [*_ERRORS, "unknown_outcome"],
            },
            {
                "name": "event",
                "version": 1,
                "title": {"en": "Send a signed event", "de": "Ein signiertes Ereignis senden"},
                "effect": "send",
                "retry": "at_most_once",
                "timeout": "30s",
                "input_schema": {
                    "type": "object",
                    "required": list(EVENT_REQUIRED),
                    "additionalProperties": False,
                    "properties": {
                        "id": {"type": "string", "minLength": 1, "maxLength": 200},
                        "type": {"type": "string", "minLength": 1, "maxLength": 200},
                        "source": {"type": "string", "minLength": 1, "maxLength": 500},
                        "time": {"type": "string"},
                        "subject": {"type": "string", "maxLength": 500},
                        "data": {},
                        "path": {"type": "string"},
                    },
                },
                "output_schema": _OUTPUT,
                "errors": [*_ERRORS, "unknown_outcome"],
            },
        ],
    },
}
MANIFEST = with_texts(MANIFEST)


def _query(value: Any) -> dict[str, str]:
    if value is None:
        return {}
    if not isinstance(value, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in value.items()
    ):
        raise ActionFailure("invalid_input", "query is an object of texts")
    return dict(value)


def _answer(response: httpx.Response, body: bytes) -> dict[str, Any]:
    content_type = response.headers.get("content-type", "")
    out: dict[str, Any] = {"status": response.status_code, "content_type": content_type}
    if "json" in content_type.split(";")[0]:
        try:
            out["json"] = json.loads(body)
        except ValueError:
            out["text"] = body.decode("utf-8", "replace")
    else:
        out["text"] = body.decode("utf-8", "replace")
    return out


class HttpProvider:
    def __init__(
        self,
        transport: httpx.AsyncBaseTransport | None = None,
        *,
        internal: InternalTargets | None = None,
        internal_transport: httpx.AsyncBaseTransport | None = None,
        artifacts: Uploader | None = None,
    ) -> None:
        self.transport = transport
        # Flow's artifact channel for answers taken as artifacts (ADR 0096).
        self.artifacts = artifacts
        # Addresses inside the installation a signed event may reach (ADR 0120).
        self.internal = internal
        self.internal_transport = internal_transport

    def _internal_client(self) -> Any:
        """Client for an approved internal target: straight to the address,
        never through a proxy of the environment, no redirects."""
        assert self.internal is not None  # noqa: S101 - checked by the caller
        if self.internal_transport is not None:
            return httpx.AsyncClient(
                follow_redirects=False, timeout=30.0, transport=self.internal_transport
            )
        return httpx.AsyncClient(
            follow_redirects=False, timeout=30.0, trust_env=False, verify=self.internal.verify()
        )

    def _event_target(self, data: dict[str, Any], call: dict[str, Any]) -> tuple[str, bool]:
        """Where the event goes, and whether that is an internal target."""
        connection = call.get("connection") or {}
        named = call.get("internal_target")
        if named is None:
            base = outbound.check_base_url((connection.get("config") or {}).get("base_url"))
            return outbound.join_path(base, data.get("path")), False
        target = self.internal.allowed(named) if self.internal is not None else None
        if target is None:
            raise ActionFailure("forbidden", "the internal target is not one of this provider")
        if data.get("path") is not None:
            raise ActionFailure("invalid_input", "an internal target takes no path")
        if is_clear_text(target) and (connection.get("config") or {}).get("auth", "none") != "none":
            raise ActionFailure("forbidden", "no credential of a connection over http")
        return target, True

    async def call(self, method: str, data: Any, call: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(data, dict):
            raise ActionFailure("invalid_input", "input must be an object")
        as_artifact = data.get("as_artifact", False)
        if not isinstance(as_artifact, bool):
            raise ActionFailure("invalid_input", "as_artifact is true or false")
        execution = str(call.get("execution_id") or "")
        if as_artifact and (self.artifacts is None or not execution):
            # Checked before the request: nothing is sent that could not be kept.
            raise ActionFailure("permanent", "no artifact channel to Flow for this call")
        connection = call.get("connection") or {}
        base = outbound.check_base_url((connection.get("config") or {}).get("base_url"))
        url = outbound.join_path(base, data.get("path"))
        headers = outbound.step_headers(data.get("headers"))
        auth_headers, auth = outbound.credentials(connection)
        headers.update(auth_headers)
        content: bytes | None = None
        if method != "GET":
            headers["Idempotency-Key"] = str(call.get("idempotency_key", ""))
            if "json" in data and "text" in data:
                raise ActionFailure("invalid_input", "give json or text, not both")
            if "json" in data:
                content = json.dumps(data["json"]).encode("utf-8")
                headers.setdefault("Content-Type", "application/json")
            elif "text" in data:
                if not isinstance(data["text"], str):
                    raise ActionFailure("invalid_input", "text must be text")
                content = data["text"].encode("utf-8")
                headers.setdefault("Content-Type", "text/plain; charset=utf-8")
        query = _query(data.get("query"))
        if not as_artifact:
            decoded: dict[str, Any] = await self._exchange(
                method, url, headers, content, query, auth
            )
            return decoded
        answer, body = await self._exchange(
            method, url, headers, content, query, auth, raw=limits.ARTIFACT_MAX_BYTES
        )
        return await self._keep(method, answer, body, execution)

    async def _keep(
        self, method: str, answer: dict[str, Any], body: bytes, execution: str
    ) -> dict[str, Any]:
        """The body as an artifact of the execution. A failed upload after a
        request that changed something is ``unknown_outcome``: repeating the
        step would send it again."""
        assert self.artifacts is not None  # noqa: S101 - checked before the request
        media = answer.get("content_type", "").split(";")[0].strip().lower()
        try:
            ref = await self.artifacts.upload_artifact(
                body, media or "application/octet-stream", execution=execution
            )
        except httpx.HTTPError as exc:
            kind = "retryable" if method == "GET" else "unknown_outcome"
            raise ActionFailure(kind, f"artifact upload failed: {type(exc).__name__}") from exc
        art = {k: ref[k] for k in ("ref", "sha256", "size", "media_type")}
        return {**answer, "artifact": art}

    async def event(self, data: Any, call: dict[str, Any]) -> dict[str, Any]:
        """One event as a signed CloudEvents envelope to the connection's target."""
        if not isinstance(data, dict) or set(data) - set(EVENT_FIELDS):
            raise ActionFailure("invalid_input", f"an event has {', '.join(EVENT_FIELDS)}")
        for name in ("id", "type", "source"):
            if not isinstance(data.get(name), str) or not data[name]:
                raise ActionFailure("invalid_input", f"{name} is a text")
        if "data" not in data:
            raise ActionFailure("invalid_input", "an event carries data")
        connection = call.get("connection") or {}
        url, inside = self._event_target(data, call)
        envelope: dict[str, Any] = {"specversion": "1.0"}
        for name in ("id", "source", "type", "time", "subject"):
            if isinstance(data.get(name), str):
                envelope[name] = data[name]
        envelope["datacontenttype"] = "application/json"
        envelope["data"] = data["data"]
        content = json.dumps(envelope, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        headers, auth = outbound.credentials(connection)
        headers["Content-Type"] = EVENT_MEDIA_TYPE
        secret = _signing_secret(connection)
        headers.update(
            signing.sign(content, msg_id=data["id"], timestamp=time.time(), secret=secret)
        )
        sent: dict[str, Any] = await self._exchange(
            "POST", url, headers, content, {}, auth, inside=inside
        )
        return sent

    async def _exchange(  # noqa: PLR0913, PLR0917 - one request
        self,
        method: str,
        url: str,
        headers: dict[str, str],
        content: bytes | None,
        query: dict[str, str],
        auth: httpx.Auth | None,
        *,
        inside: bool = False,
        raw: int | None = None,
    ) -> Any:
        """The decoded answer; with ``raw`` (a byte limit) the status and
        content type and the undecoded body."""
        client = self._internal_client() if inside else outbound.client(transport=self.transport)
        async with client as http:
            try:
                request = http.build_request(
                    method, url, params=query, headers=headers, content=content
                )
                response = await http.send(
                    request, auth=auth or httpx.USE_CLIENT_DEFAULT, stream=True
                )
            except httpx.ConnectError as exc:
                # Nothing reached the API: a repeat is safe.
                raise ActionFailure("retryable", "connection failed") from exc
            except httpx.HTTPError as exc:
                if method == "GET":
                    raise ActionFailure("retryable", type(exc).__name__) from exc
                raise ActionFailure("unknown_outcome", type(exc).__name__) from exc
            try:
                body = await outbound.read_limited(response, raw or outbound.ANSWER_MAX_BYTES)
            finally:
                await response.aclose()
        if 300 <= response.status_code < 400:  # noqa: PLR2004
            raise ActionFailure("permanent", "redirects are not followed")
        failure = outbound.status_class(response.status_code)
        if failure is not None:
            raise ActionFailure(failure, f"the API answered {response.status_code}")
        if raw is not None:
            content_type = response.headers.get("content-type", "")
            return {"status": response.status_code, "content_type": content_type}, body
        return _answer(response, body)


def _signing_secret(connection: dict[str, Any]) -> bytes:
    """The shared secret of the receiver: base64, with or without the
    prefix ``whsec_``, at least 32 bytes."""
    text = str((connection.get("secrets") or {}).get("signing_secret") or "")
    try:
        secret = base64.b64decode(text.removeprefix("whsec_"), validate=True)
    except (binascii.Error, ValueError):
        secret = b""
    if len(secret) < signing.SECRET_MIN_BYTES:
        raise ActionFailure("auth", "the connection carries no usable signing_secret")
    return secret


def openapi_operations(document: Any) -> list[dict[str, Any]]:
    """Step templates from an OpenAPI 3 document; ``servers`` is ignored."""
    if not isinstance(document, dict) or not str(document.get("openapi", "")).startswith("3."):
        raise ValueError("an OpenAPI 3 document is needed")
    paths = document.get("paths")
    if not isinstance(paths, dict):
        raise ValueError("the document has no paths")
    out: list[dict[str, Any]] = []
    for path, item in sorted(paths.items()):
        if not isinstance(item, dict) or not isinstance(path, str):
            continue
        for method in OPENAPI_METHODS:
            operation = item.get(method)
            if not isinstance(operation, dict):
                continue
            parameters = [
                {"name": p.get("name"), "in": p.get("in"), "required": bool(p.get("required"))}
                for p in [*item.get("parameters", []), *operation.get("parameters", [])]
                if isinstance(p, dict) and p.get("in") in ("path", "query")
            ]
            body = (
                ((operation.get("requestBody") or {}).get("content") or {})
                .get("application/json", {})
                .get("schema")
            )
            out.append(
                {
                    "operation_id": operation.get("operationId") or f"{method} {path}",
                    "action": "get" if method == "get" else "request",
                    "method": method.upper(),
                    "path": path,
                    "parameters": parameters,
                    "body_schema": body,
                    "summary": str(operation.get("summary", "")),
                }
            )
    return out


def create_app(
    transport: httpx.AsyncBaseTransport | None = None,
    redeem: Callable[[str], Awaitable[dict[str, str]]] | None = None,
    *,
    internal: InternalTargets | None = None,
    internal_transport: httpx.AsyncBaseTransport | None = None,
    artifacts: Uploader | None = None,
) -> Starlette:
    """``artifacts``: the Flow client that takes answers as artifacts (ADR 0096)."""
    provider = HttpProvider(
        transport, internal=internal, internal_transport=internal_transport, artifacts=artifacts
    )

    async def get(data: Any, call: dict[str, Any]) -> Any:
        if isinstance(data, dict) and ("json" in data or "text" in data or "method" in data):
            raise ActionFailure("invalid_input", "get takes no body and no method")
        return await provider.call("GET", data, call)

    async def request(data: Any, call: dict[str, Any]) -> Any:
        method = data.get("method") if isinstance(data, dict) else None
        if method not in WRITE_METHODS:
            raise ActionFailure("invalid_input", f"method is one of {', '.join(WRITE_METHODS)}")
        return await provider.call(str(method), data, call)

    async def check(connection: dict[str, Any]) -> None:
        outbound.check_base_url((connection.get("config") or {}).get("base_url"))
        outbound.credentials(connection)

    return provider_app(
        MANIFEST,
        actions={"get": get, "request": request, "event": provider.event},
        check=check,
        redeem=redeem,
    )


def main() -> None:  # pragma: no cover - process entry point
    port = int(os.environ.get("FLOW_HTTP_PORT", "8080"))
    uvicorn.run(
        create_app(),
        host="127.0.0.1",
        port=port,
        log_level="warning",
        timeout_keep_alive=KEEP_ALIVE_SECONDS,
    )


if __name__ == "__main__":  # pragma: no cover
    main()
