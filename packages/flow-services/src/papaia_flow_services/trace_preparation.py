"""Prepares the content of spans beside the steps of a worker (ADR 0242).

A step reports its result first. Its span has ended by then and waits here until
its content was looked through, which one thread does for the whole worker, one
call after the other in the order they ended. So what was found in an earlier
call of a run is known when a later one is looked through, and the loop of the
worker, with the heartbeats of its other steps, never waits for it.

Where that cannot be kept, the content is replaced: a call for which there is no
room, one that takes too much work, and one that is left at the stop. What
follows in that run is not known then. The measurements are always sent.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections import deque
from collections.abc import Awaitable, Callable, Collection, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

from papaia_flow_contract.tracing import Span
from papaia_flow_services.trace_content import MOST, CallContent, not_looked_through
from papaia_flow_services.trace_credentials import Search

log = logging.getLogger("papaia.flow.worker")

# Calls that wait, and the characters all of them may hold, those of small values counted
# as in ``trace_content.EACH``.
WAITING = 64
HELD_MOST = 8 * MOST
# Runs whose credentials a worker remembers, the latest.
RUNS = 500
# Runs of which is remembered what they are connected with.
CONNECTED = 20 * RUNS
# How long flow-control may take to say what the data of a run names.
ASK_S = 5.0
# How long the stop of a worker waits for what is left, before its last spans go.
STOP_S = 0.5


@dataclass(frozen=True)
class _Job:
    span: Span
    call: CallContent


@dataclass
class Preparation:
    """``send`` takes the finished spans; ``ask`` says what flow-control knows of the
    credentials of a run (:mod:`papaia_flow_services.trace_known`)."""

    send: Callable[[Span], None]
    ask: Callable[[int], Awaitable[Mapping[str, Any]]]
    # Calls that ended just now, as they are; and copies of those that are not too long.
    _new: deque[_Job] = field(default_factory=deque)
    _jobs: deque[_Job] = field(default_factory=deque)
    _runs: dict[int, Search] = field(default_factory=dict)
    # The oldest of the runs each run is connected with, once flow-control has said so.
    _oldest: dict[int, int] = field(default_factory=dict)
    _trimming: asyncio.Task[None] | None = None
    _task: asyncio.Task[None] | None = None
    _thread: ThreadPoolExecutor | None = None
    _copying: ThreadPoolExecutor | None = None

    def _search(self, job: _Job) -> Search:
        # Connected runs hand values to each other.
        run = self._oldest.get(job.span.run, job.span.run)
        search = self._runs.pop(run, None) or Search()
        self._runs[run] = search
        while len(self._runs) > RUNS:
            self._runs.pop(next(iter(self._runs)))
        return search

    def _connect(self, runs: Collection[int]) -> None:
        """Puts together what was found in runs before it was known that they belong
        together: an earlier question may have had no answer."""
        oldest = min(runs, default=0)
        for run in runs:
            before = self._oldest.pop(run, run)
            self._oldest[run] = oldest
            if before != oldest and (found := self._runs.pop(before, None)) is not None:
                self._runs.setdefault(oldest, Search()).join(found)
        while len(self._oldest) > CONNECTED:
            self._oldest.pop(next(iter(self._oldest)))

    def add(self, span: Span, call: CallContent) -> None:
        """A span that has ended. Nothing waits for it."""
        if len(self._new) + len(self._jobs) >= WAITING:
            self._give_up(_Job(span, call))
            return
        self._new.append(_Job(span, call))
        if self._trimming is None or self._trimming.done():
            self._trimming = asyncio.ensure_future(self._trim())

    async def _trim(self) -> None:
        """One call at a time, in a thread that does nothing else, so that a large value
        is let go soon and the loop does not copy it."""
        if self._copying is None:
            self._copying = ThreadPoolExecutor(1, thread_name_prefix="trace-copy")
        loop = asyncio.get_running_loop()
        while self._new:
            job = self._new[0]
            call: CallContent | None = None
            try:
                call = await loop.run_in_executor(self._copying, job.call.trimmed)
            except Exception as exc:  # noqa: BLE001 - a trace never stops a worker
                log.warning("content of a span not recorded: %s", type(exc).__name__)
            self._new.popleft()
            if call is None or call.size + sum(j.call.size for j in self._jobs) > HELD_MOST:
                self._give_up(job)
                continue
            self._jobs.append(_Job(job.span, call))
            if self._task is None or self._task.done():
                self._task = asyncio.ensure_future(self._work())

    def _give_up(self, job: _Job) -> None:
        self._search(job).lost = True
        job.span.content = not_looked_through(job.call)
        self.send(job.span)

    async def _told(self, job: _Job) -> CallContent:
        """The call with what flow-control knows; without an answer nothing of it shows."""
        try:
            answer = await self.ask(job.span.run)
            self._connect(answer.get("runs") or ())
            return job.call.told(answer)
        except Exception as exc:  # noqa: BLE001 - a trace never stops a worker
            log.warning("credentials of a run not asked for: %s", type(exc).__name__)
            return job.call

    async def _work(self) -> None:
        if self._thread is None:
            self._thread = ThreadPoolExecutor(1, thread_name_prefix="trace-content")
        loop = asyncio.get_running_loop()
        while self._jobs:
            job = self._jobs[0]
            job = _Job(job.span, await self._told(job))
            search = self._search(job)
            try:
                content: Any = await loop.run_in_executor(self._thread, job.call.look, search)
            except Exception as exc:  # noqa: BLE001 - a trace never stops a worker
                log.warning("content of a span not recorded: %s", type(exc).__name__)
                search.doubt = True
                content = not_looked_through(job.call)
            job.span.content = content
            self._jobs.popleft()
            self.send(job.span)

    async def settle(self, limit_s: float = STOP_S) -> None:
        """Wait for what is left, but no longer than ``limit_s``."""
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(limit_s):
                if self._trimming is not None:
                    await self._trimming
                if self._task is not None:
                    await self._task
        # The limit can end the wait for the one while the other still runs; neither may
        # touch what is given up below.
        left = [task for task in (self._trimming, self._task) if task is not None]
        for task in left:
            task.cancel()
        await asyncio.gather(*left, return_exceptions=True)
        for waiting in (self._jobs, self._new):
            while waiting:
                self._give_up(waiting.popleft())
        for thread in (self._thread, self._copying):
            if thread is not None:
                thread.shutdown(wait=False, cancel_futures=True)
        self._thread = self._copying = None
