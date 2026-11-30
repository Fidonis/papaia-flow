"""Platform halt: the state file, its watch, the mirror into the execution
layer and the halt timing of a worker (FL-40, FLO-55, PLT-61; ADR 0134).

No database: the execution layer is a stand-in that records the calls.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path
from typing import Any

import pytest

from papaia_flow_engine.retry import Outcome
from papaia_flow_services import platform_halt
from papaia_flow_services.platform_halt import HaltWatch
from papaia_flow_services.worker import RemoteWorker, StepResult

# FLO-55-A1 and PLT-61-A1 in the wording of change 39: writes stop within 10 s.
LIMIT_S = 10.0


def write_state(directory: Path, **fields: Any) -> None:
    """Replace the state file by a rename, as the host command does."""
    body = {"active": True, "since": 1790000000, "reason": "incident 42", "by": "host:ops"}
    body.update(fields)
    tmp = directory / ".halt.json.tmp"
    tmp.write_text(json.dumps(body), encoding="utf-8")
    os.replace(tmp, directory / platform_halt.STATE_FILE)


# -- the state file -----------------------------------------------------------------


def test_no_file_is_no_halt(tmp_path: Path) -> None:
    state = platform_halt.read(tmp_path)
    assert not state.active
    assert state.problem is None


def test_an_active_file_is_a_halt_with_person_and_reason(tmp_path: Path) -> None:
    write_state(tmp_path)
    state = platform_halt.read(tmp_path)
    assert state.active
    assert (state.by, state.reason, state.since) == ("host:ops", "incident 42", 1790000000)
    assert state.problem is None


def test_a_lifted_file_is_no_halt(tmp_path: Path) -> None:
    write_state(tmp_path, active=False, reason="incident closed")
    state = platform_halt.read(tmp_path)
    assert not state.active
    assert state.reason == "incident closed"


@pytest.mark.parametrize(
    "text",
    [
        "",
        "not json",
        "[]",
        '{"active": true}',
        '{"active": true, "since": 1, "reason": "", "by": "host:a", "extra": 1}',
        '{"active": "yes", "since": 1, "reason": "", "by": "host:a"}',
        '{"active": false, "since": "now", "reason": "", "by": "host:a"}',
        '{"active": false, "since": true, "reason": "", "by": "host:a"}',
        '{"active": false, "since": 1, "reason": 7, "by": "host:a"}',
        '{"active": false, "since": 1, "reason": "", "by": ""}',
        '{"active": false, "since": 1, "reason": "a\\u0000b", "by": "host:a"}',
        json.dumps({"active": False, "since": 1, "reason": "x" * 501, "by": "host:a"}),
        json.dumps({"active": False, "since": 1, "reason": "", "by": "h" * 256}),
    ],
)
def test_a_file_outside_the_format_counts_as_a_halt(tmp_path: Path, text: str) -> None:
    (tmp_path / platform_halt.STATE_FILE).write_text(text, encoding="utf-8")
    state = platform_halt.read(tmp_path)
    assert state.active
    assert state.problem


def test_a_file_that_is_too_large_counts_as_a_halt(tmp_path: Path) -> None:
    (tmp_path / platform_halt.STATE_FILE).write_text(" " * 5000, encoding="utf-8")
    state = platform_halt.read(tmp_path)
    assert state.active
    assert state.problem == "too_large"


def test_a_missing_folder_counts_as_a_halt(tmp_path: Path) -> None:
    state = platform_halt.read(tmp_path / "absent")
    assert state.active
    assert state.problem == "folder_missing"


def test_a_file_that_is_no_regular_file_counts_as_a_halt(tmp_path: Path) -> None:
    (tmp_path / platform_halt.STATE_FILE).mkdir()
    state = platform_halt.read(tmp_path)
    assert state.active
    assert state.problem == "not_a_file"


def test_the_problem_never_carries_file_content(tmp_path: Path) -> None:
    path = tmp_path / platform_halt.STATE_FILE
    path.write_text('{"note": "content-of-the-file"}', encoding="utf-8")
    state = platform_halt.read(tmp_path)
    assert "content-of-the-file" not in (state.problem or "")
    assert state.reason == ""


# -- the watch ----------------------------------------------------------------------


def test_the_watch_sees_a_file_replaced_by_a_rename_at_the_next_call(tmp_path: Path) -> None:
    watch = HaltWatch(tmp_path)
    assert not watch.active()
    write_state(tmp_path)
    assert watch.active()
    write_state(tmp_path, active=False, reason="closed")
    assert not watch.active()
    (tmp_path / platform_halt.STATE_FILE).unlink()
    assert not watch.active()


def test_the_watch_reads_the_file_only_when_it_changed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_state(tmp_path)
    watch = HaltWatch(tmp_path)
    reads = 0
    parse = platform_halt.parse

    def counted(raw: bytes) -> platform_halt.HaltState:
        nonlocal reads
        reads += 1
        return parse(raw)

    monkeypatch.setattr(platform_halt, "parse", counted)
    for _ in range(50):
        assert watch.active()
    assert reads == 1
    write_state(tmp_path, reason="second")
    assert watch.state().reason == "second"
    assert reads == 2  # noqa: PLR2004


def test_from_env(tmp_path: Path) -> None:
    assert platform_halt.from_env({}) is None
    assert platform_halt.from_env({"FLOW_HALT_DIR": " "}) is None
    watch = platform_halt.from_env({"FLOW_HALT_DIR": str(tmp_path)})
    assert watch is not None
    assert watch.directory == tmp_path
    with pytest.raises(ValueError, match="FLOW_HALT_DIR"):
        platform_halt.from_env({"FLOW_HALT_DIR": "relative/state"})


def test_the_notice_is_fixed_in_both_languages() -> None:
    assert platform_halt.NOTICE == {
        "de": "Die Plattform ist angehalten. Es werden keine Schritte ausgeführt.",
        "en": "The platform is stopped. No steps are executed.",
    }


# -- the mirror into the execution layer --------------------------------------------


class Layer:
    """Stand-in of the execution layer: the switches and the audited calls."""

    def __init__(self, *scopes: str) -> None:
        self.scopes = set(scopes)
        self.calls: list[tuple[str, bool, str | None, str | None]] = []

    async def kill_switches(self) -> list[str]:
        return sorted(self.scopes)

    async def set_kill_switch(
        self, scope: str, on: bool, reason: str | None = None, actor: str | None = None
    ) -> int:
        self.calls.append((scope, on, reason, actor))
        (self.scopes.add if on else self.scopes.discard)(scope)
        return 3 if on else 2


def test_the_mirror_sets_and_lifts_the_platform_switch_once(tmp_path: Path) -> None:
    async def body() -> None:
        layer, watch = Layer("folder:demo"), HaltWatch(tmp_path)
        assert await platform_halt.mirror(layer, watch) == 0
        assert layer.calls == []
        write_state(tmp_path)
        assert await platform_halt.mirror(layer, watch) == 3  # noqa: PLR2004
        assert await platform_halt.mirror(layer, watch) == 0
        assert layer.calls == [("platform", True, "incident 42", "host:ops")]
        write_state(tmp_path, active=False, reason="incident closed", by="host:dana")
        assert await platform_halt.mirror(layer, watch) == 2  # noqa: PLR2004
        assert await platform_halt.mirror(layer, watch) == 0
        assert layer.calls[1] == ("platform", False, "incident closed", "host:dana")
        # The switches of Flow itself are never touched.
        assert layer.scopes == {"folder:demo"}

    asyncio.run(body())


def test_the_mirror_keeps_the_halt_over_a_restart(tmp_path: Path) -> None:
    """FLO-55-A7, PLT-61-A3: a new process finds the file and the switch."""

    async def body() -> None:
        write_state(tmp_path)
        layer = Layer("platform")
        assert await platform_halt.mirror(layer, HaltWatch(tmp_path)) == 0
        assert layer.calls == []
        assert "platform" in layer.scopes

    asyncio.run(body())


def test_the_mirror_marks_the_host_and_names_a_broken_file(tmp_path: Path) -> None:
    async def body() -> None:
        (tmp_path / platform_halt.STATE_FILE).write_text("{", encoding="utf-8")
        layer = Layer()
        await platform_halt.mirror(layer, HaltWatch(tmp_path))
        (scope, on, reason, actor) = layer.calls[0]
        assert (scope, on, actor) == ("platform", True, "host:unknown")
        assert reason == "halt state unusable: not_json"
        # The file is gone: the halt is lifted, the entry says why.
        (tmp_path / platform_halt.STATE_FILE).unlink()
        await platform_halt.mirror(layer, HaltWatch(tmp_path))
        assert layer.calls[1] == ("platform", False, "halt state removed", "host:unknown")

    asyncio.run(body())


def test_a_set_without_a_reason_is_audited_with_a_fixed_text(tmp_path: Path) -> None:
    async def body() -> None:
        write_state(tmp_path, reason="")
        layer = Layer()
        await platform_halt.mirror(layer, HaltWatch(tmp_path))
        assert layer.calls == [("platform", True, "platform halt", "host:ops")]

    asyncio.run(body())


# -- halt timing of a worker --------------------------------------------------------


class Control:
    """Stand-in of flow-control that always has a step to hand out."""

    def __init__(self) -> None:
        self.posts: list[tuple[str, float]] = []
        self.n = 0

    async def post(self, path: str, body: dict[str, Any], limit_s: float = 10.0) -> Any:
        self.posts.append((path, time.monotonic()))
        if path == "claim":
            self.n += 1
            step = {"proof": f"p{self.n}", "call": {"type": "demo/write@1", "run_id": self.n}}
            return {"claims": [step] * min(1, int(body["slots"]))}
        if path == "evaluations/claim":
            return {"evaluation": None}
        if path == "notifications/claim":
            return {"deliveries": []}
        if path == "compensations/claim":
            return {"compensation": None}
        if path == "trials/claim":
            return {"trial_read": None}
        return {}


class Caller:
    """Stand-in of the provider call: records when a write began."""

    def __init__(self) -> None:
        self.begun: list[float] = []
        self.wanted = 0
        self.reached = asyncio.Event()

    async def at_least(self, count: int) -> None:
        """Return once ``count`` calls have begun."""
        self.wanted = count
        self.reached.clear()
        if len(self.begun) < count:
            await asyncio.wait_for(self.reached.wait(), 5.0)

    async def call(self, step: dict[str, Any], proof: str) -> StepResult:
        self.begun.append(time.monotonic())
        if len(self.begun) >= self.wanted:
            self.reached.set()
        await asyncio.sleep(0.01)
        return StepResult(Outcome.OK, {})


def test_halt_timing_no_step_begins_after_the_halt_is_set(tmp_path: Path) -> None:
    """Halt timing (FLO-55-A1, PLT-61-A1 as changed by 39): from the return
    of the command that sets the halt, no step begins and nothing is claimed
    or marked any more; the limit is 10 s, the worker stops at its next
    check."""

    async def body() -> None:
        control, caller = Control(), Caller()
        worker = RemoteWorker(
            control,  # type: ignore[arg-type]
            caller,  # type: ignore[arg-type]
            slots=2,
            poll_s=0.02,
            notifications=True,
            halt=HaltWatch(tmp_path),
        )
        stop = asyncio.Event()
        running = asyncio.create_task(worker.run(stop, drain_s=1.0))
        await caller.at_least(3)  # steps run before the halt
        write_state(tmp_path)
        halted_at = time.monotonic()
        await asyncio.sleep(0.6)
        stop.set()
        await running

        late = [t - halted_at for t in caller.begun if t > halted_at]
        assert not late or max(late) < LIMIT_S
        # Stricter than the limit: nothing at all after the next check.
        assert late == []
        after = [path for path, t in control.posts if t > halted_at]
        taken = {"claim", "mark", "notifications/claim", "compensations/claim", "trials/claim"}
        assert not taken & set(after)

        # Lifting the halt: the worker claims and executes again.
        before = len(caller.begun)
        write_state(tmp_path, active=False, reason="closed")
        stop = asyncio.Event()
        running = asyncio.create_task(worker.run(stop, drain_s=1.0))
        await caller.at_least(before + 1)
        stop.set()
        await running

    asyncio.run(body())


def test_a_step_claimed_before_the_halt_is_not_marked_after_it(tmp_path: Path) -> None:
    """The halt falls between claim and mark: no mark, no call, no report."""

    async def body() -> None:
        control, caller = Control(), Caller()
        worker = RemoteWorker(control, caller, halt=HaltWatch(tmp_path))  # type: ignore[arg-type]
        write_state(tmp_path)
        await worker.run_step({"proof": "p", "call": {"type": "demo/write@1", "run_id": 1}})
        assert control.posts == []
        assert caller.begun == []

    asyncio.run(body())


def test_a_worker_without_a_halt_folder_works_as_before(tmp_path: Path) -> None:
    async def body() -> None:
        control, caller = Control(), Caller()
        worker = RemoteWorker(control, caller, slots=1)  # type: ignore[arg-type]
        assert await worker.round() >= 1
        await worker.idle()
        assert len(caller.begun) == 1

    asyncio.run(body())
