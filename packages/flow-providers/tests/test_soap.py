"""Shipped provider ``soap`` (AR-51, A10): escaped envelopes, safe answers,
faults as error classes, target only from the connection."""

from __future__ import annotations

import asyncio
import datetime as dt
import json
from typing import Any

import httpx
import pytest

from papaia_flow_providers import safe_xml, soap
from papaia_flow_sdk import ActionFailure
from papaia_flow_sdk.conformance import Target, run_suite

NS = "urn:example:stock"
CONNECTION = {"config": {"endpoint": "https://erp.example.com/ws/stock", "version": "1.1"}}


def _envelope(body: str, version: str = "1.1") -> bytes:
    env = soap.ENVELOPES[version]
    return (
        f'<?xml version="1.0"?><s:Envelope xmlns:s="{env}"><s:Body>{body}</s:Body></s:Envelope>'
    ).encode()


def _service(seen: list[httpx.Request], answer: bytes | None = None, status: int = 200) -> Any:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        content = answer or _envelope(
            f'<r:GetStockResponse xmlns:r="{NS}"><r:Quantity>7</r:Quantity>'
            f"<r:Item>a</r:Item><r:Item>b</r:Item></r:GetStockResponse>"
        )
        return httpx.Response(status, content=content, headers={"content-type": "text/xml"})

    return httpx.MockTransport(handler)


def _call(
    app: Any, data: Any, connection: dict[str, Any] | None = None, action: str = "call"
) -> dict[str, Any]:
    async def go() -> dict[str, Any]:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://p") as http:
            key = "k-" + json.dumps(data, sort_keys=True)
            r = await http.post(
                f"/v1/actions/{action}",
                json={
                    "execution_id": "e",
                    "idempotency_key": key,
                    "deadline": (dt.datetime.now(dt.UTC) + dt.timedelta(seconds=30)).isoformat(),
                    "input": data,
                    "connection": connection or CONNECTION,
                },
                headers={"Idempotency-Key": key},
            )
            return dict(r.json())

    return asyncio.run(go())


def test_call_builds_an_escaped_envelope_and_reads_the_answer() -> None:
    seen: list[httpx.Request] = []
    app = soap.create_app(_service(seen))
    answer = _call(
        app,
        {"operation": "GetStock", "namespace": NS, "params": {"sku": "<x>&</x>", "n": [1, 2]}},
    )
    assert answer["status"] == "succeeded", answer
    assert answer["output"]["result"] == {"Quantity": "7", "Item": ["a", "b"]}
    (req,) = seen
    assert str(req.url) == "https://erp.example.com/ws/stock"
    assert req.headers["soapaction"] == f'"{NS}/GetStock"'
    root = safe_xml.parse(req.content)
    call = root[0][0]
    assert safe_xml.local(call.tag) == "GetStock"
    # The value stays a value: no element was injected.
    assert safe_xml.to_value(call) == {"sku": "<x>&</x>", "n": ["1", "2"]}


def test_soap_12_uses_its_envelope_and_content_type() -> None:
    seen: list[httpx.Request] = []
    app = soap.create_app(_service(seen, _envelope("<ok/>", "1.2")))
    connection = {"config": {**CONNECTION["config"], "version": "1.2"}}
    answer = _call(app, {"operation": "Ping", "namespace": NS}, connection)
    assert answer["status"] == "succeeded", answer
    assert 'action="urn:example:stock/Ping"' in seen[0].headers["content-type"]
    assert soap.ENVELOPES["1.2"].encode() in seen[0].content


@pytest.mark.parametrize("name", ["bad name", "1x", "a<b", ""])
def test_names_must_be_xml_names(name: str) -> None:
    seen: list[httpx.Request] = []
    app = soap.create_app(_service(seen))
    answer = _call(app, {"operation": "Op", "namespace": NS, "params": {name: 1}})
    assert answer["error"]["class"] == "invalid_input"
    answer = _call(app, {"operation": name or "-", "namespace": NS})
    assert answer["error"]["class"] == "invalid_input"
    assert seen == []


@pytest.mark.parametrize("action", ['urn:x" injected', "urn:x\r\nX-Evil: 1", "urn:x\ny"])
def test_a_soap_action_that_could_break_its_header_is_refused(action: str) -> None:
    seen: list[httpx.Request] = []
    app = soap.create_app(_service(seen))
    answer = _call(app, {"operation": "Op", "namespace": NS, "soap_action": action})
    assert answer["error"]["class"] == "invalid_input"
    assert seen == []


@pytest.mark.parametrize(
    ("fault", "error_class"),
    [
        (
            "<s:Fault><faultcode>s:Client</faultcode><faultstring>bad sku</faultstring></s:Fault>",
            "invalid_input",
        ),
        (
            "<s:Fault><faultcode>s:Server</faultcode><faultstring>down</faultstring></s:Fault>",
            "permanent",
        ),
    ],
)
def test_faults_become_error_classes(fault: str, error_class: str) -> None:
    body = _envelope(fault).replace(b"<s:Fault>", b"<s:Fault>")
    app = soap.create_app(_service([], body, status=500))
    answer = _call(app, {"operation": "GetStock", "namespace": NS})
    assert answer["error"]["class"] == error_class
    assert "SOAP fault" in answer["error"]["message"]


def test_soap_12_fault_code_is_read() -> None:
    fault = (
        "<s:Fault><s:Code><s:Value>s:Sender</s:Value></s:Code>"
        "<s:Reason><s:Text>no</s:Text></s:Reason></s:Fault>"
    )
    app = soap.create_app(_service([], _envelope(fault, "1.2"), status=500))
    connection = {"config": {**CONNECTION["config"], "version": "1.2"}}
    answer = _call(app, {"operation": "X", "namespace": NS}, connection)
    assert answer["error"]["class"] == "invalid_input"


def test_answer_with_a_document_type_is_refused() -> None:
    evil = (
        b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa"><!ENTITY b "&a;&a;&a;">]><x>&b;</x>'
    )
    app = soap.create_app(_service([], evil))
    answer = _call(app, {"operation": "GetStock", "namespace": NS})
    assert answer["error"]["class"] == "permanent"
    with pytest.raises(ActionFailure, match="document type"):
        safe_xml.parse(evil)


def test_external_entity_is_refused() -> None:
    xxe = b'<?xml version="1.0"?><!DOCTYPE x SYSTEM "file:///etc/passwd"><x/>'
    with pytest.raises(ActionFailure, match="document type"):
        safe_xml.parse(xxe)


def test_too_deep_xml_is_refused() -> None:
    deep = b"<a>" * (safe_xml.MAX_DEPTH + 1) + b"</a>" * (safe_xml.MAX_DEPTH + 1)
    with pytest.raises(ActionFailure, match="deeper"):
        safe_xml.parse(deep)


def test_html_error_page_is_retryable() -> None:
    app = soap.create_app(_service([], b"<html><body>oops", status=502))
    assert _call(app, {"operation": "X", "namespace": NS})["error"]["class"] == "retryable"


def test_blocked_endpoint_is_refused() -> None:
    seen: list[httpx.Request] = []
    app = soap.create_app(_service(seen))
    answer = _call(
        app, {"operation": "X", "namespace": NS}, {"config": {"endpoint": "https://10.1.2.3/ws"}}
    )
    assert answer["error"]["class"] == "forbidden"
    assert seen == []


def test_soap_passes_core() -> None:
    app = soap.create_app(_service([]))
    target = Target(
        action="call",
        input={"operation": "GetStock", "namespace": NS, "params": {"sku": "{n}"}},
        invalid_input={"operation": 5},
        connection=CONNECTION["config"],
    )

    async def go() -> Any:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://provider") as http:
            return await run_suite(http, target, ["core"])

    report = asyncio.run(go())
    assert report.passed, [r for r in report.results if not r.passed]


# -- lookup: reading operations confirmed by the connection -----------------------

READING = {"config": {**CONNECTION["config"], "read_operations": ["GetStock"]}}


def test_lookup_calls_an_operation_the_connection_lists_as_reading() -> None:
    seen: list[httpx.Request] = []
    app = soap.create_app(_service(seen))
    answer = _call(app, {"operation": "GetStock", "namespace": NS}, READING, "lookup")
    assert answer["status"] == "succeeded", answer
    assert answer["output"]["result"]["Quantity"] == "7"
    assert len(seen) == 1


@pytest.mark.parametrize("connection", [CONNECTION, READING])
def test_lookup_refuses_an_operation_not_listed_and_sends_nothing(
    connection: dict[str, Any],
) -> None:
    seen: list[httpx.Request] = []
    app = soap.create_app(_service(seen))
    answer = _call(app, {"operation": "SetStock", "namespace": NS}, connection, "lookup")
    assert answer["status"] == "failed", answer
    assert answer["error"]["class"] == "forbidden"
    assert seen == []


def test_lookup_reads_and_may_be_repeated_call_sends() -> None:
    actions = {a["name"]: a for a in soap.MANIFEST["spec"]["actions"]}
    assert (actions["lookup"]["effect"], actions["lookup"]["retry"]) == ("read", "safe")
    assert (actions["call"]["effect"], actions["call"]["retry"]) == ("send", "at_most_once")
    assert "unknown_outcome" not in actions["lookup"]["errors"]


def test_a_broken_transport_of_a_lookup_is_retryable() -> None:
    def broken(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    app = soap.create_app(httpx.MockTransport(broken))
    answer = _call(app, {"operation": "GetStock", "namespace": NS}, READING, "lookup")
    assert answer["error"]["class"] == "retryable", answer
