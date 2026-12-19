"""A round of ``llm.tools@1`` at the model gateway (ADR 0192): only such a
round sends tools, the model sees no fixed field of a tool, and the calls
of its answer come back as data. No database."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx

from papaia_flow_engine.retry import Outcome
from papaia_flow_services.language_model import Gateway

TOOLS = [{"name": "find", "description": "Find a customer.", "input_schema": {"type": "object"}}]
ROUND = {
    "model": "local-small",
    "prompt": "Kunde Muster",
    "tools": TOOLS,
    "transcript": [
        {
            "text": None,
            "calls": [
                {"id": "c1", "name": "find", "arguments": {"name": "Muster"}, "result": {"id": 7}},
                {"id": "c2", "name": "drop", "arguments": {}, "refused": "no such tool"},
            ],
        }
    ],
}


def _gateway(seen: list[dict[str, Any]], message: dict[str, Any]) -> Gateway:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"message": message}], "usage": {}})

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://gw:4000/v1")
    return Gateway(http, "k-flow")


def test_a_plain_model_step_never_sends_tools() -> None:
    seen: list[dict[str, Any]] = []
    gw = _gateway(seen, {"content": "ok", "tool_calls": [{"function": {"name": "find"}}]})
    got = asyncio.run(gw.complete(ROUND, 40, "internal"))
    assert "tools" not in seen[0]
    # Nor does a plain step read calls from an answer.
    assert "tool_calls" not in got.output


def test_a_round_sends_the_offered_tools_and_the_transcript() -> None:
    seen: list[dict[str, Any]] = []
    gw = _gateway(seen, {"content": "Kunde 7"})
    got = asyncio.run(gw.complete(ROUND, 40, "internal", tools=True))
    assert got.outcome is Outcome.OK
    assert got.output["tool_calls"] == []
    body = seen[0]
    assert body["tools"] == [
        {
            "type": "function",
            "function": {
                "name": "find",
                "description": "Find a customer.",
                "parameters": {"type": "object"},
            },
        }
    ]
    roles = [m["role"] for m in body["messages"]]
    assert roles == ["user", "assistant", "tool", "tool"]
    assert body["messages"][2] == {
        "role": "tool",
        "tool_call_id": "c1",
        "content": '{"result": {"id": 7}}',
    }
    assert "no such tool" in body["messages"][3]["content"]


def test_the_calls_of_an_answer_come_back_as_data() -> None:
    message = {
        "content": None,
        "tool_calls": [
            {"id": "a", "function": {"name": "find", "arguments": '{"name": "${env.key}"}'}},
            {"id": "b", "function": {"name": "find", "arguments": "not json"}},
        ],
    }
    got = asyncio.run(_gateway([], message).complete(ROUND, 40, "internal", tools=True))
    assert got.outcome is Outcome.OK
    assert got.output["tool_calls"] == [
        {"id": "a", "name": "find", "arguments": {"name": "${env.key}"}},
        {"id": "b", "name": "find", "arguments": "not json"},
    ]
