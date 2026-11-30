"""Stand-ins of the effect steps (WP5): recorder, artifacts, state."""

from __future__ import annotations

import asyncio
from typing import Any

from papaia_flow_engine.retry import Outcome
from papaia_flow_interpreter.executors import (
    Call,
    Executors,
    MemoryArtifacts,
    MemoryState,
    Recorder,
    Result,
)


def call(type_name: str, config: Any = None, step_id: str = "s", run_id: int = 1) -> Call:
    return Call(
        run_id=run_id,
        step_id=step_id,
        type=type_name,
        config=config or {},
        idempotency_key="k",
        attempt=1,
        data_class="internal",
        run_as={"mode": "service"},
    )


def test_recorder_scripts_by_path_or_step_id() -> None:
    rec = Recorder()
    rec.script("each[1]/send", Result(Outcome.PERMANENT))
    rec.script("send", Result(Outcome.OK, {"n": 1}))

    async def body() -> list[Result]:
        return [
            await rec.execute(call("notify@1", step_id="each[0]/send")),
            await rec.execute(call("notify@1", step_id="each[1]/send")),
            await rec.execute(call("notify@1", step_id="each[2]/send")),
        ]

    results = asyncio.run(body())
    assert [r.outcome for r in results] == [Outcome.OK, Outcome.PERMANENT, Outcome.OK]
    assert results[0].output == {"n": 1}
    assert results[2].output == {"recorded": "notify"}
    assert len(rec.calls) == 3


def test_artifacts_are_content_addressed() -> None:
    store = MemoryArtifacts()

    async def body() -> tuple[Result, Result, Result]:
        put = await store.execute(call("artifact.put@1", {"name": "a.txt", "content": "hello"}))
        got = await store.execute(call("artifact.get@1", {"ref": put.output["ref"]}))
        missing = await store.execute(call("artifact.get@1", {"ref": "sha256:00"}))
        return put, got, missing

    put, got, missing = asyncio.run(body())
    assert put.output["ref"].startswith("sha256:")
    assert got.output["content"] == "hello"
    # An unknown address is refused like a foreign one: no oracle of content.
    assert missing.outcome is Outcome.PERMANENT
    assert missing.output["class"] == "artifact_not_of_run"


def test_an_artifact_is_read_only_by_the_run_that_put_it() -> None:
    # ADR 0125: the address is computable from the content, so it proves
    # nothing; another run is refused even with the exact address.
    store = MemoryArtifacts()

    async def body() -> tuple[Result, Result, Result]:
        put = await store.execute(call("artifact.put@1", {"content": "secret"}, run_id=1))
        ref = put.output["ref"]
        foreign = await store.execute(call("artifact.get@1", {"ref": ref}, run_id=2))
        # The other run puts the same content: it reads its own copy.
        await store.execute(call("artifact.put@1", {"content": "secret"}, run_id=2))
        own = await store.execute(call("artifact.get@1", {"ref": ref}, run_id=2))
        return put, foreign, own

    put, foreign, own = asyncio.run(body())
    assert foreign.outcome is Outcome.PERMANENT
    assert foreign.output == {"class": "artifact_not_of_run", "ref": put.output["ref"]}
    assert own.outcome is Outcome.OK
    assert own.output["content"] == "secret"


def test_state_compare_and_set() -> None:
    state = MemoryState()

    async def body() -> list[Result]:
        return [
            await state.execute(call("state.set@1", {"scope": "workflow", "key": "n", "value": 1})),
            await state.execute(
                call("state.set@1", {"scope": "workflow", "key": "n", "value": 2, "expected": 0})
            ),
            await state.execute(
                call("state.set@1", {"scope": "workflow", "key": "n", "value": 2, "expected": 1})
            ),
            await state.execute(call("state.get@1", {"scope": "workflow", "key": "n"})),
        ]

    results = asyncio.run(body())
    assert [r.outcome for r in results] == [Outcome.OK, Outcome.CONFLICT, Outcome.OK, Outcome.OK]
    assert results[-1].output == {"value": 2}


def test_registry_routes_by_type_and_falls_back_to_the_recorder() -> None:
    class Fixed:
        async def execute(self, c: Call) -> Result:
            return Result(Outcome.OK, {"fixed": c.type})

    executors = Executors()
    executors.register("erp/book", Fixed())

    async def body() -> list[Result]:
        return [
            await executors.execute(call("erp/book@1")),
            await executors.execute(call("erp/read@1")),
            await executors.execute(call("state.get@1", {"scope": "folder", "key": "x"})),
        ]

    results = asyncio.run(body())
    assert [r.output for r in results] == [
        {"fixed": "erp/book@1"},
        {"recorded": "erp/read"},
        {"value": None},
    ]
    assert [c.type for c in executors.recorder.calls] == ["erp/read@1"]
