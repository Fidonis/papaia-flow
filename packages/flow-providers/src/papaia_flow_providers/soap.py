"""Shipped provider ``soap``: operations of a SOAP service through an approved
connection (AR-51; A10 "Altsystem ohne API").

The connection names the endpoint (``endpoint``, same rules as ``http``:
SE-33), the SOAP version and the sign-in. The step names the operation, its
namespace and the parameters as a JSON object. The provider builds the
envelope itself and escapes every value: a step never writes raw XML, so a
value from an event cannot add elements to the request.

The answer is read with :mod:`safe_xml` (no document type, no entities,
size and depth limits) and returned as plain JSON. A SOAP fault becomes an
AR-57 error: ``Client``/``Sender`` is ``invalid_input``, anything else
``permanent``; the fault code and text go into the message.

Two actions:

* ``call`` (``send``, ``at_most_once``): a SOAP operation may change the
  remote system and the protocol has no idempotency key;
* ``lookup`` (``read``, ``safe``): only an operation the connection lists in
  ``read_operations``. SOAP cannot enforce that an operation only reads; the
  list is part of the connection, so the second person who approves the
  connection confirms it (four eyes), and the provider refuses any other
  operation with ``forbidden``. The definition names the operation as fixed
  text (FLOW-SOAP-OPERATION-DYNAMIC), so the reviewers of a release see it.
"""

from __future__ import annotations

import os
import re
import xml.etree.ElementTree as ET  # noqa: S405 - only for building, parsing via safe_xml
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
import uvicorn
from starlette.applications import Starlette

from papaia_flow_providers import outbound, safe_xml
from papaia_flow_providers.form_texts import with_texts
from papaia_flow_sdk import ActionFailure, provider_app
from papaia_flow_sdk.serving import KEEP_ALIVE_SECONDS

ENVELOPES = {
    "1.1": "http://schemas.xmlsoap.org/soap/envelope/",
    "1.2": "http://www.w3.org/2003/05/soap-envelope",
}
_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]{0,127}$")
MAX_PARAM_DEPTH = 16

MANIFEST: dict[str, Any] = {
    "apiVersion": "provider.flow.papaia/v1alpha",
    "kind": "Provider",
    "metadata": {
        "name": "soap",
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
                "required": ["endpoint"],
                "properties": {
                    "endpoint": {"type": "string"},
                    "version": {"enum": ["1.1", "1.2"]},
                    "auth": {"enum": ["none", "bearer", "basic", "header"]},
                    "header_name": {"type": "string"},
                    # Operations that only read, confirmed by the approval of
                    # the connection: the only ones ``lookup`` calls.
                    "read_operations": {
                        "type": "array",
                        "items": {"type": "string", "pattern": "^[A-Za-z_][A-Za-z0-9_.-]{0,127}$"},
                        "uniqueItems": True,
                    },
                },
            },
            # The credentials of ``auth`` (outbound.credentials, ADR 0053).
            "secrets": ["token", "username", "password", "api_key"],
        },
        "actions": [
            {
                "name": "call",
                "version": 1,
                "title": {"en": "Call a SOAP operation", "de": "SOAP-Operation aufrufen"},
                "effect": "send",
                "retry": "at_most_once",
                "timeout": "60s",
                "input_schema": {
                    "type": "object",
                    "required": ["operation", "namespace"],
                    "properties": {
                        "operation": {"type": "string"},
                        "namespace": {"type": "string"},
                        "soap_action": {"type": "string"},
                        "params": {"type": "object"},
                    },
                },
                "output_schema": {
                    "type": "object",
                    "properties": {"operation": {"type": "string"}, "result": {}},
                },
                "errors": [
                    "invalid_input",
                    "auth",
                    "forbidden",
                    "not_found",
                    "rate_limited",
                    "retryable",
                    "permanent",
                    "unknown_outcome",
                ],
            },
            {
                "name": "lookup",
                "version": 1,
                "title": {
                    "en": "Look up with a SOAP operation",
                    "de": "Mit SOAP-Operation nachschlagen",
                },
                "effect": "read",
                "retry": "safe",
                "timeout": "60s",
                "input_schema": {
                    "type": "object",
                    "required": ["operation", "namespace"],
                    "properties": {
                        "operation": {"type": "string"},
                        "namespace": {"type": "string"},
                        "soap_action": {"type": "string"},
                        "params": {"type": "object"},
                    },
                },
                "output_schema": {
                    "type": "object",
                    "properties": {"operation": {"type": "string"}, "result": {}},
                },
                "errors": [
                    "invalid_input",
                    "auth",
                    "forbidden",
                    "not_found",
                    "rate_limited",
                    "retryable",
                    "permanent",
                ],
            },
        ],
    },
}
MANIFEST = with_texts(MANIFEST)


def _append(parent: ET.Element, namespace: str, name: str, value: Any, depth: int) -> None:
    if not _NAME.match(name):
        raise ActionFailure("invalid_input", f"parameter name {name!r} is not an XML name")
    if depth > MAX_PARAM_DEPTH:
        raise ActionFailure("invalid_input", "parameters nested too deep")
    if isinstance(value, list):
        for item in value:
            _append(parent, namespace, name, item, depth + 1)
        return
    element = ET.SubElement(parent, f"{{{namespace}}}{name}")
    if isinstance(value, dict):
        for key, inner in value.items():
            _append(element, namespace, str(key), inner, depth + 1)
    elif isinstance(value, bool):
        element.text = "true" if value else "false"
    elif value is None:
        element.set("{http://www.w3.org/2001/XMLSchema-instance}nil", "true")
    else:
        element.text = str(value)


def envelope(version: str, namespace: str, operation: str, params: dict[str, Any]) -> bytes:
    """The request envelope; every value is escaped by the XML writer."""
    soap_ns = ENVELOPES[version]
    root = ET.Element(f"{{{soap_ns}}}Envelope")
    body = ET.SubElement(root, f"{{{soap_ns}}}Body")
    if not _NAME.match(operation):
        raise ActionFailure("invalid_input", "operation is not an XML name")
    call = ET.SubElement(body, f"{{{namespace}}}{operation}")
    for key, value in params.items():
        _append(call, namespace, str(key), value, 1)
    data: bytes = ET.tostring(root, encoding="utf-8", xml_declaration=True)
    return data


def _fault(body: ET.Element) -> tuple[str, str] | None:
    for child in body:
        if safe_xml.local(child.tag) != "Fault":
            continue
        value = safe_xml.to_value(child)
        if not isinstance(value, dict):
            return "Server", str(value)
        code = value.get("faultcode") or value.get("Code", {})
        if isinstance(code, dict):
            code = code.get("Value", "")
        text = value.get("faultstring") or value.get("Reason", {})
        if isinstance(text, dict):
            text = text.get("Text", "")
        return str(code).rsplit(":", 1)[-1], str(text)
    return None


def _request(data: Any, connection: dict[str, Any]) -> tuple[str, dict[str, str], bytes, Any]:
    """URL, headers, envelope and auth of a call; nothing is sent here."""
    if not isinstance(data, dict):
        raise ActionFailure("invalid_input", "input must be an object")
    operation, namespace = data.get("operation"), data.get("namespace")
    if not isinstance(operation, str) or not isinstance(namespace, str) or not namespace:
        raise ActionFailure("invalid_input", "operation and namespace are required")
    params = data.get("params", {})
    if not isinstance(params, dict):
        raise ActionFailure("invalid_input", "params must be an object")
    config = connection.get("config") or {}
    parts = outbound.check_base_url(config.get("endpoint"))
    version = str(config.get("version", "1.1"))
    if version not in ENVELOPES:
        raise ActionFailure("invalid_input", "version is 1.1 or 1.2")
    request = envelope(version, namespace, operation, params)
    auth_headers, auth = outbound.credentials(connection)
    soap_action = str(data.get("soap_action", f"{namespace.rstrip('/')}/{operation}"))
    if "\n" in soap_action or "\r" in soap_action or '"' in soap_action:
        raise ActionFailure("invalid_input", "soap_action is a plain URI")
    if version == "1.1":
        headers = {"Content-Type": "text/xml; charset=utf-8", "SOAPAction": f'"{soap_action}"'}
    else:
        headers = {"Content-Type": f'application/soap+xml; charset=utf-8; action="{soap_action}"'}
    headers.update(auth_headers)
    return f"{parts.scheme}://{parts.netloc}{parts.path or '/'}", headers, request, auth


def _result(status: int, raw: bytes) -> Any:
    """The result of a SOAP answer, or the AR-57 error it stands for."""
    if 300 <= status < 400:  # noqa: PLR2004
        raise ActionFailure("permanent", "redirects are not followed")
    failure = outbound.status_class(status)
    if status != 500 and failure is not None:  # noqa: PLR2004 - 500 carries faults
        raise ActionFailure(failure, f"the service answered {status}")
    try:
        root = safe_xml.parse(raw)
    except ActionFailure as exc:
        # The service's answer, not the step's input, is broken.
        error = "retryable" if status >= 500 else "permanent"  # noqa: PLR2004
        raise ActionFailure(error, "the answer is no readable XML") from exc
    body = next((c for c in root if safe_xml.local(c.tag) == "Body"), None)
    if safe_xml.local(root.tag) != "Envelope" or body is None:
        raise ActionFailure("permanent", "the answer is no SOAP envelope")
    fault = _fault(body)
    if fault is not None:
        code, text = fault
        error = "invalid_input" if code in ("Client", "Sender") else "permanent"
        raise ActionFailure(error, f"SOAP fault {code}: {text}"[:512])
    if status >= 400:  # noqa: PLR2004
        raise ActionFailure("retryable", f"the service answered {status}")
    children = list(body)
    return safe_xml.to_value(children[0]) if children else None


def _read_operation(data: Any, connection: dict[str, Any]) -> None:
    """``forbidden`` unless the connection lists the operation as reading."""
    listed = (connection.get("config") or {}).get("read_operations") or []
    operation = data.get("operation") if isinstance(data, dict) else None
    if not isinstance(listed, list) or operation not in listed:
        raise ActionFailure(
            "forbidden", "lookup calls only an operation the connection lists in read_operations"
        )


class SoapProvider:
    def __init__(self, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.transport = transport

    async def lookup(self, data: Any, call: dict[str, Any]) -> dict[str, Any]:
        _read_operation(data, call.get("connection") or {})
        return await self.call(data, call, reading=True)

    async def call(
        self, data: Any, call: dict[str, Any], *, reading: bool = False
    ) -> dict[str, Any]:
        url, headers, request, auth = _request(data, call.get("connection") or {})
        async with outbound.client(timeout_s=60.0, transport=self.transport) as http:
            try:
                response = await http.send(
                    http.build_request("POST", url, headers=headers, content=request),
                    auth=auth or httpx.USE_CLIENT_DEFAULT,
                    stream=True,
                )
            except httpx.ConnectError as exc:
                raise ActionFailure("retryable", "connection failed") from exc
            except httpx.HTTPError as exc:
                # A reading operation may be repeated; a call may have acted.
                error = "retryable" if reading else "unknown_outcome"
                raise ActionFailure(error, type(exc).__name__) from exc
            try:
                raw = await outbound.read_limited(response)
            finally:
                await response.aclose()
        return {"operation": data["operation"], "result": _result(response.status_code, raw)}


def create_app(
    transport: httpx.AsyncBaseTransport | None = None,
    redeem: Callable[[str], Awaitable[dict[str, str]]] | None = None,
) -> Starlette:
    """``redeem``: the way to flow-ingress for the secrets of a call (ADR 0053)."""
    provider = SoapProvider(transport)

    async def call(data: Any, info: dict[str, Any]) -> Any:
        return await provider.call(data, info)

    async def lookup(data: Any, info: dict[str, Any]) -> Any:
        return await provider.lookup(data, info)

    async def check(connection: dict[str, Any]) -> None:
        outbound.check_base_url((connection.get("config") or {}).get("endpoint"))
        outbound.credentials(connection)

    return provider_app(
        MANIFEST, actions={"call": call, "lookup": lookup}, check=check, redeem=redeem
    )


def main() -> None:  # pragma: no cover - process entry point
    port = int(os.environ.get("FLOW_SOAP_PORT", "8080"))
    uvicorn.run(
        create_app(),
        host="127.0.0.1",
        port=port,
        log_level="warning",
        timeout_keep_alive=KEEP_ALIVE_SECONDS,
    )


if __name__ == "__main__":  # pragma: no cover
    main()
