"""The link bridge checks an https address inside the installation against
the CA of the platform and nothing else (ADR 0198, Fidonis/papaia-flow#71).

An address inside is one whose host is a single service name, as the
platform PKI issues them (the TLS bridge of the search server,
``https://qdrant-mcp-tls:8443/mcp``). Without the platform CA such an address
gets no call: nothing is sent, the person's token least of all. A
certificate the platform CA did not sign for that name ends the step with a
TLS error of its own, not with a retry. Checked with stand-in transports; the
handshake itself is tested with the settings of the host process in
``packages/flow-services/tests/test_link_platform_ca_tls.py``."""

from __future__ import annotations

import asyncio
import copy
import datetime as dt
import ssl
from typing import Any

import httpx
import pytest
from link_support import CRM, CrmTools

from papaia_flow_providers import link_bridge

INSIDE_SERVER = {"crm-tools": "https://crm-tools:8443/mcp"}
ANSWER = {"customers": [{"id": "c-1"}]}


def _call(input_: Any, key: str = "k-1") -> dict[str, Any]:
    deadline = dt.datetime.now(dt.UTC) + dt.timedelta(seconds=20)
    return {
        "execution_id": f"x-{key}",
        "idempotency_key": key,
        "deadline": deadline.isoformat(),
        "input": input_,
    }


def _person_tools() -> dict[str, Any]:
    """The CRM with its tool action acting as the person."""
    declaration = copy.deepcopy(CRM)
    declaration["actions"][0].update(identity="person", audience="crm-standin")
    return declaration


def _rest_at(base_url: str) -> dict[str, Any]:
    declaration = copy.deepcopy(CRM)
    declaration["actions"][1]["base_url"] = base_url
    return declaration


class Seen:
    """A stand-in transport that records what reached it."""

    def __init__(self, fail: BaseException | None = None) -> None:
        self.requests: list[httpx.Request] = []
        self.fail = fail

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if self.fail is not None:
            raise self.fail
        self.requests.append(request)
        return httpx.Response(200, json=ANSWER)


def _untrusted() -> httpx.ConnectError:
    """What the client raises when the handshake fails the certificate check."""
    cause = ssl.SSLCertVerificationError(1, "certificate verify failed: unable to get issuer")
    try:
        raise httpx.ConnectError("handshake") from cause
    except httpx.ConnectError as exc:
        return exc


async def _post(  # noqa: PLR0913 - the parts of one call
    action: str,
    call: dict[str, Any],
    declaration: dict[str, Any],
    *,
    public: httpx.AsyncBaseTransport,
    platform: httpx.AsyncBaseTransport | None,
    servers: dict[str, str] | None = None,
    bearer: str = "run-token",
) -> dict[str, Any]:
    async with (
        httpx.AsyncClient(transport=public) as upstream,
        httpx.AsyncClient(transport=platform or httpx.MockTransport(_never)) as inside,
    ):
        app = link_bridge.create_app(
            "crm-standin",
            "1.2.0",
            declaration,
            upstream,
            servers=servers or {"crm-tools": "http://crm-tools/mcp"},
            platform=inside if platform is not None else None,
            context_mode="off",
        )
        headers = {"Idempotency-Key": call["idempotency_key"], "Authorization": "Bearer " + bearer}
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://bridge"
        ) as http:
            answer = await http.post(f"/v1/actions/{action}", json=call, headers=headers)
    body: dict[str, Any] = answer.json()
    return body


def _never(request: httpx.Request) -> httpx.Response:
    raise AssertionError(f"nothing may be sent to {request.url}")


@pytest.mark.parametrize(
    ("url", "inside"),
    [
        ("https://qdrant-mcp-tls:8443/mcp", True),
        ("https://crm-standin:8443", True),
        ("HTTPS://Qdrant-Mcp-Tls:8443/mcp", True),
        ("http://qdrant-mcp:8000/mcp", False),  # clear text: no certificate to check
        ("https://crm.example.com", False),  # a dotted name keeps the public trust store
        ("https://10.231.60.10:8443", False),  # an address is no service name
        ("https://134744072", False),
        ("https://1abc:8443", False),
        ("https://:8443", False),
        ("not a url", False),
    ],
)
def test_an_address_inside_is_https_to_one_service_name(url: str, inside: bool) -> None:
    assert link_bridge.inside(url) is inside


def test_a_rest_action_inside_goes_through_the_client_of_the_platform_ca() -> None:
    public, platform = Seen(), Seen()
    answer = asyncio.run(
        _post(
            "find_customer",
            _call({"q": "Muster"}),
            _rest_at("https://crm-standin:8443"),
            public=httpx.MockTransport(public),
            platform=httpx.MockTransport(platform),
        )
    )
    assert answer["status"] == "succeeded", answer
    assert public.requests == []
    (request,) = platform.requests
    assert str(request.url) == "https://crm-standin:8443/api/customers?q=Muster"
    assert request.headers["authorization"] == "Bearer run-token"


def test_an_address_outside_keeps_the_public_trust_store() -> None:
    public, platform = Seen(), Seen()
    answer = asyncio.run(
        _post(
            "find_customer",
            _call({"q": "Muster"}),
            _rest_at("https://crm.example.com"),
            public=httpx.MockTransport(public),
            platform=httpx.MockTransport(platform),
        )
    )
    assert answer["status"] == "succeeded", answer
    assert platform.requests == []
    assert len(public.requests) == 1


def test_without_the_platform_ca_a_rest_action_inside_sends_nothing() -> None:
    answer = asyncio.run(
        _post(
            "find_customer",
            _call({"q": "Muster"}),
            _rest_at("https://crm-standin:8443"),
            public=httpx.MockTransport(_never),
            platform=None,
        )
    )
    error = answer["error"]
    assert error["class"] == "permanent"
    assert error["message"].startswith("tls:")
    assert "crm-standin" in error["message"]
    assert "FLOW_LINK_PLATFORM_CA" in error["message"]
    assert "run-token" not in str(answer)


def test_without_the_platform_ca_a_tool_server_inside_gets_no_call() -> None:
    answer = asyncio.run(
        _post(
            "add_note",
            _call({"customer": "c-1", "text": "Note"}),
            _person_tools(),
            public=httpx.MockTransport(_never),
            platform=None,
            servers=INSIDE_SERVER,
        )
    )
    assert answer["error"]["class"] == "permanent"
    assert answer["error"]["message"].startswith("tls:")
    assert "crm-tools" in answer["error"]["message"]


def test_a_tool_server_inside_is_called_through_the_client_of_the_platform_ca() -> None:
    tools = CrmTools()
    answer = asyncio.run(
        _post(
            "add_note",
            _call({"customer": "c-1", "text": "Note"}),
            _person_tools(),
            public=httpx.MockTransport(_never),
            platform=httpx.ASGITransport(app=tools.app()),
            servers=INSIDE_SERVER,
        )
    )
    assert answer["status"] == "succeeded", answer
    assert tools.calls == [{"name": "add_note", "arguments": {"customer": "c-1", "text": "Note"}}]
    assert tools.bearers == ["Bearer run-token"]


def test_a_certificate_the_platform_ca_did_not_sign_is_a_tls_error_not_a_retry() -> None:
    answer = asyncio.run(
        _post(
            "find_customer",
            _call({"q": "x"}),
            _rest_at("https://crm-standin:8443"),
            public=httpx.MockTransport(_never),
            platform=httpx.MockTransport(Seen(fail=_untrusted())),
        )
    )
    assert answer["error"]["class"] == "permanent"
    assert answer["error"]["message"].startswith("tls:")
    assert "crm-standin" in answer["error"]["message"]


def test_a_tool_server_with_a_foreign_certificate_is_a_tls_error_not_a_retry() -> None:
    answer = asyncio.run(
        _post(
            "add_note",
            _call({"customer": "c-1", "text": "Note"}),
            _person_tools(),
            public=httpx.MockTransport(_never),
            platform=httpx.MockTransport(Seen(fail=_untrusted())),
            servers=INSIDE_SERVER,
        )
    )
    assert answer["error"]["class"] == "permanent"
    assert answer["error"]["message"].startswith("tls:")


def test_a_lost_connection_inside_stays_retryable() -> None:
    lost = Seen(fail=httpx.ConnectError("connection refused"))
    answer = asyncio.run(
        _post(
            "find_customer",
            _call({"q": "x"}),
            _rest_at("https://crm-standin:8443"),
            public=httpx.MockTransport(_never),
            platform=httpx.MockTransport(lost),
        )
    )
    assert answer["error"]["class"] == "retryable"
