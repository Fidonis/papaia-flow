"""Shipped provider ``http`` (AR-51, SE-33, T-06): target only from the
connection, no redirects, error classes, secrets never in answers."""

from __future__ import annotations

import asyncio
import base64
import datetime as dt
import json
import time
from typing import Any

import httpx
import pytest

from papaia_flow_contract import signing
from papaia_flow_providers import http_provider, outbound
from papaia_flow_sdk import ActionFailure
from papaia_flow_sdk.conformance import Target, run_suite

SECRET = "s3cr3t-token-value-0123456789"
CONNECTION = {"config": {"base_url": "https://api.example.com/v2", "auth": "bearer"}}


def _api(seen: list[httpx.Request], status: int = 200, body: Any = None) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if body is not None:
            return httpx.Response(status, json=body)
        return httpx.Response(status, json={"echo": request.url.path, "token_seen": True})

    return httpx.MockTransport(handler)


def _call(
    app: Any, action: str, data: Any, connection: dict[str, Any] | None = None
) -> dict[str, Any]:
    async def go() -> dict[str, Any]:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://p") as http:
            body = {
                "execution_id": "e1",
                "idempotency_key": "k-" + action + json.dumps(data, sort_keys=True),
                "deadline": (dt.datetime.now(dt.UTC) + dt.timedelta(seconds=30)).isoformat(),
                "input": data,
                "connection": connection or {**CONNECTION, "secrets": {"token": SECRET}},
            }
            r = await http.post(
                f"/v1/actions/{action}",
                json=body,
                headers={"Idempotency-Key": body["idempotency_key"]},
            )
            return dict(r.json())

    return asyncio.run(go())


def test_get_goes_to_the_connection_host_with_the_secret() -> None:
    seen: list[httpx.Request] = []
    app = http_provider.create_app(_api(seen))
    answer = _call(app, "get", {"path": "orders/7", "query": {"x": "1"}})
    assert answer["status"] == "succeeded", answer
    assert answer["output"]["status"] == 200
    (req,) = seen
    assert str(req.url) == "https://api.example.com/v2/orders/7?x=1"
    assert req.headers["authorization"] == "Bearer " + SECRET
    assert SECRET not in json.dumps(answer)


def test_request_sends_the_idempotency_key_and_json() -> None:
    seen: list[httpx.Request] = []
    app = http_provider.create_app(_api(seen))
    answer = _call(app, "request", {"method": "POST", "path": "orders", "json": {"a": 1}})
    assert answer["status"] == "succeeded", answer
    (req,) = seen
    assert req.method == "POST"
    assert json.loads(req.content) == {"a": 1}
    assert req.headers["idempotency-key"].startswith("k-request")


@pytest.mark.parametrize(
    "path",
    ["https://evil.example.org/x", "//evil.example.org/x", "../admin", "a/../../b", "x?y=1"],
)
def test_the_step_cannot_choose_another_target(path: str) -> None:
    seen: list[httpx.Request] = []
    app = http_provider.create_app(_api(seen))
    answer = _call(app, "get", {"path": path})
    assert answer["status"] == "failed"
    assert answer["error"]["class"] == "invalid_input"
    assert seen == []


@pytest.mark.parametrize(
    "base_url",
    [
        "http://api.example.com",
        "https://127.0.0.1",
        "https://10.0.0.5/api",
        "https://169.254.169.254/latest",
        "https://[::1]/",
        "https://[fd00::1]/",
        "https://[::ffff:8.8.8.8]/",
        "https://flow-control:8445",
        "https://db.internal",
        "https://user:pw@api.example.com",
    ],
)
def test_blocked_targets_are_refused_before_any_request(base_url: str) -> None:
    seen: list[httpx.Request] = []
    app = http_provider.create_app(_api(seen))
    answer = _call(app, "get", {"path": "x"}, {"config": {"base_url": base_url}})
    assert answer["status"] == "failed"
    assert answer["error"]["class"] == "forbidden", answer
    assert seen == []


@pytest.mark.parametrize("header", ["Authorization", "Cookie", "Host", "Proxy-Authorization"])
def test_the_step_cannot_set_identity_headers(header: str) -> None:
    seen: list[httpx.Request] = []
    app = http_provider.create_app(_api(seen))
    answer = _call(app, "get", {"headers": {header: "x"}})
    assert answer["error"]["class"] == "invalid_input"
    assert seen == []


@pytest.mark.parametrize(
    ("status", "error_class"),
    [
        (400, "invalid_input"),
        (401, "auth"),
        (403, "forbidden"),
        (404, "not_found"),
        (409, "conflict"),
        (418, "permanent"),
        (429, "rate_limited"),
        (503, "retryable"),
        (302, "permanent"),
    ],
)
def test_status_maps_to_error_classes(status: int, error_class: str) -> None:
    app = http_provider.create_app(_api([], status=status, body={"secret": SECRET}))
    answer = _call(app, "get", {})
    assert answer["status"] == "failed"
    assert answer["error"]["class"] == error_class


def test_transport_failure_after_sending_is_unknown_outcome() -> None:
    def broken(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    app = http_provider.create_app(httpx.MockTransport(broken))
    answer = _call(app, "request", {"method": "PUT", "path": "x", "text": "t"})
    assert answer["error"]["class"] == "unknown_outcome"
    assert _call(app, "get", {"path": "y"})["error"]["class"] == "retryable"


def test_connection_refused_is_retryable() -> None:
    def refused(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    app = http_provider.create_app(httpx.MockTransport(refused))
    assert _call(app, "request", {"method": "POST"})["error"]["class"] == "retryable"


def test_large_answer_is_refused() -> None:
    def big(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"x" * (outbound.ANSWER_MAX_BYTES + 1))

    app = http_provider.create_app(httpx.MockTransport(big))
    assert _call(app, "get", {})["error"]["class"] == "permanent"


class _Flow:
    """Flow's artifact channel: records what the provider hands over."""

    def __init__(self, fail: bool = False) -> None:
        self.uploads: list[tuple[bytes, str, str | None]] = []
        self.fail = fail

    async def upload_artifact(
        self,
        data: bytes,
        media_type: str,
        *,
        subscription: str | None = None,
        execution: str | None = None,
    ) -> dict[str, Any]:
        if self.fail:
            raise httpx.ConnectError("flow-ingress down")
        self.uploads.append((data, media_type, execution))
        return {
            "ref": "art_" + "c" * 32,
            "sha256": "sha256:x",
            "size": len(data),
            "media_type": media_type,
            "expires_at": "later",
        }


PDF = b"%PDF-1.7\n\x00\xff binary" + b"x" * 2_000_000


def _pdf_api(seen: list[httpx.Request]) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, content=PDF, headers={"content-type": "application/pdf"})

    return httpx.MockTransport(handler)


def test_an_answer_kept_as_an_artifact_is_not_decoded_and_may_be_larger() -> None:
    # G5: a PDF from an API reaches docs/pdf_text@1 by artifact, beyond the
    # 1 MiB of a decoded answer.
    seen: list[httpx.Request] = []
    flow = _Flow()
    app = http_provider.create_app(_pdf_api(seen), artifacts=flow)
    answer = _call(app, "get", {"path": "invoices/7.pdf", "as_artifact": True})
    assert answer["status"] == "succeeded", answer
    assert answer["output"] == {
        "status": 200,
        "content_type": "application/pdf",
        "artifact": {
            "ref": "art_" + "c" * 32,
            "sha256": "sha256:x",
            "size": len(PDF),
            "media_type": "application/pdf",
        },
    }
    assert flow.uploads == [(PDF, "application/pdf", "e1")]
    # Without it the same answer is too large to decode, as before.
    plain = _call(app, "get", {"path": "invoices/7.pdf"})
    assert plain["error"]["class"] == "permanent"


def test_an_artifact_answer_needs_the_channel_and_a_failed_upload_is_classed() -> None:
    seen: list[httpx.Request] = []
    none = _call(http_provider.create_app(_pdf_api(seen)), "get", {"as_artifact": True})
    assert none["error"]["class"] == "permanent"
    assert seen == []  # refused before anything was sent
    down = http_provider.create_app(_pdf_api(seen), artifacts=_Flow(fail=True))
    assert _call(down, "get", {"as_artifact": True})["error"]["class"] == "retryable"
    sent = _call(down, "request", {"method": "POST", "as_artifact": True})
    assert sent["error"]["class"] == "unknown_outcome"
    wrong = _call(down, "get", {"as_artifact": "yes"})
    assert wrong["error"]["class"] == "invalid_input"


def test_auth_kinds() -> None:
    assert outbound.credentials({"config": {}}) == ({}, None)
    headers, _ = outbound.credentials(
        {"config": {"auth": "header", "header_name": "X-Key"}, "secrets": {"api_key": "k"}}
    )
    assert headers == {"X-Key": "k"}
    _, auth = outbound.credentials(
        {"config": {"auth": "basic"}, "secrets": {"username": "u", "password": "p"}}
    )
    assert isinstance(auth, httpx.BasicAuth)
    with pytest.raises(ActionFailure, match="no secret"):
        outbound.credentials({"config": {"auth": "bearer"}, "secrets": {}})
    with pytest.raises(ActionFailure, match="reserved"):
        outbound.credentials(
            {"config": {"auth": "header", "header_name": "Cookie"}, "secrets": {"api_key": "k"}}
        )


def test_an_unknown_auth_kind_is_refused() -> None:
    with pytest.raises(ActionFailure, match="unknown auth"):
        outbound.credentials({"config": {"auth": "digest"}, "secrets": {"token": "t"}})


@pytest.mark.parametrize(
    ("action", "data"),
    [
        ("get", {"path": "x", "json": {"a": 1}}),
        ("get", {"path": "x", "text": "a"}),
        ("get", {"path": "x", "method": "POST"}),
        ("request", {"method": "POST", "path": "x", "json": {"a": 1}, "text": "a"}),
    ],
)
def test_a_body_where_none_or_one_belongs_is_refused_before_any_request(
    action: str, data: dict[str, Any]
) -> None:
    seen: list[httpx.Request] = []
    app = http_provider.create_app(_api(seen))
    answer = _call(app, action, data)
    assert answer["status"] == "failed"
    assert answer["error"]["class"] == "invalid_input", answer
    assert seen == []


def test_openapi_import_ignores_servers() -> None:
    document = {
        "openapi": "3.1.0",
        "servers": [{"url": "https://attacker.example.org"}],
        "paths": {
            "/orders/{id}": {
                "parameters": [{"name": "id", "in": "path", "required": True}],
                "get": {"operationId": "getOrder", "summary": "One order"},
                "delete": {},
            },
            "/orders": {
                "post": {
                    "requestBody": {"content": {"application/json": {"schema": {"type": "object"}}}}
                }
            },
        },
    }
    ops = http_provider.openapi_operations(document)
    assert [(o["method"], o["path"], o["action"]) for o in ops] == [
        ("POST", "/orders", "request"),
        ("GET", "/orders/{id}", "get"),
        ("DELETE", "/orders/{id}", "request"),
    ]
    assert ops[1]["parameters"] == [{"name": "id", "in": "path", "required": True}]
    assert ops[0]["body_schema"] == {"type": "object"}
    assert "attacker" not in json.dumps(ops)
    with pytest.raises(ValueError, match="OpenAPI 3"):
        http_provider.openapi_operations({"swagger": "2.0"})


@pytest.mark.parametrize(
    ("action", "data", "invalid"),
    [
        ("get", {"path": "items/{n}"}, {"path": 5}),
        ("request", {"method": "POST", "path": "items", "json": {"n": "{n}"}}, {"method": "TRACE"}),
    ],
)
def test_http_passes_core(action: str, data: dict[str, Any], invalid: dict[str, Any]) -> None:
    app = http_provider.create_app(_api([]))
    target = Target(
        action=action,
        input=data,
        invalid_input=invalid,
        connection={"base_url": "https://api.example.com"},
    )

    async def go() -> Any:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://provider") as http:
            return await run_suite(http, target, ["core"])

    report = asyncio.run(go())
    assert report.passed, [r for r in report.results if not r.passed]


# -- signed events (ADR 0119) -----------------------------------------------------

SIGNING = base64.b64encode(b"k" * 32).decode()
EVENT = {
    "id": "flow-notification-7",
    "type": "flow.notification",
    "source": "https://flow.example/notifications",
    "time": "2026-11-20T09:00:00+00:00",
    "data": {"title": "Offer 4711", "person": "P-anna"},
}
HOOK = {"config": {"base_url": "https://chat.example.com/hooks/flow"}}


def test_an_event_leaves_as_a_signed_cloudevents_envelope() -> None:
    seen: list[httpx.Request] = []
    app = http_provider.create_app(_api(seen))
    connection = {**HOOK, "secrets": {"signing_secret": "whsec_" + SIGNING}}
    answer = _call(app, "event", EVENT, connection)
    assert answer["status"] == "succeeded", answer
    (request,) = seen
    assert (request.method, str(request.url)) == ("POST", "https://chat.example.com/hooks/flow")
    assert request.headers["content-type"] == "application/cloudevents+json"
    envelope = json.loads(request.content)
    assert envelope == {"specversion": "1.0", "datacontenttype": "application/json", **EVENT}
    # The receiver checks it the Standard Webhooks way with the shared secret.
    keys = signing.SigningKeys(secrets=(b"k" * 32,))
    headers = dict(request.headers)
    assert signing.verify(headers, request.content, keys, now=time.time()) == EVENT["id"]
    with pytest.raises(signing.SignatureError):
        signing.verify(headers, request.content + b" ", keys, now=time.time())
    # The secret is in no answer.
    assert SIGNING not in json.dumps(answer)


@pytest.mark.parametrize(
    ("secrets", "data", "error_class"),
    [
        ({}, EVENT, "auth"),
        ({"signing_secret": "short"}, EVENT, "auth"),
        ({"signing_secret": SIGNING}, {**EVENT, "type": ""}, "invalid_input"),
        ({"signing_secret": SIGNING}, {**EVENT, "headers": {"x": "y"}}, "invalid_input"),
    ],
)
def test_an_event_without_a_usable_secret_or_shape_does_not_leave(
    secrets: dict[str, str], data: dict[str, Any], error_class: str
) -> None:
    seen: list[httpx.Request] = []
    app = http_provider.create_app(_api(seen))
    answer = _call(app, "event", data, {**HOOK, "secrets": secrets})
    assert answer["status"] == "failed"
    assert answer["error"]["class"] == error_class
    assert seen == []
