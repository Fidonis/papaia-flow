"""Rate limits of the API and quotas of run starts (ADR 0117).

**Rate limit.** Every call of the API and of the tool endpoint passes
``FlowApi.invoke``; there one token bucket per person and per service
identity is charged with one statement on PostgreSQL (no other store). The
installation sets the default (``FLOW_API_RATE_PER_S``, ``FLOW_API_RATE_BURST``)
and wider or narrower limits per realm role (``FLOW_API_RATE_ROLES``, e.g.
``flow-admin=50:200``); the most generous limit among the roles of the caller
applies. Without ``FLOW_API_RATE_PER_S`` nothing is limited. A refused call
is ``FLOW-API-RATE-LIMITED`` (429) with ``Retry-After``. Decisions on
approvals and releases, kill switches and break-glass are never limited.

**Quotas.** Per workflow or per folder (with its subfolders): started runs
per hour and per day, and unfinished runs per starting person. They are set
over the API (``POST /quotas``) and enforced by flow-control at the ``start``
command, the path of persons and service identities; starts by triggers have
the rate of their subscription. Runs are counted through the execution
layer (:mod:`papaia_flow_engine.quota`). A refused start is
``FLOW-QUOTA-RUNS-EXCEEDED`` or ``FLOW-QUOTA-CONCURRENT-EXCEEDED`` (429) with
``Retry-After``.

Operations and the command are registered in :mod:`papaia_flow_services.api`
and :mod:`papaia_flow_services.commands`.
"""

from __future__ import annotations

import asyncio
import math
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import asyncpg

from papaia_flow_access.matrix import Action
from papaia_flow_access.model import Target
from papaia_flow_engine import quota as run_quota
from papaia_flow_engine.interface import RunStart
from papaia_flow_services.api_store import Deployments
from papaia_flow_services.problems import ApiError

if TYPE_CHECKING:
    from papaia_flow_services.api import Call, FlowApi
    from papaia_flow_services.oidc import Principal

# Operations that are never rate limited: a decision that waits for a person
# and the emergency controls must not be throttled away.
EXEMPT = frozenset(
    {
        "decide_approval",
        "decide_task",
        "submit_task_form",
        "decide_release",
        "set_switch",
        "activate_breakglass",
        "confirm_breakglass",
        "end_breakglass",
    }
)
RETRY_AFTER_MAX_S = 24 * 3600
# A bucket nobody charged for a day is full again under every accepted rate
# (see _rate): its row says nothing but when its subject called last.
BUCKET_IDLE_S = 24 * 3600
CONCURRENT_RETRY_S = 60


@dataclass(frozen=True)
class Rate:
    per_s: float
    burst: int


def _rate(per_s: str, burst: str, name: str) -> Rate:
    try:
        rate = Rate(float(per_s), int(burst))
    except ValueError as exc:
        raise ValueError(f"{name}: a rate is <calls per second> and <burst>") from exc
    if not (rate.per_s > 0 and rate.burst >= 1 and math.isfinite(rate.per_s)):
        raise ValueError(f"{name}: rate and burst must be positive")
    if rate.burst / rate.per_s > BUCKET_IDLE_S:
        # A bucket idle for that long is dropped as full (purge_buckets).
        raise ValueError(f"{name}: the burst must refill within a day")
    return rate


@dataclass
class ApiLimits:
    pool: asyncpg.Pool
    default: Rate
    roles: Mapping[str, Rate] = field(default_factory=dict)
    # Called with the name of every refused operation (the metric).
    on_refusal: Callable[[str], None] | None = None

    def rate_for(self, roles: frozenset[str]) -> Rate:
        """The most generous limit among the limits of ``roles``, else the default."""
        own = [self.roles[r] for r in roles if r in self.roles]
        return max(own, key=lambda r: (r.per_s, r.burst)) if own else self.default

    async def admit(self, principal: Principal, operation: str) -> None:
        """Charge one call; raises ``FLOW-API-RATE-LIMITED`` when the bucket is empty."""
        if operation in EXEMPT:
            return
        rate = self.rate_for(principal.roles)
        subject = (
            f"person:{principal.person_id}"
            if principal.person_id
            else f"service:{principal.subject}"
        )
        wait = await take(self.pool, subject, rate)
        if wait <= 0:
            return
        if self.on_refusal is not None:
            self.on_refusal(operation)
        raise ApiError(
            "FLOW-API-RATE-LIMITED",
            f"at most {rate.per_s:g} calls per second with a burst of {rate.burst}",
            retry_after=_retry_after(wait),
        )


async def take(pool: asyncpg.Pool, subject: str, rate: Rate) -> float:
    """Charge one token of the shared bucket ``subject``; 0 when taken, else the
    seconds until the next token. Every flow-api instance charges the same row."""
    # One statement: refill by the time passed, take one token if there is one.
    taken = await pool.fetchval(
        "INSERT INTO flow_api.rate_buckets AS b (subject, tokens) VALUES ($1, $2::float8 - 1)"
        " ON CONFLICT (subject) DO UPDATE SET"
        " tokens = least($2::float8, b.tokens + extract(epoch FROM clock_timestamp()"
        " - b.updated_at) * $3::float8) - 1, updated_at = clock_timestamp()"
        " WHERE least($2::float8, b.tokens + extract(epoch FROM clock_timestamp()"
        " - b.updated_at) * $3::float8) >= 1 RETURNING tokens",
        subject,
        float(rate.burst),
        rate.per_s,
    )
    if taken is not None:
        return 0.0
    tokens = await pool.fetchval(
        "SELECT least($2::float8, tokens + extract(epoch FROM clock_timestamp()"
        " - updated_at) * $3::float8) FROM flow_api.rate_buckets WHERE subject = $1",
        subject,
        float(rate.burst),
        rate.per_s,
    )
    return max(max(1.0 - float(tokens or 0.0), 0.0) / rate.per_s, 1e-6)


# -- what the buckets keep about a person ------------------------------------------------


def _bucket(person: str) -> str:
    return f"person:{person}"


def search_bucket(person: str) -> str:
    """The bucket of a person's searches for persons (ADR 0124)."""
    return f"person-search:{person}"


def data_bucket(person: str) -> str:
    """The bucket of a person's summaries and exports of their own data (ADR 0124)."""
    return f"person-data:{person}"


def data_chain_bucket(person: str) -> str:
    """When the export of a person's own data was last chained (ADR 0124)."""
    return f"person-data-chain:{person}"


def person_buckets(person: str) -> list[str]:
    return [_bucket(person), search_bucket(person), data_bucket(person), data_chain_bucket(person)]


async def of_person(con: asyncpg.Connection | asyncpg.Pool, person: str) -> list[dict[str, Any]]:
    """The bucket of a person for the subject export (Art. 15): the tokens
    left and the time of the last call that was charged."""
    rows = await con.fetch(
        "SELECT tokens, updated_at FROM flow_api.rate_buckets WHERE subject = ANY($1::text[])"
        " ORDER BY subject",
        person_buckets(person),
    )
    return [{"tokens": r["tokens"], "updated_at": r["updated_at"].isoformat()} for r in rows]


async def erase_person(con: asyncpg.Connection | asyncpg.Pool, person: str) -> int:
    """Drop the bucket of a person (Art. 17). The next call of the person
    starts a full bucket, as the first call did."""
    gone: int = await con.fetchval(
        "WITH d AS (DELETE FROM flow_api.rate_buckets WHERE subject = ANY($1::text[])"
        " RETURNING 1) SELECT count(*) FROM d",
        person_buckets(person),
    )
    return gone


async def purge_buckets(pool: asyncpg.Pool, idle_s: float = BUCKET_IDLE_S) -> int:
    """Drop the buckets nobody charged for ``idle_s``; returns their number."""
    gone: int = await pool.fetchval(
        "WITH d AS (DELETE FROM flow_api.rate_buckets"
        " WHERE updated_at < clock_timestamp() - make_interval(secs => $1::float8)"
        " RETURNING 1) SELECT count(*) FROM d",
        idle_s,
    )
    return gone


def _retry_after(seconds: float) -> int:
    return min(max(math.ceil(seconds), 1), RETRY_AFTER_MAX_S)


def limits_from(
    env: Mapping[str, str], pool: asyncpg.Pool, on_refusal: Callable[[str], None] | None = None
) -> ApiLimits | None:
    """The rate limits of the installation; None when none is configured."""
    if not env.get("FLOW_API_RATE_PER_S"):
        return None
    default = _rate(
        env["FLOW_API_RATE_PER_S"], env.get("FLOW_API_RATE_BURST", "20"), "FLOW_API_RATE_PER_S"
    )
    roles: dict[str, Rate] = {}
    for part in filter(None, (p.strip() for p in env.get("FLOW_API_RATE_ROLES", "").split(","))):
        role, _, value = part.partition("=")
        per_s, colon, burst = value.partition(":")
        if not role.strip() or not colon:
            raise ValueError("FLOW_API_RATE_ROLES: entries are <role>=<per second>:<burst>")
        roles[role.strip()] = _rate(per_s, burst, "FLOW_API_RATE_ROLES")
    return ApiLimits(pool, default, roles, on_refusal)


# -- quotas -------------------------------------------------------------------------------

LIMITS = ("runs_per_hour", "runs_per_day", "concurrent_per_starter")
QUOTA_MAX = 1_000_000


def _folder(scope: str) -> str:
    """The folder of a folder scope as runs name it (no leading slash)."""
    return scope.removeprefix("folder:").strip("/")


def scopes_of(workflow: str, folder: str) -> list[str]:
    """The quota scopes that apply to a run of ``workflow`` in ``folder``:
    the workflow, its folder, every folder above it and the root."""
    parts = [p for p in folder.strip("/").split("/") if p]
    folders = ["/" + "/".join(parts[:i]) for i in range(len(parts), 0, -1)] + ["/"]
    return [f"workflow:{workflow}"] + [f"folder:{f}" for f in folders]


@dataclass
class Quotas:
    pool: asyncpg.Pool
    on_refusal: Callable[[str], None] | None = None
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    async def listed(self) -> list[dict[str, Any]]:
        rows = await self.pool.fetch("SELECT * FROM flow_api.run_quotas ORDER BY scope")
        return [
            {**{k: r[k] for k in ("scope", *LIMITS, "updated_by")}, "updated_at": r["updated_at"]}
            for r in rows
        ]

    async def set(self, scope: str, limits: Mapping[str, int | None], actor: str) -> dict[str, Any]:
        values = [limits.get(name) for name in LIMITS]
        if all(v is None for v in values):
            await self.pool.execute("DELETE FROM flow_api.run_quotas WHERE scope = $1", scope)
            return {"scope": scope, **dict.fromkeys(LIMITS), "removed": True}
        await self.pool.execute(
            "INSERT INTO flow_api.run_quotas (scope, runs_per_hour, runs_per_day,"
            " concurrent_per_starter, updated_by) VALUES ($1, $2, $3, $4, $5)"
            " ON CONFLICT (scope) DO UPDATE SET runs_per_hour = $2, runs_per_day = $3,"
            " concurrent_per_starter = $4, updated_by = $5, updated_at = clock_timestamp()",
            scope,
            *values,
            actor,
        )
        return {"scope": scope, **dict(zip(LIMITS, values, strict=True)), "removed": False}

    async def started(self, start: RunStart, begin: Callable[[], Awaitable[int]]) -> int:
        """Start a run with ``begin`` unless a quota that applies to it is
        used up. Starts under a quota are counted and started one after
        another, so two of them cannot both take the last place; flow-control
        is the only process that starts them (the leader)."""
        rows = await self.pool.fetch(
            "SELECT * FROM flow_api.run_quotas WHERE scope = ANY($1::text[])",
            scopes_of(start.workflow, start.folder),
        )
        if not rows:
            return await begin()
        async with self._lock:
            await self._check(start, rows)
            return await begin()

    async def _check(self, start: RunStart, rows: list[asyncpg.Record]) -> None:
        for row in rows:
            scope = row["scope"]
            where: dict[str, Any] = (
                {"workflow": scope.removeprefix("workflow:")}
                if scope.startswith("workflow:")
                else {"folder": _folder(scope)}
            )
            counts = await run_quota.start_counts(self.pool, started_by=start.started_by, **where)
            for name, used, window_s, oldest in (
                ("runs_per_hour", counts.hour, 3600.0, counts.oldest_hour_s),
                ("runs_per_day", counts.day, 86400.0, counts.oldest_day_s),
            ):
                if row[name] is not None and used >= row[name]:
                    self._refuse(
                        "FLOW-QUOTA-RUNS-EXCEEDED",
                        f"{scope}: {name} is {row[name]}",
                        window_s - (oldest or 0.0),
                    )
            limit = row["concurrent_per_starter"]
            if limit is not None and start.started_by and counts.concurrent >= limit:
                self._refuse(
                    "FLOW-QUOTA-CONCURRENT-EXCEEDED",
                    f"{scope}: concurrent_per_starter is {limit}",
                    CONCURRENT_RETRY_S,
                )

    def _refuse(self, code: str, detail: str, wait_s: float) -> None:
        if self.on_refusal is not None:
            self.on_refusal(code)
        raise ApiError(code, detail, retry_after=_retry_after(wait_s))


def quota_refusals(registry: Any) -> Callable[[str], None]:
    """The counter of starts refused by a quota, by code (flow-control)."""
    counter = registry.counter(
        "flow_quota_refused_total", "Run starts refused by a quota.", ["code"]
    )
    return lambda code: counter.inc(code=code)


# Entry of the governance chain (action, object kind, object).
GOVERNED: dict[str, tuple[str, str, Callable[[dict[str, Any]], object]]] = {
    "set_quota": ("quota.set", "quota", lambda a: a["scope"]),
}


def commands(quotas: Quotas) -> dict[str, Callable[[dict[str, Any]], Awaitable[Any]]]:
    async def set_quota(args: dict[str, Any]) -> dict[str, Any]:
        limits = {name: args.get(name) for name in LIMITS}
        return await quotas.set(str(args["scope"]), limits, actor=str(args["actor"]))

    return {"set_quota": set_quota}


_COUNT = {"type": ["integer", "null"], "minimum": 1, "maximum": QUOTA_MAX}

# Keyword arguments of the operations (``papaia_flow_services.api.Op``).
OPERATIONS: tuple[dict[str, Any], ...] = (
    {
        "method": "GET",
        "path": "/quotas",
        "name": "list_quotas",
        "resource": "runs",
        "summary": "Quotas of run starts per workflow and folder",
        "action": Action.VIEW_WORKFLOW,
    },
    {
        "method": "POST",
        "path": "/quotas",
        "name": "set_quota",
        "resource": "runs",
        "summary": "Set the quota of a workflow (workflow:name) or folder (folder:/path):"
        " started runs per hour and day, unfinished runs per starter; no limit removes it",
        "action": Action.MANAGE_BINDINGS,
        "writes": True,
        "body": {
            "type": "object",
            "required": ["scope"],
            "properties": {"scope": {"type": "string"}, **dict.fromkeys(LIMITS, _COUNT)},
        },
    },
)


async def _scope_folder(deployments: Deployments, scope: Any) -> str:
    """The folder (``/a/b``) a quota scope belongs to."""
    if isinstance(scope, str) and scope.startswith("folder:/"):
        return "/" + _folder(scope)
    if isinstance(scope, str) and scope.startswith("workflow:") and len(scope) > len("workflow:"):
        history = await deployments.history(scope.removeprefix("workflow:"))
        if not history:
            raise ApiError("FLOW-API-NOT-FOUND", scope)
        return "/" + str(history[0]["folder"]).strip("/")
    raise ApiError("FLOW-API-INVALID-REQUEST", "scope is workflow:<name> or folder:/<path>")


async def list_quotas(api: FlowApi, call: Call) -> tuple[int, Any]:
    out = []
    for quota in await Quotas(api.access.pool).listed():
        try:
            folder = await _scope_folder(api.deployments, quota["scope"])
        except ApiError:
            continue  # the workflow is gone
        if call.guard.allows(Action.VIEW_WORKFLOW, api._wf(folder.strip("/"))):
            out.append({**quota, "updated_at": quota["updated_at"].isoformat()})
    return 200, {"quotas": out}


async def set_quota(api: FlowApi, call: Call) -> tuple[int, Any]:
    body = call.body
    unknown = sorted(set(body) - {"scope", *LIMITS})
    if unknown:
        raise ApiError("FLOW-API-INVALID-REQUEST", f"unknown field {unknown[0]}")
    folder = await _scope_folder(api.deployments, body.get("scope"))
    call.guard.require(
        Action.MANAGE_BINDINGS, Target(folder=folder, environment=api.environment.name)
    )
    limits: dict[str, int | None] = {}
    for name in LIMITS:
        value = body.get(name)
        ok = isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= QUOTA_MAX
        if value is not None and not ok:
            raise ApiError("FLOW-API-INVALID-REQUEST", f"{name} is 1 to {QUOTA_MAX} or absent")
        limits[name] = value
    scope = str(body["scope"])
    if scope.startswith("folder:"):
        scope = "folder:" + folder
    return 200, await api.control.send(
        "set_quota", {"scope": scope, **limits, "actor": api._actor(call)}, call.command
    )


Handler = Callable[["FlowApi", "Call"], Awaitable[tuple[int, Any]]]
HANDLERS: dict[str, Handler] = {"list_quotas": list_quotas, "set_quota": set_quota}
