"""Block protocol and restore hold (SE-66; T-34 part; ADR 0047).

Revocations of bindings and kill states (later also revoked delegations and
powers, key and secret rotations, deletions and the deduplication ids of
outward effects) are copied from the governance chain into an append-only,
hash-chained file outside the database and its restore point.

At its start the leader of ``flow-control`` compares the file with the chain
in the database. If the file holds a chain position the database does not
have, the database was restored to an older state: the installation goes on
hold (global kill switch, no trigger starts, no provider leases), applies
the lost entries again and stays on hold until an operator asks for the
release (``flow-restore release``) after reconciling with the identity
provider and the audit anchor.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import asyncpg

from papaia_flow_engine import pool as engine_pool
from papaia_flow_engine.interface import ExecutionLayer
from papaia_flow_services import (
    governance,
    notifications,
    secret_files,
    subject_rights,
    trace_modes,
)
from papaia_flow_services.access_store import AccessStore, AccessStoreError

GENESIS = "0" * 64
# Erasures of data-subject requests (ADR 0087) are applied again after a
# restore; they name the run or the hash of a state key, never the person.
# A person who deleted their notifications in the personal area (ADR 0142)
# is named: the deletion is theirs, and its receipt goes with it.
BLOCK_ACTIONS = (
    "binding.revoked",
    "kill_switch.set",
    "run.erased",
    "state.erased",
    "person.notifications_erased",
)
HOLD_SCOPE = "global"
RESTORE_ACTOR = "service/restore"


def _line_hash(prev: str, record: dict[str, Any]) -> str:
    text = json.dumps(record, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256((prev + text).encode()).hexdigest()


@dataclass
class BlockLog:
    """The file: one JSON line per entry, each chained to the previous one."""

    path: Path

    def lines(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        return [json.loads(x) for x in self.path.read_text("utf-8").splitlines() if x.strip()]

    def verify(self) -> list[int]:
        """Numbers of the lines whose link or hash is broken."""
        bad, prev = [], GENESIS
        for n, line in enumerate(self.lines(), 1):
            record = {k: v for k, v in line.items() if k not in {"prev", "hash"}}
            if line.get("prev") != prev or line.get("hash") != _line_hash(prev, record):
                bad.append(n)
            prev = str(line.get("hash"))
        return bad

    def append(self, records: list[dict[str, Any]]) -> None:
        if not records:
            return
        lines = self.lines()
        prev = str(lines[-1]["hash"]) if lines else GENESIS
        n = int(lines[-1]["n"]) if lines else 0
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as fh:
            for item in records:
                n += 1
                record = {**item, "n": n}
                h = _line_hash(prev, record)
                fh.write(json.dumps({**record, "prev": prev, "hash": h}, sort_keys=True) + "\n")
                prev = h
            fh.flush()
            os.fsync(fh.fileno())

    def position(self) -> tuple[int, str] | None:
        """The newest chain position the file vouches for."""
        lines = self.lines()
        if not lines:
            return None
        return int(lines[-1]["chain_seq"]), str(lines[-1]["chain_hash"])


async def copy_new(pool: asyncpg.Pool, log: BlockLog) -> int:
    """Copy block entries of the chain after the file's position into the file."""
    pos = log.position()
    after = pos[0] if pos else 0
    rows = await pool.fetch(
        "SELECT seq, body, hash FROM flow_gov.chain WHERE seq > $1 ORDER BY seq LIMIT 1000",
        after,
    )
    records = []
    for r in rows:
        entry = json.loads(r["body"])
        if entry["action"] not in BLOCK_ACTIONS:
            continue
        if entry["action"] == "kill_switch.set" and entry["detail"].get("phase") != "done":
            continue
        records.append(
            {
                "kind": "entry",
                "chain_seq": r["seq"],
                "chain_hash": bytes(r["hash"]).hex(),
                "entry": entry,
            }
        )
    log.append(records)
    return len(records)


async def diverged(pool: asyncpg.Pool, log: BlockLog) -> bool:
    """True if the database lacks the chain position the file vouches for."""
    pos = log.position()
    if pos is None:
        return False
    found = await pool.fetchval("SELECT hash FROM flow_gov.chain WHERE seq = $1", pos[0])
    return found is None or bytes(found).hex() != pos[1]


async def held(pool: asyncpg.Pool) -> bool:
    return bool(await pool.fetchval("SELECT held FROM flow_gov.hold"))


@dataclass
class Restore:
    pool: asyncpg.Pool
    layer: ExecutionLayer
    access: AccessStore
    log: BlockLog
    # Traces can leave the installation (an OTLP endpoint is set).
    collector: bool = False

    async def hold(self, reason: str) -> None:
        await self.pool.execute(
            "UPDATE flow_gov.hold SET held = true, reason = $1, since = clock_timestamp(),"
            " release_requested_by = '', release_reason = ''",
            reason,
        )
        await self.layer.set_kill_switch(HOLD_SCOPE, True, reason=reason, actor=RESTORE_ACTOR)
        await governance.append(
            self.pool,
            "restore.held",
            object_kind="installation",
            object_id="flow",
            actor=RESTORE_ACTOR,
            detail={"reason": reason},
        )

    async def reapply(self) -> list[str]:
        """Apply the file's entries the database lacks; returns what failed."""
        failed = []
        known = {
            bytes(r["hash"]).hex() for r in await self.pool.fetch("SELECT hash FROM flow_gov.chain")
        }
        for line in self.log.lines():
            if line.get("kind") != "entry" or line["chain_hash"] in known:
                continue
            entry = line["entry"]
            try:
                await self._apply(entry)
            except (AccessStoreError, ValueError) as exc:
                failed.append(f"{line['n']}:{exc}")
                continue
            await governance.append(
                self.pool,
                "restore.reapplied",
                object_kind=entry["object_kind"],
                object_id=entry["object"],
                actor=RESTORE_ACTOR,
                detail={"action": entry["action"], "block_line": int(line["n"])},
            )
        return failed

    async def _apply(self, entry: dict[str, Any]) -> None:
        if entry["action"] == "binding.revoked":
            binding_id = int(entry["detail"]["binding"])
            if await self.access.binding(binding_id) is not None:
                await self.access.revoke(binding_id, actor=RESTORE_ACTOR)
        elif entry["action"] in ("run.erased", "state.erased"):
            await subject_rights.erase_again(self.pool, self.layer, entry, RESTORE_ACTOR)
        elif entry["action"] == "person.notifications_erased":
            await notifications.erase_deliveries(self.pool, str(entry["object"]))
        elif entry["action"] == "kill_switch.set":
            scope, _, on = str(entry["object"]).rpartition("=")
            await self.layer.set_kill_switch(
                scope, on == "True", reason="reapplied after restore", actor=RESTORE_ACTOR
            )

    async def maybe_release(self) -> bool:
        """Release when an operator asked for it; the file then vouches for
        the new head, so the next start does not hold again."""
        row = await self.pool.fetchrow("SELECT * FROM flow_gov.hold")
        if not row["held"] or not row["release_requested_by"]:
            return False
        await governance.append(
            self.pool,
            "restore.released",
            object_kind="installation",
            object_id="flow",
            actor=row["release_requested_by"],
            detail={"reason": row["release_reason"]},
        )
        await copy_new(self.pool, self.log)
        head = await self.pool.fetchrow("SELECT seq, hash FROM flow_gov.head")
        self.log.append(
            [{"kind": "rebase", "chain_seq": head["seq"], "chain_hash": bytes(head["hash"]).hex()}]
        )
        await self.pool.execute("UPDATE flow_gov.hold SET held = false")
        await self.layer.set_kill_switch(
            HOLD_SCOPE, False, reason=row["release_reason"], actor=row["release_requested_by"]
        )
        return True

    async def start(self) -> bool:
        """At the leader's start: hold and reapply after a restore."""
        if await held(self.pool):
            return True
        if not await diverged(self.pool, self.log):
            return False
        # What was switched off or ended since the backup is not known (ADR 0241).
        # Before the hold: a start that breaks off after it does not come back here.
        await trace_modes.after_restore(self.pool, RESTORE_ACTOR, collector=self.collector)
        await self.layer.forget_told()
        await self.hold("restore_detected")
        failed = await self.reapply()
        if failed:
            await governance.append(
                self.pool,
                "restore.reapply_failed",
                object_kind="installation",
                object_id="flow",
                actor=RESTORE_ACTOR,
                detail={"lines": failed[:50]},
            )
        return True


async def request_release(pool: asyncpg.Pool, actor: str, reason: str) -> bool:
    if not actor or not reason:
        raise ValueError("actor and reason are required")
    done = await pool.fetchval(
        "UPDATE flow_gov.hold SET release_requested_by = $1, release_reason = $2"
        " WHERE held RETURNING 1",
        actor,
        reason,
    )
    return bool(done)


def main(argv: list[str] | None = None) -> int:  # pragma: no cover - thin entry point
    parser = argparse.ArgumentParser(prog="flow-restore", description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    rel = sub.add_parser("release", help="release the hold after the reconciliation")
    rel.add_argument("--actor", required=True)
    rel.add_argument("--reason", required=True)
    ns = parser.parse_args(argv)
    secret_files.start("flow-restore")

    async def go() -> int:
        pool = await engine_pool.create_pool(os.environ["FLOW_DSN"], min_size=1, max_size=1)
        try:
            if ns.cmd == "status":
                row = await pool.fetchrow("SELECT * FROM flow_gov.hold")
                print(json.dumps({k: str(v) for k, v in dict(row).items()}, indent=2))
                return 0
            ok = await request_release(pool, ns.actor, ns.reason)
            print("release requested" if ok else "not on hold", file=sys.stderr)
            return 0 if ok else 1
        finally:
            await pool.close()

    return asyncio.run(go())
