"""Who may decide an approval: the server-side ``azp`` list (FLO-30-A6, FL-16).

A decision is accepted from a decision client of the bundle
(``decision_clients`` of the manifest, ``FLOW_DECISION_CLIENTS`` of flow-api)
or from a module client the relay contract names for the route; any other
client is refused before any store is asked, whatever scope its token
carries. The MCP surfaces never decide: a token with the decision scope is
refused there before a tool is listed (KE-28). These tests need no database:
a store that is touched fails the test.
"""

from __future__ import annotations

import asyncio
from typing import Any, cast

import httpx
import pytest
from api_support import auth, verifier

from papaia_flow_services import api_service, decision_clients, names, relay_routes
from papaia_flow_services.api import DECISION_OPS, OPS_BY_NAME, PREFIX, FlowApi

DECIDE = "openid aud-flow flow:approval.decide"
PATHS = {
    "decide_approval": "/approvals/7/decision",
    "decide_task": "/tasks/7/decision",
    "submit_task_form": "/tasks/7/form",
}
BODY = {"outcome": "approved", "parameter_hash": "sha256:" + "0" * 64}


class Untouched:
    """A store the request must not reach."""

    pool = None

    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"the store was asked for {name}")


def api(clients: frozenset[str] | None = None) -> FlowApi:
    untouched = cast(Any, Untouched())
    extra: dict[str, Any] = {} if clients is None else {"decision_clients": clients}
    return FlowApi(
        layer=untouched,
        interpreter=untouched,
        catalog=untouched,
        deployments=untouched,
        idempotency=untouched,
        verifier=verifier(),
        access=untouched,
        control=untouched,
        stack=False,
        **extra,
    )


async def _post(flow: FlowApi, path: str, headers: dict[str, str], body: Any) -> httpx.Response:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=flow.app()), base_url="https://flow.example.test"
    ) as http:
        return await http.post(path, json=body, headers=headers)


def _decide(op: str, flow: FlowApi | None = None, **who: Any) -> httpx.Response:
    headers = auth("flow-user", sub="ben", key="k-1", **who)
    return asyncio.run(_post(flow or api(), PREFIX + PATHS[op], headers, BODY))


def _refused_for_the_client(answer: httpx.Response) -> None:
    assert answer.status_code == 403, answer.text  # noqa: PLR2004
    assert answer.json()["code"] == "FLOW-APPROVAL-CLIENT-REFUSED"


def test_the_three_decisions_are_the_operations_checked() -> None:
    assert set(PATHS) == DECISION_OPS
    for name, path in PATHS.items():
        op = OPS_BY_NAME[name]
        assert (op.method, path.replace("7", "{task}")) == ("POST", op.path)


# -- the list of the bundle ----------------------------------------------------------


def test_without_a_setting_the_console_is_the_one_decision_client() -> None:
    assert decision_clients.from_env({}) == frozenset({names.CONSOLE})
    assert api().decision_clients == frozenset({names.CONSOLE})


def test_the_setting_names_the_decision_clients() -> None:
    env = {decision_clients.SETTING: "flow-dev-cli, flow-console"}
    assert decision_clients.from_env(env) == frozenset({"flow-dev-cli", names.CONSOLE})


@pytest.mark.parametrize(
    "value",
    [
        "",
        " , ",
        # A client of another module never decides in Flow (KE-28).
        "librechat",
        "assist-gate",
        relay_routes.STUDIO,
        # Flow's own clients that never sign a person in to decide.
        names.API,
        names.ENGINE,
        "flow-console;drop",
        "Flow-Console",
        "flow-" + "x" * 64,
        ",".join(f"flow-c{i}" for i in range(decision_clients.MOST + 1)),
    ],
)
def test_a_setting_that_does_not_fit_stops_the_start(value: str) -> None:
    with pytest.raises(ValueError, match=decision_clients.SETTING):
        decision_clients.from_env({decision_clients.SETTING: value})


# -- flow-api refuses every other client -------------------------------------------


@pytest.mark.parametrize("op", sorted(PATHS))
@pytest.mark.parametrize(
    "azp",
    [None, "librechat", relay_routes.ASSISTANT, relay_routes.ME, relay_routes.MESSENGER],
)
def test_an_unlisted_client_never_decides_even_with_the_scope(op: str, azp: str | None) -> None:
    _refused_for_the_client(_decide(op, scope=DECIDE, azp=azp))
    # Without the scope just the same.
    _refused_for_the_client(_decide(op, azp=azp))


def test_studio_decides_through_the_relay_only_on_the_relay_routes() -> None:
    # /approvals/{task}/decision is no relay route: Studio's gateway is refused there.
    _refused_for_the_client(_decide("decide_approval", azp=relay_routes.STUDIO, scope=DECIDE))


def test_the_list_comes_from_the_setting_of_the_bundle() -> None:
    dev = api(frozenset({"flow-dev-cli"}))
    for op in sorted(PATHS):
        _refused_for_the_client(_decide(op, dev, scope=DECIDE, azp=names.CONSOLE))


@pytest.mark.parametrize("op", sorted(PATHS))
def test_a_listed_client_passes_the_check_and_reaches_the_rights_of_the_person(op: str) -> None:
    """The client check lets the console through; the store that holds the
    person's rights is the next to be asked (the database tests decide)."""
    with pytest.raises(AssertionError, match="the store was asked"):
        _decide(op, scope=DECIDE, azp=names.CONSOLE)


@pytest.mark.parametrize("op", ["decide_task", "submit_task_form"])
def test_the_relay_callers_of_the_route_pass_the_check(op: str) -> None:
    with pytest.raises(AssertionError, match="the store was asked"):
        _decide(op, azp=relay_routes.STUDIO)


# -- the MCP surfaces never decide (FLO-30-A6, KE-28) ------------------------------


def _rpc(surface: str, method: str, params: dict[str, Any], **who: Any) -> httpx.Response:
    # An author lists the fixed tools only: no workflow is read for the list.
    headers = auth("flow-author", sub="ben", **who)
    msg = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    return asyncio.run(_post(api(), f"/mcp/{surface}", headers, msg))


@pytest.mark.parametrize("surface", ["use", "build"])
@pytest.mark.parametrize(
    ("method", "params"),
    [
        ("tools/list", {}),
        ("tools/call", {"name": "decide_approval", "arguments": {"task": "7", **BODY}}),
        ("initialize", {}),
    ],
)
def test_a_decision_token_is_refused_on_the_mcp_surfaces(
    surface: str, method: str, params: dict[str, Any]
) -> None:
    answer = _rpc(surface, method, params, scope=DECIDE, azp=names.CONSOLE)
    assert answer.status_code == 403, answer.text  # noqa: PLR2004
    assert answer.json()["error"]["message"] == "FLOW-APPROVAL-SCOPE-DECISION-ONLY"


@pytest.mark.parametrize("surface", ["use", "build"])
def test_no_mcp_surface_has_a_tool_that_decides(surface: str) -> None:
    called = _rpc(surface, "tools/call", {"name": "decide_approval", "arguments": BODY})
    assert called.status_code == 200  # noqa: PLR2004
    assert called.json()["error"]["message"] == "unknown tool or bad arguments"


def test_flow_api_does_not_start_with_a_list_that_does_not_fit() -> None:
    with pytest.raises(ValueError, match=decision_clients.SETTING):
        api_service.check_settings({decision_clients.SETTING: "librechat"})
