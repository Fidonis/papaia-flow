"""The worker checks the target of an ``mcp@1`` step before any call
(ADR 0072 condition, ADR 0075). No database needed."""

from __future__ import annotations

import asyncio
import datetime as dt
from typing import Any

import httpx

from papaia_flow_engine.retry import Outcome
from papaia_flow_services.worker import ProviderCaller, RemoteWorker, StepResult


class _Recorder:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def call(self, step: dict[str, Any], proof: str) -> StepResult:
        self.calls.append(step)
        return StepResult(Outcome.OK, {})


def _step(config: dict[str, Any]) -> dict[str, Any]:
    deadline = (dt.datetime.now(dt.UTC) + dt.timedelta(seconds=30)).isoformat()
    return {
        "call": {
            "type": "mcp@1",
            "config": config,
            "run_id": 1,
            "step_id": "lookup",
            "attempt": 1,
            "idempotency_key": "k-1",
        },
        "deadline": deadline,
        "target": {
            "provider": "wiki",
            "endpoint": "https://wiki.provider",
            "reach": "direct",
            "trust": "platform",
            "async_actions": [],
        },
    }


def _worker(caller: Any) -> RemoteWorker:
    return RemoteWorker(control=None, caller=caller)  # type: ignore[arg-type]


def test_target_outside_allow_is_never_sent() -> None:
    recorder = _Recorder()
    config = {"server": "Wiki", "tool": "delete_page", "allow": ["Wiki/search_pages"]}
    result = asyncio.run(_worker(recorder)._execute(_step(config), "proof"))
    assert result.outcome is Outcome.PERMANENT
    assert result.output == {"class": "unapproved"}
    assert recorder.calls == []


def test_permitted_target_goes_to_the_provider() -> None:
    recorder = _Recorder()
    config = {"server": "Wiki", "tool": "search_pages", "allow": ["Wiki/search_pages"]}
    result = asyncio.run(_worker(recorder)._execute(_step(config), "proof"))
    assert result.outcome is Outcome.OK
    assert len(recorder.calls) == 1


def test_mcp_call_posts_to_the_action_of_the_tool() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"status": "succeeded", "output": {"hits": 1}})

    async def go() -> StepResult:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            caller = ProviderCaller(control=None, http=http)  # type: ignore[arg-type]
            config = {"server": "Wiki", "tool": "search.pages", "input": {"query": "x"}}
            return await caller.call(_step(config), "proof")

    result = asyncio.run(go())
    assert result.outcome is Outcome.OK
    assert seen[0].url.path == "/v1/actions/search_pages"
    assert seen[0].read() and b'"query"' in seen[0].read()
