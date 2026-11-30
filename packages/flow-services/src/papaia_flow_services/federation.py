"""Federated governance events: the signed outbox of Flow (ADR 0085, ADR 0086).

The governance chain (:mod:`papaia_flow_services.governance`) stays in Flow.
Its entries and anchors are handed to the receiver of the suite as signed
events in the format ``papaia.governance.event/v1``
(``docs/federation/governance-events-v1.md``):

* :class:`Signer` builds the event of one entry or anchor: persons
  pseudonymised as in the SIEM export, signed with the anchor key under a
  prefix of its own. The ``id`` comes from source, kind and sequence number,
  and Ed25519 is deterministic, so the same entry always gives the same bytes;
* :class:`Outbox` fills ``flow_gov.outbox`` from the chain (entries before the
  anchors that cover them) and delivers it at least once through a
  :class:`Sink`, advancing its position only after the sink confirmed;
* :func:`verify_events` checks delivered lines offline with the public keys
  only, the way the receiver does.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import datetime as dt
import json
import logging
import os
import re
import sys
import time
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

import asyncpg
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

from papaia_flow_services import governance as gov

log = logging.getLogger("papaia.flow.federation")

SCHEMA = "papaia.governance.event/v1"
DEPUTY_SCHEMA = "papaia.deputy/v1"
SIGNING_PREFIX = b"papaia-governance-event-v1\n"
ANCHOR_FORMAT = "flow-governance-anchor-v1"
PRODUCT = "flow"
GENESIS_HEX = gov.GENESIS.hex()
KEEP_DAYS = 30  # delivered events kept in the outbox
RETRY_MAX_S = 300.0

_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
_HASH = re.compile(r"^[0-9a-f]{64}$")
_KEY_ID = re.compile(r"^ed25519:[0-9a-f]{16}$")
_SIG = re.compile(r"^[A-Za-z0-9_-]{86}$")
_TIME = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]{1,6})?Z$")
_TYPE = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$")
_DETAIL_KEY = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]{0,63}$")
_DEPUTY_STATES = {
    "delegation.created": "named",
    "delegation.renewed": "renewed",
    "delegation.ended": "ended",
}


# -- canonical JSON and signatures -------------------------------------------------


def _no_floats(value: Any) -> None:
    if isinstance(value, float):
        raise ValueError("canonical JSON of governance events has no float")
    if isinstance(value, dict):
        for v in value.values():
            _no_floats(v)
    elif isinstance(value, list):
        for v in value:
            _no_floats(v)


def canonical(value: Any) -> bytes:
    """Sorted members, no white space, UTF-8, integers only (section 2)."""
    _no_floats(value)
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def line(delivered: Mapping[str, Any]) -> str:
    """The delivered form of one event: its canonical text."""
    return canonical(dict(delivered)).decode()


@dataclass(frozen=True)
class Source:
    product: str
    installation: str

    def __post_init__(self) -> None:
        for name in ("product", "installation"):
            if not _NAME.match(getattr(self, name)):
                raise ValueError(f"invalid {name} name {getattr(self, name)!r}")

    @property
    def key(self) -> tuple[str, str]:
        return (self.product, self.installation)


def event_id(source: Source, kind: str, seq: int) -> str:
    return f"{source.product}:{source.installation}:{kind}:{seq}"


def _utc(text: str) -> str:
    stamp = dt.datetime.fromisoformat(text)
    if stamp.tzinfo is None:
        raise ValueError("a time without zone")
    return stamp.astimezone(dt.UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def deputy_record(source: Source, entry: Mapping[str, Any]) -> dict[str, Any] | None:
    """The suite deputy record of a pseudonymised delegation entry (ADR 0086);
    None for other entries and for entries written before the record existed."""
    state = _DEPUTY_STATES.get(str(entry.get("action")))
    detail = entry.get("detail") or {}
    if state is None or not all(
        detail.get(k) for k in ("delegation", "delegator", "subject", "environment", "until")
    ):
        return None
    renews = detail.get("renews") if state == "renewed" else None
    prefix = f"{source.product}:{source.installation}:deputy:"
    return {
        "schema": DEPUTY_SCHEMA,
        "record": f"{prefix}{int(detail['delegation'])}",
        "state": state,
        "principal": str(detail["delegator"]),
        "deputy": str(detail["subject"]),
        "scope": f"{source.product}:{detail['environment']}:{entry.get('object')}",
        "valid_until": _utc(str(detail["until"])),
        "renews": f"{prefix}{int(renews)}" if renews else None,
    }


@dataclass(frozen=True)
class Signer:
    """Builds and signs the events of one source with the anchor key."""

    source: Source
    key: Ed25519PrivateKey
    pseudonyms: gov.Pseudonyms

    @property
    def key_id(self) -> str:
        return gov.key_id(self.key.public_key())

    def _event(self, kind: str, seq: int, at: str) -> dict[str, Any]:
        return {
            "schema": SCHEMA,
            "id": event_id(self.source, kind, seq),
            "source": {
                "product": self.source.product,
                "installation": self.source.installation,
                "key_id": self.key_id,
            },
            "kind": kind,
            "seq": seq,
            "at": at,
        }

    def sign(self, event: dict[str, Any]) -> dict[str, Any]:
        return {"event": event, "signature": b64(self.key.sign(SIGNING_PREFIX + canonical(event)))}

    def entry(self, e: gov.Entry) -> dict[str, Any]:
        plain = gov.pseudonymised(e.body, self.pseudonyms)
        event = self._event("entry", e.seq, str(plain["at"]))
        event["entry"] = {
            "type": plain["action"],
            "object_kind": plain.get("object_kind") or "",
            "object": plain.get("object") or "",
            "actor": plain.get("actor") or "",
            "detail": plain.get("detail") or {},
            "prev_hash": e.prev_hash.hex(),
            "hash": e.hash.hex(),
        }
        record = deputy_record(self.source, plain)
        if record is not None:
            event["deputy"] = record
        return self.sign(event)

    def anchor(self, a: gov.Anchor) -> dict[str, Any]:
        event = self._event("anchor", a.seq, a.at)
        event["anchor"] = {
            "hash": a.hash.hex(),
            "format": ANCHOR_FORMAT,
            "key_id": a.key_id,
            "signature": b64(a.signature),
        }
        return self.sign(event)


# -- offline verification (section 8) ---------------------------------------------


@dataclass(frozen=True)
class EventFinding:
    line: int  # 1-based position in the delivered lines; 0 for a source finding
    id: str
    seq: int
    kind: str  # malformed, schema, id, key_unknown, signature, conflict, gap, link,
    # anchor_hash, anchor_signature, anchor_format


@dataclass(frozen=True)
class Head:
    """The last verified, contiguous entry of a source and its newest anchor."""

    seq: int
    hash: str
    anchored_seq: int = 0


def _shape_ok(doc: Any) -> bool:  # noqa: C901, PLR0911 - one check per member
    """The members and types of the schema, without a schema library (the
    receiver needs none)."""
    if not isinstance(doc, dict) or set(doc) != {"event", "signature"}:
        return False
    event, sig = doc["event"], doc["signature"]
    if not isinstance(event, dict) or not isinstance(sig, str) or not _SIG.match(sig):
        return False
    base = {"schema", "id", "source", "kind", "seq", "at"}
    if not base <= set(event):
        return False
    kind, src = event["kind"], event["source"]
    allowed = base | ({"entry", "deputy"} if kind == "entry" else {"anchor"})
    if kind not in ("entry", "anchor") or not set(event) <= allowed:
        return False
    if not isinstance(event["schema"], str) or not isinstance(event["id"], str):
        return False
    if not (
        isinstance(src, dict)
        and set(src) == {"product", "installation", "key_id"}
        and all(isinstance(src[k], str) for k in src)
        and _NAME.match(src["product"])
        and _NAME.match(src["installation"])
        and _KEY_ID.match(src["key_id"])
    ):
        return False
    seq, at = event["seq"], event["at"]
    if isinstance(seq, bool) or not isinstance(seq, int) or seq < 1:
        return False
    if not isinstance(at, str) or not _TIME.match(at):
        return False
    if kind == "entry":
        return _entry_ok(event.get("entry")) and _deputy_ok(event.get("deputy", {}))
    return _anchor_ok(event.get("anchor"))


def _entry_ok(entry: Any) -> bool:
    keys = {"type", "object_kind", "object", "actor", "detail", "prev_hash", "hash"}
    if not isinstance(entry, dict) or set(entry) != keys:
        return False
    if not all(isinstance(entry[k], str) for k in keys - {"detail"}):
        return False
    detail = entry["detail"]
    return bool(
        _TYPE.match(entry["type"])
        and _HASH.match(entry["prev_hash"])
        and _HASH.match(entry["hash"])
        and isinstance(detail, dict)
        and all(isinstance(k, str) and _DETAIL_KEY.match(k) for k in detail)
    )


def _deputy_ok(record: Any) -> bool:
    if record == {}:
        return True
    keys = {"schema", "record", "state", "principal", "deputy", "scope", "valid_until", "renews"}
    return (
        isinstance(record, dict)
        and set(record) == keys
        and record["schema"] == DEPUTY_SCHEMA
        and record["state"] in ("named", "renewed", "ended")
        and all(isinstance(record[k], str) for k in keys - {"renews"})
        and (record["renews"] is None or isinstance(record["renews"], str))
    )


def _anchor_ok(anchor: Any) -> bool:
    return (
        isinstance(anchor, dict)
        and set(anchor) == {"hash", "format", "key_id", "signature"}
        and all(isinstance(v, str) for v in anchor.values())
        and bool(_HASH.match(anchor["hash"]))
        and bool(_KEY_ID.match(anchor["key_id"]))
        and bool(_SIG.match(anchor["signature"]))
    )


@dataclass
class _Checked:
    entries: dict[int, dict[str, Any]] = field(default_factory=dict)
    anchors: dict[int, dict[str, Any]] = field(default_factory=dict)


def _check_line(  # noqa: PLR0911 - one return per finding, in the order of section 8
    n: int, text: str, keys: Mapping[str, Ed25519PublicKey], seen: dict[str, bytes]
) -> tuple[dict[str, Any] | None, EventFinding | None]:
    try:
        doc = json.loads(text)
    except ValueError:
        return None, EventFinding(n, "", 0, "malformed")
    if not _shape_ok(doc):
        return None, EventFinding(n, "", 0, "malformed")
    event: dict[str, Any] = doc["event"]
    eid, seq = event["id"], event["seq"]
    if event["schema"] != SCHEMA:
        return None, EventFinding(n, eid, seq, "schema")
    src = event["source"]
    if eid != f"{src['product']}:{src['installation']}:{event['kind']}:{seq}":
        return None, EventFinding(n, eid, seq, "id")
    public = keys.get(src["key_id"])
    if public is None:
        return None, EventFinding(n, eid, seq, "key_unknown")
    try:
        public.verify(unb64(doc["signature"]), SIGNING_PREFIX + canonical(event))
    except (InvalidSignature, ValueError):
        return None, EventFinding(n, eid, seq, "signature")
    raw = canonical(doc)
    if eid in seen:
        return None, (None if seen[eid] == raw else EventFinding(n, eid, seq, "conflict"))
    seen[eid] = raw
    return event, None


def _anchor_finding(
    event: dict[str, Any], keys: Mapping[str, Ed25519PublicKey], known: str | None
) -> str | None:
    anchor, seq = event["anchor"], event["seq"]
    if known is not None and known != anchor["hash"]:
        return "anchor_hash"
    if anchor["format"] != ANCHOR_FORMAT:
        return "anchor_format"
    public = keys.get(anchor["key_id"])
    if public is None:
        return "key_unknown"
    message = gov.anchor_message(seq, bytes.fromhex(anchor["hash"]), event["at"])
    try:
        public.verify(unb64(anchor["signature"]), message)
    except (InvalidSignature, ValueError):
        return "anchor_signature"
    return None


def _verify_source(
    checked: _Checked,
    keys: Mapping[str, Ed25519PublicKey],
    head: Head,
    findings: list[EventFinding],
) -> Head:
    prev_seq, prev_hash, contiguous, new = head.seq, head.hash, True, head
    for seq in sorted(checked.entries):
        entry = checked.entries[seq]
        body = entry["entry"]
        if seq <= head.seq:
            if seq == head.seq and body["hash"] != head.hash:
                findings.append(EventFinding(0, entry["id"], seq, "link"))
            continue
        if seq != prev_seq + 1:
            findings.append(EventFinding(0, entry["id"], seq, "gap"))
            contiguous = False
        elif body["prev_hash"] != prev_hash:
            findings.append(EventFinding(0, entry["id"], seq, "link"))
            contiguous = False
        if contiguous:
            new = Head(seq, body["hash"], new.anchored_seq)
        prev_seq, prev_hash = seq, body["hash"]
    return _verify_anchors(checked, keys, head, new, findings)


def _verify_anchors(
    checked: _Checked,
    keys: Mapping[str, Ed25519PublicKey],
    head: Head,
    new: Head,
    findings: list[EventFinding],
) -> Head:
    for seq in sorted(checked.anchors):
        event = checked.anchors[seq]
        if seq in checked.entries:
            known: str | None = checked.entries[seq]["entry"]["hash"]
        elif seq == head.seq:
            known = head.hash
        elif seq > head.seq:
            known = ""  # an anchor beyond the delivered entries matches nothing
        else:
            known = None  # checked with an earlier delivery
        kind = _anchor_finding(event, keys, known)
        if kind is not None:
            findings.append(EventFinding(0, event["id"], seq, kind))
        elif seq <= new.seq:
            new = Head(new.seq, new.hash, max(new.anchored_seq, seq))
    return new


def verify_events(
    lines: Iterable[str],
    keys: Mapping[str, Ed25519PublicKey],
    heads: Mapping[tuple[str, str], Head] | None = None,
) -> tuple[list[EventFinding], dict[tuple[str, str], Head]]:
    """Every finding of the delivered lines, and the new head of each source.

    ``heads`` are the heads of an earlier verification; entries up to a head
    were verified then. Repeated identical lines are not findings (delivery
    is at least once)."""
    findings: list[EventFinding] = []
    seen: dict[str, bytes] = {}
    by_source: dict[tuple[str, str], _Checked] = {}
    for n, text in enumerate(lines, start=1):
        event, finding = _check_line(n, text, keys, seen)
        if finding is not None:
            findings.append(finding)
        if event is None:
            continue
        src = (event["source"]["product"], event["source"]["installation"])
        checked = by_source.setdefault(src, _Checked())
        (checked.entries if event["kind"] == "entry" else checked.anchors)[event["seq"]] = event
    out = dict(heads or {})
    for src, checked in by_source.items():
        out[src] = _verify_source(checked, keys, out.get(src, Head(0, GENESIS_HEX)), findings)
    return findings, out


# -- transports (section 7) --------------------------------------------------------


class Sink(Protocol):
    async def send(self, first: int, last: int, lines: Sequence[str]) -> None:
        """Deliver the lines of outbox positions ``first`` to ``last``; return
        only when the receiving side holds them."""


def _write_file(directory: Path, name: str, data: bytes) -> None:
    tmp = directory / f".{name}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o640)
    try:
        os.write(fd, data)
        os.fsync(fd)
    finally:
        os.close(fd)
    os.replace(tmp, directory / name)
    dfd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(dfd)
    finally:
        os.close(dfd)


@dataclass
class DirectorySink:
    """One JSON-lines file per batch, renamed into place when complete."""

    path: Path

    async def send(self, first: int, last: int, lines: Sequence[str]) -> None:
        name = f"{first:012d}-{last:012d}.jsonl"
        data = "".join(text + "\n" for text in lines).encode()
        await asyncio.to_thread(_write_file, self.path, name, data)


def read_directory(path: Path) -> list[str]:
    """The delivered lines of a directory in the order of the file names."""
    out: list[str] = []
    for f in sorted(path.glob("*.jsonl")):
        if f.name.startswith("."):
            continue
        out.extend(x for x in f.read_text("utf-8").splitlines() if x.strip())
    return out


# -- the outbox in flow_gov ----------------------------------------------------------


@dataclass
class Outbox:
    """Fills ``flow_gov.outbox`` from the chain and delivers it at least once.

    Run by the leader of flow-control only, after the export and the anchor
    of a round."""

    pool: asyncpg.Pool
    signer: Signer
    sink: Sink | None = None
    batch: int = 500
    _retry_at: float = field(default=0.0)

    async def fill(self) -> int:
        """Events of new entries, then of new anchors up to the last entry
        filled; returns how many were added."""
        added = 0
        while True:
            async with self.pool.acquire() as con, con.transaction():
                pos = await con.fetchrow(
                    "SELECT entry_seq, anchor_seq FROM flow_gov.outbox_position FOR UPDATE"
                )
                rows = await con.fetch(
                    "SELECT seq, body, prev_hash, hash FROM flow_gov.chain"
                    " WHERE seq > $1 ORDER BY seq LIMIT $2",
                    pos["entry_seq"],
                    self.batch,
                )
                entry_seq = rows[-1]["seq"] if rows else pos["entry_seq"]
                anchors = await con.fetch(
                    "SELECT seq, hash, key_id, signature, to_char(at AT TIME ZONE 'UTC',"
                    ' \'YYYY-MM-DD"T"HH24:MI:SS.US"Z"\') AS at_text FROM flow_gov.anchors'
                    " WHERE seq > $1 AND seq <= $2 ORDER BY seq",
                    pos["anchor_seq"],
                    entry_seq,
                )
                events = [("entry", r["seq"], self.signer.entry(_entry(r))) for r in rows] + [
                    ("anchor", a["seq"], self.signer.anchor(_anchor(a))) for a in anchors
                ]
                for kind, seq, delivered in events:
                    added += await con.fetchval(
                        "WITH ins AS (INSERT INTO flow_gov.outbox (id, kind, seq, line)"
                        " VALUES ($1, $2, $3, $4) ON CONFLICT (id) DO NOTHING RETURNING 1)"
                        " SELECT count(*) FROM ins",
                        delivered["event"]["id"],
                        kind,
                        seq,
                        line(delivered),
                    )
                anchor_seq = anchors[-1]["seq"] if anchors else pos["anchor_seq"]
                await con.execute(
                    "UPDATE flow_gov.outbox_position SET entry_seq = $1, anchor_seq = $2",
                    entry_seq,
                    anchor_seq,
                )
            if len(rows) < self.batch:
                return added

    async def deliver(self, now: float | None = None) -> int:
        """Send undelivered events in batches; on a failure keep the position,
        record it and wait (doubling, at most :data:`RETRY_MAX_S`)."""
        if self.sink is None:
            return 0
        now = time.monotonic() if now is None else now
        if now < self._retry_at:
            return 0
        sent = 0
        while True:
            pos = await self.pool.fetchrow(
                "SELECT delivered_pos, attempts FROM flow_gov.outbox_position"
            )
            rows = await self.pool.fetch(
                "SELECT pos, line FROM flow_gov.outbox WHERE pos > $1 ORDER BY pos LIMIT $2",
                pos["delivered_pos"],
                self.batch,
            )
            if not rows:
                return sent
            first, last = rows[0]["pos"], rows[-1]["pos"]
            try:
                await self.sink.send(first, last, [r["line"] for r in rows])
            except Exception as exc:  # noqa: BLE001 - delivered again next time
                attempts = pos["attempts"] + 1
                self._retry_at = now + min(RETRY_MAX_S, 5.0 * 2 ** min(attempts, 10))
                await self.pool.execute(
                    "UPDATE flow_gov.outbox_position SET attempts = $1, last_error = $2,"
                    " last_attempt_at = clock_timestamp()",
                    attempts,
                    type(exc).__name__,
                )
                log.warning("governance event delivery failed: %s", type(exc).__name__)
                return sent
            await self.pool.execute(
                "UPDATE flow_gov.outbox_position SET delivered_pos = greatest(delivered_pos, $1),"
                " attempts = 0, last_error = '', last_attempt_at = clock_timestamp()",
                last,
            )
            self._retry_at = 0.0
            sent += len(rows)

    async def prune(self, keep_days: int = KEEP_DAYS) -> int:
        """Delete delivered events older than ``keep_days``; the chain and its
        anchors stay, so the outbox can be filled again from them."""
        result: str = await self.pool.execute(
            "DELETE FROM flow_gov.outbox WHERE pos <= (SELECT delivered_pos"
            " FROM flow_gov.outbox_position)"
            " AND created_at < clock_timestamp() - make_interval(days => $1)",
            keep_days,
        )
        return int(result.rsplit(maxsplit=1)[-1])


def _entry(r: asyncpg.Record) -> gov.Entry:
    return gov.Entry(r["seq"], r["body"], bytes(r["prev_hash"]), bytes(r["hash"]))


def _anchor(r: asyncpg.Record) -> gov.Anchor:
    return gov.Anchor(r["seq"], bytes(r["hash"]), r["at_text"], r["key_id"], bytes(r["signature"]))


def outbox_from(
    env: Mapping[str, str],
    pool: asyncpg.Pool,
    key: Ed25519PrivateKey,
    pseudonyms: gov.Pseudonyms,
) -> Outbox | None:
    """The outbox of flow-control when ``FLOW_FEDERATION_DIR`` names the
    directory transport; it then needs ``FLOW_INSTALLATION_ID``."""
    directory = env.get("FLOW_FEDERATION_DIR", "")
    if not directory:
        return None
    installation = env.get("FLOW_INSTALLATION_ID", "")
    if not installation:
        raise ValueError("FLOW_FEDERATION_DIR needs FLOW_INSTALLATION_ID")
    signer = Signer(Source(PRODUCT, installation), key, pseudonyms)
    return Outbox(pool, signer, DirectorySink(Path(directory)))


def public_key_pem(key: Ed25519PrivateKey) -> bytes:
    """The public key to hand to the receiver (installation handbook)."""
    return key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )


def load_public_keys(paths: Iterable[Path]) -> dict[str, Ed25519PublicKey]:
    """Public keys from PEM files, by key id."""
    keys: dict[str, Ed25519PublicKey] = {}
    for path in paths:
        public = serialization.load_pem_public_key(path.read_bytes())
        if not isinstance(public, Ed25519PublicKey):
            raise ValueError(f"{path}: not an Ed25519 public key")
        keys[gov.key_id(public)] = public
    return keys


def main(argv: list[str] | None = None) -> int:
    """``verify DIR --key PEM``: check delivered events offline (exit 1 on a
    finding). ``public-key PRIVATE_PEM``: print the public key for the
    receiver."""
    parser = argparse.ArgumentParser(prog="flow-federation", description=main.__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    ver = sub.add_parser("verify")
    ver.add_argument("directory", type=Path)
    ver.add_argument("--key", type=Path, action="append", required=True)
    pub = sub.add_parser("public-key")
    pub.add_argument("private_key", type=Path)
    ns = parser.parse_args(argv)
    if ns.cmd == "public-key":
        key = serialization.load_pem_private_key(ns.private_key.read_bytes(), None)
        if not isinstance(key, Ed25519PrivateKey):
            parser.error("not an Ed25519 private key")
        sys.stdout.write(public_key_pem(key).decode())
        return 0
    findings, heads = verify_events(read_directory(ns.directory), load_public_keys(ns.key))
    for f in findings:
        sys.stdout.write(f"finding {f.kind} seq={f.seq} id={f.id} line={f.line}\n")
    for (product, installation), head in sorted(heads.items()):
        sys.stdout.write(
            f"head {product}:{installation} seq={head.seq} hash={head.hash}"
            f" anchored={head.anchored_seq}\n"
        )
    return 1 if findings else 0
