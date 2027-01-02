"""The module actions of a restore in the stack (FL-43; FLO-50, PLT-66;
RE-06, RE-65; Ä-22; ADR 0160).

``papaia-ctl restore``, ``rollback`` and ``recover-snapshot`` run the two
reserved actions of the manifest once, after the database is up and before any Flow service starts,
as ``docker compose run --rm flow-lifecycle <action>`` with
``PAPAIA_ERASURE_TRIGGER`` and ``PAPAIA_CORRELATION_ID``:

``erasure-replay``
    applies every line of ``papaia-flow.jsonl`` after the applied ``seq`` again
    (:mod:`papaia_flow_services.erasure_journal`), then runs the retention
    purge once (:class:`~papaia_flow_services.retention.RunPurge`): the
    payloads, envelopes and artifacts whose retention ended after the
    restore point are erased before the first request, not with the first
    hourly sweep. A journal that cannot be read in full (target unreachable,
    damaged, gap) fails the action, and the core keeps Flow down. With
    ``PAPAIA_ERASURE_TARGET=none`` the core never kept a journal at a target:
    the local copy is the journal then (:mod:`papaia_flow_services.erasure_copy`).
    The action prints the kit's row ``erasure_replayed`` as one JSON line, with
    ``source`` and, for the local copy, how far it reaches.

``post-restore``
    delegations from the restore point are invalid (ISB-P05): a new sealing
    key in the volume ``flow-delegation-key``, every delegation ends without
    material (reason ``restore``), and every unfinished person run halts with
    ``identity_revoked`` (:meth:`hold_after_restore`). Once the person grants
    a new delegation, their runs continue and can be decided (the grant
    calls :meth:`release_after_restore`; :func:`release_granted` in the
    control loop catches a release the grant could not make). Service-account
    runs go on. Debug of traces that was open at the restore point ends, and the
    traces of the installation are off until an administrator switches them on
    again: what was ended or switched off since the backup is not known any
    more (ADR 0241). Without a collector and without a mode or a debug in the
    backup nothing of this happens. Ending the offline
    sessions at the identity provider and the realm's "not before" are the
    core's part of the step.

``journal-set-aside`` is run by an operator (``papaia-ctl addon run``) when the
local copy is the only journal and cannot be read: it keeps the copy under
another name, so Flow can start.

The two actions of a restore are idempotent and write one governance entry each, which is one
``papaia.audit/1`` row in the stack, with the restore's correlation id.

``flow-lifecycle journal`` is no action of the manifest: it is the command of
the long-running service flow-lifecycle, the journal service that writes the
erasure journal for flow-control (:mod:`papaia_flow_services.journal_service`,
ADR 0182).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import secrets
import sys
import uuid
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import asyncpg
from papaia_kit.correlation import accept_correlation_id
from papaia_kit.erasure import (
    ErasureJournal,
    ErasureKey,
    JournalEntry,
    JournalError,
    ReplayError,
    ReplayTrigger,
    erasure_replayed_event,
    replay,
)

from papaia_flow_contract.tracing import ENV_ENDPOINT
from papaia_flow_engine.interface import ExecutionLayer
from papaia_flow_services import (
    directory,
    erasure_copy,
    erasure_journal,
    governance,
    journal_service,
    limits,
    notifications,
    person_data,
    person_settings,
    platform_audit,
    retention,
    run_delegation,
    secret_files,
    subject_rights,
    trace_debug,
    trace_modes,
    workflow_requests,
)

PROGRAM = "flow-lifecycle"
ACTOR = PROGRAM
ERASURE_REPLAY = "erasure-replay"
POST_RESTORE = "post-restore"
SET_ASIDE = "journal-set-aside"
ACTIONS = (ERASURE_REPLAY, POST_RESTORE, SET_ASIDE)
# The command of the long-running service (ADR 0182), not an action.
JOURNAL = "journal"
TRIGGER_ENV = "PAPAIA_ERASURE_TRIGGER"
CORRELATION_ENV = "PAPAIA_CORRELATION_ID"
TRIGGERS = {
    "restore": ReplayTrigger.RESTORE,
    "rollback": ReplayTrigger.ROLLBACK,
    "recover-snapshot": ReplayTrigger.RECOVER_SNAPSHOT,
}
# The way out when the local copy is the only journal.
SET_ASIDE_HINT = (
    "The local copy is the only erasure journal of this installation."
    " Bring back an intact copy of the volume papaia-erasure, or run"
    " 'papaia-ctl addon run papaia-flow journal-set-aside' and start Flow again:"
    " it keeps the damaged copy under another name, and the deletions since the"
    " restore point have to be repeated."
)


class ActionError(Exception):
    """The action did not complete; ``code`` names why, without content, and
    ``hint`` the way out."""

    def __init__(self, code: str, hint: str = "") -> None:
        super().__init__(code)
        self.code = code
        self.hint = hint


def trigger_of(env: Mapping[str, str]) -> ReplayTrigger:
    """Only the restores of the core start the actions."""
    found = TRIGGERS.get(env.get(TRIGGER_ENV, "").strip())
    if found is None:
        raise ActionError("trigger")
    return found


# -- erasure-replay ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Replayed:
    applied: int
    last_seq: int
    by_kind: dict[str, int]
    retention_erased: int  # payloads whose retention ended after the restore point
    row: dict[str, object]  # the kit's row erasure_replayed, for papaia-ctl


async def _persons(con: asyncpg.Connection, query: str) -> list[str]:
    return [str(r["p"]) for r in await con.fetch(query)]


_PERSONS = (
    "SELECT person_id AS p FROM flow_api.notification_deliveries"
    " UNION SELECT person_id FROM flow_api.notification_addresses"
    " UNION SELECT person_id FROM flow_api.notification_preferences"
    " UNION SELECT person_id FROM flow_api.person_settings"
    " UNION SELECT person FROM flow_api.draft_scratch"
    " UNION SELECT person_id FROM flow_directory.persons"
    " UNION SELECT requested_by FROM flow_api.workflow_requests"
)
# Whom debug of traces knows (ADR 0241). Apart from the others: somebody who only
# named a deputy is no reason to erase anything else again.
_DEBUG_PERSONS = (
    "SELECT person AS p FROM flow_api.trace_debug,"
    "  unnest(ARRAY[requested_by, approved_by, ended_by, appointed_by]) person"
    "  WHERE person IS NOT NULL"
    " UNION SELECT coalesce(appointed_by, set_by) FROM flow_api.workflow_deputies"
)
_RECIPIENTS = "SELECT DISTINCT person_id AS p FROM flow_api.notification_deliveries"


@dataclass
class Replay:
    pool: asyncpg.Pool
    layer: ExecutionLayer
    key: ErasureKey

    async def apply(self, entry: JournalEntry) -> None:
        """One line again; every branch is idempotent."""
        what, ident = erasure_journal.parse_ref(entry.kind, entry.object_ref)
        if what == "run":
            await subject_rights.erase_again(
                self.pool, self.layer, {"action": "run.erased", "object": ident}, ACTOR
            )
        elif what == "delegation":
            await self._revoke(uuid.UUID(ident), entry)
        else:
            async with self.pool.acquire() as con, con.transaction():
                query = _RECIPIENTS if what == erasure_journal.NOTIFICATIONS else _PERSONS
                for person in await _persons(con, query):
                    if not self.key.matches(person, entry.subject_ref):
                        continue
                    if what == erasure_journal.NOTIFICATIONS:
                        await notifications.erase_deliveries(con, person)
                    else:
                        await notifications.erase_person(con, person)
                        await limits.erase_person(con, person)
                        await person_settings.erase_person(con, person)
                        await person_data.erase_drafts(con, person)
                        await directory.forget(con, person)
                        await workflow_requests.erase_person(con, person)
                if what != erasure_journal.NOTIFICATIONS:
                    for person in await _persons(con, _DEBUG_PERSONS):
                        if self.key.matches(person, entry.subject_ref):
                            await trace_debug.erase_person(con, person)

    async def _revoke(self, delegation_id: uuid.UUID, entry: JournalEntry) -> None:
        reason = entry.reason if entry.reason in run_delegation.REASONS else "person"
        async with self.pool.acquire() as con, con.transaction():
            row = await con.fetchrow(
                "SELECT sub, state FROM flow_delegation.delegations WHERE delegation_id = $1"
                " FOR UPDATE",
                delegation_id,
            )
            if row is None or row["state"] != "active":
                return
            if not self.key.matches(row["sub"], entry.subject_ref):
                # The line names another person than the row: never act on it.
                raise ActionError("journal_mismatch")
            await con.execute(
                "UPDATE flow_delegation.delegations SET state = 'revoked',"
                " sealed_refresh = NULL, revoked_at = clock_timestamp(), revoked_by = $2,"
                " reason = $3 WHERE delegation_id = $1",
                delegation_id,
                ACTOR,
                reason,
            )
            await governance.append(
                con,
                "run_delegation.revoked",
                object_kind=run_delegation.OBJECT_KIND,
                object_id=str(delegation_id),
                actor=ACTOR,
                detail={"module": run_delegation.MODULE, "reason": reason, "replayed": True},
            )
        await self.layer.revoke_identity(row["sub"])


async def erasure_replay(
    pool: asyncpg.Pool,
    layer: ExecutionLayer,
    recorder: erasure_journal.Recorder,
    key: ErasureKey,
    trigger: ReplayTrigger,
    *,
    purge: retention.RunPurge,
    copy: erasure_copy.LocalCopy | None = None,
) -> Replayed:
    """``copy``: the core keeps no journal at a target, so an unreachable target
    is no fault and the local copy counts."""
    cid = platform_audit.current_correlation()
    hint = "" if copy is None else SET_ASIDE_HINT
    if not isinstance(recorder.journal, ErasureJournal):
        # The replay reads the journal itself, never through the journal service.
        raise ActionError("journal_not_configured")
    try:
        read = recorder.journal.entries(correlation_id=cid)
    except JournalError as exc:
        raise ActionError("journal_unreadable", hint) from exc
    finally:
        rows = recorder.rows.take()
        async with pool.acquire() as con, con.transaction():
            await platform_audit.forward_rows(con, rows)
    if not read.provisional:
        copy = None  # a target is there after all, and it is the journal
    elif copy is None:
        # The target is the journal; a copy alone may miss lines.
        raise ActionError("journal_unavailable")
    applied_before = await erasure_journal.applied_seq(pool)
    pending: list[JournalEntry] = []
    try:
        result = replay(
            read.entries,
            applied_seq=applied_before,
            handler=pending.append,
            trigger=trigger,
        )
    except (JournalError, ReplayError) as exc:
        raise ActionError("journal_gap", hint) from exc
    source: dict[str, object] = {"source": "target"}
    if copy is not None:
        state = copy.state(read.entries, pending, applied_before)
        source = {"source": "local_copy", "local_copy": state.value}
        copy.fill(state, key, result.journal_end, applied_before)
        # Lines that stand for lost ones are no deletions.
        by_kind = Counter(e.kind.value for e in pending if not erasure_copy.is_filler(e))
        result = replace(result, applied=by_kind.total(), by_kind=dict(by_kind))
    apply = Replay(pool, layer, key)
    for entry in pending:
        await apply.apply(entry)
        await erasure_journal.store_applied(pool, entry.seq)
    retention_erased, _dropped = await purge.sweep()
    await governance.append(
        pool,
        "restore.erasure_replayed",
        object_kind="installation",
        object_id=erasure_journal.MODULE,
        actor=ACTOR,
        detail={
            "trigger": trigger.value,
            "applied": result.applied,
            "seq": result.last_seq,
            **{f"applied_{kind}": count for kind, count in sorted(result.by_kind.items())},
            "journal_behind": result.journal_behind,
            "retention_erased": retention_erased,
            **source,
        },
    )
    row = erasure_replayed_event(
        result,
        module=erasure_journal.MODULE,
        writer=platform_audit.writer_name(),
        correlation_id=cid,
    )
    detail = row["detail"]
    row["detail"] = {**(detail if isinstance(detail, dict) else {}), **source}
    if copy is not None:
        copy.settled()
    return Replayed(result.applied, result.last_seq, dict(result.by_kind), retention_erased, row)


# -- post-restore -----------------------------------------------------------------------------


def new_delegation_key(path: Path) -> str:
    """A fresh key replaces the one of the volume (mode 0600, atomic); the
    key of the restore point never seals again. Returns its ``key_id``."""
    key = secrets.token_bytes(run_delegation.KEY_BYTES)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="ascii") as out:
            out.write(key.hex() + "\n")
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return run_delegation.Sealer(key).key_id


# What a person reads after a restore that switched the traces off.
TRACES_OFF = (
    "The telemetry of papaia Flow is switched off after this restore, because the backup does"
    " not know what was switched off since. First switch off again the workflows that were"
    ' switched off after the backup, each on its page under "Telemetrie" (Telemetry). Then set'
    ' "Einstellungen > Telemetrie" (Settings > Telemetry) in the console to "Qualität"'
    " (Quality)."
)


@dataclass(frozen=True)
class PostRestored:
    key_id: str | None
    delegations: int
    runs: int
    traces: trace_modes.Restored

    @property
    def notice(self) -> str:
        """What the person who restores has to do in the console; empty: nothing."""
        return TRACES_OFF if self.traces.switched_off else ""


async def post_restore(
    pool: asyncpg.Pool, layer: ExecutionLayer, key_file: Path | None, *, collector: bool = False
) -> PostRestored:
    """``collector``: an OTLP endpoint is set, so traces can leave."""
    key_id = None if key_file is None else new_delegation_key(key_file)
    async with pool.acquire() as con, con.transaction():
        ended = await con.fetch(
            "UPDATE flow_delegation.delegations SET state = 'revoked', sealed_refresh = NULL,"
            " revoked_at = clock_timestamp(), revoked_by = $1, reason = 'restore'"
            " WHERE state = 'active' RETURNING delegation_id",
            ACTOR,
        )
        for row in ended:
            await governance.append(
                con,
                "run_delegation.revoked",
                object_kind=run_delegation.OBJECT_KIND,
                object_id=str(row["delegation_id"]),
                actor=ACTOR,
                detail={"module": run_delegation.MODULE, "reason": "restore"},
            )
    traces = await trace_modes.after_restore(pool, ACTOR, collector=collector)
    await layer.forget_told()
    halted = await layer.hold_after_restore()
    runs = sum(len(ids) for ids in halted.values())
    await governance.append(
        pool,
        "restore.post_restore_applied",
        object_kind="installation",
        object_id=erasure_journal.MODULE,
        actor=ACTOR,
        detail={
            "delegations": len(ended),
            "runs": runs,
            "new_key": key_id is not None,
            **({"debug_ended": traces.debug_ended} if traces.switched_off else {}),
        },
    )
    return PostRestored(key_id, len(ended), runs, traces)


async def release_granted(pool: asyncpg.Pool, layer: ExecutionLayer) -> int:
    """The runs a restore halted whose person holds an active delegation go
    on; returns how many. The grant releases them itself; this round of the
    control loop catches a release that failed after the grant committed."""
    held = await layer.restore_held_subjects()
    if not held:
        return 0
    rows = await pool.fetch(
        "SELECT DISTINCT sub FROM flow_delegation.delegations"
        " WHERE state = 'active' AND sub = ANY($1::text[]) ORDER BY sub",
        held,
    )
    released = 0
    for row in rows:
        released += len(await layer.release_after_restore(row["sub"]))
    return released


# -- entry point ------------------------------------------------------------------------------


def local_copy_of(env: Mapping[str, str]) -> erasure_copy.LocalCopy | None:
    """The local copy when the core says that it is the only journal."""
    try:
        alone = erasure_copy.no_target(env)
    except ValueError as exc:
        raise ActionError("target") from exc
    directory = env.get(erasure_journal.LOCAL_ENV, "").strip()
    return erasure_copy.LocalCopy(Path(directory)) if alone and directory else None


async def set_aside(
    pool: asyncpg.Pool, copy: erasure_copy.LocalCopy, key: ErasureKey
) -> str | None:
    """Put a damaged local copy aside; None without a copy. The copy is the proof
    of deletions, so the entry names the file and the ``seq`` applied last. The
    entry is written first and counts only once the file has its new name."""
    name = copy.aside_name()
    if name is None:
        return None
    applied = await erasure_journal.applied_seq(pool)
    async with pool.acquire() as con, con.transaction():
        await governance.append(
            con,
            "restore.journal_set_aside",
            object_kind="erasure_journal",
            object_id=name,
            actor=ACTOR,
            detail={"module": erasure_journal.MODULE, "applied_seq": applied},
        )
        copy.set_aside(key, applied, name)
    return name


async def run_action(
    action: str, env: Mapping[str, str]
) -> dict[str, Any]:  # pragma: no cover - needs the stack
    from papaia_flow_engine import pool as engine_pool  # noqa: PLC0415 - the action only
    from papaia_flow_engine.leadership import Leadership  # noqa: PLC0415
    from papaia_flow_engine.pg import PgExecutionLayer  # noqa: PLC0415

    trigger = None if action == SET_ASIDE else trigger_of(env)
    copy = local_copy_of(env) if action == ERASURE_REPLAY else None
    dsn = env["FLOW_DSN"]
    platform_audit.configure(env, PROGRAM)
    from papaia_flow_services.control import migrate_schemas  # noqa: PLC0415

    con = await engine_pool.connect_for_migration(dsn)
    try:
        await migrate_schemas(con)
    finally:
        await con.close()
    leader = Leadership(dsn, PROGRAM)
    epoch = await leader.try_acquire()
    if epoch is None:
        raise ActionError("flow_running", "Stop Flow first: papaia-ctl addon stop papaia-flow.")
    pool = await engine_pool.create_pool(dsn, min_size=1, max_size=2)
    try:
        layer = PgExecutionLayer(pool, epoch)
        platform_audit.attach(layer)
        if action == SET_ASIDE:
            kept = await set_aside(
                pool,
                erasure_copy.LocalCopy(Path(env[erasure_journal.LOCAL_ENV])),
                ErasureKey.from_file(Path(env[erasure_journal.KEY_ENV])),
            )
            return {"kept_as": kept}
        if action == ERASURE_REPLAY and trigger is not None:
            recorder = erasure_journal.from_env(env)
            if recorder is None:
                raise ActionError("journal_not_configured")
            key = ErasureKey.from_file(Path(env[erasure_journal.KEY_ENV]))
            purge = retention.RunPurge(pool, layer, retention.retention_from(env))
            done = await erasure_replay(pool, layer, recorder, key, trigger, purge=purge, copy=copy)
            # The line papaia-ctl reads its counts and the source from.
            print(json.dumps(done.row, separators=(",", ":")))
            return {
                "applied": done.applied,
                "seq": done.last_seq,
                "by_kind": done.by_kind,
                "retention_erased": done.retention_erased,
            }
        key_file = env.get(run_delegation.KEY_ENV, "").strip()
        restored = await post_restore(
            pool,
            layer,
            Path(key_file) if key_file else None,
            collector=bool(env.get(ENV_ENDPOINT, "").strip()),
        )
        counts = {"delegations": restored.delegations, "runs": restored.runs}
        if restored.notice:
            print(restored.notice)
            counts["debug_ended"] = restored.traces.debug_ended
        return counts
    finally:
        await pool.close()
        await leader.release()


def main(argv: list[str] | None = None) -> int:  # pragma: no cover - thin entry point
    parser = argparse.ArgumentParser(prog=PROGRAM, description="Module actions of a restore")
    parser.add_argument("action", choices=(*ACTIONS, JOURNAL))
    ns = parser.parse_args(argv)
    secret_files.start(PROGRAM)
    env = dict(os.environ)
    if ns.action == JOURNAL:
        platform_audit.configure(env, PROGRAM)
        asyncio.run(journal_service.serve(env))
        return 0
    cid = accept_correlation_id(env.get(CORRELATION_ENV))
    try:
        with platform_audit.request(correlation_id=cid):
            counts = asyncio.run(run_action(ns.action, env))
    except ActionError as exc:
        print(f"{PROGRAM} {ns.action}: failed ({exc.code}) {exc.hint}".rstrip(), file=sys.stderr)
        return 1
    print(f"{PROGRAM} {ns.action}: done {counts}")
    return 0
