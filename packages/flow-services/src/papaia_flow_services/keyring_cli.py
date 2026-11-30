"""``flow-keyring``: the operator command for the keyring of the secret store
(FLO-53-A4, PLT-65-A3; ADR 0051, docs/operations/connections.md).

The built-in secret store wraps the data key of every connection with a
master key of the keyring (``FLOW_SECRET_KEYS``, one ``<kid>.key`` per key);
``FLOW_SECRET_ACTIVE_KID`` names the key that wraps new data keys. A
rotation is three steps:

1. the operator names a new kid (``FLOW_SECRET_ACTIVE_KID``); flow-pki-init
   writes its key once, and after the restart new secrets are sealed under it
   while every old one still opens;
2. ``flow-keyring rewrap --actor NAME --reason TEXT`` wraps every data key
   that names another kid with the active key, one transaction per
   connection, while runs go on. It prints the kids still in use and those
   no data key needs any more (``retirable``);
3. a retirable key file may be removed; it opens nothing any more.

``flow-keyring status`` prints the same report without changing anything.
The command runs with the settings and the directory of flow-control
(``docker compose run --rm --no-deps flow-control flow-keyring ...``). Each
rewrap is one entry ``secrets.rewrapped`` of the governance chain with the
actor ``host:<NAME>``, in the stack one ``papaia.audit/1`` row with the
correlation id of ``PAPAIA_CORRELATION_ID`` (or a new one). Neither a key nor
a secret value is ever printed or recorded.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import asyncpg
from papaia_kit.correlation import accept_correlation_id

from papaia_flow_services import governance, platform_audit, secret_files
from papaia_flow_services.secret_store import BuiltinSecrets, Keyring, SecretError

PROGRAM = "flow-keyring"
CORRELATION_ENV = "PAPAIA_CORRELATION_ID"
_ACTOR = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._@-]{0,63}$")
REASON_MAX = 500
_CONTROL = 32  # characters below the space end a line or the text


def checked_actor(actor: str, reason: str) -> tuple[str, str]:
    """The host actor and the reason, each checked for shape and length."""
    if not _ACTOR.fullmatch(actor):
        raise ValueError("actor must be a name of letters, digits, '.', '_', '@' or '-'")
    text = reason.strip()
    if not text or len(text) > REASON_MAX or any(ord(c) < _CONTROL for c in text):
        raise ValueError(f"reason must be one line of 1 to {REASON_MAX} characters")
    return actor, text


def keyring_from(env: Mapping[str, str]) -> Keyring:
    """The keyring of flow-control's settings; refuses a missing directory."""
    directory = env.get("FLOW_SECRET_KEYS", "")
    if not directory:
        raise ValueError("FLOW_SECRET_KEYS names no directory")
    return Keyring.load(Path(directory), env.get("FLOW_SECRET_ACTIVE_KID", ""))


def report(keyring: Keyring, *, in_use: set[str], rewrapped: int | None) -> dict[str, Any]:
    """The kids of the keyring and their use; never key material."""
    out: dict[str, Any] = {
        "active_kid": keyring.active,
        "kids": sorted(keyring.keys),
        "kids_in_use": sorted(in_use),
        "retirable": sorted(set(keyring.keys) - in_use - {keyring.active}),
    }
    if rewrapped is not None:
        out["rewrapped"] = rewrapped
    return out


async def status(pool: asyncpg.Pool, keyring: Keyring) -> dict[str, Any]:
    store = BuiltinSecrets(pool, keyring)
    return report(keyring, in_use=await store.kids_in_use(), rewrapped=None)


async def rewrap(
    pool: asyncpg.Pool,
    keyring: Keyring,
    *,
    actor: str,
    reason: str,
    correlation_id: str | None,
) -> dict[str, Any]:
    """Wrap every data key with the active master key and record it once."""
    actor, reason = checked_actor(actor, reason)
    store = BuiltinSecrets(pool, keyring)
    done = await store.rotate_master()
    result = report(keyring, in_use=await store.kids_in_use(), rewrapped=done)
    with platform_audit.request(correlation_id=correlation_id):
        await governance.append(
            pool,
            "secrets.rewrapped",
            object_kind="installation",
            object_id="/",
            actor=f"host:{actor}",
            detail={
                "active_kid": keyring.active,
                "rewrapped": done,
                "kids_in_use": result["kids_in_use"],
                "reason": reason,
            },
        )
    return result


def main(argv: list[str] | None = None) -> int:  # pragma: no cover - thin entry point
    parser = argparse.ArgumentParser(prog=PROGRAM, description=__doc__.split("\n", 1)[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status", help="kids of the keyring and which of them are in use")
    wrap = sub.add_parser("rewrap", help="wrap every data key with the active master key")
    wrap.add_argument("--actor", required=True, help="name of the person at the host")
    wrap.add_argument("--reason", required=True)
    ns = parser.parse_args(argv)
    secret_files.start(PROGRAM)
    env = dict(os.environ)
    try:
        keyring = keyring_from(env)
        if ns.cmd == "rewrap":
            checked_actor(ns.actor, ns.reason)
    except (ValueError, SecretError) as exc:
        print(f"{PROGRAM}: {exc}", file=sys.stderr)
        return 2
    platform_audit.configure(env, PROGRAM)
    cid = accept_correlation_id(env.get(CORRELATION_ENV))

    async def go() -> dict[str, Any]:
        from papaia_flow_engine import pool as engine_pool  # noqa: PLC0415 - the command only

        pool = await engine_pool.create_pool(env["FLOW_DSN"], min_size=1, max_size=2)
        try:
            if ns.cmd == "status":
                return await status(pool, keyring)
            return await rewrap(pool, keyring, actor=ns.actor, reason=ns.reason, correlation_id=cid)
        finally:
            await pool.close()

    try:
        result = asyncio.run(go())
    except SecretError as exc:
        print(f"{PROGRAM}: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result))
    return 0
