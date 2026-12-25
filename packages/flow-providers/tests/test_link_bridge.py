"""The link bridge executes the declared actions of an add-on (ADR 0115):
through its tool server or by exactly the declared REST call. Checked
against a stand-in tool server and a stand-in REST server; no database."""

from __future__ import annotations

import asyncio
import copy
import datetime as dt
from typing import Any

import httpx
import pytest
from link_support import CRM, CrmTools

from papaia_flow_providers import link_bridge

SERVERS = {"crm-tools": "http://crm-tools/mcp"}


async def _redeem(reference: str) -> dict[str, str]:
    assert reference == "ref-1"
    return {"api_key": "service-key-of-the-crm"}


def _call(input_: Any, key: str = "k-1", **extra: Any) -> dict[str, Any]:
    deadline = dt.datetime.now(dt.UTC) + dt.timedelta(seconds=20)
    return {
        "execution_id": f"x-{key}",
        "idempotency_key": key,
        "deadline": deadline.isoformat(),
        "input": input_,
        **extra,
    }


class Rest:
    """Stand-in REST server of the CRM."""

    def __init__(self, status: int = 200) -> None:
        self.requests: list[httpx.Request] = []
        self.status = status

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.host != "crm-standin":
            return httpx.Response(599)
        return httpx.Response(self.status, json={"customers": [{"id": "c-1"}]})


async def _post(  # noqa: PLR0913 - the parts of one call
    action: str,
    call: dict[str, Any],
    *,
    tools: CrmTools | None = None,
    rest: Rest | None = None,
    declaration: dict[str, Any] = CRM,
    bearer: str = "",
) -> dict[str, Any]:
    tools = tools or CrmTools()

    def route(request: httpx.Request) -> httpx.Response:
        assert rest is not None, "no REST call expected"
        return rest(request)

    mounts = {
        "http://crm-tools": httpx.ASGITransport(app=tools.app()),
        "all://": httpx.MockTransport(route),
    }
    async with httpx.AsyncClient(mounts=mounts) as upstream:
        app = link_bridge.create_app(
            "crm-standin",
            "1.2.0",
            declaration,
            upstream,
            servers=SERVERS,
            redeem=_redeem,
            context_mode="off",
            # crm-standin is a service inside the installation (ADR 0198).
            platform=upstream,
        )
        headers = {"Idempotency-Key": call["idempotency_key"]}
        if bearer:
            headers["Authorization"] = "Bearer " + bearer
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://bridge"
        ) as http:
            answer = await http.post(f"/v1/actions/{action}", json=call, headers=headers)
    body: dict[str, Any] = answer.json()
    return body


NOTE = {"customer": "c-1", "text": "Document 12 was added"}
CONNECTION: dict[str, Any] = {"connection": {"name": "crm", "secret_ref": "ref-1"}}


def test_a_tool_action_calls_the_tool_with_the_key_of_the_connection() -> None:
    tools = CrmTools()
    answer = asyncio.run(_post("add_note", _call(NOTE, **CONNECTION), tools=tools))
    assert answer["status"] == "succeeded", answer
    assert answer["output"]["structured"] == {"id": 7}
    assert tools.calls == [{"name": "add_note", "arguments": NOTE}]
    assert tools.bearers == ["Bearer service-key-of-the-crm"]
    # The key is no part of any answer.
    assert "service-key" not in str(answer)


def test_a_service_action_without_its_key_calls_nothing() -> None:
    tools = CrmTools()
    answer = asyncio.run(_post("add_note", _call(NOTE), tools=tools, bearer="run-token"))
    assert answer["error"]["class"] == "auth"
    assert tools.calls == []


def test_input_outside_the_declared_schema_calls_nothing() -> None:
    tools = CrmTools()
    call = _call({"customer": "c-1", "text": "x", "admin": True}, **CONNECTION)
    answer = asyncio.run(_post("add_note", call, tools=tools))
    assert answer["error"]["class"] == "invalid_input"
    assert tools.calls == []


def test_a_tool_the_server_no_longer_offers_is_refused() -> None:
    tools = CrmTools()
    tools.tools = [t for t in tools.tools if t["name"] != "add_note"]
    answer = asyncio.run(_post("add_note", _call(NOTE, **CONNECTION), tools=tools))
    assert answer["error"]["class"] == "forbidden"
    assert tools.calls == []


def test_only_declared_actions_exist() -> None:
    tools = CrmTools()
    answer = asyncio.run(_post("delete_customer", _call({}, **CONNECTION), tools=tools))
    assert answer["error"]["class"] == "not_found"
    assert tools.calls == []


def test_a_rest_action_calls_exactly_the_declared_address_as_the_person() -> None:
    rest = Rest()
    answer = asyncio.run(
        _post("find_customer", _call({"q": "Muster"}), rest=rest, bearer="run-token")
    )
    assert answer["status"] == "succeeded", answer
    assert answer["output"] == {"status": 200, "body": {"customers": [{"id": "c-1"}]}}
    (request,) = rest.requests
    assert (request.method, str(request.url)) == (
        "GET",
        "https://crm-standin:8443/api/customers?q=Muster",
    )
    assert request.headers["authorization"] == "Bearer run-token"
    assert "run-token" not in str(answer)


def test_a_person_action_without_a_run_token_calls_nothing() -> None:
    rest = Rest()
    answer = asyncio.run(_post("find_customer", _call({"q": "x"}), rest=rest))
    assert answer["error"]["class"] == "auth"
    assert rest.requests == []


def test_input_cannot_move_a_rest_call_elsewhere() -> None:
    rest = Rest()
    call = _call({"q": {"nested": "http://other/"}})
    answer = asyncio.run(_post("find_customer", call, rest=rest, bearer="run-token"))
    assert answer["error"]["class"] == "invalid_input"
    assert rest.requests == []


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (401, "auth"),
        (403, "forbidden"),
        (404, "not_found"),
        (429, "rate_limited"),
        (302, "permanent"),
    ],
)
def test_rest_answers_map_to_error_classes(status: int, expected: str) -> None:
    rest = Rest(status)
    answer = asyncio.run(_post("find_customer", _call({"q": "x"}), rest=rest, bearer="run-token"))
    assert answer["error"]["class"] == expected
    assert len(rest.requests) == 1  # a redirect is never followed


def test_a_lost_answer_of_a_writing_rest_action_is_an_unknown_outcome() -> None:
    declaration = copy.deepcopy(CRM)
    declaration["actions"][1].update(method="POST", effect="write", retry="at_most_once")
    rest = Rest(503)
    answer = asyncio.run(
        _post(
            "find_customer",
            _call({"q": "x"}),
            rest=rest,
            declaration=declaration,
            bearer="run-token",
        )
    )
    assert answer["error"]["class"] == "unknown_outcome"
    (request,) = rest.requests
    assert request.method == "POST"
    assert request.headers["idempotency-key"] == "k-1"
    assert request.read() == b'{"q":"x"}'
    # The same reading call may be repeated.
    assert (
        asyncio.run(_post("find_customer", _call({"q": "x"}), rest=Rest(503), bearer="run-token"))[
            "error"
        ]["class"]
        == "retryable"
    )


def test_the_bridge_serves_the_registration_derived_from_the_declaration() -> None:
    async def body() -> dict[str, Any]:
        async with httpx.AsyncClient() as upstream:
            app = link_bridge.create_app(
                "crm-standin", "1.2.0", CRM, upstream, servers=SERVERS, context_mode="off"
            )
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://bridge"
            ) as http:
                manifest: dict[str, Any] = (await http.get("/v1/manifest")).json()
                return manifest

    manifest = asyncio.run(body())
    assert manifest["metadata"]["name"] == "crm_standin"
    assert [a["name"] for a in manifest["spec"]["actions"]] == ["add_note", "find_customer"]


def test_an_unknown_tool_server_refuses_the_start() -> None:
    async def body() -> None:
        async with httpx.AsyncClient() as upstream:
            link_bridge.create_app("crm-standin", "1.2.0", CRM, upstream, servers={})

    with pytest.raises(ValueError, match="crm-tools"):
        asyncio.run(body())


class Endless(httpx.AsyncByteStream):
    """An answer far beyond the limit (32 MiB, so that a reader without a
    limit fails instead of filling the memory); counts what was taken."""

    def __init__(self) -> None:
        self.taken = 0

    async def __aiter__(self) -> Any:
        while self.taken < 32 * 1024 * 1024:
            self.taken += 64 * 1024
            yield b"x" * (64 * 1024)


def test_an_answer_is_read_up_to_the_limit_and_no_further() -> None:
    """Review finding 9: the answer was taken whole before its size was
    looked at."""
    stream = Endless()

    class Flood(Rest):
        def __call__(self, request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            return httpx.Response(200, stream=stream)

    answer = asyncio.run(
        _post("find_customer", _call({"q": "x"}), rest=Flood(), bearer="run-token")
    )
    assert answer["error"]["class"] == "permanent", answer
    assert stream.taken <= link_bridge.ANSWER_MAX_BYTES + 64 * 1024
    # An answer that says how large it is, is not read at all.
    stream = Endless()

    class Announced(Rest):
        def __call__(self, request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200, stream=stream, headers={"content-length": str(50 * 1024 * 1024)}
            )

    answer = asyncio.run(
        _post("find_customer", _call({"q": "x"}), rest=Announced(), bearer="run-token")
    )
    assert answer["error"]["class"] == "permanent", answer
    assert stream.taken == 0


def _start(declaration: dict[str, Any], servers: dict[str, str] = SERVERS) -> None:
    async def body() -> None:
        async with httpx.AsyncClient() as upstream:
            link_bridge.create_app(
                "crm-standin", "1.2.0", declaration, upstream, servers=servers, context_mode="off"
            )

    asyncio.run(body())


def test_no_token_of_a_person_travels_in_clear_text(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review finding 9: an address ``http://`` is refused for an action with
    the person's identity, and for every action under the profile kritis."""
    monkeypatch.delenv("FLOW_SECURITY_PROFILE", raising=False)
    clear = copy.deepcopy(CRM)
    clear["actions"][1]["base_url"] = "http://crm-standin:8080"
    with pytest.raises(ValueError, match="clear text"):
        _start(clear)
    service = copy.deepcopy(clear)
    service["actions"][1].update(identity="service")
    del service["actions"][1]["audience"]
    _start(service)
    # A tool server is reached the same way.
    person_tool = copy.deepcopy(CRM)
    person_tool["actions"][0].update(identity="person", audience="crm-standin")
    with pytest.raises(ValueError, match="clear text"):
        _start(person_tool)
    _start(person_tool, {"crm-tools": "https://crm-tools/mcp"})
    monkeypatch.setenv("FLOW_SECURITY_PROFILE", "kritis")
    with pytest.raises(ValueError, match="clear text"):
        _start(service)
    with pytest.raises(ValueError, match="clear text"):
        _start(CRM)  # the tool server of the service action
    _start(CRM, {"crm-tools": "https://crm-tools/mcp"})
