"""Answers to the callers of webhooks (ADR 0121): the store and the wait.

The path of an answer:

1. The receiver of the webhook delivers the event as today; Flow persists it
   before anything else (OP-36). Only then does the receiver ask
   ``GET /provider/v1/answers`` and hold the caller.
2. The run the event started reaches an ``answer`` step; flow-control
   executes it itself and calls :meth:`AnswerStore.record`. The first answer
   of the event wins (key of deduplication); later ones are recorded in the
   audit and ignored.
3. flow-ingress waits (:class:`AnswerWaits`) by polling the row of the event
   with a bounded step, at most the ``timeout_s`` of the declaration and the
   ceiling of the installation (GW-05). The answer belongs to the event the
   receiver delivered on its own subscription; no other key reaches it.
4. When the run ends without an answer, or the event starts no run,
   flow-control marks the event ``ended`` (:meth:`AnswerStore.ended`) and the
   receiver sends the fallback at once instead of after the wait.

Bounds of waiting callers: per subscription and per installation; over the
bound the wait returns ``busy`` at once and the receiver sends the fallback.
The event was accepted, so the caller is not asked to try again.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import asyncpg

from papaia_flow_contract import answer as rules
from papaia_flow_contract import ingress as ing
from papaia_flow_contract.metrics import LabelRefusedError, Registry

WAITS_PER_SUBSCRIPTION = 20
WAITS_TOTAL = 100
WAITS_PER_SUBSCRIPTION_KRITIS = 10
WAITS_TOTAL_KRITIS = 50
STEP_S = 0.1
# An event waits this long after its acceptance for the end mark of
# flow-control; later the wait has ended anyway.
SETTLE_WINDOW_S = rules.TIMEOUT_MAX_S + 5


@dataclass(frozen=True)
class Caller:
    """The caller that waits for the answer of a run: the event that started it."""

    subscription: str
    source: str
    event_id: str
    policy: rules.Policy


@dataclass(frozen=True)
class Recorded:
    # answered | already_answered | no_caller | refused
    status: str
    subscription: str | None = None
    digest: str | None = None


@dataclass
class AnswerStore:
    """Writes of flow-control: answers, end marks, purge."""

    pool: asyncpg.Pool
    keep_s: float = float(rules.KEEP_S)

    async def caller(self, run_id: int) -> Caller | None:
        """The waiting caller of ``run_id``: the event that started the run,
        when its subscription declares ``mode: step``."""
        row = await self.pool.fetchrow(
            "SELECT e.subscription, e.source, e.event_id, s.config"
            " FROM flow_providers.events e"
            " JOIN flow_providers.subscriptions s ON s.id = e.subscription"
            " WHERE e.run_id = $1 ORDER BY e.seq LIMIT 1",
            run_id,
        )
        if row is None:
            return None
        try:
            policy = rules.policy(row["config"])
        except rules.AnswerError:
            return None
        if policy is None or policy.mode != "step":
            return None
        return Caller(row["subscription"], row["source"], row["event_id"], policy)

    async def record(
        self,
        run_id: int,
        step: str,
        answer: rules.Answer,
        *,
        admit: Callable[[rules.Policy], bool] | None = None,
    ) -> Recorded:
        """Keep the answer of ``step`` for the caller of ``run_id``; the first
        one wins. ``admit`` decides whether the run may answer the audience
        of the declaration (data class); a refusal records nothing."""
        caller = await self.caller(run_id)
        if caller is None:
            return Recorded("no_caller")
        event = {"event": caller.event_id, "run": run_id, "step": step}
        if admit is not None and not admit(caller.policy):
            await self._audit(caller.subscription, "answer_refused", event)
            return Recorded("refused", caller.subscription)
        async with self.pool.acquire() as con, con.transaction():
            inserted = await con.fetchval(
                "INSERT INTO flow_providers.answers (source, event_id, subscription, outcome,"
                " run_id, step, status, media_type, headers, body, digest, expires_at)"
                " VALUES ($1, $2, $3, 'answered', $4, $5, $6, $7, $8, $9, $10,"
                " clock_timestamp() + make_interval(secs => $11))"
                " ON CONFLICT (source, event_id) DO NOTHING RETURNING true",
                caller.source,
                caller.event_id,
                caller.subscription,
                run_id,
                step,
                answer.status,
                answer.media_type,
                dict(answer.headers),
                answer.body,
                answer.digest,
                self.keep_s,
            )
            if inserted:
                detail = {
                    **event,
                    "status": answer.status,
                    "size": len(answer.body),
                    "digest": answer.digest,
                }
                await self._audit(caller.subscription, "answered", detail, con)
                return Recorded("answered", caller.subscription, answer.digest)
            kept = await con.fetchrow(
                "SELECT outcome, run_id, step, digest FROM flow_providers.answers"
                " WHERE source = $1 AND event_id = $2",
                caller.source,
                caller.event_id,
            )
        if kept is not None and (kept["outcome"], kept["run_id"], kept["step"]) == (
            "answered",
            run_id,
            step,
        ):
            # A repeated attempt of the same step: the same answer.
            return Recorded("answered", caller.subscription, kept["digest"])
        await self._audit(caller.subscription, "answer_ignored", {**event, "digest": answer.digest})
        return Recorded("already_answered", caller.subscription)

    async def ended(self, source: str, event_id: str, subscription: str, reason: str) -> bool:
        """Mark the event: no answer will come (the run ended without one,
        or no run started). True when the mark is new."""
        done = await self.pool.fetchval(
            "INSERT INTO flow_providers.answers (source, event_id, subscription, outcome,"
            " reason, expires_at) VALUES ($1, $2, $3, 'ended', $4,"
            " clock_timestamp() + make_interval(secs => $5))"
            " ON CONFLICT (source, event_id) DO NOTHING RETURNING true",
            source,
            event_id,
            subscription,
            reason,
            self.keep_s,
        )
        return bool(done)

    async def open_events(self, limit: int = 200) -> list[asyncpg.Record]:
        """Events of the last :data:`SETTLE_WINDOW_S` whose subscription
        waits for an answer and that have neither answer nor end mark."""
        rows: list[asyncpg.Record] = await self.pool.fetch(
            "SELECT e.source, e.event_id, e.subscription, e.run_id, e.consumed"
            " FROM flow_providers.events e"
            " JOIN flow_providers.subscriptions s ON s.id = e.subscription"
            " WHERE e.received_at > clock_timestamp() - make_interval(secs => $1)"
            " AND s.config->'answer'->>'mode' = 'step'"
            " AND NOT EXISTS (SELECT 1 FROM flow_providers.answers a"
            "  WHERE a.source = e.source AND a.event_id = e.event_id)"
            " ORDER BY e.seq LIMIT $2",
            float(SETTLE_WINDOW_S),
            limit,
        )
        return rows

    async def purge(self) -> int:
        """Delete the answers whose time ran out."""
        rows = await self.pool.fetch(
            "DELETE FROM flow_providers.answers WHERE expires_at <= clock_timestamp() RETURNING 1"
        )
        return len(rows)

    async def _audit(
        self,
        subscription: str,
        action: str,
        detail: dict[str, Any],
        con: asyncpg.Connection | None = None,
    ) -> None:
        await (con or self.pool).execute(
            "INSERT INTO flow_providers.audit (subscription, action, detail) VALUES ($1, $2, $3)",
            subscription,
            action,
            detail,
        )


@dataclass
class AnswerWaits:
    """The bounded wait of flow-ingress for the answer of one event."""

    pool: asyncpg.Pool
    ceiling_s: float = float(rules.TIMEOUT_DEFAULT_CEILING_S)
    per_subscription: int = WAITS_PER_SUBSCRIPTION
    total: int = WAITS_TOTAL
    step_s: float = STEP_S
    registry: Registry | None = None
    _held: dict[str, int] = field(default_factory=dict)

    def __post_init__(self) -> None:
        registry = self.registry or Registry()
        self._outcomes = registry.counter(
            "flow_answer_waits_total",
            "Waits of webhook callers for the answer of their run, by outcome.",
            ["outcome"],
        )
        self._waiting = registry.gauge(
            "flow_answer_waiting", "Webhook callers waiting for the answer of their run now."
        )
        self._waiting.set(0)

    @classmethod
    def from_env(
        cls, pool: asyncpg.Pool, env: dict[str, str], registry: Registry | None = None
    ) -> AnswerWaits:
        kritis = env.get("FLOW_SECURITY_PROFILE", "").strip().lower() == "kritis"
        per_default = WAITS_PER_SUBSCRIPTION_KRITIS if kritis else WAITS_PER_SUBSCRIPTION
        total_default = WAITS_TOTAL_KRITIS if kritis else WAITS_TOTAL

        def bound(name: str, default: int) -> int:
            try:
                value = int(env.get(name, str(default)))
            except ValueError:
                return default
            # kritis takes a lower bound, never a higher one.
            return max(1, min(value, default) if kritis else value)

        return cls(
            pool,
            ceiling_s=rules.ceiling(env),
            per_subscription=bound("FLOW_ANSWER_WAITS_PER_TRIGGER", per_default),
            total=bound("FLOW_ANSWER_WAITS_MAX", total_default),
            registry=registry,
        )

    @property
    def waiting(self) -> int:
        return sum(self._held.values())

    def _count(self, outcome: str) -> None:
        with contextlib.suppress(LabelRefusedError):
            self._outcomes.inc(outcome=outcome)

    async def wait(
        self, instance: ing.Instance, subscription: str, event_id: str, wait_s: float
    ) -> dict[str, Any]:
        sub = await self.pool.fetchrow(
            "SELECT provider, source, config FROM flow_providers.subscriptions WHERE id = $1",
            subscription,
        )
        if sub is None or sub["provider"] != instance.provider:
            raise ing.NotFoundError("unknown_subscription", subscription)
        try:
            policy = rules.policy(sub["config"])
        except rules.AnswerError:
            policy = None
        if policy is None or policy.mode != "step":
            self._count("none")
            return {"state": "none"}
        known = await self.pool.fetchval(
            "SELECT true FROM flow_providers.events WHERE subscription = $1 AND event_id = $2"
            " LIMIT 1",
            subscription,
            event_id,
        )
        if not known:
            raise ing.NotFoundError("unknown_event", event_id)
        if self._held.get(subscription, 0) >= self.per_subscription or self.waiting >= self.total:
            self._count("busy")
            return {"state": "busy"}
        self._held[subscription] = self._held.get(subscription, 0) + 1
        self._waiting.set(self.waiting)
        try:
            state = await self._poll(sub["source"], event_id, subscription, policy, wait_s)
        finally:
            self._held[subscription] -= 1
            if not self._held[subscription]:
                del self._held[subscription]
            self._waiting.set(self.waiting)
        self._count("timeout" if state["state"] == "pending" else state["state"])
        return state

    async def _poll(
        self, source: str, event_id: str, subscription: str, policy: rules.Policy, wait_s: float
    ) -> dict[str, Any]:
        deadline = time.monotonic() + max(0.0, min(wait_s, policy.wait_s(self.ceiling_s)))
        while True:
            row = await self.pool.fetchrow(
                "SELECT outcome, status, media_type, headers, body FROM flow_providers.answers"
                " WHERE source = $1 AND event_id = $2 AND subscription = $3"
                " AND expires_at > clock_timestamp()",
                source,
                event_id,
                subscription,
            )
            if row is not None and row["outcome"] == "ended":
                return {"state": "ended"}
            if row is not None:
                answer = rules.Answer(
                    row["status"],
                    row["media_type"],
                    tuple(sorted(dict(row["headers"]).items())),
                    bytes(row["body"]),
                )
                return {"state": "answered", "answer": rules.to_wire(answer)}
            left = deadline - time.monotonic()
            if left <= 0:
                return {"state": "pending"}
            await asyncio.sleep(min(self.step_s, left))
