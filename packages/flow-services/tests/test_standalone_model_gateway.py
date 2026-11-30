"""The model gateway the operator of a standalone installation enters
(FLO-24-A3): its address, its key file, the models it offers, and the one
way out of the delivery towards it.

Standalone Flow reaches an outside gateway only through the channel of
flow-egress (``FLOW_LLM_GATEWAY_PROXY``): the worker calls it through that
channel, and the page "connected services" asks through it whether the
gateway answers. The models the operator names (``FLOW_LLM_GATEWAY_MODELS``)
are the routes of the installation. The fake exit below stands in for
flow-egress; no outside address is called.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from papaia_flow_release.environment import Environment
from papaia_flow_services import connected_services, workflows
from papaia_flow_services.wiring import gateway_client

GATEWAY = {
    "FLOW_LLM_GATEWAY_URL": "https://models.example.test/v1",
    "FLOW_LLM_GATEWAY_KEY_FILE": "/run/flow/model-gateway.key",
}
LLM = """\
apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata: {name: classify, folder: demo}
spec:
  data_class: internal
  compliance: {ai_act: minimal}
  run_as: {mode: service, identity: svc-flow-demo}
  llm_budget: {run_tokens: 500, period_tokens: 1000, period: day}
  triggers:
    - {id: start, type: manual@1}
  steps:
    - id: classify
      type: llm@1
      model: chat-small
      system: "Answer offer or question."
      input: {text: "${trigger.data.text}"}
      max_tokens: 50
      tests:
        min_pass: 0.5
        cases:
          - {input: {text: "Offer for chairs"}, expect: {contains: [offer]}}
          - {input: {text: "When do you open?"}, expect: {contains: [question]}}
"""


class Exit:
    """A stand-in for the channel of flow-egress: it records the target of
    each ``CONNECT`` and answers with ``status``; nothing is passed on."""

    def __init__(self, status: int = 200) -> None:
        self.status = status
        self.targets: list[str] = []
        self.server: asyncio.Server | None = None

    async def __aenter__(self) -> str:
        self.server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        return f"http://127.0.0.1:{self.server.sockets[0].getsockname()[1]}"

    async def __aexit__(self, *_: object) -> None:
        assert self.server is not None
        self.server.close()
        await self.server.wait_closed()

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        head = await reader.readuntil(b"\r\n\r\n")
        self.targets.append(head.split(b"\r\n", 1)[0].decode())
        reason = "Connection established" if self.status == 200 else "Forbidden"  # noqa: PLR2004
        writer.write(f"HTTP/1.1 {self.status} {reason}\r\n\r\n".encode())
        await writer.drain()
        writer.close()


# -- the models of the operator are the routes of the installation -----------------------


def test_the_models_of_the_operator_become_the_routes() -> None:
    env = {**GATEWAY, "FLOW_LLM_GATEWAY_MODELS": "chat-small:local:confidential,big:eu:internal"}
    found = connected_services.environment_for(Environment("prod"), env, stack=False)
    assert found.model_gateway
    small = found.model_routes.route("chat-small")
    big = found.model_routes.route("big")
    assert small is not None and big is not None
    assert (small.location, small.max_class) == ("local", "confidential")
    assert (big.location, big.max_class) == ("eu", "internal")
    # The preset of the environment file stays: only local by default (SE-70).
    assert found.model_routes.refusal("big", "internal") != ""
    assert found.model_routes.refusal("chat-small", "internal") == ""


def test_without_a_gateway_no_model_is_a_route() -> None:
    env = {"FLOW_LLM_GATEWAY_MODELS": "chat-small:local:confidential"}
    found = connected_services.environment_for(Environment("prod"), env, stack=False)
    assert not found.model_gateway
    assert found.model_routes.route("chat-small") is None


@pytest.mark.parametrize(
    "models",
    [
        "chat-small",
        "chat-small:moon:internal",
        "chat-small:local:top-secret",
        "chat-small:local:internal,chat-small:eu:internal",
        "chat small:local:internal",
        ",",
    ],
)
def test_a_wrong_list_of_models_refuses_the_start_and_names_the_setting(models: str) -> None:
    env = {**GATEWAY, "FLOW_LLM_GATEWAY_MODELS": models}
    with pytest.raises(ValueError, match="FLOW_LLM_GATEWAY_MODELS"):
        connected_services.environment_for(Environment("prod"), env, stack=False)


def test_the_entered_gateway_and_its_model_let_the_workflow_pass_the_check() -> None:
    """FLO-24-A3: the workflow the check refused without a gateway passes."""
    env = {**GATEWAY, "FLOW_LLM_GATEWAY_MODELS": "chat-small:local:confidential"}
    with_gateway = connected_services.environment_for(Environment("prod"), env, stack=False)
    plan = workflows.plan(LLM, workflows.registry_of([]), with_gateway)
    assert plan["ok"] is True, plan["issues"]
    without = connected_services.environment_for(Environment("prod"), {}, stack=False)
    refused = workflows.plan(LLM, workflows.registry_of([]), without)
    assert "FLOW-REL-MODEL-NOT-CONFIGURED" in [i["code"] for i in refused["issues"]]


# -- the way out: the channel of flow-egress ----------------------------------------------


def test_the_status_asks_through_the_exit_and_shows_the_gateway_connected() -> None:
    async def body() -> tuple[dict[str, Any], list[str]]:
        exit_ = Exit()
        async with exit_ as proxy:
            found = await connected_services.diagnose_env(
                {**GATEWAY, "FLOW_LLM_GATEWAY_PROXY": proxy}, stack=False
            )
        return found, exit_.targets

    found, targets = asyncio.run(body())
    assert targets == ["CONNECT models.example.test:443 HTTP/1.1"]
    gateway = next(s for s in found["services"] if s["id"] == "model_gateway")
    assert gateway["state"] == "connected"
    assert gateway["text"]["de"] == "Modell-Gateway: Angebunden"


def test_a_refusal_of_the_exit_shows_the_gateway_disturbed() -> None:
    async def body() -> dict[str, Any]:
        async with Exit(status=403) as proxy:
            return await connected_services.diagnose_env(
                {**GATEWAY, "FLOW_LLM_GATEWAY_PROXY": proxy}, stack=False
            )

    gateway = next(s for s in asyncio.run(body())["services"] if s["id"] == "model_gateway")
    assert gateway["state"] == "disturbed"
    assert gateway["reason"]["code"] == "unreachable"


def test_the_api_asks_through_the_exit_its_settings_name() -> None:
    async def body() -> tuple[str | None, str | None, list[str]]:
        exit_ = Exit()
        async with exit_ as proxy:
            reach = connected_services.reach_for({"FLOW_LLM_GATEWAY_PROXY": proxy})
            through = await reach("https://models.example.test:8443/v1")
        direct = await connected_services.reach_for({})("not a url")
        return through, direct, exit_.targets

    through, direct, targets = asyncio.run(body())
    assert through is None
    assert targets == ["CONNECT models.example.test:8443 HTTP/1.1"]
    assert direct == "invalid_address"


def test_an_exit_that_does_not_answer_is_unreachable() -> None:
    async def body() -> str | None:
        server = await asyncio.start_server(lambda _r, w: w.close(), "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        async with server:
            return await connected_services.reachable(
                "https://models.example.test/v1", proxy=f"http://127.0.0.1:{port}"
            )

    assert asyncio.run(body()) == "unreachable"


def test_the_worker_calls_the_gateway_through_the_exit() -> None:
    async def body() -> list[str]:
        exit_ = Exit(status=403)
        async with exit_ as proxy:
            env = {**GATEWAY, "FLOW_LLM_GATEWAY_PROXY": proxy}
            async with gateway_client(env) as http:
                with pytest.raises(Exception):  # noqa: B017, PT011 - the exit refuses
                    await http.post("/chat/completions", json={})
        return exit_.targets

    assert asyncio.run(body()) == ["CONNECT models.example.test:443 HTTP/1.1"]


def test_without_an_exit_the_worker_takes_no_proxy_of_its_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only the setting of the gateway opens the way; a proxy variable of the
    process does not redirect the gateway call."""

    async def body() -> list[str]:
        exit_ = Exit()
        async with exit_ as proxy:
            monkeypatch.setenv("HTTPS_PROXY", proxy)
            monkeypatch.setenv("HTTP_PROXY", proxy)
            env = {"FLOW_LLM_GATEWAY_URL": "http://127.0.0.1:9/v1"}
            async with gateway_client(env) as http:
                with pytest.raises(Exception):  # noqa: B017, PT011 - nothing listens
                    await http.post("/chat/completions", json={})
        return exit_.targets

    assert asyncio.run(body()) == []
