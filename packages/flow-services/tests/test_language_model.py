"""``llm@1`` in the worker through the model gateway (FA-06, SE-45; ADR 0084)
and the test-set runs of the release gate (ADR 0083). No database."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from papaia_flow_engine.retry import Outcome
from papaia_flow_services.language_model import (
    COST_HEADER,
    DATA_NOTE,
    MEMORY_HEADER,
    Answer,
    Gateway,
    messages,
    run_cases,
    standin_complete,
)
from papaia_flow_services.wiring import language_model
from papaia_flow_services.worker import (
    STANDIN_LLM_TEXT,
    ControlClient,
    ProviderCaller,
    RemoteWorker,
    llm_executor,
)

SCHEMA = {"type": "object", "required": ["intent"], "properties": {"intent": {"enum": ["a", "b"]}}}
CONFIG = {
    "model": "local-small",
    "system": "Classify.",
    "input": {"text": "Offer, please"},
    "output_schema": SCHEMA,
}


def sync[T](awaitable: Awaitable[T]) -> T:
    async def go() -> T:
        return await awaitable

    return asyncio.run(go())


def gateway(handler: Callable[[httpx.Request], httpx.Response]) -> Gateway:
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://gw:4000/v1")
    return Gateway(http, "k-flow")


def answer(content: str, **headers: str) -> httpx.Response:
    body = {
        "choices": [{"message": {"content": content}}],
        "usage": {"prompt_tokens": 20, "completion_tokens": 5, "total_tokens": 25},
    }
    return httpx.Response(200, json=body, headers=headers)


def test_call_goes_to_the_gateway_with_the_cap_and_a_typed_answer() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return answer('{"intent": "a"}', **{COST_HEADER: "0.0004"})

    got = asyncio.run(gateway(handler).complete(CONFIG, 40, "internal"))
    assert got.outcome is Outcome.OK
    assert got.output == {
        "text": '{"intent": "a"}',
        "data": {"intent": "a"},
        "model": "local-small",
        "usage": {"prompt_tokens": 20, "completion_tokens": 5, "total_tokens": 25, "cost": 0.0004},
    }
    request = seen[0]
    assert request.url.path == "/v1/chat/completions"
    assert request.headers["authorization"] == "Bearer k-flow"
    body = json.loads(request.content)
    assert body["model"] == "local-small"
    assert body["max_tokens"] == 40
    assert body["response_format"]["json_schema"]["schema"] == SCHEMA
    # Run data is marked as data (TB5).
    assert body["messages"] == [
        {"role": "system", "content": "Classify."},
        {"role": "user", "content": DATA_NOTE + '\n{"text": "Offer, please"}'},
    ]


@pytest.mark.parametrize(
    ("response", "outcome", "cls"),
    [
        (answer("not json"), Outcome.PERMANENT, "invalid_output"),
        (answer('{"intent": "c"}'), Outcome.PERMANENT, "invalid_output"),  # SE-45
        (httpx.Response(429, headers={"retry-after": "7"}), Outcome.RETRYABLE, "retryable"),
        (httpx.Response(503), Outcome.RETRYABLE, "retryable"),
        (httpx.Response(400), Outcome.PERMANENT, "gateway_refused"),
        (httpx.Response(200, json={"choices": []}), Outcome.PERMANENT, "invalid_output"),
    ],
)
def test_answers_that_are_no_result(response: httpx.Response, outcome: Outcome, cls: str) -> None:
    got = asyncio.run(gateway(lambda _r: response).complete(CONFIG, None, "internal"))
    assert (got.outcome, got.output["class"]) == (outcome, cls)
    if response.status_code == 429:  # noqa: PLR2004
        assert got.retry_after == 7.0  # noqa: PLR2004
    if cls == "invalid_output" and response.status_code == 200 and "choices" in response.text:
        assert got.output.get("usage", {}).get("total_tokens") in (25, None)


def test_invalid_answer_still_counts_its_tokens() -> None:
    got = asyncio.run(gateway(lambda _r: answer("{}")).complete(CONFIG, None, "internal"))
    assert got.output["usage"]["total_tokens"] == 25  # noqa: PLR2004 - for the budget


@pytest.mark.parametrize(
    ("error", "outcome"),
    [
        (httpx.ConnectError("refused"), Outcome.NOT_SENT),
        (httpx.ReadTimeout("slow"), Outcome.UNKNOWN_OUTCOME),
    ],
)
def test_transport_errors(error: Exception, outcome: Outcome) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise error

    assert asyncio.run(gateway(handler).complete(CONFIG, None, "internal")).outcome is outcome


def test_no_cap_left_sends_nothing() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("called")

    got = asyncio.run(gateway(handler).complete(CONFIG, 0, "internal"))
    assert (got.outcome, got.output["class"]) == (Outcome.PERMANENT, "llm_budget")


def test_text_answer_without_schema() -> None:
    config = {"model": "m", "prompt": "Say hi."}
    got = asyncio.run(gateway(lambda _r: answer("hi")).complete(config, None, "internal"))
    assert (got.outcome, got.output["text"], got.output["data"]) == (Outcome.OK, "hi", None)


def test_key_comes_from_a_file(tmp_path: Path) -> None:
    key = tmp_path / "key"
    key.write_text("k-1\n", encoding="utf-8")
    http = httpx.AsyncClient()
    assert Gateway.from_env({"FLOW_LLM_GATEWAY_KEY_FILE": str(key)}, http).key == "k-1"
    key.write_text("", encoding="utf-8")
    with pytest.raises(ValueError, match="empty"):
        Gateway.from_env({"FLOW_LLM_GATEWAY_KEY_FILE": str(key)}, http)


def test_executor_uses_the_cap_of_the_claim() -> None:
    caps: list[int | None] = []

    async def complete(config: Any, cap: int | None, data_class: object) -> Answer:
        caps.append(cap)
        return Answer(Outcome.OK, {"text": "x"})

    run = llm_executor(complete)
    sync(run({"config": {"max_tokens": 90}, "llm": {"max_tokens": 30}}))
    sync(run({"config": {"max_tokens": 90}, "llm": None}))
    sync(run({"config": {}}))
    assert caps == [30, 90, None]


def test_selection_of_the_model_call(tmp_path: Path) -> None:
    http = httpx.AsyncClient()
    local, evaluate = language_model({"FLOW_WORKER_STANDINS": "llm"}, http)
    assert "llm" in local
    assert evaluate is not None
    standin = sync(evaluate({"model": "m"}, None, "internal"))
    assert standin.output["standin"] is True
    assert language_model({}, http) == ({}, None)  # no gateway: no llm step runs here
    key = tmp_path / "key"
    key.write_text("k", encoding="utf-8")
    env = {"FLOW_LLM_GATEWAY_URL": "http://gw:4000/v1", "FLOW_LLM_GATEWAY_KEY_FILE": str(key)}
    local, evaluate = language_model(env, http)
    assert set(local) == {"llm", "llm.tools"}
    assert evaluate is not None


def test_test_set_run_reports_check_names_only() -> None:
    cases = [
        {
            "step": "/spec/steps/0",
            "case": 0,
            "request": CONFIG,
            "expect": {"fields": {"intent": "a"}},
            "data_class": "internal",
        },
        {
            "step": "/spec/steps/0",
            "case": 1,
            "request": CONFIG,
            "expect": {"contains": ["b"]},
            "data_class": "internal",
        },
        {
            "step": "/spec/steps/0",
            "case": 2,
            "request": CONFIG,
            "expect": {"schema": True},
            "data_class": "internal",
        },
    ]
    replies = iter([answer('{"intent": "a"}'), answer('{"intent": "a"}'), httpx.Response(503)])
    results, standin = asyncio.run(run_cases(gateway(lambda _r: next(replies)).complete, cases))
    assert results == [
        {"step": "/spec/steps/0", "case": 0, "failed": "", "tokens": 25},
        {"step": "/spec/steps/0", "case": 1, "failed": "contains", "tokens": 25},
        {"step": "/spec/steps/0", "case": 2, "failed": "call:retryable", "tokens": 0},
    ]
    assert standin is False
    _, standin = asyncio.run(run_cases(standin_complete(STANDIN_LLM_TEXT), cases[:1]))
    assert standin is True


def test_a_refused_llm_step_calls_nothing() -> None:
    async def complete(config: Any, cap: int | None, data_class: object) -> Answer:
        raise AssertionError("called")

    http = httpx.AsyncClient()
    control = ControlClient(http)
    worker = RemoteWorker(
        control, ProviderCaller(control, http), local={"llm": llm_executor(complete)}
    )
    step = {"call": {"type": "llm@1", "config": {}}, "refused": "llm_budget"}
    got = asyncio.run(worker._execute(step, "proof"))  # noqa: SLF001 - the dispatch itself
    assert (got.outcome, got.output) == (
        Outcome.PERMANENT,
        {"class": "llm_budget", "code": "FLOW-LLM-BUDGET-EXCEEDED"},
    )
    step["refused"] = "model_route_forbidden"
    got = asyncio.run(worker._execute(step, "proof"))  # noqa: SLF001
    assert got.output["code"] == "FLOW-LLM-ROUTE-REFUSED"


def test_cost_header_is_configurable(tmp_path: Path) -> None:
    """ADR 0109: another gateway reports the cost under its own header."""
    key = tmp_path / "key"
    key.write_text("k-1\n", encoding="utf-8")
    http = httpx.AsyncClient()
    default = Gateway.from_env({"FLOW_LLM_GATEWAY_KEY_FILE": str(key)}, http)
    assert default.cost_header == COST_HEADER
    env = {"FLOW_LLM_GATEWAY_KEY_FILE": str(key), "FLOW_LLM_COST_HEADER": "X-Call-Cost"}
    assert Gateway.from_env(env, http).cost_header == "x-call-cost"
    for bad in ("a b", "x:y", "x\n", "é"):
        with pytest.raises(ValueError, match="FLOW_LLM_COST_HEADER"):
            Gateway.from_env(env | {"FLOW_LLM_COST_HEADER": bad}, http)

    def handler(_: httpx.Request) -> httpx.Response:
        return answer("hi", **{"x-call-cost": "0.5", COST_HEADER: "9"})

    own = Gateway(
        httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://gw/v1"),
        "k",
        cost_header="x-call-cost",
    )
    assert (
        asyncio.run(own.complete({"model": "m", "prompt": "p"}, None, "internal")).output["usage"][
            "cost"
        ]
        == 0.5
    )
    assert (
        asyncio.run(
            gateway(handler).complete({"model": "m", "prompt": "p"}, None, "internal")
        ).output["usage"]["cost"]
        == 9.0
    )


@pytest.mark.parametrize(
    ("setting", "sent"),
    [
        ({"company_memory": True}, "company"),
        ({"company_memory": False}, None),
        ({}, None),
        ({"company_memory": "true"}, None),
    ],
)
@pytest.mark.parametrize("tools", [False, True])
def test_only_a_step_that_is_set_so_asks_for_the_company_memory(
    setting: dict[str, Any], sent: str | None, tools: bool
) -> None:
    """ADR 0217: a header next to the class, never a part of the request itself."""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return answer("ok")

    config = {"model": "m", "prompt": "hi", **setting, **({"tools": []} if tools else {})}
    got = sync(gateway(handler).complete(config, None, "internal", tools=tools))
    assert got.outcome is Outcome.OK
    assert seen[0].headers.get(MEMORY_HEADER) == sent
    assert seen[0].headers["x-papaia-data-class"] == "internal"
    assert b"company_memory" not in seen[0].content


def test_prompt_and_data_are_one_message() -> None:
    """Chat templates of Gemma and Mistral refuse two user messages in a row."""
    sent = messages({"system": "S", "prompt": "Answer.", "input": {"a": 1}})
    assert sent == [
        {"role": "system", "content": "S"},
        {"role": "user", "content": f'Answer.\n\n{DATA_NOTE}\n{{"a": 1}}'},
    ]
    assert messages({"system": "S"}) == [{"role": "system", "content": "S"}]
