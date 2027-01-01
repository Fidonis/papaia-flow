"""Read access to runs for services outside the execution layer (AR-03, ADR 0044).

``flow-api`` shows runs, their steps, journal and audit through the reading
methods of :class:`papaia_flow_engine.pg.PgExecutionLayer` with its own
database role; it never writes a transition (AR-28). The privileges those
methods need live here, next to the queries.
"""

from __future__ import annotations

import re

_ROLE = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")


def run_read_grants(role: str) -> list[str]:
    """Privileges for ``run``, ``runs``, ``journal`` and ``audit``; nothing else."""
    if not _ROLE.match(role):
        raise ValueError(f"invalid role name {role!r}")
    return [
        f"GRANT USAGE ON SCHEMA flow_exec TO {role}",
        f"GRANT SELECT ON flow_exec.runs, flow_exec.queue, flow_exec.step_states,"
        f" flow_exec.journal, flow_exec.audit, flow_exec.told_restores TO {role}",
        # A number: how many traces wait to be deleted (ADR 0243).
        f"GRANT SELECT ON flow_exec.open_trace_deletions TO {role}",
    ]
