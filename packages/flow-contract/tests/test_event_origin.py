"""The origin of an event on a database from before it was recorded (ADR 0230).

flow-control migrates at every start, so an upgrade and the start on the
restored backup of an older version are the same case: the tables of
migration 13 with their content, then the missing migration. The origin of
the events in it stays empty and is not derived from their subscription.
"""

from __future__ import annotations

from typing import Any

import pytest
from contract_support import manifest
from engine_support import dsn, run  # noqa: F401 - fixture

from papaia_flow_contract.migrate import PACKAGE, migrate_contract
from papaia_flow_contract.registry import Registry
from papaia_flow_contract.spec import manifest_digest
from papaia_flow_engine import migrate as engine_migrate
from papaia_flow_engine import pool as engine_pool

BEFORE = 13


def test_an_older_database_with_events_gets_the_columns_and_no_guessed_origin(
    dsn: str,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    every = engine_migrate.available(PACKAGE)

    def older(_package: str) -> list[Any]:
        return [m for m in every if m.version <= BEFORE]

    async def body() -> None:
        con = await engine_pool.connect(dsn)
        try:
            await con.execute(
                "DROP SCHEMA IF EXISTS flow_providers CASCADE;"
                " DROP TABLE IF EXISTS public.flow_providers_migrations"
            )
            with monkeypatch.context() as patched:
                patched.setattr(engine_migrate, "available", older)
                assert (await migrate_contract(con))[-1] == BEFORE
            await con.execute(
                "INSERT INTO flow_providers.providers (name, manifest, manifest_digest, state)"
                " VALUES ('demo', $1, $2, 'accepted')",
                manifest(),
                manifest_digest(manifest()),
            )
            await con.execute(
                "INSERT INTO flow_providers.subscriptions (id, provider, trigger, trigger_version,"
                " config, source, workflow, folder, deployment_digest)"
                " VALUES ('s1', 'demo', 'tick', 1, '{}', 'urn:demo:s1', 'w', 'f', $1)",
                "sha256:" + "a" * 64,
            )
            seq = await con.fetchval(
                "INSERT INTO flow_providers.events (subscription, source, event_id, envelope,"
                " consumed, run_id) VALUES ('s1', 'urn:demo:s1', 'm-1', $1, true, 7)"
                " RETURNING seq",
                {"id": "m-1", "type": "x.demo.tick.v1", "data": {"n": 1}},
            )
            assert await migrate_contract(con) == [m.version for m in every if m.version > BEFORE]
            assert await migrate_contract(con) == []
        finally:
            await con.close()
        pool = await engine_pool.create_pool(dsn, min_size=1, max_size=1)
        try:
            assert await Registry(pool).starting_event(7, seq) == {
                "origin": None,
                "provider": None,
                "type": "x.demo.tick.v1",
                "subscription": "s1",
                "id": "m-1",
            }
        finally:
            await pool.close()

    run(body())
