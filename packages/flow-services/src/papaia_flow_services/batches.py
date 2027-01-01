"""Batch over rows in runs of their own (FA-33, GW-16, ADR 0078).

The planner splits a ``batch`` step into ``<step>/start`` and a wait for the
signal ``batch.done``. flow-control executes the start itself (it is never
handed to a worker):

* it takes the rows: inline from ``items`` (at most GW-15), or from one or
  more artifacts (pages) that a step of this run, or the subscription of its
  trigger, uploaded (AR-62). The checksum is checked on reading (AR-21);
* it writes the batch with all its chunks in one transaction. A repeated
  start finds the batch and loads nothing twice.

Each round of the control loop advances the open batches:

* a chunk becomes a run of the same deployment that runs the body once per
  row (the planner's chunk mode). The engine starts it under the key
  ``batch:<batch>:<chunk>``, so a start repeated after a crash returns the
  run started before. At most ``parallel`` chunk runs of a batch run at once;
* a finished chunk run hands over its failed rows to the error list, at most
  one entry per row. A chunk run that does not succeed as a whole (cancelled,
  timed out) puts each of its rows on the error list with the run, so no row
  is lost without a trace;
* over ``max_errors`` failed rows no further chunk starts; the batch fails
  and names the rows skipped;
* a parent that ends while chunks run takes them along (cancelled, recorded
  in the governance chain as ``run.batch_cancelled``);
* the end of a batch is handed to the waiting step once.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import re
from dataclasses import dataclass
from typing import Any

import asyncpg

from papaia_flow_engine.interface import (
    NOBODY_ENTERED,
    ExecutionLayer,
    InvalidTransitionError,
    RunStart,
)
from papaia_flow_engine.retry import Outcome
from papaia_flow_engine.run_identity import RunIdentity
from papaia_flow_interpreter.executors import Call, Result
from papaia_flow_interpreter.planner import (
    BATCH_SIGNAL,
    BATCH_SOURCE,
    Interpreter,
    Workflow,
    base_type,
)
from papaia_flow_services import governance

log = logging.getLogger(__name__)

ROWS_MAX = 1_000_000  # GW-16
INLINE_MAX = 10_000  # GW-15: rows inline in the definition's data
SUMMARY_ERRORS = 20  # errors in the step output; the rest through the API
ROUND_BATCHES = 100  # open batches advanced per round
_REF = re.compile(r"^art_[0-9a-f]{32}$")
_NDJSON = frozenset({"application/x-ndjson", "application/jsonl", "application/json-seq"})


def is_batch_start(call_type: str, step_id: str) -> bool:
    return base_type(call_type) == "batch" and step_id.endswith("/start")


def is_chunk_run(event: Any) -> bool:
    """A run of a chunk of a batch; only flow-control starts such runs."""
    return isinstance(event, dict) and event.get("source") == BATCH_SOURCE


class _Refused(Exception):  # noqa: N818 - a refusal of the start, not a fault
    def __init__(self, kind: str, detail: str) -> None:
        super().__init__(detail)
        self.kind = kind
        self.detail = detail


def _refuse(kind: str, detail: str) -> Result:
    return Result(Outcome.PERMANENT, {"class": kind, "detail": detail})


@dataclass
class Batches:
    pool: asyncpg.Pool
    layer: ExecutionLayer
    interpreter: Interpreter

    # -- start ----------------------------------------------------------------------

    async def start(self, call: Call, workflow: Workflow) -> Result:
        config = call.config if isinstance(call.config, dict) else {}
        step = call.step_id.removesuffix("/start")
        known = await self.pool.fetchval(
            "SELECT id FROM flow_api.batches WHERE run_id = $1 AND step = $2", call.run_id, step
        )
        if known is not None:
            return Result(Outcome.OK, {"batch_id": int(known)})
        view = await self.layer.run(call.run_id)
        if view.run_mode == "caller":
            # Chunk runs have no section of the person (ADR 0055, ADR 0078).
            return _refuse("batch_mode", "a batch runs in a service run, not as a person")
        if str(config.get("pointer")) not in workflow.batch_steps:
            return _refuse("batch_unknown", "the step is no batch of this deployment")
        try:
            rows = await self._rows(config.get("items"), call.run_id, view.input)
        except _Refused as refused:
            return _refuse(refused.kind, refused.detail)
        size = int(config.get("size") or 500)
        chunks = [
            (n, first, rows[first : first + size])
            for n, first in enumerate(range(0, len(rows), size))
        ]
        async with self.pool.acquire() as con, con.transaction():
            batch_id = await con.fetchval(
                "INSERT INTO flow_api.batches (run_id, step, workflow, folder,"
                " deployment_digest, run_mode, started_by, pointer, path, frame, size,"
                " parallel, max_errors, total, state, finished_at)"
                " VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14,"
                " CASE WHEN $14 = 0 THEN 'succeeded' ELSE 'running' END,"
                " CASE WHEN $14 = 0 THEN clock_timestamp() END)"
                " ON CONFLICT (run_id, step) DO NOTHING RETURNING id",
                call.run_id,
                step,
                view.workflow,
                view.folder,
                view.deployment_digest,
                view.run_mode,
                view.started_by,
                str(config["pointer"]),
                str(config.get("path") or step),
                config.get("frame") or {},
                size,
                int(config.get("parallel") or 8),
                config.get("max_errors"),
                len(rows),
            )
            if batch_id is None:  # started in between by a repeated start
                batch_id = await con.fetchval(
                    "SELECT id FROM flow_api.batches WHERE run_id = $1 AND step = $2",
                    call.run_id,
                    step,
                )
                return Result(Outcome.OK, {"batch_id": int(batch_id)})
            await con.executemany(
                "INSERT INTO flow_api.batch_chunks (batch_id, n, first_row, count, rows)"
                " VALUES ($1, $2, $3, $4, $5)",
                [(batch_id, n, first, len(part), part) for n, first, part in chunks],
            )
        log.info(
            "run %s: batch %s with %s rows in %s chunks",
            call.run_id,
            batch_id,
            len(rows),
            len(chunks),
        )
        return Result(Outcome.OK, {"batch_id": int(batch_id), "total": len(rows)})

    async def _rows(self, items: Any, run_id: int, trigger: Any) -> list[dict[str, Any]]:
        if isinstance(items, dict) and "ref" in items:
            pages: list[Any] = [items]
        elif (
            isinstance(items, list)
            and items
            and all(
                isinstance(i, dict) and "ref" in i and len(i) <= 8 and _REF.match(str(i["ref"]))  # noqa: PLR2004
                for i in items
            )
        ):
            pages = items
        elif isinstance(items, list):
            if len(items) > INLINE_MAX:
                raise _Refused(
                    "batch_inline_limit",
                    f"more than {INLINE_MAX} rows inline (GW-15); hand them over as artifacts",
                )
            return _objects(items, 0)
        else:
            raise _Refused("invalid_input", "items are rows (objects) or artifact references")
        rows: list[dict[str, Any]] = []
        for page in pages:
            rows += _objects(await self._page(page, run_id, trigger), len(rows))
            if len(rows) > ROWS_MAX:
                raise _Refused("batch_too_large", f"more than {ROWS_MAX} rows (GW-16)")
        return rows

    async def _page(self, page: dict[str, Any], run_id: int, trigger: Any) -> list[Any]:
        """The rows of one artifact. It must belong to this run: uploaded for
        an execution of one of its steps, or for the subscription of its
        trigger (AR-62); the checksum must match on reading (AR-21)."""
        ref = str(page.get("ref"))
        row = await self.pool.fetchrow(
            "SELECT data, sha256, media_type, execution, subscription"
            " FROM flow_providers.artifacts WHERE ref = $1",
            ref,
        )
        subscription = trigger.get("flowsubscription") if isinstance(trigger, dict) else None
        if row is None or not (
            str(row["execution"] or "").startswith(f"{run_id}:")
            or (row["subscription"] is not None and row["subscription"] == subscription)
        ):
            raise _Refused("forbidden", f"artifact {ref} does not belong to this run")
        data = bytes(row["data"])
        digest = "sha256:" + hashlib.sha256(data).hexdigest()
        if digest != row["sha256"] or page.get("sha256") not in (None, row["sha256"]):
            raise _Refused("forbidden", f"artifact {ref} does not match its checksum")
        try:
            if row["media_type"] in _NDJSON:
                return [json.loads(line) for line in data.splitlines() if line.strip()]
            if row["media_type"] == "application/json":
                value = json.loads(data)
                if isinstance(value, list):
                    return value
        except (ValueError, UnicodeDecodeError) as exc:
            raise _Refused("invalid_input", f"artifact {ref} is not JSON rows") from exc
        raise _Refused("invalid_input", f"artifact {ref} is not JSON rows (array or JSON lines)")

    # -- rounds ---------------------------------------------------------------------

    async def advance(self) -> dict[str, int]:
        """Advance every open batch once; counts for the control loop."""
        moved = {"started": 0, "collected": 0, "delivered": 0}
        ids = await self.pool.fetch(
            "SELECT id FROM flow_api.batches WHERE delivered_at IS NULL ORDER BY id LIMIT $1",
            ROUND_BATCHES,
        )
        for row in ids:
            async with self.pool.acquire() as con, con.transaction():
                batch = await con.fetchrow(
                    "SELECT * FROM flow_api.batches WHERE id = $1 FOR UPDATE SKIP LOCKED",
                    row["id"],
                )
                if batch is None:
                    continue  # another flow-control has it this round
                for key, value in (await self._advance(con, dict(batch))).items():
                    moved[key] += value
        return moved

    async def _advance(self, con: Any, batch: dict[str, Any]) -> dict[str, int]:
        moved = {"started": 0, "collected": 0, "delivered": 0}
        parent = await self.layer.run(batch["run_id"])
        if batch["state"] in ("running", "stopping") and parent.finished:
            await self._take_along(con, batch, parent.state)
            batch["state"] = "cancelled"
        if batch["state"] in ("running", "stopping"):
            moved["collected"] = await self._collect(con, batch)
            batch.update(
                await con.fetchrow(
                    "SELECT state, failed, skipped FROM flow_api.batches WHERE id = $1",
                    batch["id"],
                )
            )
            if batch["state"] == "running":
                moved["started"] = await self._start_chunks(con, batch)
            await self._finish_if_done(con, batch)
            batch["state"] = await con.fetchval(
                "SELECT state FROM flow_api.batches WHERE id = $1", batch["id"]
            )
        if batch["state"] in ("succeeded", "failed", "cancelled"):
            moved["delivered"] = await self._deliver(con, batch, parent.finished)
        return moved

    async def _collect(self, con: Any, batch: dict[str, Any]) -> int:
        collected = 0
        started = await con.fetch(
            "SELECT n, first_row, count, child_run FROM flow_api.batch_chunks"
            " WHERE batch_id = $1 AND state = 'started' ORDER BY n",
            batch["id"],
        )
        for chunk in started:
            child = await self.layer.run(int(chunk["child_run"]))
            if not child.finished:
                continue
            if child.state == "succeeded" and isinstance(child.output, dict):
                errors = child.output.get("errors") or []
                entries = [
                    (batch["id"], int(e["row"]), str(e["step"]), e["error"], child.run_id)
                    for e in errors
                ]
                state = "done"
            else:
                # The run of the chunk ended as a whole: each row of it goes on
                # the error list with the run, its outcome is not known.
                error = {"class": f"chunk_{child.state}", "detail": None}
                entries = [
                    (batch["id"], row, "", error, child.run_id)
                    for row in range(chunk["first_row"], chunk["first_row"] + chunk["count"])
                ]
                state = "failed"
            await con.executemany(
                "INSERT INTO flow_api.batch_errors (batch_id, row_no, step, error, child_run)"
                " VALUES ($1, $2, $3, $4, $5) ON CONFLICT DO NOTHING",
                entries,
            )
            failed = sum(1 for _ in entries)
            await con.execute(
                "UPDATE flow_api.batch_chunks SET state = $3 WHERE batch_id = $1 AND n = $2",
                batch["id"],
                chunk["n"],
                state,
            )
            await con.execute(
                "UPDATE flow_api.batches SET processed = processed + $2, failed = failed + $3"
                " WHERE id = $1",
                batch["id"],
                int(chunk["count"]) - failed,
                failed,
            )
            collected += 1
        await self._check_limit(con, batch)
        return collected

    async def _check_limit(self, con: Any, batch: dict[str, Any]) -> None:
        if batch["max_errors"] is None:
            return
        failed = await con.fetchval(
            "SELECT failed FROM flow_api.batches WHERE id = $1", batch["id"]
        )
        if failed <= batch["max_errors"] or batch["state"] != "running":
            return
        skipped = await con.fetchval(
            "WITH s AS (UPDATE flow_api.batch_chunks SET state = 'skipped', rows = NULL"
            " WHERE batch_id = $1 AND state = 'pending' RETURNING count)"
            " SELECT coalesce(sum(count), 0) FROM s",
            batch["id"],
        )
        await con.execute(
            "UPDATE flow_api.batches SET state = 'stopping', skipped = skipped + $2 WHERE id = $1",
            batch["id"],
            int(skipped),
        )
        log.info("batch %s over its error limit; %s rows skipped", batch["id"], skipped)

    async def _start_chunks(self, con: Any, batch: dict[str, Any]) -> int:
        running = await con.fetchval(
            "SELECT count(*) FROM flow_api.batch_chunks WHERE batch_id = $1 AND state = 'started'",
            batch["id"],
        )
        free = batch["parallel"] - running
        if free <= 0:
            return 0
        pending = await con.fetch(
            "SELECT n, first_row, rows FROM flow_api.batch_chunks"
            " WHERE batch_id = $1 AND state = 'pending' ORDER BY n LIMIT $2",
            batch["id"],
            free,
        )
        if not pending:
            return 0
        # A chunk acts exactly as its parent run (FL-14, D-06).
        identity = RunIdentity.from_record((await self.layer.run(batch["run_id"])).identity)
        for chunk in pending:
            run_id = await self.layer.start(self.chunk_start(batch, dict(chunk), identity))
            await self._started(con, batch["id"], chunk["n"], run_id)
        return len(pending)

    def chunk_start(
        self, batch: dict[str, Any], chunk: dict[str, Any], identity: RunIdentity
    ) -> RunStart:
        """The run of one chunk: same deployment, mode, starter and identity
        as the parent, no concurrency key of its own (the parent holds it)."""
        event = {
            "id": f"batch-{batch['id']}-{chunk['n']}",
            "source": BATCH_SOURCE,
            "type": "batch",
            "time": dt.datetime.now(dt.UTC).isoformat(),
            "data": {
                "pointer": batch["pointer"],
                "path": batch["path"],
                "offset": chunk["first_row"],
                "rows": chunk["rows"],
                "frame": batch["frame"],
            },
            "parent": {
                "run_id": batch["run_id"],
                "step": batch["step"],
                "batch_id": batch["id"],
                "chunk": chunk["n"],
            },
        }
        return RunStart(
            workflow=batch["workflow"],
            folder=batch["folder"],
            deployment_digest=batch["deployment_digest"],
            input=event,
            started_by=batch["started_by"],
            run_mode=batch["run_mode"],
            start_key=f"batch:{batch['id']}:{chunk['n']}",
            above_run=batch["run_id"],
            # What was entered counts at the run above (ADR 0246).
            told_at=NOBODY_ENTERED,
            identity=identity,
        )

    async def _started(self, con: Any, batch_id: int, n: int, run_id: int) -> None:
        await con.execute(
            "UPDATE flow_api.batch_chunks SET state = 'started', child_run = $3, rows = NULL"
            " WHERE batch_id = $1 AND n = $2 AND state = 'pending'",
            batch_id,
            n,
            run_id,
        )

    async def _finish_if_done(self, con: Any, batch: dict[str, Any]) -> None:
        open_chunks = await con.fetchval(
            "SELECT count(*) FROM flow_api.batch_chunks WHERE batch_id = $1"
            " AND state IN ('pending', 'started')",
            batch["id"],
        )
        if open_chunks:
            return
        await con.execute(
            "UPDATE flow_api.batches SET finished_at = clock_timestamp(),"
            " state = CASE WHEN state = 'running' THEN 'succeeded' ELSE 'failed' END"
            " WHERE id = $1 AND state IN ('running', 'stopping')",
            batch["id"],
        )

    async def _take_along(self, con: Any, batch: dict[str, Any], parent_state: str) -> None:
        """A parent that ended takes its running chunk runs along. Chunks that
        ended before keep their result; the rows of a cancelled chunk run go on
        the error list with the run; chunks not started count as skipped."""
        reason = f"parent run {batch['run_id']} ended {parent_state}"
        await self._collect(con, batch)
        children = await con.fetch(
            "SELECT child_run FROM flow_api.batch_chunks WHERE batch_id = $1 AND state = 'started'",
            batch["id"],
        )
        for child in children:
            try:
                await self.layer.cancel(
                    int(child["child_run"]), actor="flow-control", reason=reason
                )
            except InvalidTransitionError:
                continue  # ended in between; collected below with its outcome
        await self._collect(con, batch)
        skipped = await con.fetchval(
            "WITH s AS (UPDATE flow_api.batch_chunks SET state = 'skipped', rows = NULL"
            " WHERE batch_id = $1 AND state = 'pending' RETURNING count)"
            " SELECT coalesce(sum(count), 0) FROM s",
            batch["id"],
        )
        await con.execute(
            "UPDATE flow_api.batches SET state = 'cancelled', finished_at = clock_timestamp(),"
            " skipped = skipped + $2 WHERE id = $1",
            batch["id"],
            int(skipped),
        )
        await governance.append(
            con,
            "run.batch_cancelled",
            object_kind="run",
            object_id=str(batch["run_id"]),
            actor="flow-control",
            detail={
                "batch_id": batch["id"],
                "parent_state": parent_state,
                "cancelled_runs": len(children),
                "skipped_rows": int(skipped),
            },
        )
        log.info("batch %s cancelled: %s", batch["id"], reason)

    async def _deliver(self, con: Any, batch: dict[str, Any], parent_finished: bool) -> int:
        row = await con.fetchrow(
            "SELECT total, processed, failed, skipped, state FROM flow_api.batches WHERE id = $1",
            batch["id"],
        )
        errors = await con.fetch(
            "SELECT row_no, step, error FROM flow_api.batch_errors WHERE batch_id = $1"
            " ORDER BY row_no LIMIT $2",
            batch["id"],
            SUMMARY_ERRORS + 1,
        )
        summary = {
            "batch_id": batch["id"],
            "total": row["total"],
            "processed": row["processed"],
            "failed": row["failed"],
            "skipped": row["skipped"],
            "errors": [
                {"row": e["row_no"], "step": e["step"], "error": e["error"]}
                for e in errors[:SUMMARY_ERRORS]
            ],
            "errors_more": len(errors) > SUMMARY_ERRORS,
        }
        answer = {"outcome": row["state"], "output": summary}
        woken = False
        if row["state"] != "cancelled":
            woken = bool(
                await self.layer.deliver_signal(
                    BATCH_SIGNAL, str(batch["id"]), answer, told_at=NOBODY_ENTERED
                )
            )
        if woken or parent_finished:
            await con.execute(
                "UPDATE flow_api.batches SET delivered_at = clock_timestamp() WHERE id = $1",
                batch["id"],
            )
            return 1
        return 0

    # -- error list ---------------------------------------------------------------------

    async def errors(
        self, run_id: int, step: str, after: int, limit: int
    ) -> list[dict[str, Any]] | None:
        """A page of the error list of a batch step; None for no such batch."""
        batch_id = await self.pool.fetchval(
            "SELECT id FROM flow_api.batches WHERE run_id = $1 AND step = $2", run_id, step
        )
        if batch_id is None:
            return None
        rows = await self.pool.fetch(
            "SELECT row_no, step, error, child_run FROM flow_api.batch_errors"
            " WHERE batch_id = $1 AND row_no > $2 ORDER BY row_no LIMIT $3",
            batch_id,
            after,
            limit,
        )
        return [
            {"row": r["row_no"], "step": r["step"], "error": r["error"], "run_id": r["child_run"]}
            for r in rows
        ]


def _objects(items: list[Any], offset: int) -> list[dict[str, Any]]:
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            raise _Refused("invalid_input", f"row {offset + index} is not an object")
    return items
