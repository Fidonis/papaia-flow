"""Read access to the kill switches for services outside the execution layer.

``flow-ingress`` rejects deliveries of a provider whose kill switch is on
(OP-100) without touching the execution layer's tables itself (AR-03): the
query and the privilege it needs live here.
"""

from __future__ import annotations

import re

import asyncpg

_ROLE = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")


async def provider_switch(con: asyncpg.Connection, provider: str) -> str | None:
    """The active switch that blocks ``provider`` (``global``, ``platform``
    for the halt of the whole platform, or ``provider:<name>``), or ``None``."""
    scope: str | None = await con.fetchval(
        "SELECT scope FROM flow_exec.kill_switches"
        " WHERE scope IN ('global', 'platform') OR scope = 'provider:' || $1"
        " ORDER BY scope LIMIT 1",
        provider,
    )
    return scope


# Switches that stop the whole installation: the global kill switch of Flow
# and the mirrored halt of the platform (ADR 0134).
INSTALLATION_SCOPES = ("global", "platform")


def installation_switch(scopes: list[str]) -> str | None:
    """The switch among ``scopes`` that stops the whole installation; the
    halt of the platform is named first."""
    for scope in ("platform", "global"):
        if scope in scopes:
            return scope
    return None


def read_grants(role: str) -> list[str]:
    """Privileges a role needs for :func:`provider_switch`."""
    if not _ROLE.match(role):
        raise ValueError(f"invalid role name {role!r}")
    return [
        f"GRANT USAGE ON SCHEMA flow_exec TO {role}",
        f"GRANT SELECT ON flow_exec.kill_switches TO {role}",
    ]
