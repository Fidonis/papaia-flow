"""Counts of runs for the quotas of run starts (ADR 0117).

The tables of ``flow_exec`` stay private to this package (AR-03);
``flow-control`` counts started and unfinished runs only through this
function. Nothing here returns an input or an output. The chunk runs of a
batch are not counted: they are the work of one started run.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

import asyncpg

# Source of the start event of a chunk run (planner, ADR 0078).
_CHUNK_SOURCE = "urn:papaia:flow:batch"


@dataclass(frozen=True)
class StartCounts:
    """Runs of a workflow or of a folder with its subfolders."""

    hour: int  # started within the last hour
    day: int  # started within the last 24 hours
    # Age in seconds of the oldest start inside each window; None when empty.
    oldest_hour_s: float | None
    oldest_day_s: float | None
    # Unfinished runs of the starter; 0 when no starter was asked for.
    concurrent: int


async def start_counts(
    pool: asyncpg.Pool | asyncpg.Connection,
    *,
    workflow: str | None = None,
    folder: str | None = None,
    started_by: str = "",
) -> StartCounts:
    """Counts for ``workflow``, or for ``folder`` and the folders below it
    (the empty folder is the root)."""
    row = await pool.fetchrow(
        "WITH scope AS (SELECT created_at, finished_at, started_by,"
        " clock_timestamp() AS now FROM flow_exec.runs"
        " WHERE ($1::text IS NULL OR workflow = $1)"
        " AND ($2::text IS NULL OR $2 = '' OR folder = $2 OR folder LIKE $2 || '/%')"
        " AND (created_at > clock_timestamp() - interval '24 hours' OR finished_at IS NULL)"
        " AND input ->> 'source' IS DISTINCT FROM $4)"
        " SELECT count(*) FILTER (WHERE created_at > now - interval '1 hour') AS hour,"
        " count(*) FILTER (WHERE created_at > now - interval '24 hours') AS day,"
        " max(now - created_at) FILTER (WHERE created_at > now - interval '1 hour') AS oldest_hour,"
        " max(now - created_at) FILTER (WHERE created_at > now - interval '24 hours')"
        " AS oldest_day,"
        " count(*) FILTER (WHERE finished_at IS NULL AND $3 <> '' AND started_by = $3)"
        " AS concurrent FROM scope",
        workflow,
        folder,
        started_by,
        _CHUNK_SOURCE,
    )
    return StartCounts(
        hour=row["hour"],
        day=row["day"],
        oldest_hour_s=_seconds(row["oldest_hour"]),
        oldest_day_s=_seconds(row["oldest_day"]),
        concurrent=row["concurrent"],
    )


def _seconds(value: dt.timedelta | None) -> float | None:
    return None if value is None else value.total_seconds()
