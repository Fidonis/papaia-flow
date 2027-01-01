"""Subflow runs (AR-11, FA-22, ADR 0064).

The planner splits a ``subflow`` step into ``<step>/start`` and a wait for
the signal ``subflow.done``. flow-control executes the start itself (it is
never handed to a worker): it checks the pinned child and starts its run.
Each round of the control loop delivers the end of finished children to
their waiting parents.

Rules of M2:

* The child is the deployment the parent's lock file pins (AR-42). It must be
  active in this environment; otherwise the step fails with ``unapproved``
  (T-28: a changed child needs a new release of the parent).
* The child runs as a service run under its own identity. A child in
  ``caller`` mode is refused (no hand-over of the person's section).
* Parent and child have the same data class, so no data moves between
  classes in either direction.
* A row per parent step is written before the child starts. A repeated start
  returns the same child; a start whose child is unknown after a crash is an
  unknown outcome and goes to review, never a second child.
* A parent that ends while its child still runs (cancelled or timed out)
  takes the child along: flow-control cancels the child in the next round
  and writes ``run.subflow_cancelled`` into the governance chain. A child of
  a child follows one round later.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import logging
from dataclasses import dataclass
from typing import Any

import asyncpg

from papaia_flow_engine.interface import NOBODY_ENTERED, ExecutionLayer, InvalidTransitionError
from papaia_flow_engine.retry import Outcome
from papaia_flow_engine.run_identity import RunIdentityError
from papaia_flow_interpreter.executors import Call, Result
from papaia_flow_interpreter.planner import SUBFLOW_SIGNAL, Interpreter, Workflow, base_type
from papaia_flow_services import governance
from papaia_flow_services.api_store import Deployments, load_deployment

log = logging.getLogger(__name__)


def is_start(call_type: str, step_id: str) -> bool:
    return base_type(call_type) == "subflow" and step_id.endswith("/start")


def _refuse(kind: str, detail: str) -> Result:
    return Result(Outcome.PERMANENT, {"class": kind, "detail": detail})


@dataclass
class Subflows:
    pool: asyncpg.Pool
    layer: ExecutionLayer
    deployments: Deployments
    interpreter: Interpreter

    async def _child(self, digest: str) -> Workflow | None:
        dep = await self.deployments.by_digest(digest, active=True) if digest else None
        if dep is None or dep.get("legacy"):
            return None
        if digest not in self.interpreter.workflows:
            load_deployment(self.interpreter, dep, digest)
        return self.interpreter.workflows[digest]

    async def start(self, call: Call, parent: Workflow) -> Result:  # noqa: PLR0911 - one return per refusal
        config = call.config if isinstance(call.config, dict) else {}
        digest = str(config.get("digest") or "")
        child = await self._child(digest)
        if child is None:
            return _refuse("unapproved", "the pinned subflow is not an active deployment")
        if child.spec["run_as"]["mode"] != "service":
            return _refuse("subflow_mode", "a subflow runs as a service run")
        if child.spec["data_class"] != parent.spec["data_class"]:
            return _refuse("subflow_data_class", "parent and subflow differ in data class")
        step = call.step_id.removesuffix("/start")
        async with self.pool.acquire() as con:
            created = await con.fetchval(
                "INSERT INTO flow_api.subflows (parent_run, step, deployment_digest)"
                " VALUES ($1, $2, $3) ON CONFLICT DO NOTHING RETURNING true",
                call.run_id,
                step,
                digest,
            )
            if not created:
                known = await con.fetchval(
                    "SELECT child_run FROM flow_api.subflows WHERE parent_run = $1 AND step = $2",
                    call.run_id,
                    step,
                )
                if known is None:
                    return Result(Outcome.UNKNOWN_OUTCOME, {"class": "subflow_start_unknown"})
                return Result(Outcome.OK, {"run_id": int(known)})
        event = {
            "id": f"subflow-{call.run_id}-{step}",
            "source": "urn:papaia:flow:subflow",
            "type": "subflow",
            "time": dt.datetime.now(dt.UTC).isoformat(),
            "data": config.get("input") or {},
            "parent": {"run_id": call.run_id, "step": step},
        }
        try:
            # A run of Flow starts the child: it acts as the child's declared
            # account (FL-14, D-06).
            start = dataclasses.replace(
                self.interpreter.run_start(child, event, trigger="event"),
                above_run=call.run_id,
                # What was entered counts at the run above (ADR 0246).
                told_at=NOBODY_ENTERED,
            )
        except RunIdentityError as exc:
            return _refuse("subflow_identity", exc.text_en)
        run_id = await self.layer.start(start)
        await self.pool.execute(
            "UPDATE flow_api.subflows SET child_run = $3 WHERE parent_run = $1 AND step = $2",
            call.run_id,
            step,
            run_id,
        )
        log.info("run %s started subflow run %s", call.run_id, run_id)
        return Result(Outcome.OK, {"run_id": run_id})

    async def deliver(self) -> int:
        """Wake the parents of finished children; once per child."""
        rows = await self.pool.fetch(
            "SELECT parent_run, child_run FROM flow_api.subflows"
            " WHERE delivered_at IS NULL AND child_run IS NOT NULL ORDER BY child_run"
        )
        delivered = 0
        for row in rows:
            child = await self.layer.run(int(row["child_run"]))
            if not child.finished:
                await self._follow_parent(int(row["parent_run"]), child.run_id)
                continue
            answer: dict[str, Any] = {"outcome": child.state, "output": child.output}
            woken = await self.layer.deliver_signal(
                SUBFLOW_SIGNAL, str(child.run_id), answer, told_at=NOBODY_ENTERED
            )
            parent = await self.layer.run(int(row["parent_run"]))
            if woken or parent.finished:
                await self.pool.execute(
                    "UPDATE flow_api.subflows SET delivered_at = clock_timestamp()"
                    " WHERE child_run = $1",
                    child.run_id,
                )
                delivered += 1
        return delivered

    async def _follow_parent(self, parent_run: int, child_run: int) -> None:
        """Cancel a running child whose parent has ended (ADR 0064)."""
        parent = await self.layer.run(parent_run)
        if not parent.finished:
            return
        reason = f"parent run {parent_run} ended {parent.state}"
        try:
            await self.layer.cancel(child_run, actor="flow-control", reason=reason)
        except InvalidTransitionError:
            return  # ended in between; delivered next round
        await governance.append(
            self.pool,
            "run.subflow_cancelled",
            object_kind="run",
            object_id=str(child_run),
            actor="flow-control",
            detail={"parent_run": parent_run, "parent_state": parent.state},
        )
        log.info("subflow run %s cancelled: %s", child_run, reason)
