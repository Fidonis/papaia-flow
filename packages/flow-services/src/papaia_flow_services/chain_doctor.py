"""``flow-doctor --chain``: does the governance chain verify? (SE-60, P-25; FLO-20-A1 "Prüfkette")

Runs in flow-control, which holds the database role and the anchor key
(``FLOW_DSN``, ``FLOW_DSN_PASSWORD_FILE``, ``FLOW_GOVERNANCE_KEY``). The smoke
action of the add-on bundle (``flow-smoke``) names the public half of the key
instead (``FLOW_GOVERNANCE_PUBLIC_KEY``): verifying needs no private key. It reads
the chain and its anchors once, verifies every link and hash and every
anchor of the installation's current key, and prints one line:

* ``OK    chain: <n> entries, <m> anchors, intact`` (exit 0);
* ``ERROR chain: <k> finding(s) in <n> entries`` and one line per finding,
  ``seq <s>: <kind>``, at most :data:`MAX_LINES` of them (exit 1);
* ``ERROR chain: not checked (<reason>)`` when a setting is missing or the
  database cannot be read (exit :data:`EX_UNCHECKED`); the reason is a word
  or the class of the error, never its text, a password or an entry.

Anchors signed with an earlier key (another ``key_id``) are checked against
the chain they name, not against the current key: a key change leaves them
valid. The report never prints the body of an entry.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Callable, Coroutine, Mapping
from pathlib import Path
from typing import Any

import asyncpg
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

from papaia_flow_services import governance as gov
from papaia_flow_services import secret_files

EX_FINDINGS = 1
EX_UNCHECKED = 2
MAX_LINES = 20
_ANCHOR_KINDS = frozenset({"anchor_signature", "anchor_hash"})

Load = Callable[[str], Coroutine[Any, Any, tuple[list[gov.Entry], list[gov.Anchor]]]]


def _plural(count: int, one: str, many: str) -> str:
    return f"{count} {one if count == 1 else many}"


def report(
    entries: list[gov.Entry], anchors: list[gov.Anchor], public_key: Ed25519PublicKey
) -> tuple[list[str], int]:
    """Lines and exit code of the verification; pure."""
    current = gov.key_id(public_key)
    own = [a for a in anchors if a.key_id == current]
    earlier = [a for a in anchors if a.key_id != current]
    findings = gov.verify(entries, own, public_key)
    findings += [f for f in gov.verify(entries, earlier) if f.kind in _ANCHOR_KINDS]
    if findings:
        ordered = sorted(set(findings), key=lambda f: (f.seq, f.kind))
        counted = _plural(len(entries), "entry", "entries")
        lines = [f"ERROR chain: {len(ordered)} finding(s) in {counted}"]
        lines += [f"seq {f.seq}: {f.kind}" for f in ordered[:MAX_LINES]]
        if len(ordered) > MAX_LINES:
            lines.append(f"... {len(ordered) - MAX_LINES} more")
        return lines, EX_FINDINGS
    counted = _plural(len(anchors), "anchor", "anchors")
    if earlier:
        counted += f" ({len(earlier)} of an earlier key)"
    return [f"OK    chain: {_plural(len(entries), 'entry', 'entries')}, {counted}, intact"], 0


# Reads the chain once with the role of the service (needs the database).
async def _load(dsn: str) -> tuple[list[gov.Entry], list[gov.Anchor]]:  # pragma: no cover
    con = await asyncpg.connect(dsn)
    try:
        return await gov.load(con)
    finally:
        await con.close()


def _public_key(path: str) -> Ed25519PublicKey:
    key = serialization.load_pem_private_key(Path(path).read_bytes(), None)
    if not isinstance(key, Ed25519PrivateKey):
        raise TypeError("not an Ed25519 key")
    return key.public_key()


def _given_public_key(path: str) -> Ed25519PublicKey:
    key = serialization.load_pem_public_key(Path(path).read_bytes())
    if not isinstance(key, Ed25519PublicKey):
        raise TypeError("not an Ed25519 key")
    return key


def main(env: Mapping[str, str] | None = None, load: Load | None = None) -> int:
    """Verify the chain of the installation; prints the report."""
    settings = dict(os.environ if env is None else env)
    try:
        secret_files.apply(settings)
        dsn, key_file = settings.get("FLOW_DSN", ""), settings.get("FLOW_GOVERNANCE_KEY", "")
        public_file = settings.get("FLOW_GOVERNANCE_PUBLIC_KEY", "")
        if not dsn or bool(key_file) == bool(public_file):
            raise ValueError("settings")
        public_key = _public_key(key_file) if key_file else _given_public_key(public_file)
    except (OSError, ValueError, TypeError):
        print("ERROR chain: not checked (settings)")
        return EX_UNCHECKED
    try:
        entries, anchors = asyncio.run((load or _load)(dsn))
    except Exception as exc:  # noqa: BLE001 - only the class is shown: the text may name the DSN
        print(f"ERROR chain: not checked ({type(exc).__name__})")
        return EX_UNCHECKED
    lines, code = report(entries, anchors, public_key)
    for line in lines:
        print(line)
    return code
