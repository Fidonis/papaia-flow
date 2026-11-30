"""One view of what did not arrive (ADR 0119).

Flow keeps what failed where it failed: deliveries of notifications in the
outbox, events of add-on links in their quarantine, dropped events in the
event table, runs in the execution layer. ``GET /dead-letters`` lists them
side by side for an operator: kind, age, a reason code and the existing
operation that drives the entry again. It stores nothing and drives nothing
itself; every entry is shown only to who may use its operation.

=============  ===========================================  ====================
kind           what                                         drive again with
=============  ===========================================  ====================
notification   delivery in state ``failed``                 ``redeliver_notification``
link_event     event of an add-on link in quarantine        ``replay_link_event``
event          accepted event dropped by an overflow rule   ``replay_event``
review         run in ``needs_review`` (outcome unknown)    ``review_run``
run            run in ``failed``, with its error class      ``retry_run``
=============  ===========================================  ====================

The handlers are mixed into :class:`papaia_flow_services.api.FlowApi`.
"""

from __future__ import annotations

import datetime as dt
from typing import TYPE_CHECKING, Any

import asyncpg

from papaia_flow_access.matrix import Action
from papaia_flow_services.notifications import Notifications
from papaia_flow_services.problems import ApiError

if TYPE_CHECKING:
    from papaia_flow_services.api import Call

KINDS = ("notification", "link_event", "event", "review", "run")
LIMIT_DEFAULT = 50
LIMIT_MAX = 200
# Run states the view lists, by kind.
RUN_STATES = {"review": "needs_review", "run": "failed"}
# Right, operation and last path segment that drive a run of the kind again.
RUN_OPERATIONS = {
    "review": (Action.RESOLVE_REVIEW, "review_run", "review"),
    "run": (Action.RETRY_RUN, "retry_run", "retry"),
}

FAILED_DELIVERIES = "SELECT count(*) FROM flow_api.notification_deliveries WHERE state = 'failed'"
QUARANTINED = "SELECT count(*) FROM flow_api.link_events WHERE state = 'quarantined'"
DROPPED = "SELECT count(*) FROM flow_providers.events WHERE dropped"


def entry(  # noqa: PLR0913 - the columns of one line
    kind: str,
    ident: str,
    *,
    since: dt.datetime,
    reason: str,
    operation: str,
    path: str,
    now: dt.datetime,
    **facts: Any,
) -> dict[str, Any]:
    return {
        "kind": kind,
        "id": ident,
        "since": since.isoformat(),
        "age_s": max(0, int((now - since).total_seconds())),
        "reason": reason,
        # The existing operation of the API that drives the entry again.
        "redrive": {"operation": operation, "method": "POST", "path": path},
        **{k: v for k, v in facts.items() if v is not None},
    }


async def counts(con: asyncpg.Connection, run_states: dict[str, int]) -> dict[str, int]:
    """Entries per kind for the metric; the store of the API or of the
    contract may be missing where only the engine runs."""
    out = {kind: int(run_states.get(state, 0)) for kind, state in RUN_STATES.items()}
    for kind, table, query in (
        ("notification", "flow_api.notification_deliveries", FAILED_DELIVERIES),
        ("link_event", "flow_api.link_events", QUARANTINED),
        ("event", "flow_providers.events", DROPPED),
    ):
        if await con.fetchval("SELECT to_regclass($1)", table) is not None:
            out[kind] = int(await con.fetchval(query))
    return out


class DeadLettersApi:
    """``GET /dead-letters``; needs the attributes of ``FlowApi``."""

    access: Any
    catalog: Any
    layer: Any

    async def list_dead_letters(self, call: Call) -> tuple[int, Any]:
        wanted = call.query.get("kind")
        if wanted is not None and wanted not in KINDS:
            raise ApiError("FLOW-API-INVALID-REQUEST", f"kind is one of {', '.join(KINDS)}")
        try:
            limit = int(call.query.get("limit") or LIMIT_DEFAULT)
        except ValueError as exc:
            raise ApiError("FLOW-API-INVALID-REQUEST", "limit must be an integer") from exc
        limit = max(1, min(limit, LIMIT_MAX))
        now = dt.datetime.now(dt.UTC)
        found: dict[str, list[dict[str, Any]]] = {}
        for kind in KINDS if wanted is None else (wanted,):
            lister = getattr(self, f"_dead_{kind}s")
            found[kind] = await lister(call, limit, now)
        entries = sorted(
            (e for items in found.values() for e in items), key=lambda e: e["since"], reverse=True
        )
        return 200, {
            "dead_letters": entries,
            # What this answer lists per kind; the totals of the
            # installation are the metric ``flow_dead_letters``.
            "counts": {kind: len(items) for kind, items in found.items()},
        }

    async def _dead_notifications(
        self, call: Call, limit: int, now: dt.datetime
    ) -> list[dict[str, Any]]:
        rows = await Notifications(self.access.pool).listing("failed", limit)
        return [
            entry(
                "notification",
                str(row["id"]),
                since=row["updated_at"],
                reason=row["error"] or "failed",
                operation="redeliver_notification",
                path=f"/notifications/{row['id']}/redeliver",
                now=now,
                workflow=row["workflow"],
                folder=row["folder"],
                run_id=row["run_id"],
                channel=row["channel"],
            )
            for row in rows
            if self._may_operate(call, row)  # type: ignore[attr-defined]
        ]

    async def _dead_link_events(
        self, call: Call, limit: int, now: dt.datetime
    ) -> list[dict[str, Any]]:
        try:
            # Links belong to who registers providers (ADR 0115).
            call.guard.capable(Action.REGISTER_PROVIDER)
        except ApiError:
            return []
        rows = await self.access.pool.fetch(
            "SELECT id, addon, event, reason, received_at FROM flow_api.link_events"
            " WHERE state = 'quarantined' ORDER BY id DESC LIMIT $1",
            limit,
        )
        return [
            entry(
                "link_event",
                f"{row['addon']}/{row['id']}",
                since=row["received_at"],
                reason=row["reason"],
                operation="replay_link_event",
                path=f"/links/{row['addon']}/quarantine/{row['id']}/replay",
                now=now,
                addon=row["addon"],
                event=row["event"],
            )
            for row in rows
        ]

    async def _dead_events(self, call: Call, limit: int, now: dt.datetime) -> list[dict[str, Any]]:
        rows = await self.access.pool.fetch(
            "SELECT e.seq, e.received_at, s.id AS subscription, s.workflow, s.folder"
            " FROM flow_providers.events e"
            " JOIN flow_providers.subscriptions s ON s.id = e.subscription"
            " WHERE e.dropped ORDER BY e.seq DESC LIMIT $1",
            limit,
        )
        return [
            entry(
                "event",
                str(row["seq"]),
                since=row["received_at"],
                reason="dropped_overflow",
                operation="replay_event",
                path=f"/events/{row['seq']}/replay",
                now=now,
                workflow=row["workflow"],
                folder=row["folder"],
                subscription=row["subscription"],
            )
            for row in rows
            if call.guard.allows(Action.RETRY_RUN, self._trigger_run(row["folder"]))  # type: ignore[attr-defined]
        ]

    async def _runs_in(
        self, call: Call, limit: int, now: dt.datetime, kind: str
    ) -> list[dict[str, Any]]:
        action, operation, verb = RUN_OPERATIONS[kind]
        runs = await self.layer.runs(state=RUN_STATES[kind], limit=limit)
        return [
            entry(
                kind,
                str(r.run_id),
                since=r.started_at,
                reason=r.error_class or ("unknown_outcome" if kind == "review" else "failed"),
                operation=operation,
                path=f"/runs/{r.run_id}/{verb}",
                now=now,
                workflow=r.workflow,
                folder=r.folder,
                run_id=r.run_id,
                failed_step=r.failed_step,
            )
            for r in runs
            if call.guard.allows(action, self._run(r))  # type: ignore[attr-defined]
        ]

    async def _dead_reviews(self, call: Call, limit: int, now: dt.datetime) -> list[dict[str, Any]]:
        return await self._runs_in(call, limit, now, "review")

    async def _dead_runs(self, call: Call, limit: int, now: dt.datetime) -> list[dict[str, Any]]:
        return await self._runs_in(call, limit, now, "run")
