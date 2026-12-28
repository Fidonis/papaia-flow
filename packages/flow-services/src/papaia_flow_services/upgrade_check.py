"""Which live workflows halt after an upgrade to this release (issue 206).

A release pins the hash of every capability it uses, and a step halts when
the approved capability has another hash that is not a compatible successor
(ADR 0066 with addendum 1). An upgrade registers the providers this image
ships. ``flowctl upgrade`` runs this module from the image of the new
version against the database of the running one, before it restarts
anything, and prints what it finds: one line per workflow, the name, a tab,
and the building blocks its steps halt at.

    python -m papaia_flow_services.upgrade_check

Providers Flow does not ship are not changed by an upgrade and are left out.
The check reads only.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from collections.abc import Iterable, Mapping
from typing import Any

from papaia_flow_release.lock import pinned_capabilities
from papaia_flow_services import capability_approval, secret_files
from papaia_flow_services.capability_approval import hashes

PROGRAM = "flow-upgrade-check"
QUERY = (
    "SELECT workflow, lock FROM flow_api.deployments"
    " WHERE state = 'active' AND lock IS NOT NULL ORDER BY workflow"
)


def shipped_hashes() -> dict[str, dict[str, str]]:
    """Per shipped provider the hash of each of its capabilities."""
    from papaia_flow_services.provider_host import SHIPPED  # noqa: PLC0415

    return {name: hashes(manifest) for name, manifest in SHIPPED.items()}


def halting(
    deployments: Iterable[Mapping[str, Any]],
    shipped: Mapping[str, Mapping[str, str]] | None = None,
) -> dict[str, list[str]]:
    """Per workflow the building blocks of shipped providers whose pinned
    hash this release neither has nor stands for."""
    now = shipped_hashes() if shipped is None else shipped
    table = capability_approval._compatible()
    out: dict[str, list[str]] = {}
    for row in deployments:
        lock = row["lock"]
        pins = pinned_capabilities(json.loads(lock) if isinstance(lock, str) else lock)
        for step_type, pinned in sorted(pins.items()):
            provider = step_type.partition("/")[0]
            if provider not in now:
                continue
            current = now[provider].get(step_type)
            kept_current, earlier = table.get(step_type, ("", frozenset()))
            if pinned == current or (current == kept_current and pinned in earlier):
                continue
            out.setdefault(str(row["workflow"]), []).append(step_type)
    return out


async def _read(dsn: str) -> list[Mapping[str, Any]]:  # pragma: no cover - needs the stack
    from papaia_flow_engine import pool as engine_pool  # noqa: PLC0415

    pool = await engine_pool.create_pool(dsn, min_size=1, max_size=1, application_name=PROGRAM)
    try:
        return list(await pool.fetch(QUERY))
    finally:
        await pool.close()


def main() -> int:  # pragma: no cover - thin entry point
    secret_files.start(PROGRAM)
    try:
        found = halting(asyncio.run(_read(os.environ["FLOW_DSN"])))
    except Exception as exc:  # noqa: BLE001 - the caller goes on without the list
        print(f"{PROGRAM}: not checked ({type(exc).__name__})", file=sys.stderr)
        return 1
    for workflow, types in found.items():
        print(workflow + "\t" + ", ".join(types))
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
