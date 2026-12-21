"""Governance chain, signed anchors and the export to the SIEM (SE-60, P-25, OP-73).

* :func:`append` writes one entry through ``flow_gov.append`` in the caller's
  transaction. The entry names action, object and actor and carries a small
  ``detail``; never payloads, arguments or prompts (SE-61).
* :class:`Anchorer` signs the head of the chain (P-25: hourly) with the anchor
  key of ``flow-control``.
* :class:`Exporter` copies new entries continuously to a file outside the
  database (the SIEM picks them up); the actor is pseudonymised (SE-61).
* :func:`verify` checks a chain against its anchors and the exported copy and
  returns every finding (T-13).
"""

from __future__ import annotations

import contextvars
import datetime as dt
import hashlib
import hmac
import json
import re
from collections.abc import AsyncIterator, Iterable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import asyncpg
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

from papaia_flow_engine.migrate import migrate
from papaia_flow_services import platform_audit

PACKAGE = "papaia_flow_services.governance_migrations"
TABLE = "flow_gov_migrations"
GENESIS = bytes(32)
ANCHOR_INTERVAL_S = 3600.0  # P-25
EXPORT_INTERVAL_S = 5.0
DETAIL_MAX_TEXT = 200
PSEUDONYM_KEY_MIN = 32

_ACTION = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$")
# Whether the request acts in the check folder of the smoke (ADR 0176): the
# guard marks it when it allows an action there; every entry written for the
# request then names the folder kind, none is left out.
_IN_CHECK_FOLDER: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "papaia_flow_in_check_folder", default=False
)


def begin_request() -> None:
    """A new request acts nowhere yet."""
    _IN_CHECK_FOLDER.set(False)


def mark_check_folder() -> None:
    """The request acts in the check folder."""
    _IN_CHECK_FOLDER.set(True)


async def migrate_governance(con: asyncpg.Connection) -> list[int]:
    return await migrate(con, package=PACKAGE, table=TABLE)


def governance_grants(role: str) -> list[str]:
    """Writing entries without any privilege on the tables of the chain. A
    role that writes entries also appends their rows to the audit outbox of
    the platform; it cannot read, change or delete them (ADR 0132)."""
    return [
        f"GRANT USAGE ON SCHEMA flow_gov TO {role}",
        f"GRANT EXECUTE ON FUNCTION flow_gov.append(text, text, text, text, jsonb) TO {role}",
        *platform_audit.outbox_grants(role),
    ]


def decision_read_grants(role: str) -> list[str]:
    """The API role reads the outcomes of approval decisions through
    ``flow_gov.run_decisions`` only (FL-37, ADR 0046); the other writers of
    the chain do not get it."""
    return [f"GRANT EXECUTE ON FUNCTION {f} TO {role}" for f in _DECISIONS_FUNCTIONS]


_DECISIONS_FUNCTIONS = (
    "flow_gov.run_decisions(bigint, text[], integer)",
    # The same with a period for the audit of an auditor (#66 study).
    "flow_gov.run_decisions_between(bigint, text[], integer, timestamptz, timestamptz)",
)
DECISIONS_MAX = 1000


@dataclass(frozen=True)
class Decision:
    """The outcome of the decision of an approval as the chain records it:
    no comment, no digest, no other detail."""

    at: dt.datetime
    actor: str
    task: int | None
    run_id: int | None
    # ``done`` or ``failed`` (with ``code``).
    phase: str
    code: str | None
    # The way the decision came, e.g. "Studio / <App>" (FLO-37-A4).
    via: str | None


async def run_decisions(
    con: asyncpg.Connection | asyncpg.Pool,
    run_id: int | None,
    actors: Iterable[str] | None,
    limit: int,
    *,
    since: dt.datetime | None = None,
    until: dt.datetime | None = None,
) -> list[Decision]:
    """The outcome entries of ``approval.decided`` of one run (all runs with
    None), of the given persons only (all with None), in the period from
    ``since`` to ``until`` (both included; open with None), newest first."""
    names = None if actors is None else sorted(set(actors))
    count = max(1, min(limit, DECISIONS_MAX))
    if since is None and until is None:
        rows = await con.fetch(
            "SELECT at, actor, task, run_id, phase, code, via"
            " FROM flow_gov.run_decisions($1, $2, $3)",
            run_id,
            names,
            count,
        )
    else:
        rows = await con.fetch(
            "SELECT at, actor, task, run_id, phase, code, via"
            " FROM flow_gov.run_decisions_between($1, $2, $3, $4, $5)",
            run_id,
            names,
            count,
            since,
            until,
        )
    return [
        Decision(r["at"], r["actor"], r["task"], r["run_id"], r["phase"], r["code"], r["via"])
        for r in rows
    ]


def _check_detail(detail: Mapping[str, Any]) -> dict[str, Any]:
    """Only short scalars: a payload cannot end up in the chain by accident."""
    out: dict[str, Any] = {}
    for key, value in detail.items():
        if (
            value is None
            or isinstance(value, bool | int)
            or isinstance(value, str)
            and len(value) <= DETAIL_MAX_TEXT
        ):
            out[key] = value
        elif isinstance(value, list | tuple) and all(
            isinstance(v, str) and len(v) <= DETAIL_MAX_TEXT for v in value
        ):
            out[key] = list(value)[:50]
        else:
            raise ValueError(f"governance detail {key!r} must be a short scalar")
    return out


async def append(
    con: asyncpg.Connection | asyncpg.Pool,
    action: str,
    *,
    object_kind: str,
    object_id: str,
    actor: str,
    detail: Mapping[str, Any] | None = None,
    forward: bool = True,
    result: str | None = None,
    error_code: str | None = None,
) -> int:
    """One entry of the chain and, in the stack, its row for the audit of the
    platform. ``forward=False``: the entry is a step of an action whose one
    row is written elsewhere (FLO-52-A1: one row per action). ``result`` and
    ``error_code`` set the outcome of the row of a failed action."""
    if not _ACTION.match(action):
        raise ValueError(f"invalid governance action {action!r}")
    checked = _check_detail(detail or {})
    if _IN_CHECK_FOLDER.get():
        checked["folder_kind"] = "check"
    if not forward or platform_audit.forwarder() is None:
        seq: int = await con.fetchval(_APPEND, action, object_kind, object_id, actor, checked)
        return seq
    # In the stack the entry and its row for the audit of the platform are
    # one transaction: both are written or neither (PLT-19, ADR 0132).
    async with _transaction(con) as tx:
        seq = await tx.fetchval(_APPEND, action, object_kind, object_id, actor, checked)
        await platform_audit.forward(
            tx,
            action,
            object_kind=object_kind,
            object_id=object_id,
            actor=actor,
            # A self-approval is flagged in the row too (E-18, ADR 0151).
            self_approval=checked.get("selbstfreigabe") is True,
            version=platform_audit.version_of(checked),
            result=result,
            error_code=error_code,
        )
    return seq


_APPEND = "SELECT flow_gov.append($1, $2, $3, $4, $5)"


@asynccontextmanager
async def _transaction(con: asyncpg.Connection | asyncpg.Pool) -> AsyncIterator[asyncpg.Connection]:
    """A transaction on ``con``; inside an open one it is a savepoint."""
    if isinstance(con, asyncpg.Pool):
        async with con.acquire() as acquired, acquired.transaction():
            yield acquired
    else:
        async with con.transaction():
            yield con


def entry_hash(prev_hash: bytes, body: str) -> bytes:
    return hashlib.sha256(prev_hash + body.encode()).digest()


# -- pseudonyms ---------------------------------------------------------------------


@dataclass(frozen=True)
class Pseudonyms:
    """Keyed pseudonyms of person ids (SE-61): stable per key, not reversible
    without the key, which stays in flow-control."""

    key: bytes

    def __post_init__(self) -> None:
        if len(self.key) < PSEUDONYM_KEY_MIN:
            raise ValueError("the pseudonym key needs at least 32 bytes")

    def of(self, person_id: str) -> str:
        if not person_id:
            return ""
        return "p-" + hmac.new(self.key, person_id.encode(), hashlib.sha256).hexdigest()[:24]


# -- anchors ------------------------------------------------------------------------


def anchor_message(seq: int, chain_hash: bytes, at: str) -> bytes:
    return f"flow-governance-anchor-v1\n{seq}\n{chain_hash.hex()}\n{at}".encode()


def key_id(public: Ed25519PublicKey) -> str:
    raw = public.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return "ed25519:" + hashlib.sha256(raw).hexdigest()[:16]


@dataclass
class Anchorer:
    pool: asyncpg.Pool
    key: Ed25519PrivateKey

    async def anchor(self) -> int | None:
        """Signs the head if it moved since the last anchor; returns its seq."""
        async with self.pool.acquire() as con, con.transaction():
            head = await con.fetchrow("SELECT seq, hash FROM flow_gov.head FOR UPDATE")
            last = await con.fetchval("SELECT max(seq) FROM flow_gov.anchors")
            if head["seq"] == 0 or (last is not None and last >= head["seq"]):
                return None
            at = await con.fetchval(
                "SELECT to_char(clock_timestamp() AT TIME ZONE 'UTC',"
                ' \'YYYY-MM-DD"T"HH24:MI:SS.US"Z"\')'
            )
            message = anchor_message(head["seq"], bytes(head["hash"]), at)
            await con.execute(
                "INSERT INTO flow_gov.anchors (seq, hash, at, key_id, signature)"
                " VALUES ($1, $2, $3::text::timestamptz, $4, $5)",
                head["seq"],
                head["hash"],
                at,
                key_id(self.key.public_key()),
                self.key.sign(message),
            )
            return int(head["seq"])


# -- export to the SIEM -------------------------------------------------------------


PERSON_KEYS = ("delegator", "deputy_for", "from", "deputy", "person", "confirmed_by")


def pseudonymised(body: str, pseudonyms: Pseudonyms) -> dict[str, Any]:
    entry: dict[str, Any] = json.loads(body)
    actor = str(entry.get("actor") or "")
    # Service identities stay readable; persons are pseudonymised.
    if actor and not actor.startswith("service/"):
        entry["actor"] = pseudonyms.of(actor)
    if entry.get("object_kind") == "person" and entry.get("object"):
        entry["object"] = pseudonyms.of(str(entry["object"]))
    detail = entry.get("detail") or {}
    # A subject of a binding or a simulation is a person unless it is a group
    # or a service account.
    if detail.get("subject") and detail.get("subject_kind", "person") == "person":
        detail["subject"] = pseudonyms.of(str(detail["subject"]))
    # Further persons of delegations and hand-overs (ADR 0058).
    for key in PERSON_KEYS:
        if detail.get(key):
            detail[key] = pseudonyms.of(str(detail[key]))
    return entry


@dataclass
class Exporter:
    """Appends new entries as JSON lines to ``path`` (OP-73). Each line carries
    seq, hash and prev_hash of the entry, so the copy outside the database is
    the reference against which a rewritten chain is detected (T-13)."""

    pool: asyncpg.Pool
    path: Path
    pseudonyms: Pseudonyms
    batch: int = 500

    async def export(self) -> int:
        count = 0
        while True:
            async with self.pool.acquire() as con, con.transaction():
                position = await con.fetchval("SELECT seq FROM flow_gov.export_position FOR UPDATE")
                rows = await con.fetch(
                    "SELECT seq, body, prev_hash, hash FROM flow_gov.chain"
                    " WHERE seq > $1 ORDER BY seq LIMIT $2",
                    position,
                    self.batch,
                )
                if not rows:
                    return count
                with self.path.open("a", encoding="utf-8") as fh:
                    for r in rows:
                        line = {
                            "seq": r["seq"],
                            "hash": bytes(r["hash"]).hex(),
                            "prev_hash": bytes(r["prev_hash"]).hex(),
                            "entry": pseudonymised(r["body"], self.pseudonyms),
                        }
                        fh.write(json.dumps(line, sort_keys=True) + "\n")
                    fh.flush()
                await con.execute("UPDATE flow_gov.export_position SET seq = $1", rows[-1]["seq"])
                count += len(rows)


def read_export(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text("utf-8").splitlines() if line.strip()]


# -- verification -------------------------------------------------------------------


@dataclass(frozen=True)
class Entry:
    seq: int
    body: str
    prev_hash: bytes
    hash: bytes


@dataclass(frozen=True)
class Anchor:
    seq: int
    hash: bytes
    at: str
    key_id: str
    signature: bytes


@dataclass(frozen=True)
class Finding:
    seq: int
    kind: str  # hash, link, gap, anchor_signature, anchor_hash, export_hash, export_missing


def verify(
    entries: Iterable[Entry],
    anchors: Iterable[Anchor] = (),
    public_key: Ed25519PublicKey | None = None,
    exported: Iterable[Mapping[str, Any]] = (),
) -> list[Finding]:
    """Every deviation of the chain, its anchors and the exported copy."""
    findings: list[Finding] = []
    by_seq: dict[int, Entry] = {}
    prev = GENESIS
    expected = 1
    for e in sorted(entries, key=lambda x: x.seq):
        if e.seq != expected:
            findings.append(Finding(expected, "gap"))
        if e.prev_hash != prev:
            findings.append(Finding(e.seq, "link"))
        if entry_hash(e.prev_hash, e.body) != e.hash:
            findings.append(Finding(e.seq, "hash"))
        by_seq[e.seq] = e
        prev = e.hash
        expected = e.seq + 1
    for a in anchors:
        if public_key is not None:
            try:
                public_key.verify(a.signature, anchor_message(a.seq, a.hash, a.at))
            except InvalidSignature:
                findings.append(Finding(a.seq, "anchor_signature"))
        entry = by_seq.get(a.seq)
        if entry is None or entry.hash != a.hash:
            findings.append(Finding(a.seq, "anchor_hash"))
    for line in exported:
        seq = int(line["seq"])
        entry = by_seq.get(seq)
        if entry is None:
            findings.append(Finding(seq, "export_missing"))
        elif entry.hash.hex() != line["hash"]:
            findings.append(Finding(seq, "export_hash"))
    return findings


async def load(con: asyncpg.Connection | asyncpg.Pool) -> tuple[list[Entry], list[Anchor]]:
    entries = [
        Entry(r["seq"], r["body"], bytes(r["prev_hash"]), bytes(r["hash"]))
        for r in await con.fetch(
            "SELECT seq, body, prev_hash, hash FROM flow_gov.chain ORDER BY seq"
        )
    ]
    anchors = [
        Anchor(
            r["seq"],
            bytes(r["hash"]),
            r["at_text"],
            r["key_id"],
            bytes(r["signature"]),
        )
        for r in await con.fetch(
            "SELECT seq, hash, key_id, signature, to_char(at AT TIME ZONE 'UTC',"
            ' \'YYYY-MM-DD"T"HH24:MI:SS.US"Z"\') AS at_text FROM flow_gov.anchors ORDER BY seq'
        )
    ]
    return entries, anchors


# -- access log per step (SE-61, P-20) ---------------------------------------------

ACCESS_KEEP_DAYS = 90  # P-20


def argument_hash(arguments: Any) -> str:
    """Hash of the rendered arguments of a step; the arguments stay out of the log."""
    text = json.dumps(arguments, sort_keys=True, separators=(",", ":"), default=str)
    return "sha256:" + hashlib.sha256(text.encode()).hexdigest()


def size_of(value: Any) -> int:
    if value is None:
        return 0
    return len(json.dumps(value, separators=(",", ":"), default=str).encode())


@dataclass(frozen=True)
class AccessRecord:
    person_id: str
    workflow: str
    digest: str
    run_id: int
    step_id: str
    attempt: int
    run_mode: str
    scope: str
    decision: str  # allow, deny
    argument_hash: str
    reason_code: str = ""
    outcome: str = ""
    size_bytes: int | None = None
    duration_ms: int | None = None


@dataclass
class AccessLog:
    pool: asyncpg.Pool
    pseudonyms: Pseudonyms

    async def record(self, r: AccessRecord) -> None:
        await self.pool.execute(
            "INSERT INTO flow_gov.access_log (person, workflow, digest, run_id, step_id,"
            " attempt, run_mode, scope, decision, reason_code, outcome, size_bytes,"
            " duration_ms, argument_hash)"
            " VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14)",
            self.pseudonyms.of(r.person_id),
            r.workflow,
            r.digest,
            r.run_id,
            r.step_id,
            r.attempt,
            r.run_mode,
            r.scope,
            r.decision,
            r.reason_code,
            r.outcome,
            r.size_bytes,
            r.duration_ms,
            r.argument_hash,
        )

    async def expire(self, keep_days: int = ACCESS_KEEP_DAYS) -> int:
        """Fold rows older than P-20 into daily counts without persons; returns
        the number of rows folded."""
        async with self.pool.acquire() as con, con.transaction():
            folded: int = await con.fetchval(
                "WITH old AS (DELETE FROM flow_gov.access_log"
                " WHERE at < clock_timestamp() - make_interval(days => $1) RETURNING *),"
                " agg AS (SELECT (at AT TIME ZONE 'UTC')::date AS day, workflow, scope,"
                " decision, outcome, count(*) AS steps, coalesce(sum(size_bytes), 0) AS size"
                " FROM old GROUP BY 1, 2, 3, 4, 5),"
                " ins AS (INSERT INTO flow_gov.access_daily AS d"
                " SELECT day, workflow, scope, decision, outcome, steps, size FROM agg"
                " ON CONFLICT (day, workflow, scope, decision, outcome) DO UPDATE"
                " SET steps = d.steps + EXCLUDED.steps,"
                " size_bytes = d.size_bytes + EXCLUDED.size_bytes RETURNING 1)"
                " SELECT count(*) FROM old",
                keep_days,
            )
            return folded
