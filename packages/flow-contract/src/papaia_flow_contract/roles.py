"""Database privileges of ``flow-ingress`` (OP-07, extended by ADR 0008).

OP-07: the ingress may only insert events and write position markers. The
decision record of ADR 0008 adds what the contract needs on top: heartbeat
and lease renewal of its own instances, the token bucket and the drop counter
of a subscription, marking events dropped under ``drop_oldest``, artifacts and
audit rows. Assigning leases, binding subscriptions, consuming events and
deleting anything stay with ``flow-control``.

The statements are applied by the installation (B-04) to a role created there;
the database tests apply them to a throw-away role.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from papaia_flow_engine import switches

ROLE_NAME = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")


def ingress_grants(role: str) -> list[str]:
    if not ROLE_NAME.match(role):
        raise ValueError(f"invalid role name {role!r}")
    return [
        f"GRANT USAGE ON SCHEMA flow_providers TO {role}",
        *switches.read_grants(role),
        f"GRANT SELECT ON flow_providers.providers TO {role}",
        f"GRANT SELECT, INSERT ON flow_providers.instances TO {role}",
        f"GRANT UPDATE (last_heartbeat, disturbed, closed) ON flow_providers.instances TO {role}",
        f"GRANT SELECT ON flow_providers.subscriptions TO {role}",
        f"GRANT UPDATE (position, lease_until, bucket_tokens, bucket_at, dropped)"
        f" ON flow_providers.subscriptions TO {role}",
        f"GRANT SELECT, INSERT ON flow_providers.events TO {role}",
        f"GRANT UPDATE (consumed, dropped) ON flow_providers.events TO {role}",
        f"GRANT SELECT, INSERT, UPDATE (received_at) ON flow_providers.event_keys TO {role}",
        f"GRANT SELECT, INSERT ON flow_providers.artifacts TO {role}",
        f"GRANT UPDATE (referenced, expires_at, execution) ON flow_providers.artifacts TO {role}",
        f"GRANT INSERT ON flow_providers.audit TO {role}",
        # ADR 0080: which provider may bind uploads to an execution.
        f"GRANT SELECT ON flow_providers.executions TO {role}",
        # WP8 (ADR 0035): replay lock, back channel and callbacks.
        f"GRANT SELECT, INSERT, UPDATE (seen_at) ON flow_providers.delivery_ids TO {role}",
        f"GRANT SELECT ON flow_providers.action_jobs TO {role}",
        f"GRANT UPDATE (state, instance, fetched_at, answer, answered_at)"
        f" ON flow_providers.action_jobs TO {role}",
        f"GRANT SELECT ON flow_providers.callbacks TO {role}",
        f"GRANT UPDATE (used_at, answer) ON flow_providers.callbacks TO {role}",
        # ADR 0121: answers to webhook callers; flow-control writes them.
        f"GRANT SELECT ON flow_providers.answers TO {role}",
    ]


async def provision_ingress_role(con: Any, role: str, password: str) -> None:
    """Create or update the login role of ``flow-ingress`` and grant OP-07.

    Used by installations that let ``flow-control`` provision the role (the
    dev stack).
    """
    await provision_role(con, role, password, ingress_grants)


async def provision_role(
    con: Any, role: str, password: str, grants: Callable[[str], list[str]]
) -> None:
    """Create or update a login role of a Flow service and apply ``grants(role)``.

    Idempotent; the password is passed as a quoted literal built by the
    server (``format('%L')``), never by string concatenation here.
    """
    if not ROLE_NAME.match(role):
        raise ValueError(f"invalid role name {role!r}")
    if len(password) < 16:  # noqa: PLR2004
        raise ValueError(f"password of role {role} shorter than 16 characters")
    exists = await con.fetchval("SELECT 1 FROM pg_roles WHERE rolname = $1", role)
    verb = "ALTER" if exists else "CREATE"
    stmt = await con.fetchval(
        "SELECT format('%s ROLE %I LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE"
        " NOINHERIT PASSWORD %L', $1::text, $2::text, $3::text)",
        verb,
        role,
        password,
    )
    await con.execute(stmt)
    for grant in grants(role):
        await con.execute(grant)
