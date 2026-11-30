"""``flow-doctor --secrets``: secrets their contract does not declare (FLOW-112; ADR 0053).

Runs in flow-control, which holds the database role of the secret store and
the provider registry (``FLOW_DSN``, ``FLOW_DSN_PASSWORD_FILE``). It reads
the names of the stored secrets of every connection of the store, never a
value, and the declaration of the contract of its provider
(``spec.connection.secrets`` of the approved registration). It prints one
line, the checkpoint "Geheimnisse wie im Vertrag" of ``flowctl smoke``:

* ``OK    secrets: Geheimnisse wie im Vertrag (keine Abweichung)`` (exit 0);
* ``ERROR secrets: ... nicht bestanden: <connection>: <name> (...)`` (exit 1)
  for a secret stored before the delivery refused it: Flow never hands it
  over, and a release that uses the connection is refused until it is
  deleted;
* ``ERROR secrets: not checked (<reason>)`` when a setting is missing or the
  database cannot be read (exit :data:`EX_UNCHECKED`); the reason is a word
  or the class of the error, never its text.
"""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import Callable, Coroutine, Iterable, Mapping
from dataclasses import dataclass
from typing import Any

import asyncpg

from papaia_flow_services import declared_secrets, secret_files

EX_FINDINGS = 1
EX_UNCHECKED = 2
CHECKPOINT = "Geheimnisse wie im Vertrag"
# Every stored name with the provider and contract of the newest version of
# its connection and the manifest Flow calls that provider with.
STORED = (
    "SELECT s.connection, s.name, c.contract,"
    " coalesce(p.approved_manifest, p.manifest) AS manifest, p.name IS NOT NULL AS known"
    " FROM flow_secrets.secret_values s"
    " JOIN LATERAL (SELECT contract, provider FROM flow_api.connections c"
    "  WHERE c.name = s.connection ORDER BY version DESC LIMIT 1) c ON true"
    " LEFT JOIN flow_providers.providers p ON p.name = c.provider"
    " ORDER BY s.connection, s.name"
)


@dataclass(frozen=True)
class Stored:
    """A stored secret's name, the contract of its connection and what that
    contract declares (None: no connection is declared, ADR 0089);
    ``known`` False when Flow knows no provider of that contract."""

    connection: str
    name: str
    contract: str
    declaration: frozenset[str] | None
    known: bool = True


Load = Callable[[str], Coroutine[Any, Any, list[Stored]]]


def findings(stored: Iterable[Stored]) -> list[Stored]:
    """The stored secrets the contract does not declare; pure."""
    return [s for s in stored if not s.known or declared_secrets.undeclared(s.name, s.declaration)]


def report(found: list[Stored]) -> tuple[list[str], int]:
    """Lines and exit code; names, never values."""
    if not found:
        return [f"OK    secrets: {CHECKPOINT} (keine Abweichung)"], 0
    named = "; ".join(
        f"{s.connection}: {s.name} (Vertrag {s.contract} "
        + ("sieht es nicht vor)" if s.known else "unbekannt)")
        for s in found
    )
    return [
        f"ERROR secrets: {CHECKPOINT} nicht bestanden: {named};"
        " das Geheimnis löschen oder die Verbindung auf einen Vertrag umstellen, der es vorsieht"
    ], EX_FINDINGS


# Reads once with the role of the service (needs the database).
async def _load(dsn: str) -> list[Stored]:  # pragma: no cover
    con = await asyncpg.connect(dsn)
    try:
        rows = await con.fetch(STORED)
    finally:
        await con.close()
    out = []
    for row in rows:
        manifest = row["manifest"]
        if isinstance(manifest, str):
            manifest = json.loads(manifest)
        declaration = declared_secrets.declared(manifest) if row["known"] else frozenset()
        out.append(
            Stored(row["connection"], row["name"], row["contract"], declaration, row["known"])
        )
    return out


def main(env: Mapping[str, str] | None = None, load: Load | None = None) -> int:
    """Read the stored names of the installation; prints the report."""
    settings = dict(os.environ if env is None else env)
    try:
        secret_files.apply(settings)
        dsn = settings.get("FLOW_DSN", "")
        if not dsn:
            raise ValueError("settings")
    except (OSError, ValueError):
        print("ERROR secrets: not checked (settings)")
        return EX_UNCHECKED
    try:
        stored = asyncio.run((load or _load)(dsn))
    except Exception as exc:  # noqa: BLE001 - only the class is shown: the text may name the DSN
        print(f"ERROR secrets: not checked ({type(exc).__name__})")
        return EX_UNCHECKED
    lines, code = report(findings(stored))
    for line in lines:
        print(line)
    return code
