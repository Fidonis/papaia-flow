"""Helpers of the contract database tests (``make test-db``)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

from engine_support import DIGEST, Env, engine

from papaia_flow_contract import ingress as ing
from papaia_flow_contract.migrate import migrate_contract
from papaia_flow_contract.registry import Binding, Registry
from papaia_flow_engine import pool as engine_pool
from papaia_flow_engine.interface import Complete, Extend, PlanContext, StepPlan

KEY = b"k" * 32


class OneStep:
    """Planner: every run has one step ``a`` and then succeeds."""

    async def next(self, context: PlanContext) -> Extend | Complete:
        if context.steps:
            return Complete("succeeded")
        return Extend((StepPlan("a"),))


def manifest(name: str = "demo", delivery: str = "stream", **trigger: Any) -> dict[str, Any]:
    return {
        "apiVersion": "provider.flow.papaia/v1alpha",
        "kind": "Provider",
        "metadata": {
            "name": name,
            "vendor": "fidonis",
            "version": "1.0.0",
            "license": "MIT",
            "contract": "v1alpha",
        },
        "spec": {
            "endpoint": {"base_path": "/v1"},
            "triggers": [
                {
                    "name": "tick",
                    "version": 1,
                    "title": {"en": "Tick"},
                    "delivery": delivery,
                    "guarantee": "at_least_once",
                    "replay": "source",
                    "config_schema": {"type": "object"},
                    "events": [{"type": "x.demo.tick.v1"}],
                    "trust": "untrusted",
                    **trigger,
                }
            ],
        },
    }


def event(i: int | str, source: str = "urn:demo:s1", **kw: Any) -> dict[str, Any]:
    return {
        "specversion": "1.0",
        "id": str(i),
        "source": source,
        "type": "x.demo.tick.v1",
        "data": {"n": i},
        **kw,
    }


@dataclass
class ContractEnv:
    env: Env
    ingress: ing.PgIngress
    registry: Registry
    digest: str

    async def val(self, query: str, *args: Any) -> Any:
        return await self.env.pool.fetchval(query, *args)

    async def sql(self, query: str, *args: Any) -> None:
        await self.env.pool.execute(query, *args)

    async def bind(self, sub: str = "s1", **kw: Any) -> None:
        await self.registry.bind(
            Binding(
                id=sub,
                provider=kw.pop("provider", "demo"),
                trigger="tick",
                workflow=kw.pop("workflow", "w"),
                folder="f",
                deployment_digest=DIGEST,
                config=kw.pop("config", {}),
                source=kw.pop("source", "urn:demo:" + sub),
                **kw,
            )
        )

    async def instance(self, name: str = "i1", provider: str = "demo") -> ing.Instance:
        session = await self.ingress.open_session(provider, name, self.digest, ["v1alpha"])
        return await self.ingress.authenticate(session.token)

    async def leased(self, sub: str = "s1", name: str = "i1") -> tuple[ing.Instance, int]:
        """An instance with a heartbeat that holds the lease of ``sub``."""
        inst = await self.instance(name)
        await self.ingress.subscriptions(inst)
        await self.registry.assign_leases()
        listing = await self.ingress.subscriptions(inst)
        (s,) = [s for s in listing.subscriptions if s.id == sub]
        return inst, s.epoch

    async def expire_lease(self, sub: str = "s1") -> None:
        await self.sql(
            "UPDATE flow_providers.subscriptions"
            " SET lease_until = clock_timestamp() - interval '1 second' WHERE id = $1",
            sub,
        )


async def reset_contract(dsn: str) -> None:
    con = await engine_pool.connect(dsn)
    try:
        await con.execute(
            "DROP SCHEMA IF EXISTS flow_providers CASCADE;"
            " DROP TABLE IF EXISTS public.flow_providers_migrations"
        )
        await migrate_contract(con)
    finally:
        await con.close()


@asynccontextmanager
async def contract(
    dsn: str, *, delivery: str = "stream", **trigger: Any
) -> AsyncIterator[ContractEnv]:
    async with engine(dsn, planner=OneStep()) as env:
        await reset_contract(dsn)
        registry = Registry(env.pool)
        digest = await registry.register(manifest(delivery=delivery, **trigger))
        yield ContractEnv(env, ing.PgIngress(env.pool, KEY), registry, digest)
