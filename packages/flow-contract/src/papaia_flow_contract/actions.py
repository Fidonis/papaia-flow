"""Back channel and callbacks of the Flow side (AR-57, AR-61, GW-59, P-29; ADR 0035).

Back channel: a provider that only connects outwards fetches its action
calls with ``GET /provider/v1/actions`` (long poll) and answers with
``POST /provider/v1/actions/{id}/result``. The worker that holds the step
enqueues the job through ``flow-control`` and waits for the answer:

* not fetched within ``fetch_wait_s`` (GW-59, 5 min, at most until the
  deadline of the call): ``provider_unavailable``;
* fetched, but the deadline passed or the instance lost its session
  (disturbed heartbeat, closed) before an answer: the lease is lost; a
  ``safe`` or ``idempotent`` job is assigned again (``reassign``), an
  ``at_most_once`` job ends as ``unknown_outcome`` and the run goes to
  review. A late answer is refused with ``stale_lease``.

Callbacks: an asynchronous action answers ``accepted``; its final answer
arrives at ``POST /provider/v1/callbacks/{id}`` with a one-time token that is
valid until the deadline of the step and bound to the provider of the call.
Only the hash of the token is stored.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import hashlib
import hmac
import secrets
import time
from dataclasses import dataclass
from typing import Any

import asyncpg

from papaia_flow_contract import ingress as ing

FETCH_WAIT_S = 300.0  # GW-59 default
FETCH_WAIT_MAX_S = 24 * 3600.0  # GW-59 upper bound
FETCH_MAX = 100
LONG_POLL_MAX_S = 30.0
ANSWER_STATUS = ("succeeded", "accepted", "failed", "running", "cancelled")
_PURGE = (
    "DELETE FROM flow_providers.delivery_ids"
    " WHERE seen_at < clock_timestamp() - interval '24 hours'",
    "DELETE FROM flow_providers.action_jobs"
    " WHERE deadline < clock_timestamp() - interval '24 hours'",
    "DELETE FROM flow_providers.callbacks WHERE deadline < clock_timestamp() - interval '24 hours'",
    "DELETE FROM flow_providers.executions WHERE expires_at < clock_timestamp()",
)

# Time after the step's deadline in which an upload may still be bound to the
# execution; a call that outlives its deadline is not answered anyway.
EXECUTION_GRACE_S = 60.0


def execution_id(run_id: int, step_id: str, attempt: int) -> str:
    """The execution id of one attempt of a step, as the provider sees it."""
    return f"{run_id}:{step_id}:{attempt}"[:128]


@dataclass(frozen=True)
class Job:
    id: str
    action: str
    call: dict[str, Any]


@dataclass(frozen=True)
class Answer:
    """Final state of a job or callback as the waiting worker sees it.

    ``state``: ``answered``, ``provider_unavailable``, ``reassign``,
    ``unknown_outcome``, ``cancelled`` or ``expired``.
    """

    state: str
    answer: dict[str, Any] | None


def _hash(token: str) -> bytes:
    return hashlib.sha256(token.encode("utf-8")).digest()


def _check_answer(answer: Any) -> dict[str, Any]:
    if not isinstance(answer, dict) or answer.get("status") not in ANSWER_STATUS:
        raise ing.BadRequestError("invalid_answer", "ActionAnswer with a known status")
    return answer


def _json(value: Any) -> Any:
    """A jsonb document as decoded by the pool codec (never a JSON string)."""
    if isinstance(value, str):
        raise TypeError("jsonb document stored as a JSON string")
    return value


@dataclass(frozen=True)
class PgActions:
    pool: asyncpg.Pool
    poll_step_s: float = 0.25

    # -- worker side (flow-control) ---------------------------------------------

    async def enqueue(
        self,
        provider: str,
        action: str,
        call: dict[str, Any],
        *,
        run_id: int,
        fence: int,
        repeatability: str,
        deadline: dt.datetime,
        fetch_wait_s: float = FETCH_WAIT_S,
    ) -> str:
        if not 0 <= fetch_wait_s <= FETCH_WAIT_MAX_S:
            raise ValueError("GW-59: the fetch wait is at most 24 h")
        job_id = secrets.token_urlsafe(16)
        fetch_by = min(deadline, dt.datetime.now(dt.UTC) + dt.timedelta(seconds=fetch_wait_s))
        await self.pool.execute(
            "INSERT INTO flow_providers.action_jobs (id, provider, action, call, run_id, fence,"
            " repeatability, fetch_by, deadline) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)",
            job_id,
            provider,
            action,
            call,
            run_id,
            fence,
            repeatability,
            fetch_by,
            deadline,
        )
        return job_id

    async def job_owner(self, job_id: str) -> tuple[int, int] | None:
        """Run and fence of the step that enqueued the job."""
        row = await self.pool.fetchrow(
            "SELECT run_id, fence FROM flow_providers.action_jobs WHERE id = $1", job_id
        )
        return None if row is None else (row["run_id"], row["fence"])

    async def callback_owner(self, callback_id: str) -> tuple[int, int] | None:
        row = await self.pool.fetchrow(
            "SELECT run_id, fence FROM flow_providers.callbacks WHERE id = $1", callback_id
        )
        return None if row is None else (row["run_id"], row["fence"])

    async def cancel(self, job_id: str) -> None:
        await self.pool.execute(
            "UPDATE flow_providers.action_jobs SET state = 'cancelled'"
            " WHERE id = $1 AND state IN ('queued', 'fetched')",
            job_id,
        )

    async def _settle(self, job_id: str) -> Answer | None:
        async with self.pool.acquire() as con, con.transaction():
            row = await con.fetchrow(
                "SELECT j.state, j.answer, j.repeatability, j.fetched_at,"
                " j.fetch_by <= clock_timestamp() AS fetch_late,"
                " j.deadline <= clock_timestamp() AS late,"
                " coalesce(i.disturbed OR i.closed, false) AS gone"
                " FROM flow_providers.action_jobs j"
                " LEFT JOIN flow_providers.instances i ON i.id = j.instance"
                " WHERE j.id = $1 FOR UPDATE OF j",
                job_id,
            )
            if row is None:
                raise ing.NotFoundError("unknown_job", job_id)
            state = row["state"]
            if state == "answered":
                return Answer("answered", _json(row["answer"]))
            if state == "cancelled":
                return Answer("cancelled", None)
            expired = state == "expired"
            if state == "queued" and row["fetch_late"]:
                expired = True
            if state == "fetched" and (row["late"] or row["gone"]):
                expired = True
            if not expired:
                return None
            if state != "expired":
                await con.execute(
                    "UPDATE flow_providers.action_jobs SET state = 'expired' WHERE id = $1", job_id
                )
            if row["fetched_at"] is None:
                return Answer("provider_unavailable", None)
            if row["repeatability"] == "at_most_once":
                return Answer("unknown_outcome", None)
            return Answer("reassign", None)

    async def wait_job(self, job_id: str, wait_s: float) -> Answer | None:
        """Final state of a job, or ``None`` if it is still open after ``wait_s``."""
        deadline = time.monotonic() + max(0.0, min(wait_s, LONG_POLL_MAX_S))
        while True:
            answer = await self._settle(job_id)
            if answer is not None or time.monotonic() >= deadline:
                return answer
            await asyncio.sleep(min(self.poll_step_s, max(0.0, deadline - time.monotonic())))

    async def open_callback(
        self, provider: str, *, run_id: int, fence: int, deadline: dt.datetime
    ) -> tuple[str, str]:
        """Id and one-time token of a callback (P-29); only the hash is stored."""
        callback_id = secrets.token_urlsafe(16)
        token = secrets.token_urlsafe(32)
        await self.pool.execute(
            "INSERT INTO flow_providers.callbacks (id, token_hash, provider, run_id, fence,"
            " deadline) VALUES ($1, $2, $3, $4, $5, $6)",
            callback_id,
            _hash(token),
            provider,
            run_id,
            fence,
            deadline,
        )
        return callback_id, token

    async def wait_callback(self, callback_id: str, wait_s: float) -> Answer | None:
        deadline = time.monotonic() + max(0.0, min(wait_s, LONG_POLL_MAX_S))
        while True:
            row = await self.pool.fetchrow(
                "SELECT answer, deadline <= clock_timestamp() AS late"
                " FROM flow_providers.callbacks WHERE id = $1",
                callback_id,
            )
            if row is None:
                raise ing.NotFoundError("unknown_callback", callback_id)
            if row["answer"] is not None:
                return Answer("answered", _json(row["answer"]))
            if row["late"]:
                return Answer("expired", None)
            if time.monotonic() >= deadline:
                return None
            await asyncio.sleep(min(self.poll_step_s, max(0.0, deadline - time.monotonic())))

    async def grant_execution(self, provider: str, execution: str, deadline: dt.datetime) -> None:
        """Record that ``execution`` is handed to ``provider`` until shortly
        after ``deadline``; only that provider may bind uploads to it (ADR 0080).
        An execution handed to another provider before keeps its provider."""
        await self.pool.execute(
            "INSERT INTO flow_providers.executions (execution, provider, expires_at)"
            " VALUES ($1, $2, $3::timestamptz + make_interval(secs => $4::float8))"
            " ON CONFLICT (execution) DO UPDATE SET expires_at = EXCLUDED.expires_at"
            " WHERE flow_providers.executions.provider = EXCLUDED.provider",
            execution,
            provider,
            deadline,
            EXECUTION_GRACE_S,
        )

    async def purge(self) -> int:
        """Delete delivery ids, jobs and callbacks older than their windows."""
        total = 0
        for statement in _PURGE:
            result = await self.pool.execute(statement)
            total += int(result.split()[-1])
        return total

    # -- provider side (flow-ingress, later flow-edge) ----------------------------

    async def fetch(self, instance: ing.Instance, max_jobs: int, wait_s: float) -> list[Job]:
        """Lease up to ``max_jobs`` queued jobs of the provider to ``instance``."""
        max_jobs = max(1, min(FETCH_MAX, max_jobs))
        deadline = time.monotonic() + max(0.0, min(wait_s, LONG_POLL_MAX_S))
        while True:
            rows = await self.pool.fetch(
                "UPDATE flow_providers.action_jobs SET state = 'fetched', instance = $2,"
                " fetched_at = clock_timestamp() WHERE id IN ("
                " SELECT id FROM flow_providers.action_jobs WHERE provider = $1"
                " AND state = 'queued' AND fetch_by > clock_timestamp()"
                " ORDER BY created_at LIMIT $3 FOR UPDATE SKIP LOCKED)"
                " RETURNING id, action, call, created_at",
                instance.provider,
                instance.id,
                max_jobs,
            )
            if rows or time.monotonic() >= deadline:
                rows = sorted(rows, key=lambda r: r["created_at"])
                return [Job(r["id"], r["action"], _json(r["call"])) for r in rows]
            await asyncio.sleep(min(self.poll_step_s, max(0.0, deadline - time.monotonic())))

    async def answer(self, instance: ing.Instance, job_id: str, answer: Any) -> None:
        answer = _check_answer(answer)
        async with self.pool.acquire() as con, con.transaction():
            row = await con.fetchrow(
                "SELECT state, instance, deadline > clock_timestamp() AS valid"
                " FROM flow_providers.action_jobs WHERE id = $1 AND provider = $2 FOR UPDATE",
                job_id,
                instance.provider,
            )
            if row is None:
                raise ing.NotFoundError("unknown_job", job_id)
            if row["state"] != "fetched" or row["instance"] != instance.id or not row["valid"]:
                raise ing.ConflictError("stale_lease", "the job is no longer leased to you")
            await con.execute(
                "UPDATE flow_providers.action_jobs SET state = 'answered', answer = $2,"
                " answered_at = clock_timestamp() WHERE id = $1",
                job_id,
                answer,
            )

    async def callback(self, callback_id: str, token: str, provider: str, answer: Any) -> None:
        answer = _check_answer(answer)
        async with self.pool.acquire() as con, con.transaction():
            row = await con.fetchrow(
                "SELECT token_hash, provider, used_at, deadline > clock_timestamp() AS valid"
                " FROM flow_providers.callbacks WHERE id = $1 FOR UPDATE",
                callback_id,
            )
            if row is None:
                raise ing.NotFoundError("unknown_callback", callback_id)
            if not hmac.compare_digest(bytes(row["token_hash"]), _hash(token)):
                raise ing.UnauthorizedError("invalid_token")
            if row["provider"] != provider:
                raise ing.ForbiddenError("wrong_provider", "callback of another provider")
            if row["used_at"] is not None:
                raise ing.ConflictError("callback_used", "the token was used")
            if not row["valid"]:
                raise ing.ForbiddenError("callback_expired", "the deadline of the step passed")
            await con.execute(
                "UPDATE flow_providers.callbacks SET used_at = clock_timestamp(), answer = $2"
                " WHERE id = $1",
                callback_id,
                answer,
            )
