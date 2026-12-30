"""REST operations of the platform catalog through the link bridge (ADR
0227): the address of the entry comes from the operator or with the call,
path fields are filled as single segments, the class of the run is the one
flow-control wrote, the idempotency key goes along, a person's token never
travels in clear text and a test run never writes. Checked against a
stand-in REST server; no database."""

from __future__ import annotations

import asyncio
import copy
import datetime as dt
import json
from typing import Any

import httpx
import pytest

from papaia_flow_contract.context import TRIAL_EXECUTION_PREFIX
from papaia_flow_providers import link_bridge

ENTRY = "0b9d4c1e-5f7a-4c3b-9e2d-1a2b3c4d5e6f"
ASSIGN_INPUT: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["app", "table", "entry", "person"],
    "properties": {
        "app": {"type": "string"},
        "table": {"type": "string"},
        "entry": {"type": "string"},
        "person": {"type": ["string", "null"]},
    },
}
# What flow-control derives from a catalog entry of kind rest (ADR 0227).
APPS: dict[str, Any] = {
    "api": 1,
    "source": "urn:papaia:addon:apps-api",
    "actions": [
        {
            "name": "assign_entry",
            "version": 1,
            "title": {"de": "Eintrag zuteilen", "en": "Assign entry"},
            "via": "rest",
            "server": "apps-api",
            "method": "POST",
            "path": "/api/v1/apps/{app}/tables/{table}/entries/{entry}/assignment",
            "operation": "assign_entry",
            "run_fields": ["data_class"],
            "identity": "person",
            "audience": "papaia-apps",
            "effect": "write",
            "retry": "idempotent",
            "input_schema": ASSIGN_INPUT,
            "output_schema": {"type": "object"},
            "data_class_max": "personal",
        },
        {
            "name": "list_tasks",
            "version": 1,
            "title": {"de": "Meine Aufgaben", "en": "My tasks"},
            "via": "rest",
            "server": "apps-api",
            "method": "GET",
            "path": "/api/v1/me/tasks",
            "identity": "person",
            "audience": "papaia-apps",
            "effect": "read",
            "retry": "safe",
            "input_schema": {"type": "object", "additionalProperties": False},
            "output_schema": {"type": "object"},
            "data_class_max": "personal",
        },
    ],
}
ADDRESS = "https://apps-gateway:8080"
GIVEN = {"app": "dispatch", "table": "orders", "entry": ENTRY, "person": "p-7"}


class Rest:
    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return httpx.Response(200, json={"count": 1})


def _call(input_: Any, *, key: str = "7:assign:0", **extra: Any) -> dict[str, Any]:
    deadline = dt.datetime.now(dt.UTC) + dt.timedelta(seconds=20)
    return {
        "execution_id": extra.pop("execution_id", f"x-{key}"),
        "idempotency_key": key,
        "deadline": deadline.isoformat(),
        "input": input_,
        **extra,
    }


async def _post(
    action: str,
    call: dict[str, Any],
    rest: Rest,
    *,
    servers: dict[str, str] | None = None,
    bearer: str = "run-token",
) -> dict[str, Any]:
    async with httpx.AsyncClient(transport=httpx.MockTransport(rest)) as upstream:
        app = link_bridge.create_app(
            "apps-api",
            "0.4.0",
            APPS,
            upstream,
            servers=servers or {},
            context_mode="off",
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


def _assign(input_: Any, rest: Rest, **extra: Any) -> dict[str, Any]:
    servers = extra.pop("servers", None)
    return asyncio.run(_post("assign_entry", _call(input_, **extra), rest, servers=servers))


def test_the_operation_is_called_at_the_address_of_its_entry_with_the_path_filled() -> None:
    rest = Rest()
    answer = _assign({**GIVEN, "data_class": "personal"}, rest, address=ADDRESS)
    assert answer["status"] == "succeeded", answer
    assert answer["output"] == {"status": 200, "body": {"count": 1}}
    (request,) = rest.requests
    assert request.method == "POST"
    assert str(request.url) == (
        f"{ADDRESS}/api/v1/apps/dispatch/tables/orders/entries/{ENTRY}/assignment"
    )
    # The path fields leave the body; the class of the run is in it.
    assert json.loads(request.content) == {"person": "p-7", "data_class": "personal"}
    assert request.headers["authorization"] == "Bearer run-token"
    # Derived from run and step, the same in every attempt (ADR 0157).
    assert request.headers["idempotency-key"] == "7:assign:0"


def test_the_address_the_operator_names_comes_first() -> None:
    rest = Rest()
    servers = {"apps-api": "https://apps-gateway-tls:8443"}
    answer = _assign({**GIVEN, "data_class": "internal"}, rest, address=ADDRESS, servers=servers)
    assert answer["status"] == "succeeded", answer
    assert rest.requests[0].url.host == "apps-gateway-tls"


def test_without_an_address_nothing_is_sent() -> None:
    rest = Rest()
    answer = _assign({**GIVEN, "data_class": "internal"}, rest)
    assert answer["error"]["class"] == "permanent"
    assert "no address" in answer["error"]["message"]
    assert rest.requests == []


@pytest.mark.parametrize(
    "address",
    [
        "http://apps-gateway:8080",
        "https://user:pw@apps-gateway:8080",
        "https://apps-gateway:8080/?next=x",
        "ftp://apps-gateway",
        "not an address",
    ],
)
def test_a_person_token_never_goes_to_clear_text_or_a_strange_address(address: str) -> None:
    rest = Rest()
    answer = _assign({**GIVEN, "data_class": "internal"}, rest, address=address)
    assert answer["error"]["class"] == "permanent"
    assert rest.requests == []


def test_an_operator_address_in_clear_text_refuses_the_start() -> None:
    with pytest.raises(ValueError, match="clear text"):
        asyncio.run(
            _post(
                "assign_entry",
                _call(GIVEN),
                Rest(),
                servers={"apps-api": "http://apps-gateway:8080"},
            )
        )


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("app", "../admin"),
        ("table", "orders/../../x"),
        ("entry", "a/b"),
        ("entry", "a\\b"),
        ("entry", "1\n2"),
        ("app", ".."),
        ("app", "."),
        ("app", ""),
        ("app", 7.5),
        ("app", ["a"]),
        ("app", True),
        ("app", None),
    ],
)
def test_a_path_field_that_is_no_single_segment_sends_nothing(field: str, value: Any) -> None:
    rest = Rest()
    answer = _assign({**GIVEN, field: value, "data_class": "internal"}, rest, address=ADDRESS)
    assert answer["error"]["class"] == "invalid_input", answer
    assert field in answer["error"]["message"]
    assert rest.requests == []


@pytest.mark.parametrize(
    ("value", "segment"),
    [
        ("1?admin=true", "1%3Fadmin%3Dtrue"),
        ("1#x", "1%23x"),
        ("%2e%2e", "%252e%252e"),
        ("%2F", "%252F"),
        ("Grüße", "Gr%C3%BC%C3%9Fe"),
    ],
)
def test_a_path_field_is_sent_as_one_encoded_segment(value: str, segment: str) -> None:
    rest = Rest()
    answer = _assign({**GIVEN, "entry": value, "data_class": "internal"}, rest, address=ADDRESS)
    assert answer["status"] == "succeeded", answer
    (request,) = rest.requests
    assert request.url.host == "apps-gateway"
    assert request.url.raw_path.decode() == (
        f"/api/v1/apps/dispatch/tables/orders/entries/{segment}/assignment"
    )
    assert request.url.query == b""


def test_the_class_of_the_run_must_be_there() -> None:
    rest = Rest()
    for given in (GIVEN, {**GIVEN, "data_class": "top-secret"}):
        answer = _assign(given, rest, address=ADDRESS)
        assert answer["error"]["class"] == "permanent"
    assert rest.requests == []


def test_input_outside_the_schema_is_refused() -> None:
    rest = Rest()
    answer = _assign({**GIVEN, "admin": True, "data_class": "internal"}, rest, address=ADDRESS)
    assert answer["error"]["class"] == "invalid_input"
    assert rest.requests == []


def test_a_reading_operation_sends_its_input_as_query() -> None:
    rest = Rest()
    answer = asyncio.run(_post("list_tasks", _call({}, address=ADDRESS), rest))
    assert answer["status"] == "succeeded", answer
    assert str(rest.requests[0].url) == f"{ADDRESS}/api/v1/me/tasks"


def test_a_test_run_never_writes() -> None:
    rest = Rest()
    call = _call(
        {**GIVEN, "data_class": "internal"},
        address=ADDRESS,
        execution_id=TRIAL_EXECUTION_PREFIX + "abc",
    )
    answer = asyncio.run(_post("assign_entry", call, rest))
    assert answer["error"]["class"] == "forbidden"
    assert rest.requests == []


def test_a_declaration_with_server_and_base_url_is_invalid() -> None:
    both = copy.deepcopy(APPS)
    both["actions"][0]["base_url"] = ADDRESS
    with pytest.raises(ValueError, match="invalid declaration"):
        _start(both)


async def _start_async(declaration: dict[str, Any]) -> None:
    async with httpx.AsyncClient() as upstream:
        link_bridge.create_app(
            "apps-api", "0.4.0", declaration, upstream, servers={}, context_mode="off"
        )


def _start(declaration: dict[str, Any]) -> None:
    asyncio.run(_start_async(declaration))
