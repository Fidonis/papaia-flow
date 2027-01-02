"""A REST operation of an entry that offers service identities only (ADR
0239) through the link bridge: the bridge sends the token of the run's
service account and never the secret of a connection, and the token never
travels in clear text. Checked against a stand-in REST server; no
database."""

from __future__ import annotations

import asyncio
import copy
import datetime as dt
from typing import Any

import httpx
import pytest

from papaia_flow_contract import link
from papaia_flow_providers import link_bridge
from papaia_flow_sdk import ActionFailure

SERVICE_REST: dict[str, Any] = {
    "name": "list_items",
    "version": 1,
    "title": {"de": "Einträge", "en": "Items"},
    "via": "rest",
    "server": "svc-api",
    "method": "GET",
    "path": "/api/v1/items",
    "identity": "service",
    "audience": "papaia-svc",
    "effect": "read",
    "retry": "safe",
    "input_schema": {"type": "object", "additionalProperties": False},
    "output_schema": {"type": "object"},
    "data_class_max": "personal",
}
DECLARATION: dict[str, Any] = {
    "api": 1,
    "source": "urn:papaia:addon:svc-api",
    "actions": [SERVICE_REST],
}
ADDRESS = "https://svc-gateway:8080"
SECRET = "static-connection-secret"


class Rest:
    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return httpx.Response(200, json={"count": 1})


def _call(**extra: Any) -> dict[str, Any]:
    deadline = dt.datetime.now(dt.UTC) + dt.timedelta(seconds=20)
    return {
        "execution_id": "x-1",
        "idempotency_key": "7:list:0",
        "deadline": deadline.isoformat(),
        "input": {},
        **extra,
    }


async def _post(rest: Rest, *, bearer: str, **extra: Any) -> dict[str, Any]:
    async with httpx.AsyncClient(transport=httpx.MockTransport(rest)) as upstream:
        app = link_bridge.create_app(
            "svc-api",
            "0.4.0",
            DECLARATION,
            upstream,
            servers={},
            context_mode="off",
            platform=upstream,
        )
        headers = {"Idempotency-Key": "7:list:0"}
        if bearer:
            headers["Authorization"] = "Bearer " + bearer
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://bridge"
        ) as http:
            answer = await http.post("/v1/actions/list_items", json=_call(**extra), headers=headers)
    body: dict[str, Any] = answer.json()
    return body


def test_the_token_of_the_run_is_sent_and_never_the_secret() -> None:
    rest = Rest()
    connection = {"secrets": {"api_key": SECRET}}
    answer = asyncio.run(_post(rest, bearer="run-token", address=ADDRESS, connection=connection))
    assert answer["status"] == "succeeded", answer
    (request,) = rest.requests
    assert request.headers["authorization"] == "Bearer run-token"
    assert SECRET not in str(request.headers)


def test_without_a_token_the_secret_is_no_fallback() -> None:
    rest = Rest()
    connection = {"secrets": {"api_key": SECRET}}
    answer = asyncio.run(_post(rest, bearer="", address=ADDRESS, connection=connection))
    assert answer["error"]["class"] == "auth"
    assert rest.requests == []


@pytest.mark.parametrize("address", ["http://svc-gateway:8080", "http://10.0.0.5:8080"])
def test_the_token_of_a_service_account_never_goes_to_clear_text(address: str) -> None:
    rest = Rest()
    answer = asyncio.run(_post(rest, bearer="run-token", address=address))
    assert answer["error"]["class"] == "permanent"
    assert "clear text" in answer["error"]["message"]
    assert rest.requests == []


def test_an_address_of_the_operator_in_clear_text_refuses_the_start() -> None:
    async def start() -> None:
        async with httpx.AsyncClient() as upstream:
            link_bridge.create_app(
                "svc-api",
                "0.4.0",
                DECLARATION,
                upstream,
                servers={"svc-api": "http://svc-gateway:8080"},
                context_mode="off",
            )

    with pytest.raises(ValueError, match="clear text"):
        asyncio.run(start())


def test_a_service_action_without_an_audience_keeps_the_secret_of_the_connection() -> None:
    bearer = link_bridge._bearer  # noqa: SLF001
    held = {"connection": {"secrets": {"api_key": SECRET}}}
    plain = {k: v for k, v in SERVICE_REST.items() if k != "audience"}
    assert bearer(plain, held) == SECRET
    tool = {**plain, "via": "tools", "tool": "list_items"}
    assert bearer(tool, held) == SECRET
    # A token that arrives anyway is not used for it.
    assert bearer(tool, {"bearer": "x", **held}) == SECRET
    with pytest.raises(ActionFailure):
        bearer(tool, {"bearer": "x"})


def test_a_person_action_and_a_service_action_with_an_audience_carry_the_token() -> None:
    assert link.carries_run_token({**SERVICE_REST, "identity": "person"})
    assert link.carries_run_token(SERVICE_REST)
    assert not link.carries_run_token({k: v for k, v in SERVICE_REST.items() if k != "audience"})


def test_the_registration_of_such_an_action_asks_for_no_secret() -> None:
    manifest = link.manifest_of("svc-api", "0.4.0", DECLARATION)
    assert "connection" not in manifest["spec"]
    plain = copy.deepcopy(DECLARATION)
    del plain["actions"][0]["audience"]
    assert link.manifest_of("svc-api", "0.4.0", plain)["spec"]["connection"]["secrets"] == [
        "api_key"
    ]


def test_the_schema_admits_an_audience_of_a_service_action_only_for_a_catalog_rest_action() -> None:
    assert link.declaration_errors(DECLARATION) == []
    tool = copy.deepcopy(DECLARATION)
    tool["actions"][0] |= {"via": "tools", "tool": "list_items"}
    for key in ("method", "path"):
        del tool["actions"][0][key]
    assert link.declaration_errors(tool)
    secret = copy.deepcopy(DECLARATION)
    secret["actions"][0]["secret"] = "api_key"
    assert link.declaration_errors(secret)
    own_address = copy.deepcopy(DECLARATION)
    del own_address["actions"][0]["server"]
    own_address["actions"][0]["base_url"] = ADDRESS
    assert link.declaration_errors(own_address)
