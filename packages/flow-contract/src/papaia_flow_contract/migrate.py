"""Migrations of the schema ``flow_providers`` with the runner of the engine."""

from __future__ import annotations

import asyncpg

from papaia_flow_engine.migrate import migrate

PACKAGE = "papaia_flow_contract.migrations"
TABLE = "flow_providers_migrations"


async def migrate_contract(con: asyncpg.Connection) -> list[int]:
    """Apply the missing migrations of ``flow_providers``."""
    return await migrate(con, package=PACKAGE, table=TABLE)
