"""Language-model steps in flow-control (roadmap item 15).

* Test-set runs of the release gate (ADR 0083): flow-control queues the cases
  of a release, a worker claims them, calls the pinned route and reports per
  case which check failed. flow-control never sees the answers (F2: it
  processes no foreign data) and decides the verdict from ``min_pass``.
* Route check and budgets at the claim (FA-06, ADR 0084): an ``llm`` step is
  handed out only when the current model routes allow its model for the data
  class of the run and the budget of its deployment is not used up; else the
  step gets no call and fails with a named error. The token cap of the call
  is the step's ``max_tokens`` within what is left of the run budget.
* Usage at the report: tokens and cost of every call, per run and workflow.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import secrets
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

import asyncpg

from papaia_flow_definition.strict_yaml import load
from papaia_flow_definition.walk import iter_steps
from papaia_flow_release.evaluation import evaluation_key, llm_steps, passed, refusal
from papaia_flow_release.routes import RoutePolicy
from papaia_flow_services import governance

EVALUATION_LEASE_S = 900.0
# Reason a claim refuses an llm step over its budget (codes: language_model).
BUDGET = "llm_budget"


class EvaluationError(Exception):
    """A refused request or report of a test-set run; ``code`` for the API."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _plain(row: asyncpg.Record) -> dict[str, Any]:
    out = dict(row)
    for key in ("created_at", "finished_at"):
        if out.get(key) is not None:
            out[key] = out[key].isoformat()
    return out


def cases_of(definition: str, lock: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The calls of a test-set run: per case of every ``llm`` step the
    pinned model, the fixed prompt, the case's ``input`` and its checks,
    with the data class of the workflow the gateway judges each call by."""
    data = load(definition).data
    data_class = str((data.get("spec") or {}).get("data_class", ""))
    steps = {ref.pointer: ref.step for ref in iter_steps(data)}
    out = []
    for pointer, pins in sorted(llm_steps(lock).items()):
        step = steps[pointer]
        tests = step.get("tests") or {}
        for index, case in enumerate(tests.get("cases") or []):
            request: dict[str, Any] = {
                "model": pins["model"],
                "input": case.get("input") or {},
                **{k: step[k] for k in ("system", "prompt", "output_schema") if k in step},
                **({"max_tokens": step["max_tokens"]} if "max_tokens" in step else {}),
            }
            out.append(
                {
                    "step": pointer,
                    "case": index,
                    "name": str(case.get("name", "")),
                    "request": request,
                    "expect": case.get("expect") or {},
                    "data_class": data_class,
                }
            )
    return out


@dataclass
class LlmControl:
    pool: asyncpg.Pool
    # Model routes in force (ADR 0083); local only and empty by default.
    routes: RoutePolicy = field(default_factory=RoutePolicy)
    # Accept a test-set run of the llm stand-in (dev stack only).
    accept_standin: bool = False
    lease_s: float = EVALUATION_LEASE_S
    # Environment of this installation; budgets count per workflow in it.
    environment: str = "dev"
    _budgets: dict[str, dict[str, Any]] = field(default_factory=dict)
    # Digest of the route policy this control last chained (SE-70); None
    # while it chains nothing (flow-api checks releases only).
    chained: str | None = None

    async def chain_policy(self, *, actor: str) -> bool:
        """Chain the routes in force when they differ from those this control
        chained last. In the stack the routes are read again from the
        platform catalog, so they may change while flow-control runs (ADR
        0155); True when an entry was written."""
        digest = self.routes.digest
        if digest == self.chained:
            return False
        written = await record_policy(self.pool, self.routes, actor=actor)
        self.chained = digest
        return written

    # -- release gate ------------------------------------------------------------

    async def latest(
        self, key: str, con: asyncpg.Connection | asyncpg.Pool | None = None
    ) -> dict[str, Any] | None:
        """The most recent finished test-set run of ``key``: a later failed
        run withdraws an earlier pass."""
        row = await (con or self.pool).fetchrow(
            "SELECT id, state, standin, release_id, results, tokens, created_at, finished_at"
            " FROM flow_api.llm_evaluations WHERE evaluation_key = $1"
            " AND state IN ('passed', 'failed') ORDER BY id DESC LIMIT 1",
            key,
        )
        return None if row is None else _plain(row)

    async def gate(
        self, lock: Mapping[str, Any] | None, con: asyncpg.Connection | asyncpg.Pool | None = None
    ) -> str:
        """Error code that keeps a release with ``lock`` from approval and
        activation, or ``""`` (ADR 0083)."""
        key = evaluation_key(lock)
        if key is None:
            return ""
        latest = await self.latest(key, con)
        return refusal(lock, latest, accept_standin=self.accept_standin)

    async def request(self, release: Mapping[str, Any], *, actor: str) -> dict[str, Any]:
        """Queue the test-set run of a release; an open run of the same key
        is returned instead of a second one."""
        lock = release.get("lock") or {}
        key = evaluation_key(lock)
        if key is None:
            raise EvaluationError("FLOW-API-CONFLICT", "the release has no language-model step")
        # What a run cannot fix is refused before anything is queued.
        static = refusal(lock, {"state": "passed"}, accept_standin=True)
        if static:
            raise EvaluationError(static)
        async with self.pool.acquire() as con, con.transaction():
            await con.execute("SELECT pg_advisory_xact_lock(hashtext($1))", key)
            open_row = await con.fetchrow(
                "SELECT id FROM flow_api.llm_evaluations WHERE evaluation_key = $1"
                " AND state IN ('queued', 'running') ORDER BY id LIMIT 1",
                key,
            )
            if open_row is not None:
                evaluation_id = int(open_row["id"])
            else:
                evaluation_id = await con.fetchval(
                    "INSERT INTO flow_api.llm_evaluations (evaluation_key, environment,"
                    " workflow, release_id, deployment_digest, pins, cases, requested_by)"
                    " VALUES ($1, $2, $3, $4, $5, $6, $7, $8) RETURNING id",
                    key,
                    release["environment"],
                    release["workflow"],
                    release.get("id"),
                    release["deployment_digest"],
                    llm_steps(lock),
                    cases_of(str(release["definition"]), lock),
                    actor,
                )
                await governance.append(
                    con,
                    "llm.evaluation_requested",
                    object_kind="workflow",
                    object_id=str(release["workflow"]),
                    actor=actor,
                    detail={"evaluation": evaluation_id, "release": release.get("id"), "key": key},
                )
        out = await self.get(evaluation_id)
        assert out is not None  # noqa: S101 - written above
        return out

    async def get(self, evaluation_id: int) -> dict[str, Any] | None:
        row = await self.pool.fetchrow(
            "SELECT id, evaluation_key, environment, workflow, release_id, state, results,"
            " tokens, standin, requested_by, created_at, finished_at,"
            " jsonb_array_length(cases) AS cases"
            " FROM flow_api.llm_evaluations WHERE id = $1",
            evaluation_id,
        )
        return None if row is None else _plain(row)

    async def of_release(self, lock: Mapping[str, Any] | None) -> dict[str, Any] | None:
        """The newest test-set run for the pins of a release, in any state."""
        key = evaluation_key(lock)
        if key is None:
            return None
        evaluation_id = await self.pool.fetchval(
            "SELECT max(id) FROM flow_api.llm_evaluations WHERE evaluation_key = $1", key
        )
        return None if evaluation_id is None else await self.get(int(evaluation_id))

    async def claim(self, worker: str) -> dict[str, Any] | None:
        """The oldest queued run (or one whose worker lost its lease) for
        ``worker``, with a one-time token for its report."""
        token = secrets.token_urlsafe(32)
        row = await self.pool.fetchrow(
            "UPDATE flow_api.llm_evaluations SET state = 'running', worker = $1,"
            " token_hash = $2, lease_until = clock_timestamp() + make_interval(secs => $3)"
            " WHERE id = (SELECT id FROM flow_api.llm_evaluations"
            "  WHERE state = 'queued' OR (state = 'running' AND lease_until < clock_timestamp())"
            "  ORDER BY id LIMIT 1 FOR UPDATE SKIP LOCKED)"
            " RETURNING id, cases",
            worker,
            _hash(token),
            self.lease_s,
        )
        if row is None:
            return None
        return {"id": int(row["id"]), "token": token, "cases": row["cases"]}

    async def report(
        self,
        worker: str,
        evaluation_id: int,
        token: str,
        results: list[dict[str, Any]],
        *,
        standin: bool,
    ) -> dict[str, Any]:
        """Verdict of a run: every step reaches its ``min_pass``. Only the
        worker that holds the run, with its token, reports, and only once."""
        async with self.pool.acquire() as con, con.transaction():
            row = await con.fetchrow(
                "SELECT state, worker, token_hash, pins, cases, evaluation_key, workflow,"
                " release_id FROM flow_api.llm_evaluations WHERE id = $1 FOR UPDATE",
                evaluation_id,
            )
            if (
                row is None
                or row["state"] != "running"
                or row["worker"] != worker
                or not secrets.compare_digest(str(row["token_hash"]), _hash(token))
            ):
                raise EvaluationError("FLOW-API-CONFLICT", "not the open run of this worker")
            expected = {(c["step"], c["case"]) for c in row["cases"]}
            got = {(str(r.get("step")), int(r.get("case", -1))): r for r in results}
            if set(got) != expected or len(results) != len(expected):
                raise EvaluationError("FLOW-API-INVALID-REQUEST", "one result per case")
            kept = [
                {"step": s, "case": c, "failed": str(got[(s, c)].get("failed") or "")}
                for s, c in sorted(expected)
            ]
            ok = all(
                passed(
                    [r["failed"] == "" for r in kept if r["step"] == pointer],
                    float(pins.get("min_pass", 1)),
                )
                for pointer, pins in row["pins"].items()
            )
            tokens = sum(max(0, int(r.get("tokens") or 0)) for r in results)
            state = "passed" if ok else "failed"
            await con.execute(
                "UPDATE flow_api.llm_evaluations SET state = $2, results = $3, tokens = $4,"
                " standin = $5, finished_at = clock_timestamp(), token_hash = NULL,"
                " lease_until = NULL WHERE id = $1",
                evaluation_id,
                state,
                kept,
                tokens,
                standin,
            )
            await governance.append(
                con,
                "llm.evaluated",
                object_kind="workflow",
                object_id=str(row["workflow"]),
                actor=f"worker/{worker}",
                detail={
                    "evaluation": evaluation_id,
                    "release": row["release_id"],
                    "key": row["evaluation_key"],
                    "state": state,
                    "standin": standin,
                },
            )
        out = await self.get(evaluation_id)
        assert out is not None  # noqa: S101 - locked above
        return out

    # -- claim and report of llm steps ---------------------------------------------

    async def budget(self, deployment_digest: str) -> dict[str, Any]:
        """The budget pinned in the lock file of a deployment (ADR 0084)."""
        if deployment_digest not in self._budgets:
            lock = await self.pool.fetchval(
                "SELECT lock FROM flow_api.deployments WHERE deployment_digest = $1"
                " ORDER BY id DESC LIMIT 1",
                deployment_digest,
            )
            llm = (lock or {}).get("llm") or {}
            self._budgets[deployment_digest] = dict(llm.get("budget") or {})
        return self._budgets[deployment_digest]

    def output_mode(self, model: str) -> str:
        """How the step asks for its output schema on ``model`` (M-03): with
        the schema when the alias has ``json_schema``, else the only fallback
        ``json_object``, else not at all. A route of the environment file
        names no features and keeps the schema. The answer is checked in
        the worker in every case (FLO-45-A4)."""
        route = self.routes.route(model)
        features = route.features if route is not None else ()
        if not features or "json_schema" in features:
            return "json_schema"
        return "json_object" if "json_object" in features else "none"

    async def admit(  # noqa: PLR0913 - the facts of one llm call
        self,
        *,
        run_id: int,
        workflow: str,
        environment: str,
        deployment_digest: str,
        model: str,
        data_class: str,
        max_tokens: int | None,
        now: dt.datetime | None = None,
    ) -> tuple[str, int | None]:
        """``(refusal, token cap)`` of an llm step at the claim. The route is
        checked against the routes in force, not those of the release: a
        route withdrawn since stops the step (FA-06). A change of the routes
        since the last claim is chained first (SE-70)."""
        if self.chained is not None:
            await self.chain_policy(actor="flow-control")
        reason = self.routes.refusal(model, data_class)
        if reason:
            return reason, None
        budget = await self.budget(deployment_digest)
        if not budget:
            return "", max_tokens
        now = now or dt.datetime.now(dt.UTC)
        start = (
            now.replace(hour=0, minute=0, second=0, microsecond=0)
            if budget.get("period") == "day"
            else now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        )
        run = await self.pool.fetchrow(
            "SELECT coalesce(sum(tokens), 0) AS tokens, coalesce(sum(cost), 0) AS cost"
            " FROM flow_api.llm_usage WHERE run_id = $1",
            run_id,
        )
        period = await self.pool.fetchrow(
            "SELECT coalesce(sum(tokens), 0) AS tokens, coalesce(sum(cost), 0) AS cost"
            " FROM flow_api.llm_usage WHERE workflow = $1 AND environment = $2 AND at >= $3",
            workflow,
            environment,
            start,
        )
        used: dict[str, Decimal] = {
            "run_tokens": Decimal(run["tokens"]),
            "run_cost": Decimal(run["cost"]),
            "period_tokens": Decimal(period["tokens"]),
            "period_cost": Decimal(period["cost"]),
        }
        for name, value in used.items():
            limit = budget.get(name)
            if limit is not None and value >= Decimal(str(limit)):
                return BUDGET, None
        cap = max_tokens
        for name in ("run_tokens", "period_tokens"):
            limit = budget.get(name)
            if limit is not None:
                left = int(limit) - int(used[name])
                cap = left if cap is None else min(cap, left)
        return "", cap

    async def record(  # noqa: PLR0913 - one column each
        self,
        *,
        run_id: int,
        workflow: str,
        environment: str,
        step: str,
        output: Any,
    ) -> None:
        """Tokens and cost of a reported llm call (no prompt, no answer)."""
        usage = output.get("usage") if isinstance(output, Mapping) else None
        if not isinstance(usage, Mapping):
            return
        try:
            tokens = max(0, int(usage.get("total_tokens") or 0))
            raw_cost = usage.get("cost")
            cost = None if raw_cost is None else max(Decimal(0), Decimal(str(raw_cost)))
        except (TypeError, ValueError, ArithmeticError):
            return
        await self.pool.execute(
            "INSERT INTO flow_api.llm_usage (run_id, workflow, environment, step, tokens, cost)"
            " VALUES ($1, $2, $3, $4, $5, $6)",
            run_id,
            workflow,
            environment,
            step,
            tokens,
            cost,
        )


async def record_policy(pool: asyncpg.Pool, policy: RoutePolicy, *, actor: str) -> bool:
    """SE-70: the model routes in force are a policy; every change of them,
    above all a relaxation beyond ``local``, is a governance entry. Called
    when flow-control starts and at a claim after the routes changed
    (:meth:`LlmControl.chain_policy`); True when an entry was written."""
    async with pool.acquire() as con, con.transaction():
        await con.execute("SELECT pg_advisory_xact_lock(hashtext('llm.route_policy'))")
        body = await con.fetchval(
            "SELECT body FROM flow_gov.chain WHERE body::jsonb ->> 'action' = 'llm.route_policy'"
            " ORDER BY seq DESC LIMIT 1"
        )
        last = json.loads(body)["detail"].get("digest") if body else RoutePolicy().digest
        if last == policy.digest:
            return False
        await governance.append(
            con,
            "llm.route_policy",
            object_kind="installation",
            object_id="model_routes",
            actor=actor,
            detail={
                "digest": policy.digest,
                "preset": policy.preset,
                "relaxed": policy.relaxed,
                "models": sorted(policy.routes),
            },
        )
        return True
