"""The stored approval rules of the installation (ADR 0218).

flow-control writes the one row of ``flow_api.approval_rules``
(:func:`store`); flow-api reads it. Both prepare a release with
:func:`in_force`. A row that no longer parses, for example after a return to
an older version of Flow, counts as the default: the fixed rules of the
levels ask for at least as much as any document.
"""

from __future__ import annotations

import json
import logging
from typing import Any

import asyncpg
from papaia_flow_release.rules import DEFAULT, ApprovalRules, RulesError, parse

from papaia_flow_services import governance

log = logging.getLogger(__name__)


async def in_force(pool: asyncpg.Pool | asyncpg.Connection) -> ApprovalRules:
    """The rules in force; the default without a row."""
    row = await pool.fetchrow("SELECT version, document FROM flow_api.approval_rules")
    if row is None:
        return DEFAULT
    document = row["document"]
    try:
        return parse(
            json.loads(document) if isinstance(document, str) else document,
            version=int(row["version"]),
        )
    except RulesError as exc:
        log.warning(
            "approval rules version=%s do not parse, default holds: %s", row["version"], exc
        )
        return DEFAULT


async def shown(pool: asyncpg.Pool) -> dict[str, Any]:
    """What the settings page reads: the rules, their version and who
    changed them last."""
    row = await pool.fetchrow("SELECT changed_by, changed_at FROM flow_api.approval_rules")
    rules = await in_force(pool)
    return {
        "version": rules.version,
        "document": rules.document(),
        "changed_by": row["changed_by"] if row else None,
        "changed_at": row["changed_at"].isoformat() if row else None,
    }


async def store(con: asyncpg.Connection, document: object, *, actor: str) -> ApprovalRules:
    """Put ``document`` in force and record the change in the chain. Raises
    :class:`RulesError` for a document Flow cannot follow. Versions prepared
    before keep the rules they were prepared with."""
    wanted = parse(document)
    before = await in_force(con)
    version: int = await con.fetchval(
        "INSERT INTO flow_api.approval_rules (version, document, changed_by)"
        " VALUES (1, $1, $2)"
        " ON CONFLICT (singleton) DO UPDATE SET version = flow_api.approval_rules.version + 1,"
        " document = EXCLUDED.document, changed_by = EXCLUDED.changed_by,"
        " changed_at = clock_timestamp() RETURNING version",
        json.dumps(wanted.document()),
        actor,
    )
    await governance.append(
        con,
        "approval_rules.changed",
        object_kind="installation",
        object_id="approval-rules",
        actor=actor,
        detail={"version": version, "team_before": before.team, "team_after": wanted.team},
    )
    return parse(wanted.document(), version=version)
