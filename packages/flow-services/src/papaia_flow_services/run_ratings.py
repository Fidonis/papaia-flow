"""Thumbs up and down on the result of a run, passed on to the collector of
traces (ADR 0245; trace contract, version 1).

Only flow-control decides here. A run can be rated while it has succeeded with
a model, has a trace of its own that may still leave something
(:mod:`papaia_flow_services.trace_modes`) and there is a receiver of ratings
(``FLOW_TRACE_RATINGS_SECRET_FILE``). flow-api asks whether the person sees its
result; the receiver cannot tell.

**Not who rated.** Flow keeps one rating per run, the last one, without who gave it
or when. Whoever knows who sees the run may still guess it. The operations are
neither stored under the idempotency key of the caller nor an entry of the audit:
both would name the person beside the run.

**Nobody waits.** What leaves is the trace id and ``up``, ``down`` or
``withdrawn``. It waits in the memory of flow-control for at most an hour
and is lost with a restart, so the console thanks and never says "saved".
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import secrets
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Final

import asyncpg
import httpx

from papaia_flow_access.matrix import Action
from papaia_flow_contract.tracing import ALL_ENDED_S, SEND_S, TraceContext
from papaia_flow_definition.schema import MODEL_TYPES
from papaia_flow_engine.interface import RunNotFoundError, RunView
from papaia_flow_interpreter.planner import base_type
from papaia_flow_services import trace_modes
from papaia_flow_services.guard import payload_view
from papaia_flow_services.problems import ApiError

if TYPE_CHECKING:
    from papaia_flow_services.api import Call, FlowApi

log = logging.getLogger("papaia.flow.traces")

WITHDRAWN: Final = "withdrawn"
RATINGS: Final = ("up", "down", WITHDRAWN)

QUEUE_MAX = 1000
# The receiver waits no longer for a trace either.
MAX_AGE_S = 3600.0
# Ratings that fail one after the other before the receiver gets a pause, and
# the pause, which doubles up to the longest.
FAILED_IN_A_ROW = 3
FIRST_PAUSE_S, LONGEST_PAUSE_S = 1.0, 300.0
# Answers that stay the same however often the rating is sent.
_REFUSED = frozenset({400, 404, 405, 413, 415, 422})

# After the stop, counted from it: asking what may still leave runs beside the last
# work for the traces (``tracing.END_S``) and ends before it. The last try ends
# so that with :data:`CLOSE_S` all of it has ended after ``tracing.ALL_ENDED_S``, which is
# within ``SEND_S``, for which an answer holds.
LAST_ASK_S, CLOSE_S = 1.0, 0.3
LAST_TRY_UNTIL_S = ALL_ENDED_S - CLOSE_S - 0.1

# Whether this rating of a run may leave now; an error: not known, ask later.
May = Callable[[int, str], Awaitable[bool]]


@dataclass(frozen=True)
class _Waiting:
    run_id: int
    rating: str
    since: float


@dataclass
class Sender:
    """Sends ratings one by one, of each trace only the newest."""

    http: httpx.AsyncClient
    url: str
    may: May
    clock: Callable[[], float] = time.monotonic
    _queue: dict[str, _Waiting] = field(default_factory=dict)
    _added: asyncio.Event = field(default_factory=asyncio.Event)
    _away: bool = False
    # When the process was told to stop (the clock of the event loop).
    _stopped: float = 0.0

    @property
    def waiting(self) -> int:
        return len(self._queue)

    def add(self, run_id: int, trace_id: str, rating: str) -> None:
        """Queue the rating; it only joins a queue, nothing waits for it."""
        before = self._queue.get(trace_id)
        if before is None and len(self._queue) >= QUEUE_MAX:
            log.warning("rating of a run dropped: too many wait")
            return
        since = before.since if before is not None else self.clock()
        self._queue[trace_id] = _Waiting(run_id, rating, since)
        self._added.set()

    async def flush(self) -> bool:
        """Try each waiting rating once, until several fail in a row. True when
        none is left."""
        failed, tried = 0, set[str]()
        while True:
            self._expire()
            trace_id = next((t for t in self._queue if t not in tried), None)
            if trace_id is None or failed >= FAILED_IN_A_ROW:
                break
            entry = self._queue[trace_id]
            problem, again = await self._send(trace_id, entry)
            if problem and not self._away:
                # Once until it works again, not once per rating.
                self._away = True
                log.warning("rating of a run not taken: %s", problem)
            if again:
                # Behind the others, so that it does not hold them up.
                tried.add(trace_id)
                self._queue[trace_id] = self._queue.pop(trace_id)
                failed += 1
                continue
            failed = 0
            if not problem:
                self._away = False
            # One that was changed meanwhile stays and leaves next.
            if self._queue[trace_id] is entry:
                del self._queue[trace_id]
        return not self._queue

    def _expire(self) -> None:
        old = [t for t, e in self._queue.items() if self.clock() - e.since > MAX_AGE_S]
        for trace_id in old:
            del self._queue[trace_id]
        if old:
            log.warning("%d ratings of runs dropped: not taken for an hour", len(old))

    async def _send(self, trace_id: str, entry: _Waiting) -> tuple[str, bool]:
        """What kept the rating from being taken, and whether to try again.
        Asking and sending end together after ``SEND_S``, so that switching the
        traces off holds once it is answered (ADR 0240)."""
        try:
            async with asyncio.timeout(SEND_S):
                if not await self.may(entry.run_id, entry.rating):
                    return "", False
                body = {"trace_id": trace_id, "rating": entry.rating}
                answer = await self.http.post(self.url, json=body, timeout=SEND_S)
        except Exception as exc:  # noqa: BLE001 - it concerns the rating alone
            return type(exc).__name__, True
        if answer.is_success:
            return "", False
        return f"status {answer.status_code}", answer.status_code not in _REFUSED

    async def run(self, stop: asyncio.Event) -> None:
        """Send in the background until ``stop``, which also cuts off a request
        under way: the process gives up the lead only after this returns. Then
        :meth:`close` may try once more."""
        sending = asyncio.create_task(self._loop())
        try:
            await stop.wait()
        finally:
            sending.cancel()
            await asyncio.gather(sending, return_exceptions=True)
        self._stopped = asyncio.get_running_loop().time()
        await self._last_ask()

    async def _loop(self) -> None:
        pause = FIRST_PAUSE_S
        while True:
            self._added.clear()
            done = await self.flush()
            # A new rating does not wait for the end of the pause.
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(None if done else pause):
                    await self._added.wait()
            pause = FIRST_PAUSE_S if done else min(pause * 2, LONGEST_PAUSE_S)

    async def _last_ask(self) -> None:
        """While the database is still open: what may leave with the last try.
        What is not known by then stays."""
        known: set[tuple[int, str]] = set()
        with contextlib.suppress(Exception):
            async with asyncio.timeout(LAST_ASK_S):
                for entry in list(self._queue.values()):
                    if await self.may(entry.run_id, entry.rating):
                        known.add((entry.run_id, entry.rating))

        async def answered(run_id: int, rating: str) -> bool:
            return (run_id, rating) in known

        self.may = answered

    async def close(self) -> None:
        """One last try for what waits, once the process no longer leads."""
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout_at(self._stopped + LAST_TRY_UNTIL_S):
                await self.flush()
        if self._queue:
            log.warning("%d ratings of runs lost at the stop", len(self._queue))
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(CLOSE_S):
                await self.http.aclose()


# Held while the rating of one run is kept or removed.
_LOCK = "SELECT pg_advisory_xact_lock(hashtext('flow-run-rating'), hashtext($1))"


async def forget(pool: asyncpg.Pool, run_id: int) -> None:
    """The run has been erased: its rating goes too. Waits for one that is
    being kept right now; a later one finds the run erased."""
    async with pool.acquire() as con, con.transaction():
        await con.execute(_LOCK, str(run_id))
        await con.execute("DELETE FROM flow_api.run_ratings WHERE run_id = $1", run_id)


@dataclass
class RunRatings:
    """The ratings as flow-control decides about them."""

    pool: asyncpg.Pool
    layer: Any
    modes: trace_modes.TraceModes
    # None without a receiver of ratings: no run can be rated.
    sender: Sender | None = None
    # The order in which ratings are kept is the one in which they leave.
    _one: asyncio.Lock = field(default_factory=asyncio.Lock)

    async def _trace(self, run_id: int) -> str | None:
        """The trace of a run that can be rated, else None."""
        try:
            view: RunView = await self.layer.run(run_id)
        except RunNotFoundError:
            return None
        own = TraceContext.parse(view.own_trace)
        gone = view.erased_at is not None or view.restricted
        if own is None or gone or view.state != "succeeded" or not _by_a_model(view):
            return None
        if run_id not in await trace_modes.traced(self.pool, [run_id]):
            return None
        return own.trace_id

    async def may_leave(self, run_id: int, rating: str) -> bool:
        """Asked right before sending: erased, held or switched off meanwhile?
        Nor does a rating leave that another one has replaced, perhaps at the
        flow-control that leads now."""
        kept = await self._kept(run_id)
        return (kept or WITHDRAWN) == rating and await self._trace(run_id) is not None

    async def _kept(self, run_id: int) -> str | None:
        rating: str | None = await self.pool.fetchval(
            "SELECT rating FROM flow_api.run_ratings WHERE run_id = $1", run_id
        )
        return rating

    async def of(self, run_id: int) -> dict[str, Any]:
        if self.sender is None or await self._trace(run_id) is None:
            return _shown(run_id, None, rateable=False)
        return _shown(run_id, await self._kept(run_id))

    async def rate(self, run_id: int, rating: str) -> dict[str, Any]:
        """Keep ``rating`` for the page of the run and pass it on."""
        if rating not in RATINGS:
            raise ApiError("FLOW-API-INVALID-REQUEST", "rating is up, down or withdrawn")
        sender = self.sender
        kept = None if rating == WITHDRAWN else rating
        async with self._one:
            async with self.pool.acquire() as con, con.transaction():
                await con.execute(_LOCK, str(run_id))
                trace_id = await self._trace(run_id) if sender is not None else None
                if sender is None or trace_id is None:
                    raise ApiError("FLOW-API-NOT-FOUND", "the run cannot be rated")
                if kept is None:
                    await con.execute("DELETE FROM flow_api.run_ratings WHERE run_id = $1", run_id)
                else:
                    await con.execute(
                        "INSERT INTO flow_api.run_ratings (run_id, rating) VALUES ($1, $2)"
                        " ON CONFLICT (run_id) DO UPDATE SET rating = EXCLUDED.rating",
                        run_id,
                        kept,
                    )
            sender.add(run_id, trace_id, rating)
        return _shown(run_id, kept)


def _by_a_model(view: RunView) -> bool:
    return any(
        s.status == "succeeded" and base_type(s.type or "") in MODEL_TYPES for s in view.steps
    )


def _shown(run_id: int, rating: str | None, *, rateable: bool = True) -> dict[str, Any]:
    return {"run_id": run_id, "rateable": rateable, "rating": rating}


# -- commands of flow-control --------------------------------------------------------------

# Neither stored with their answer nor governed: no trace of the caller stays.
UNSTORED = frozenset({"get_run_rating", "rate_run"})


def commands(
    ratings: Callable[[], RunRatings | None],
) -> dict[str, Callable[[dict[str, Any]], Awaitable[Any]]]:
    """``ratings``: those of this process; None without a receiver."""

    async def get(args: dict[str, Any]) -> dict[str, Any]:
        run_id, kept = int(args["run_id"]), ratings()
        return _shown(run_id, None, rateable=False) if kept is None else await kept.of(run_id)

    async def rate(args: dict[str, Any]) -> dict[str, Any]:
        kept = ratings()
        if kept is None:
            raise ApiError("FLOW-API-NOT-FOUND", "no receiver of ratings")
        return await kept.rate(int(args["run_id"]), str(args["rating"]))

    return {"get_run_rating": get, "rate_run": rate}


# -- operations of the API ----------------------------------------------------------------

_PATH = "/runs/{run_id}/rating"

# Keyword arguments of the operations (``papaia_flow_services.api.Op``).
OPERATIONS: tuple[dict[str, Any], ...] = (
    {
        "method": "GET",
        "path": _PATH,
        "name": "get_run_rating",
        "resource": "runs",
        "summary": "The rating of the result of a run, the same for everybody, and whether the run"
        " can be rated (ADR 0245)",
        "action": Action.VIEW_RUN_METADATA,
    },
    {
        "method": "PUT",
        "path": _PATH,
        "name": "rate_run",
        "resource": "runs",
        # Not ``writes``: the stored request would name the person beside the
        # run. Sent twice it says the same.
        "summary": "Rate the result of a run or take the rating back; the last one counts;"
        " 404 for a run that cannot be rated (ADR 0245)",
        "action": Action.VIEW_RUN_METADATA,
        "body": {
            "type": "object",
            "required": ["rating"],
            "additionalProperties": False,
            "properties": {"rating": {"enum": list(RATINGS)}},
        },
    },
)


async def _with_result(api: FlowApi, call: Call) -> int:
    """The run of the path if the caller sees its result, by a right of their
    own. Who sees only when it ran, such as an auditor, cannot judge it."""
    view = await api._visible_run(call)
    if payload_view(call.guard, api._run(view), breakglass=False) != "full":
        raise ApiError("FLOW-API-NOT-FOUND", "the result is not shown")
    return int(view.run_id)


async def get_run_rating(api: FlowApi, call: Call) -> tuple[int, Any]:
    run_id = await _with_result(api, call)
    if not api.collector or call.principal.service:
        return 200, _shown(run_id, None, rateable=False)
    args = {"run_id": run_id}
    return 200, await api.control.send("get_run_rating", args, secrets.token_hex(32))


async def rate_run(api: FlowApi, call: Call) -> tuple[int, Any]:
    run_id, rating = await _with_result(api, call), call.body.get("rating")
    if call.principal.service or not call.principal.person_id:
        raise ApiError("FLOW-API-FORBIDDEN", "a rating needs a person")
    if rating not in RATINGS or set(call.body) != {"rating"}:
        raise ApiError("FLOW-API-INVALID-REQUEST", "rating is up, down or withdrawn")
    if not api.collector:
        raise ApiError("FLOW-API-NOT-FOUND", "no collector of traces")
    args = {"run_id": run_id, "rating": rating}
    return 200, await api.control.send("rate_run", args, secrets.token_hex(32))


Handler = Callable[["FlowApi", "Call"], Awaitable[tuple[int, Any]]]
HANDLERS: dict[str, Handler] = {"get_run_rating": get_run_rating, "rate_run": rate_run}
