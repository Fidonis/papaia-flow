"""What Flow holds about one person and what stays after an erasure, for the
data protection officer (ADR 0087, amendment): counts, the state of the
account, the folders nobody else answers for, and the rows of the export that
belong to rights, drafts and the directory. No payload of a run."""

from __future__ import annotations

from typing import Any

import asyncpg

# What is counted: key and query by the person id (the access log: by pseudonym).
_COUNTS: dict[str, str] = {
    "notifications": "SELECT count(*) FROM flow_api.notification_deliveries WHERE person_id = $1",
    "settings": (
        "SELECT count(*) FROM (SELECT 1 FROM flow_api.notification_preferences WHERE person_id = $1"
        " UNION ALL SELECT 1 FROM flow_api.notification_addresses WHERE person_id = $1"
        " UNION ALL SELECT 1 FROM flow_api.person_settings WHERE person_id = $1) s"
    ),
    "drafts": "SELECT count(*) FROM flow_api.draft_scratch WHERE person = $1",
    "requests": "SELECT count(*) FROM flow_api.workflow_requests WHERE requested_by = $1",
    "approvals": (
        "SELECT count(*) FROM (SELECT task_id FROM flow_api.approval_votes WHERE person = $1 OR"
        " deputy = $1"
        " UNION SELECT id FROM flow_api.approval_tasks WHERE $1 = ANY(persons)) s"
    ),
    "evidence": (
        "SELECT count(*) FROM flow_gov.approval_evidence"
        " WHERE pseudonymised_at IS NULL AND (person = $1 OR deputy = $1)"
    ),
    "rights": (
        "SELECT count(*) FROM (SELECT 1 FROM flow_access.bindings WHERE kind = 'person' AND"
        " subject = $1"
        "  AND revoked_at IS NULL"
        " UNION ALL SELECT 1 FROM flow_access.designations WHERE person = $1"
        "  AND revoked_at IS NULL"
        " UNION ALL SELECT 1 FROM flow_access.shares WHERE kind = 'person' AND subject = $1"
        "  AND revoked_at IS NULL"
        " UNION ALL SELECT 1 FROM flow_access.use_rights WHERE kind = 'person' AND subject = $1"
        "  AND revoked_at IS NULL"
        " UNION ALL SELECT 1 FROM flow_access.service_account_rights"
        "  WHERE kind = 'person' AND subject = $1 AND revoked_at IS NULL) s"
    ),
    "deputies": (
        "SELECT count(*) FROM (SELECT 1 FROM flow_access.delegations WHERE delegator = $1 OR"
        " delegate = $1"
        " UNION ALL SELECT 1 FROM flow_api.workflow_deputies WHERE deputy = $1) s"
    ),
}
# Folders whose only owner by name is the person: an owner who is locked or
# unknown to a kept directory does not count. The rule asks for persons
# (binding_problems), so a group is none.
_SOLE_OWNER = (
    "SELECT b.folder, b.environment FROM flow_access.bindings b"
    " WHERE b.kind = 'person' AND b.subject = $1 AND b.role = 'owner' AND b.revoked_at IS NULL"
    " AND NOT EXISTS (SELECT 1 FROM flow_access.bindings o"
    "  LEFT JOIN flow_directory.persons p ON p.person_id = o.subject"
    "  WHERE o.folder = b.folder AND o.environment = b.environment AND o.kind = 'person'"
    "  AND o.role = 'owner' AND o.revoked_at IS NULL AND o.subject <> $1"
    "  AND (p.active OR NOT EXISTS (SELECT 1 FROM flow_directory.persons)))"
    " ORDER BY b.folder, b.environment"
)
# Rows of the export about the person's rights, drafts and directory entry.
_ROWS: dict[str, str] = {
    "shares": (
        "SELECT id, folder, workflow, level, environment, until, created_at, revoked_at"
        " FROM flow_access.shares WHERE kind = 'person' AND subject = $1 ORDER BY id LIMIT $2"
    ),
    "use_rights": (
        "SELECT id, connection, environment, created_at, revoked_at FROM flow_access.use_rights"
        " WHERE kind = 'person' AND subject = $1 ORDER BY id LIMIT $2"
    ),
    "service_account_rights": (
        'SELECT id, account, "right", environment, created_at, revoked_at'
        " FROM flow_access.service_account_rights WHERE kind = 'person' AND subject = $1"
        " ORDER BY id LIMIT $2"
    ),
    "workflow_deputies": (
        "SELECT workflow, set_at FROM flow_api.workflow_deputies WHERE deputy = $1"
        " ORDER BY workflow LIMIT $2"
    ),
    "drafts": (
        "SELECT workflow, definition, saved_at FROM flow_api.draft_scratch WHERE person = $1"
        " ORDER BY workflow LIMIT $2"
    ),
    "directory": (
        "SELECT person_id, external_id, user_name, display_name, active, roles, source,"
        " updated_at, locked_at, ARRAY(SELECT m.group_name FROM flow_directory.memberships m"
        "  WHERE m.person_id = p.person_id ORDER BY m.group_name) AS groups"
        " FROM flow_directory.persons p WHERE p.person_id = $1 LIMIT $2"
    ),
}


async def counts(pool: asyncpg.Pool, person: str, pseudonym: str) -> dict[str, int]:
    out = {key: int(await pool.fetchval(query, person)) for key, query in _COUNTS.items()}
    out["access_log"] = int(
        await pool.fetchval("SELECT count(*) FROM flow_gov.access_log WHERE person = $1", pseudonym)
    )
    return out


async def account(pool: asyncpg.Pool, person: str) -> dict[str, Any]:
    """Who the person is, as the directory names them now, and the state of
    the account: ``active``, ``locked`` or ``unknown`` (no entry)."""
    row = await pool.fetchrow(
        "SELECT user_name, display_name, active FROM flow_directory.persons WHERE person_id = $1",
        person,
    )
    named = row is not None and row["user_name"] != person
    return {
        "id": person,
        "user_name": row["user_name"] if row is not None and named else None,
        "display_name": row["display_name"] if row is not None else None,
        "account": "unknown" if row is None else "active" if row["active"] else "locked",
        # Somebody typed the user name instead of the id.
        "same_user_name": await _by_user_name(pool, person) if row is None else None,
    }


async def _by_user_name(pool: asyncpg.Pool, name: str) -> str | None:
    """The id of the one person with this user name; None for none or several."""
    found = await pool.fetch(
        "SELECT person_id FROM flow_directory.persons WHERE lower(user_name) = lower($1) LIMIT 2",
        name,
    )
    return str(found[0]["person_id"]) if len(found) == 1 else None


async def sole_owner_of(pool: asyncpg.Pool, person: str) -> list[dict[str, str]]:
    return [dict(r) for r in await pool.fetch(_SOLE_OWNER, person)]


async def rows(pool: asyncpg.Pool, person: str, most: int) -> dict[str, list[dict[str, Any]]]:
    return {
        key: [dict(r) for r in await pool.fetch(query, person, most)]
        for key, query in _ROWS.items()
    }


async def erase_drafts(con: asyncpg.Connection | asyncpg.Pool, person: str) -> int:
    """The unsaved drafts of a person (ADR 0215)."""
    gone = await con.fetch(
        "DELETE FROM flow_api.draft_scratch WHERE person = $1 RETURNING 1", person
    )
    return len(gone)
