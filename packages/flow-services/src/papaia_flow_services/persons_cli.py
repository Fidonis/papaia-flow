"""``flow-persons``: the folder binding and the audit row of a person (FLO-17, FLO-52).

The second half of ``flowctl persons`` (standalone, bundled identity
provider). ``flow-idp persons`` in the action container ``flow-idp-setup``
adds, changes or removes the person and its role at the identity provider;
this command runs in flow-api (``docker compose exec flow-api flow-persons``)
with its database role and writes the rest through the access store of
flow-api, the same rules the console's ``POST /access/bindings`` applies
after its guard: a folder that does not exist, the check folder or a binding
the owner rules refuse are refused, never written into the database by hand.

* ``check-folder --folder PATH --binding editor|reviewer``: whether the
  binding of one more person to the folder passes (exit 0), the folder does
  not exist (exit 3) or the owner rules of the console refuse it (exit 4:
  every bound folder needs an owner, a shared one two owners who are
  distinct persons); flowctl asks before it changes anything at the
  identity provider.
* ``record add|set|remove --user NAME --person ID --role-before ROLE
  --role-after ROLE [--folder PATH --binding editor|reviewer]
  [--end-sessions]``: ``add`` binds the person to the folder; ``set`` binds
  it to the new folder and revokes its other editor and reviewer bindings;
  ``remove`` revokes every binding of the person. ``remove``, a ``set`` with
  another role and every call with ``--end-sessions`` end the person's
  console sessions (flowctl passes it for each ``set --role`` and for a
  repeat after a failed record, when the identity provider already holds
  the new role). Each call writes one entry ``person.added``,
  ``person.changed`` or ``person.removed`` of the governance chain
  (``papaia.audit/1`` row ``role_changed``) with the actor ``host:flowctl``,
  the user name, the role and the bindings before and after, plus one entry
  ``binding.created`` or ``binding.revoked`` per binding it changes; all of
  them carry the correlation id of ``PAPAIA_CORRELATION_ID``. Each binding
  is its own transaction: a call that fails half way is repeated, and the
  repeat finds the bindings already written. No password ever reaches it.
* ``list``: reads the lines ``user<TAB>id<TAB>role<TAB>state`` of ``flow-idp
  persons list`` on standard input and prints them with the bindings.

Every argument is checked before the database is opened; a wrong call exits 2.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import re
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, TextIO

import asyncpg
from papaia_kit.correlation import accept_correlation_id

from papaia_flow_access.model import (
    Binding,
    FolderError,
    FolderRole,
    SubjectKind,
    binding_problems,
    folder_path,
    in_check_folder,
)
from papaia_flow_services import governance, names, platform_audit, secret_files
from papaia_flow_services.access_store import AccessStore, AccessStoreError
from papaia_flow_services.console_state import PgRows, digest

PROGRAM = "flow-persons"
ACTOR = "host:flowctl"
CORRELATION_ENV = "PAPAIA_CORRELATION_ID"
EX_OK, EX_FAILED, EX_USAGE = 0, 1, 2
# check-folder: the folder does not exist, or the owner rules refuse the
# binding (refusals, not failures).
EX_ABSENT, EX_RULES = 3, 4
# The subject of the trial binding of check-folder: a person not yet bound.
TRIAL_PERSON = "flowctl-trial-person"
# The folder roles an operator gives through flowctl persons.
BINDINGS = (FolderRole.EDITOR.value, FolderRole.REVIEWER.value)
EVENTS = {"add": "person.added", "set": "person.changed", "remove": "person.removed"}
NONE = "-"
_USER = re.compile(r"[a-z][a-z0-9._-]{0,62}")
_PERSON = re.compile(r"[A-Za-z0-9-]{1,64}")
# A bound for the person list read on standard input.
LIST_MAX = 100_000
# Two roles of Flow held at once (a conflict at the identity provider).
CONFLICT = ","


class UsageError(ValueError):
    pass


@dataclass(frozen=True)
class Record:
    action: str
    user: str
    person: str
    role_before: str | None
    role_after: str | None
    folder: str | None = None
    binding: str | None = None
    end_sessions: bool = False


def folder(text: str) -> str:
    """A folder path of the access model outside the check folder."""
    try:
        path = "/" + "/".join(folder_path(text))
    except FolderError as exc:
        raise UsageError(f"folder {text!r}: {exc}") from None
    if in_check_folder(path):
        raise UsageError("the check folder takes no binding")
    return path


def _role(text: str, *, conflict: bool = False) -> str | None:
    """A catalog role or ``-``; the role before may name a conflict."""
    if text == NONE:
        return None
    parts = text.split(CONFLICT) if conflict else [text]
    if not all(part in names.CATALOG_ROLES for part in parts):
        raise UsageError(f"role {text!r}: one of {', '.join(names.CATALOG_ROLES)}")
    return text


def record_of(ns: argparse.Namespace) -> Record:
    """The checked arguments of ``record``."""
    if not _USER.fullmatch(ns.user) or not _PERSON.fullmatch(ns.person):
        raise UsageError("user name or person id has a wrong form")
    if (ns.folder is None) != (ns.binding is None):
        raise UsageError("--folder and --binding go together")
    if ns.folder is not None and ns.action == "remove":
        raise UsageError("remove takes no folder")
    if ns.binding is not None and ns.binding not in BINDINGS:
        raise UsageError(f"binding {ns.binding!r}: one of {', '.join(BINDINGS)}")
    return Record(
        ns.action,
        ns.user,
        ns.person,
        _role(ns.role_before, conflict=True),
        _role(ns.role_after),
        folder(ns.folder) if ns.folder is not None else None,
        ns.binding,
        bool(ns.end_sessions),
    )


async def folder_known(pool: asyncpg.Pool, path: str) -> bool:
    return bool(await pool.fetchval("SELECT 1 FROM flow_access.folders WHERE path = $1", path))


async def folder_check(
    pool: asyncpg.Pool, store: AccessStore, path: str, binding: str, environment: str
) -> str | None:
    """``None`` when one more person may be bound to ``path`` as ``binding``;
    else the reason: ``folder_unknown`` or the code of the owner rules."""
    if not await folder_known(pool, path):
        return "folder_unknown"
    trial = Binding(SubjectKind.PERSON, TRIAL_PERSON, path, FolderRole(binding), environment)
    problems = binding_problems([*await store.bindings(path, environment), trial])
    return problems[0][2] if problems else None


async def person_bindings(
    pool: asyncpg.Pool, person: str, environment: str
) -> list[tuple[int, str, str]]:
    """(id, folder, role) of the active bindings of ``person`` in ``environment``."""
    rows = await pool.fetch(
        "SELECT id, folder, role FROM flow_access.bindings WHERE kind = 'person'"
        " AND subject = $1 AND environment = $2 AND revoked_at IS NULL ORDER BY id",
        person,
        environment,
    )
    return [(int(r["id"]), str(r["folder"]), str(r["role"])) for r in rows]


def _shown(bindings: Sequence[tuple[int, str, str]]) -> list[str]:
    return [f"{role}:{path}" for _, path, role in bindings]


async def record(
    pool: asyncpg.Pool,
    store: AccessStore,
    entry: Record,
    *,
    environment: str,
    correlation_id: str | None = None,
) -> dict[str, Any]:
    """Binds, rebinds or unbinds the person and writes its entry; every
    entry of the call carries ``correlation_id``."""
    with platform_audit.request(correlation_id=correlation_id):
        return await _record(pool, store, entry, environment=environment)


async def _record(
    pool: asyncpg.Pool, store: AccessStore, entry: Record, *, environment: str
) -> dict[str, Any]:
    before = await person_bindings(pool, entry.person, environment)
    ended = 0
    if entry.folder is not None and entry.binding is not None:
        wanted = (entry.folder, entry.binding)
        if wanted not in [(path, role) for _, path, role in before]:
            await store.bind(
                SubjectKind.PERSON,
                entry.person,
                entry.folder,
                FolderRole(entry.binding),
                environment,
                ACTOR,
            )
        if entry.action == "set":
            for binding_id, path, role in before:
                if role in BINDINGS and (path, role) != wanted:
                    await store.revoke(binding_id, actor=ACTOR)
    if entry.action == "remove":
        for binding_id, _, _ in before:
            await store.revoke(binding_id, actor=ACTOR)
    if (
        entry.end_sessions
        or entry.action == "remove"
        or (entry.action == "set" and entry.role_before != entry.role_after)
    ):
        # A console session carries the role of its sign-in.
        ended = await PgRows(pool).end(sid=None, subject=digest(entry.person))
    after = await person_bindings(pool, entry.person, environment)
    detail: dict[str, Any] = {
        "user": entry.user,
        "person": entry.person,
        "role_before": entry.role_before,
        "role_after": entry.role_after,
        "bindings_before": _shown(before),
        "bindings_after": _shown(after),
        "environment": environment,
    }
    if entry.action != "add" or entry.end_sessions:
        detail["sessions_ended"] = ended
    await governance.append(
        pool,
        EVENTS[entry.action],
        object_kind="person",
        object_id=entry.user,
        actor=ACTOR,
        detail=detail,
    )
    return detail


_LINE = re.compile(
    r"([a-z][a-z0-9._-]{0,62})\t([A-Za-z0-9-]{1,64})\t([a-z,-]{1,80})\t([a-z]{1,16})"
)


def read_persons(source: TextIO) -> list[tuple[str, str, str, str]]:
    """The lines of ``flow-idp persons list``; a line of another form is refused."""
    rows = []
    for number, line in enumerate(source, 1):
        if number > LIST_MAX:
            raise UsageError(f"more than {LIST_MAX} persons")
        match = _LINE.fullmatch(line.rstrip("\n"))
        if match is None:
            raise UsageError(f"line {number} of the person list has a wrong form")
        user, person, role, state = match.groups()
        rows.append((user, person, role, state))
    return rows


async def listing(
    pool: asyncpg.Pool, persons: list[tuple[str, str, str, str]], environment: str
) -> list[str]:
    """One line per person: user name, role, state and bindings."""
    lines = []
    for user, person, role, state in persons:
        bound = ", ".join(_shown(await person_bindings(pool, person, environment))) or NONE
        lines.append(f"{user}\t{role}\t{state}\t{bound}")
    return lines


def parser() -> argparse.ArgumentParser:
    out = argparse.ArgumentParser(prog=PROGRAM, description=__doc__.split("\n", 1)[0])
    sub = out.add_subparsers(dest="cmd", required=True)
    check = sub.add_parser("check-folder")
    check.add_argument("--folder", required=True)
    check.add_argument("--binding", required=True, choices=BINDINGS)
    rec = sub.add_parser("record")
    rec.add_argument("action", choices=sorted(EVENTS))
    rec.add_argument("--user", required=True)
    rec.add_argument("--person", required=True)
    rec.add_argument("--role-before", required=True)
    rec.add_argument("--role-after", required=True)
    rec.add_argument("--folder")
    rec.add_argument("--binding")
    rec.add_argument("--end-sessions", action="store_true")
    sub.add_parser("list")
    return out


def main(argv: list[str] | None = None) -> int:  # pragma: no cover - thin entry point
    ns = parser().parse_args(argv)
    try:
        entry = record_of(ns) if ns.cmd == "record" else None
        path = folder(ns.folder) if ns.cmd == "check-folder" else None
        rows = read_persons(sys.stdin) if ns.cmd == "list" else []
    except UsageError as exc:
        print(f"{PROGRAM}: {exc}", file=sys.stderr)
        return EX_USAGE
    secret_files.start(PROGRAM)
    env = dict(os.environ)
    platform_audit.configure(env, PROGRAM)
    cid = accept_correlation_id(env.get(CORRELATION_ENV))

    async def go() -> int:
        from papaia_flow_engine import pool as engine_pool  # noqa: PLC0415 - the command only
        from papaia_flow_services.control import load_environment  # noqa: PLC0415

        environment = load_environment(env.get("FLOW_ENVIRONMENT")).name
        pool = await engine_pool.create_pool(env["FLOW_DSN"], min_size=1, max_size=2)
        try:
            if path is not None:
                reason = await folder_check(pool, AccessStore(pool), path, ns.binding, environment)
                if reason is None:
                    print(f"folder {path}: a binding {ns.binding} passes")
                    return EX_OK
                print(f"{PROGRAM}: refused: {reason}", file=sys.stderr)
                return EX_ABSENT if reason == "folder_unknown" else EX_RULES
            if entry is None:
                for line in await listing(pool, rows, environment):
                    print(line)
                return EX_OK
            try:
                await record(pool, AccessStore(pool), entry, environment=environment,
                             correlation_id=cid)  # fmt: skip
            except AccessStoreError as exc:
                print(f"{PROGRAM}: refused: {exc.code}", file=sys.stderr)
                return EX_FAILED
            print(f"{EVENTS[entry.action]}: {entry.user}")
            return EX_OK
        finally:
            await pool.close()

    return asyncio.run(go())
