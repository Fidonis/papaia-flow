"""Artifacts named by events end with the run data they belong to (DS-02,
DS-09, AR-62; ADR 0097).

An accepted event marks the artifacts it names (``flowartifacts``) as
referenced; they no longer expire (ADR 0090). An event *holds* them while

* it is not consumed yet, or
* it started a run (its first run or a replay) or woke one (a signal) and
  was not released, or
* it started no run (filtered, signalled, dropped, overlap) and arrived less
  than :data:`HOLD_S` ago, the expiry of an unreferenced upload.

An event is released when every run started or woken by it had its payload
erased (retention purge, ADR 0088, or data-subject erasure, ADR 0087).
:func:`release_run` does that for one run and deletes the artifacts of its
events that no other event holds, together with the artifacts uploaded for
the executions of the run (``<run>:<step>:<attempt>``). :func:`sweep`
deletes, hourly, the referenced artifacts whose events no longer hold them.
:func:`release_leftovers` completes runs erased before events were released
with them: their events and uploads stayed (PLT-66).

Whether a run still keeps its payload is the execution layer's knowledge; it
is passed in as ``kept`` so that this module reads no table of the engine.

The payload of an event (its envelope, the run input) ends as well (GW-34,
ADR 0106): with the release of its run, and in any case
:data:`~papaia_flow_contract.limits.EVENT_RETENTION_S` after its arrival
(:data:`~papaia_flow_contract.limits.EVENT_DROPPED_RETENTION_S` for a dropped
event). What remains is :data:`TOMBSTONE`: id, source, type, time and the
artifact references, so the holds above keep working; ``flowerased`` marks it.
An erased event cannot be replayed.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

import asyncpg

from papaia_flow_contract import limits

HOLD_S = limits.ARTIFACT_UNREFERENCED_TTL_S

# The envelope without its payload (GW-34): what deduplication, the holds and
# the operators' list need. ``flowartifacts`` stays, the references carry no
# content.
TOMBSTONE = (
    "jsonb_strip_nulls(jsonb_build_object('specversion', e.envelope -> 'specversion',"
    " 'id', e.envelope -> 'id', 'source', e.envelope -> 'source',"
    " 'type', e.envelope -> 'type', 'time', e.envelope -> 'time',"
    " 'flowartifacts', e.envelope -> 'flowartifacts', 'flowerased', true))"
)
_ERASE_DUE = (
    "WITH d AS (UPDATE flow_providers.events e SET envelope = "  # noqa: S608 - fixed fragment
    + TOMBSTONE
    + " WHERE NOT (e.envelope ? 'flowerased') AND ("
    " (e.dropped AND e.received_at < clock_timestamp() - make_interval(secs => $2))"
    " OR (e.consumed AND e.received_at < clock_timestamp() - make_interval(secs => $1)))"
    " RETURNING 1) SELECT count(*) FROM d"
)


def erased(envelope: object) -> bool:
    """Whether the payload of an event was erased (GW-34)."""
    return isinstance(envelope, dict) and envelope.get("flowerased") is True


async def erase_due(
    con: asyncpg.Connection | asyncpg.Pool,
    keep_s: float = limits.EVENT_RETENTION_S,
    dropped_s: float = limits.EVENT_DROPPED_RETENTION_S,
) -> int:
    """Erase the payload of events past GW-34; returns how many."""
    gone: int = await con.fetchval(_ERASE_DUE, float(keep_s), float(dropped_s))
    return gone


# Whether the payload of a run is still kept (not erased, not dropped).
Kept = Callable[[int], Awaitable[bool]]

_NAMES = (
    "e.envelope ? 'flowartifacts'"
    " AND string_to_array(e.envelope ->> 'flowartifacts', ' ') @> ARRAY[a.ref]"
)
_HELD = (
    "EXISTS (SELECT 1 FROM flow_providers.events e WHERE "  # noqa: S608 - fixed fragment
    + _NAMES
    + " AND e.released_at IS NULL"
    " AND (NOT e.consumed OR e.run_id IS NOT NULL"
    " OR EXISTS (SELECT 1 FROM flow_providers.replays r WHERE r.seq = e.seq)"
    " OR EXISTS (SELECT 1 FROM flow_providers.signals g WHERE g.seq = e.seq)"
    " OR e.received_at > clock_timestamp() - make_interval(secs => $1)))"
)
# The statements are built from the fixed fragments above only.
_SWEEP = (
    "WITH d AS (DELETE FROM flow_providers.artifacts a WHERE a.referenced"  # noqa: S608
    " AND EXISTS (SELECT 1 FROM flow_providers.events e WHERE " + _NAMES + ")"
    " AND NOT " + _HELD + " RETURNING 1) SELECT count(*) FROM d"
)
_DELETE_NAMED = (
    "WITH d AS (DELETE FROM flow_providers.artifacts a WHERE a.ref = ANY($2::text[])"  # noqa: S608
    " AND NOT " + _HELD + " RETURNING 1) SELECT count(*) FROM d"
)
_DELETE_UPLOADED = (
    "WITH d AS (DELETE FROM flow_providers.artifacts a WHERE a.execution LIKE $2"  # noqa: S608
    " AND NOT " + _HELD + " RETURNING 1) SELECT count(*) FROM d"
)


async def sweep(con: asyncpg.Connection | asyncpg.Pool, hold_s: float = HOLD_S) -> int:
    """Delete referenced artifacts that events name but no event holds any
    more; returns how many."""
    gone: int = await con.fetchval(_SWEEP, float(hold_s))
    return gone


async def release_run(pool: asyncpg.Pool, run_id: int, kept: Kept, hold_s: float = HOLD_S) -> int:
    """The payload of ``run_id`` is being erased: release its events when no
    other run of theirs keeps its payload, and delete the artifacts of the
    run that nothing else holds. Returns how many artifacts were deleted."""
    return (await _release(pool, run_id, kept, hold_s))[1]


async def _release(pool: asyncpg.Pool, run_id: int, kept: Kept, hold_s: float) -> tuple[int, int]:
    """(events released, artifacts deleted) for ``run_id``."""
    rows = await pool.fetch(
        "SELECT e.seq, e.run_id, e.envelope ->> 'flowartifacts' AS refs,"
        " ARRAY(SELECT r.run_id FROM flow_providers.replays r WHERE r.seq = e.seq"
        " UNION SELECT g.run_id FROM flow_providers.signals g WHERE g.seq = e.seq) AS others"
        " FROM flow_providers.events e WHERE e.run_id = $1"
        " OR e.seq IN (SELECT r.seq FROM flow_providers.replays r WHERE r.run_id = $1)"
        " OR e.seq IN (SELECT g.seq FROM flow_providers.signals g WHERE g.run_id = $1)",
        run_id,
    )
    refs: set[str] = set()
    release: list[tuple[int, list[int]]] = []
    for row in rows:
        refs.update(str(row["refs"] or "").split())
        others = {int(o) for o in [row["run_id"], *row["others"]] if o is not None} - {run_id}
        if not [o for o in sorted(others) if await kept(o)]:
            release.append((int(row["seq"]), sorted(others | {run_id})))
    events = 0
    async with pool.acquire() as con, con.transaction():
        for seq, known in release:
            # A replay started or a run woken meanwhile keeps the event (and
            # its artifacts).
            done = await con.fetchval(
                "WITH u AS (UPDATE flow_providers.events e"  # noqa: S608 - fixed fragment
                " SET released_at = clock_timestamp(), envelope = "
                + TOMBSTONE
                + " WHERE e.seq = $1 AND e.released_at IS NULL AND NOT EXISTS"
                " (SELECT 1 FROM flow_providers.replays r WHERE r.seq = e.seq"
                " AND r.run_id <> ALL($2::bigint[])) AND NOT EXISTS"
                " (SELECT 1 FROM flow_providers.signals g WHERE g.seq = e.seq"
                " AND g.run_id <> ALL($2::bigint[])) RETURNING 1) SELECT count(*) FROM u",
                seq,
                known,
            )
            events += int(done)
        named: int = await con.fetchval(
            _DELETE_NAMED,
            float(hold_s),
            sorted(refs),
        )
        uploaded: int = await con.fetchval(
            _DELETE_UPLOADED,
            float(hold_s),
            f"{int(run_id)}:%",
        )
    return events, named + uploaded


# Runs whose events were not released or whose uploads are left: the
# candidates of :func:`release_leftovers`. Ids only.
_LEFTOVER_RUNS = (
    "SELECT e.run_id AS r FROM flow_providers.events e"
    " WHERE e.released_at IS NULL AND e.run_id IS NOT NULL"
    " UNION SELECT p.run_id FROM flow_providers.replays p JOIN flow_providers.events e"
    " ON e.seq = p.seq WHERE e.released_at IS NULL"
    " UNION SELECT g.run_id FROM flow_providers.signals g JOIN flow_providers.events e"
    " ON e.seq = g.seq WHERE e.released_at IS NULL"
    " UNION SELECT split_part(a.execution, ':', 1)::bigint FROM flow_providers.artifacts a"
    " WHERE a.execution ~ '^[1-9][0-9]{0,17}:'"
    " ORDER BY 1"
)


async def release_leftovers(
    pool: asyncpg.Pool, kept: Kept, hold_s: float = HOLD_S
) -> tuple[int, int]:
    """Release the events and delete the uploads of every run whose payload
    is gone although they stayed (runs erased before their events were
    released with them). Returns (events released, artifacts deleted)."""
    events, artifacts = 0, 0
    for row in await pool.fetch(_LEFTOVER_RUNS):
        run_id = int(row["r"])
        if await kept(run_id):
            continue
        released, deleted = await _release(pool, run_id, kept, hold_s)
        events += released
        artifacts += deleted
    return events, artifacts


async def record_replay(con: asyncpg.Connection | asyncpg.Pool, seq: int, run_id: int) -> None:
    """A run started by replaying event ``seq`` holds its artifacts too."""
    await con.execute(
        "INSERT INTO flow_providers.replays (run_id, seq) VALUES ($1, $2)"
        " ON CONFLICT (run_id) DO NOTHING",
        run_id,
        seq,
    )
