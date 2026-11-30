"""``flow-doctor --directory``: is the directory filled? (FLO-18, FLO-17; SE-26)

Runs in flow-control, which holds the database role of the directory
(``FLOW_DSN``, ``FLOW_DSN_PASSWORD_FILE``). It counts the active persons of
``flow_directory.persons`` that are not check persons of the smoke test and
prints one line, the checkpoint "Verzeichnis gefüllt" of ``flowctl smoke``:

* ``OK    directory: Verzeichnis gefüllt (<n> aktive Person(en))`` (exit 0);
* ``ERROR directory: ...`` when no such person is there (exit 1): the
  reconciliation with the identity provider did not fill it, and every
  check that needs an active person (the deputy of a writing workflow,
  groups and roles from the directory) is refused;
* ``ERROR directory: not checked (<reason>)`` when a setting is missing or
  the database cannot be read (exit :data:`EX_UNCHECKED`); the reason is a
  word or the class of the error, never its text.

It only reads; the reconciliation is ``flow-control reconcile-directory``
or the loop of flow-control. The line holds a count, never a name.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Callable, Coroutine, Mapping
from typing import Any

import asyncpg

from papaia_flow_services import secret_files

EX_FINDINGS = 1
EX_UNCHECKED = 2
CHECKPOINT = "Verzeichnis gefüllt"
ACTIVE_PERSONS = (
    "SELECT count(*) FROM flow_directory.persons p WHERE p.active AND NOT EXISTS"
    " (SELECT 1 FROM flow_directory.check_persons c WHERE c.person_id = p.person_id)"
)

Load = Callable[[str], Coroutine[Any, Any, int]]


def report(active: int) -> tuple[list[str], int]:
    """Lines and exit code for ``active`` persons; pure."""
    if active < 1:
        return [
            f"ERROR directory: {CHECKPOINT} nicht bestanden: keine aktive Person im Verzeichnis;"
            " der Abgleich mit dem Anmeldedienst hat es nicht gefüllt"
            " (flow-control reconcile-directory nennt den Grund)"
        ], EX_FINDINGS
    persons = "1 aktive Person" if active == 1 else f"{active} aktive Personen"
    return [f"OK    directory: {CHECKPOINT} ({persons})"], 0


# Counts once with the role of the service (needs the database).
async def _load(dsn: str) -> int:  # pragma: no cover
    con = await asyncpg.connect(dsn)
    try:
        return int(await con.fetchval(ACTIVE_PERSONS) or 0)
    finally:
        await con.close()


def main(env: Mapping[str, str] | None = None, load: Load | None = None) -> int:
    """Count the active persons of the installation; prints the report."""
    settings = dict(os.environ if env is None else env)
    try:
        secret_files.apply(settings)
        dsn = settings.get("FLOW_DSN", "")
        if not dsn:
            raise ValueError("settings")
    except (OSError, ValueError):
        print("ERROR directory: not checked (settings)")
        return EX_UNCHECKED
    try:
        active = asyncio.run((load or _load)(dsn))
    except Exception as exc:  # noqa: BLE001 - only the class is shown: the text may name the DSN
        print(f"ERROR directory: not checked ({type(exc).__name__})")
        return EX_UNCHECKED
    lines, code = report(active)
    for line in lines:
        print(line)
    return code
