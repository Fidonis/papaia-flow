"""The credentials that the data of a run names, for the worker that prepares its content
in debug (ADR 0242).

A value can go on without its name: into a later step, a subflow, the run above or a run that
continues this one, and from the data of an event. Who reads only the later text cannot know
it. So flow-control looks for named values in all that these connected runs have taken in,
and in what the calls of a run in debug were given, whichever worker made them.

The worker asks when it looks through a call, after its step has reported, so no step and no
claim waits for this. The data of a run can be long: it is looked through in one thread for
all runs. An answer that takes too long is none, and the worker then shows nothing.

These values are credentials in plain text. They are answered only to a worker that was
handed a step of that run, and only while the run is in debug with content. They stand in
memory alone, for a bounded number of runs and characters, and go soon after the run has
ended. They are in no claim, no log line and no error.
"""

from __future__ import annotations

import asyncio
import functools
import logging
from collections import deque
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

import asyncpg

from papaia_flow_engine.run_lines import brought, used
from papaia_flow_services.trace_content import learn_call, learn_texts
from papaia_flow_services.trace_credentials import KNOWN_MOST, Search

log = logging.getLogger("papaia.flow.traces")

# Connected runs looked at for one answer; a larger family is not known.
RUNS_MAX = 20
# Runs that are remembered, the latest.
REMEMBERED = 200
# The longest that all values of a run together may be.
CHARACTERS = 65_536
# Texts that wait for the thread; what comes on top is not known.
WAITING = 256
# How long an answer may take, and how long a run that has ended is remembered: its last
# step is prepared after its end.
ANSWER_S = 4.0
AFTER_S = 30.0


@dataclass
class _Run:
    search: Search = field(default_factory=Search)
    # What was looked at or waits for it (``run_lines.brought``).
    places: set[int] = field(default_factory=set)
    # The workers that were handed a step.
    workers: set[str] = field(default_factory=set)


@dataclass
class Known:
    pool: asyncpg.Pool
    _runs: dict[int, _Run] = field(default_factory=dict)
    # What waits for the thread. It gets one at a time: each handover can cost the loop a
    # few milliseconds while the thread is busy.
    _jobs: deque[tuple[Callable[[], Any], asyncio.Future[Any]]] = field(default_factory=deque)
    _task: asyncio.Task[None] | None = None
    _thread: ThreadPoolExecutor | None = None

    def handed(self, run_id: int, worker: str, config: Any, *, model: bool) -> None:
        """A step of a run in debug goes to ``worker``. Nothing waits for it."""
        run = self._run(run_id)
        run.workers.add(worker)
        self._learn(run, functools.partial(learn_call, config, model=model))

    def ended(self, run_id: int) -> None:
        if run_id in self._runs:
            asyncio.get_running_loop().call_later(AFTER_S, self._runs.pop, run_id, None)

    def close(self) -> None:
        if self._task is not None:
            self._task.cancel()
        while self._jobs:
            self._jobs.popleft()[1].cancel()
        if self._thread is not None:
            self._thread.shutdown(wait=False, cancel_futures=True)
            self._thread = None
        self._runs.clear()

    async def of(self, run_id: int, worker: str) -> dict[str, Any] | None:
        """``family``: the number the connected runs share, and ``known``: the values; None
        for not known, and for a worker that was handed no step of the run."""
        run = self._runs.get(run_id)
        if run is None or worker not in run.workers:
            return None
        try:
            async with asyncio.timeout(ANSWER_S):
                return await self._family(run_id)
        except Exception as exc:  # noqa: BLE001 - its text may hold a value
            log.warning("credentials of a run not looked for: %s", type(exc).__name__)
            return None

    async def _family(self, run_id: int) -> dict[str, Any] | None:
        family: dict[int, _Run] = {}
        todo = [run_id]
        while todo:
            number = todo.pop()
            if number in family:
                continue
            use = await used(self.pool, number)
            # 0: below a run that is not known.
            if use is None or use.above_run == 0 or len(family) >= RUNS_MAX:
                return None
            run = family[number] = self._run(number)
            given = await brought(self.pool, number, run.places)
            if given is None:
                return None
            if given:
                run.places |= given.keys()
                self._learn(run, functools.partial(learn_texts, list(given.values())))
            near = (use.retry_of, use.above_run, *(step.child for step in use.steps))
            todo += [other for other in near if other is not None]
        # After all that was handed in before.
        together = functools.partial(_together, [run.search for run in family.values()])
        known: list[str] | None = await self._add(together)
        for number, run in family.items():
            if not run.workers:  # not in debug itself: nobody says when it ends
                asyncio.get_running_loop().call_later(AFTER_S, self._forget, number)
        # The oldest run of a family has the lowest number.
        return None if known is None else {"family": min(family), "known": known}

    def _run(self, run_id: int) -> _Run:
        run = self._runs.pop(run_id, None) or _Run()
        self._runs[run_id] = run
        while len(self._runs) > REMEMBERED:
            self._runs.pop(next(iter(self._runs)))
        return run

    def _forget(self, run_id: int) -> None:
        if (run := self._runs.get(run_id)) is not None and not run.workers:
            del self._runs[run_id]

    def _learn(self, run: _Run, teach: Callable[[Search], None]) -> None:
        if len(self._jobs) >= WAITING:
            run.search.doubt = True
        else:
            self._add(functools.partial(_learn, run.search, teach))

    def _add(self, job: Callable[[], Any]) -> asyncio.Future[Any]:
        done: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        self._jobs.append((job, done))
        if self._task is None or self._task.done():
            self._task = asyncio.ensure_future(self._work())
        return done

    async def _work(self) -> None:
        if self._thread is None:
            self._thread = ThreadPoolExecutor(1, thread_name_prefix="trace-known")
        loop = asyncio.get_running_loop()
        while self._jobs:
            job, done = self._jobs.popleft()
            found = await loop.run_in_executor(self._thread, job)
            if not done.done():  # whoever asked may have given up
                done.set_result(found)


def _learn(search: Search, teach: Callable[[Search], None]) -> None:
    if not search.doubt:
        try:
            teach(search)
        except Exception as exc:  # noqa: BLE001 - its text may hold a value
            log.warning("data of a run not looked through: %s", type(exc).__name__)
            search.doubt = True
    if search.doubt or sum(map(len, search.known)) > CHARACTERS:
        search.doubt = True
        search.known.clear()  # nobody is told them


def _together(searches: list[Search]) -> list[str] | None:
    if any(search.doubt for search in searches):
        return None
    known = set[str]().union(*(search.known for search in searches))
    if len(known) > KNOWN_MOST or sum(map(len, known)) > CHARACTERS:
        return None
    return sorted(known)
