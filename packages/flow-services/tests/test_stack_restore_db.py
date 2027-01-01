"""Restore in the stack, on the database (FL-43; SA-11 and FLO-50-A1 in the
wording of Ä-22; PLT-66-A1 for Flow; RE-06; ADR 0160).

A deletion after the backup is written to the erasure journal and applied
again by ``erasure-replay`` after the restore. ``post-restore`` makes every
delegation of the restore point invalid: a person run halts with
``identity_revoked``; after a new grant by the person it can be decided and
ends; a service-account run goes on. Needs ``FLOW_TEST_DSN``.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from api_support import api_rig, auth
from engine_support import dsn, plan, run  # noqa: F401 - fixture
from papaia_kit.erasure import ErasureKey, Kind, ReplayTrigger
from test_run_delegation_db import ANNA, OFFLINE, SEALER, Idp, _fresh, _person_run, rig
from test_subject_requests import ADA, QUICK, _finished, configure
from test_subject_rights import restore_payload

from papaia_flow_engine.interface import ReviewDecision, StepPlan
from papaia_flow_engine.retry import Outcome
from papaia_flow_services import (
    erasure_journal,
    limits,
    stack_restore,
    trace_debug,
    trace_modes,
)
from papaia_flow_services.erasure_copy import LocalCopy
from papaia_flow_services.responsibility import Deputies
from papaia_flow_services.retention import RunPurge
from papaia_flow_services.run_delegation import DelegationError, DelegationVault, Sealer

MARKER = "FLOW-035-MARKER-7f3a"
BERT = "P-bert"
KEY = "cd" * 32


@pytest.fixture
def journal(tmp_path: Path) -> Iterator[dict[str, str]]:
    key = tmp_path / "erasure-hmac"
    key.write_text(KEY + "\n", encoding="ascii")
    (tmp_path / "target").mkdir()
    (tmp_path / "local").mkdir()
    env = {
        erasure_journal.KEY_ENV: str(key),
        erasure_journal.TARGET_ENV: str(tmp_path / "target"),
        erasure_journal.LOCAL_ENV: str(tmp_path / "local"),
    }
    erasure_journal.configure(env)
    yield env
    erasure_journal.configure({})


async def _chain(pool: Any) -> list[dict[str, Any]]:
    rows = await pool.fetch("SELECT body FROM flow_gov.chain ORDER BY seq")
    return [json.loads(r["body"]) for r in rows]


async def _entries(pool: Any, action: str) -> list[dict[str, Any]]:
    return [e for e in await _chain(pool) if e["action"] == action]


def test_a_deletion_after_the_backup_stays_deleted_after_the_restore(
    dsn: str,  # noqa: F811
    journal: dict[str, str],
    tmp_path: Path,
) -> None:
    async def body() -> None:
        async with api_rig(dsn) as r:
            configure(r)
            await r.apply(QUICK)
            about = await _finished(r, {"customer": {"mail": MARKER}})
            names = (
                "INSERT INTO flow_directory.persons (person_id, external_id, user_name, active,"
                " source, display_name) VALUES ($1, $1, 'ada', false, 'idp', 'Ada Muster')"
                " ON CONFLICT (person_id) DO UPDATE SET user_name = 'ada',"
                " display_name = 'Ada Muster', forgotten_at = NULL"
            )
            draft = (
                "INSERT INTO flow_api.draft_scratch (workflow, person, definition)"
                " VALUES ('meter', $1, 'draft')"
            )
            await r.env.pool.execute(names, ADA)
            await r.env.pool.execute(draft, ADA)
            # The backup is taken here: nothing of the journal applied yet.
            erased = await r.http.post(
                "/api/v1/data-subjects/requests",
                json={
                    "kind": "erasure",
                    "person_id": ADA,
                    "run_ids": [about],
                    "reference": "DSAR-35",
                },
                headers=auth("flow-reviewer", key=str(uuid.uuid4()), sub="dpo"),
            )
            assert erased.status_code == 201, erased.text
            assert await erasure_journal.applied_seq(r.env.pool) == 2
            lines = (tmp_path / "target" / "papaia-flow.jsonl").read_text(encoding="utf-8")
            assert [json.loads(x)["object_ref"] for x in lines.splitlines()] == [
                f"run:{about}",
                "person",
            ]
            # PLT-66-A3: the journal holds no content and names nobody.
            assert MARKER not in lines and ADA not in lines

            # The restore of the backup: the payload is back, the applied seq too.
            await restore_payload(r.env, about, {"customer": {"mail": MARKER}})
            await r.env.pool.execute("DELETE FROM flow_api.erasure_applied")
            assert (await r.env.layer.run(about)).input is not None
            # So are the name in the directory and the unsaved draft.
            await r.env.pool.execute(names, ADA)
            await r.env.pool.execute(draft, ADA)

            recorder = erasure_journal.from_env(journal)
            assert recorder is not None
            key = ErasureKey.from_file(Path(journal[erasure_journal.KEY_ENV]))
            done = await stack_restore.erasure_replay(
                r.env.pool,
                r.env.layer,
                recorder,
                key,
                ReplayTrigger.RESTORE,
                purge=RunPurge(r.env.pool, r.env.layer),
            )

            assert (done.applied, done.last_seq) == (2, 2)
            assert done.by_kind == {"erase": 1, "erase_subject": 1}
            assert (await r.env.layer.run(about)).input is None
            known = await r.env.pool.fetchrow(
                "SELECT * FROM flow_directory.persons WHERE person_id = $1", ADA
            )
            assert (known["user_name"], known["display_name"]) == (ADA, None)
            assert known["forgotten_at"] is not None
            assert not await r.env.pool.fetch("SELECT 1 FROM flow_api.draft_scratch")
            # Neither the payload nor a step of the run names the marker.
            dump = repr(await r.env.layer.run(about))
            assert MARKER not in dump
            assert await erasure_journal.applied_seq(r.env.pool) == 2
            (entry,) = [e for e in await _chain(r.env.pool) if e["action"].startswith("restore.")]
            assert entry["action"] == "restore.erasure_replayed"
            assert entry["detail"]["applied"] == 2
            # Idempotent: a second run applies nothing.
            again = await stack_restore.erasure_replay(
                r.env.pool,
                r.env.layer,
                recorder,
                key,
                ReplayTrigger.RESTORE,
                purge=RunPurge(r.env.pool, r.env.layer),
            )
            assert again.applied == 0

    run(body())


def test_a_journal_with_a_gap_keeps_flow_down(
    dsn: str,  # noqa: F811
    journal: dict[str, str],
    tmp_path: Path,
) -> None:
    async def body() -> None:
        async with api_rig(dsn) as r:
            recorder = erasure_journal.from_env(journal)
            assert recorder is not None
            for ident in (1, 2):
                async with r.env.pool.acquire() as con, con.transaction():
                    await recorder.record(
                        con,
                        Kind.ERASE,
                        object_ref=f"run:{ident}",
                        sub=ADA,
                        reason="art17",
                    )
            target = tmp_path / "target" / "papaia-flow.jsonl"
            target.write_text(target.read_text().splitlines()[1] + "\n")
            local = tmp_path / "local" / "papaia-flow.jsonl"
            local.write_text(local.read_text().splitlines()[1] + "\n")
            await r.env.pool.execute("DELETE FROM flow_api.erasure_applied")
            key = ErasureKey.from_file(Path(journal[erasure_journal.KEY_ENV]))
            with pytest.raises(stack_restore.ActionError) as caught:
                await stack_restore.erasure_replay(
                    r.env.pool,
                    r.env.layer,
                    recorder,
                    key,
                    ReplayTrigger.RESTORE,
                    purge=RunPurge(r.env.pool, r.env.layer),
                )
            assert caught.value.code in ("journal_gap", "journal_unreadable")
            assert await erasure_journal.applied_seq(r.env.pool) == 0

    run(body())


def test_tel_05_post_restore_ends_debug_and_says_that_the_traces_are_off(
    dsn: str,  # noqa: F811
    journal: dict[str, str],
) -> None:
    """ADR 0241: what was switched off since the backup is not known."""

    async def body() -> None:
        async with rig(dsn) as (r, _store, _clock):
            unused = await stack_restore.post_restore(r.env.pool, r.env.layer, None)
            assert (unused.traces, unused.notice) == (trace_modes.Restored(), "")
            await r.env.sql(
                "INSERT INTO flow_api.trace_debug (workflow, reason, requested_by, requested_at)"
                " VALUES ('hello', 'x', 'P-a', clock_timestamp())"
            )
            done = await stack_restore.post_restore(r.env.pool, r.env.layer, None)
            assert done.traces == trace_modes.Restored(switched_off=True, debug_ended=1)
            assert "Einstellungen > Telemetrie" in done.notice
            assert await r.env.val("SELECT ended FROM flow_api.trace_debug") == "restore"
            assert (await trace_modes.stored(r.env.pool))["installation"] == "off"

    run(body())


@pytest.mark.parametrize("used", [False, True])
@pytest.mark.parametrize("collector", [False, True])
def test_post_restore_leaves_ended_runs_as_they_are(
    dsn: str,  # noqa: F811
    journal: dict[str, str],
    collector: bool,
    used: bool,
) -> None:
    """The database refuses a change of an ended run (``FX001``): a backup with
    ended, restricted, erased and open runs is restored all the same, with and
    without a collector, and with and without modes and debug in it."""

    async def body() -> None:
        async with rig(dsn) as (r, _store, _clock):
            env, layer = r.env, r.env.layer
            why = {"actor": "P-dpo", "reason": "DSAR-1"}
            top = await env.ended_run("top", None)
            ended = [top, await env.ended_run("low", top), await env.ended_run("old", 0)]
            for above in (None, top, 0):
                restricted = await env.ended_run("low", above)
                await layer.restrict_run(restricted, True, **why)
                erased = await env.ended_run("low", above)
                assert await layer.erase_run(erased, **why)
                ended += [restricted, erased]
            waiting = await _person_run(
                env, ANNA, StepPlan("read", wait="timer", wait_seconds=600), StepPlan("write")
            )
            assert await layer.claim("w", 1) == []  # the wait begins
            service = await layer.enqueue(plan(StepPlan("a")))
            if used:
                await env.sql(
                    "INSERT INTO flow_api.trace_modes (scope, mode) VALUES"
                    " ('installation', 'quality')"
                )
                await env.sql(
                    "INSERT INTO flow_api.trace_debug (workflow, reason, requested_by,"
                    " requested_at, ended, ended_at) VALUES"
                    " ('low', 'x', 'P-a', clock_timestamp(), 'declined', clock_timestamp()),"
                    " ('low', 'x', 'P-a', clock_timestamp(), NULL, NULL)"
                )
            kept = {i: await env.run_row(i) for i in (*ended, service)}
            above_waiting = await env.above_run(waiting)

            # Twice: a restore that was interrupted runs its actions again.
            for debug in (int(used), 0):
                done = await stack_restore.post_restore(env.pool, layer, None, collector=collector)
                off = collector or used
                assert done.traces == trace_modes.Restored(off, debug if off else 0)
                assert bool(done.notice) is off
                assert {i: await env.run_row(i) for i in kept} == kept
            view = await layer.run(waiting)
            assert (view.state, view.error_class) == ("paused", "identity_revoked")
            assert await env.above_run(waiting) == above_waiting
            # An ended run below another one is restricted and erased as before.
            await layer.restrict_run(ended[1], True, **why)
            assert await layer.erase_run(ended[1], **why)
            assert await env.above_run(ended[1]) == top

    run(body())


def test_sa11_delegations_of_the_restore_point_hold_until_the_person_grants_again(
    dsn: str,  # noqa: F811
    journal: dict[str, str],
    tmp_path: Path,
) -> None:
    async def body() -> None:
        async with rig(dsn) as (r, store, _clock):
            idp = Idp()
            store.on_granted = r.env.layer.release_after_restore
            key_file = tmp_path / "delegation.key"
            key_file.write_bytes(SEALER.key)
            await store.grant(ANNA, OFFLINE, auth_time=_fresh())
            waiting = await _person_run(
                r.env, ANNA, StepPlan("read", wait="timer", wait_seconds=600), StepPlan("write")
            )
            assert await r.env.layer.claim("w", 1) == []  # the wait begins
            assert (await r.env.layer.run(waiting)).state == "waiting"
            service = await r.env.layer.enqueue(plan(StepPlan("a")))

            done = await stack_restore.post_restore(r.env.pool, r.env.layer, key_file)

            assert (done.delegations, done.runs) == (1, 1)
            assert done.key_id != SEALER.key_id
            (row,) = await store.of_person(ANNA)
            assert (row.state, row.reason) == ("revoked", "restore")
            material = await r.env.pool.fetchval(
                "SELECT count(*) FROM flow_delegation.delegations WHERE sealed_refresh IS NOT NULL"
            )
            assert material == 0
            view = await r.env.layer.run(waiting)
            assert (view.state, view.error_class) == ("paused", "identity_revoked")
            vault = DelegationVault(store, idp, r.env.layer)
            with pytest.raises(DelegationError) as caught:
                await vault.subject(waiting, "notes-mcp")
            assert caught.value.reason == "identity_revoked"
            assert idp.seen == []
            # The service-account run goes on.
            (claim,) = [c for c in await r.env.layer.claim("w", 5) if c.run_id == service]
            await r.env.layer.mark(claim)
            await r.env.layer.report(claim, Outcome.OK)
            assert (await r.env.layer.run(service)).state == "succeeded"

            # The person grants again, with the key post-restore made.
            store.sealer = Sealer.from_file(key_file)
            await store.grant(ANNA, "offline-material-of-anna.after", auth_time=_fresh())

            assert (await r.env.layer.run(waiting)).state == "running"
            assert await vault.subject(waiting, "notes-mcp")
            for _ in range(5):
                view = await r.env.layer.run(waiting)
                if view.finished:
                    break
                if view.state == "waiting":
                    # The step it halted at begins again; its timer is due now.
                    await r.env.make_due(waiting)
                    await r.env.layer.wake_due()
                    continue
                for claim in await r.env.layer.claim("w", 5):
                    await r.env.layer.mark(claim)
                    await r.env.layer.report(claim, Outcome.OK)
            assert (await r.env.layer.run(waiting)).state == "succeeded"
            actions = [e["action"] for e in await _chain(r.env.pool)]
            assert "restore.post_restore_applied" in actions

    run(body())


def test_sa11_a_run_in_review_at_the_restore_halts_later_and_a_new_grant_releases_it(
    dsn: str,  # noqa: F811
    journal: dict[str, str],
    tmp_path: Path,
) -> None:
    """A person run waits for a review at the restore point. The operator
    resolves it before the person grants again: the next step finds the
    delegation ended by the restore and halts with ``identity_revoked``,
    marked so that the new grant releases it, and the run ends (Ä-22)."""

    async def body() -> None:
        async with rig(dsn) as (r, store, _clock):
            idp = Idp()
            store.on_granted = r.env.layer.release_after_restore
            key_file = tmp_path / "delegation.key"
            key_file.write_bytes(SEALER.key)
            await store.grant(ANNA, OFFLINE, auth_time=_fresh())
            run_id = await _person_run(r.env, ANNA, StepPlan("pay"), StepPlan("next"))
            (claim,) = await r.env.layer.claim("w", 1)
            await r.env.layer.mark(claim)
            await r.env.layer.report(claim, Outcome.UNKNOWN_OUTCOME)
            assert (await r.env.layer.run(run_id)).state == "needs_review"

            await stack_restore.post_restore(r.env.pool, r.env.layer, key_file)
            await r.env.layer.resolve_review(
                run_id, ReviewDecision.OCCURRED, "ops", "checked at the target"
            )
            (claim,) = await r.env.layer.claim("w", 1)
            vault = DelegationVault(store, idp, r.env.layer)
            with pytest.raises(DelegationError) as caught:
                await vault.subject(run_id, "notes-mcp")
            assert caught.value.reason == "restore_revoked"
            await r.env.layer.hold_revoked(run_id, restore=True)
            view = await r.env.layer.run(run_id)
            assert (view.state, view.error_class) == ("paused", "identity_revoked")

            store.sealer = Sealer.from_file(key_file)
            await store.grant(ANNA, "offline-material-of-anna.after", auth_time=_fresh())

            assert (await r.env.layer.run(run_id)).state == "running"
            assert await vault.subject(run_id, "notes-mcp")
            for claim in await r.env.layer.claim("w", 5):
                await r.env.layer.mark(claim)
                await r.env.layer.report(claim, Outcome.OK)
            assert (await r.env.layer.run(run_id)).state == "succeeded"

    run(body())


async def _back_to_the_backup(pool: Any, delegation_id: uuid.UUID, backed_up: Any) -> None:
    """The delegation as the backup holds it, and no journal line applied."""
    await pool.execute(
        "UPDATE flow_delegation.delegations SET state = 'active', sealed_refresh = $2,"
        " idle_expires_at = $3, revoked_at = NULL, revoked_by = NULL,"
        " reason = NULL WHERE delegation_id = $1",
        delegation_id,
        backed_up["sealed_refresh"],
        backed_up["idle_expires_at"],
    )
    await pool.execute("DELETE FROM flow_api.erasure_applied")


async def _replay(
    env: Any, journal: dict[str, str], copy: LocalCopy | None = None
) -> stack_restore.Replayed:
    recorder = erasure_journal.from_env(journal)
    assert recorder is not None
    key = ErasureKey.from_file(Path(journal[erasure_journal.KEY_ENV]))
    return await stack_restore.erasure_replay(
        env.pool,
        env.layer,
        recorder,
        key,
        ReplayTrigger.RESTORE,
        purge=RunPurge(env.pool, env.layer),
        copy=copy,
    )


async def _journaled(pool: Any, journal: dict[str, str], ident: int) -> int:
    """The line of a deleted run, with its applied seq."""
    recorder = erasure_journal.from_env(journal)
    assert recorder is not None
    async with pool.acquire() as con, con.transaction():
        return await recorder.record(
            con, Kind.ERASE, object_ref=f"run:{ident}", sub=ADA, reason="art17"
        )


def test_who_named_a_deputy_is_forgotten_again_and_nothing_else_of_them(
    dsn: str,  # noqa: F811
    journal: dict[str, str],
) -> None:
    """ADR 0241: a person the backup knows only because they named a deputy. The
    replay lets debug forget them; what it did not touch before debug stays."""

    async def body() -> None:
        async with rig(dsn) as (r, _store, _clock):
            pool = r.env.pool
            deputies = Deputies(pool)
            await deputies.set("hello", "P-dep", actor=ADA)
            (bucket, *_) = limits.person_buckets(ADA)
            await pool.execute(
                "INSERT INTO flow_api.rate_buckets (subject, tokens) VALUES ($1, 1)", bucket
            )
            recorder = erasure_journal.from_env(journal)
            assert recorder is not None
            async with pool.acquire() as con, con.transaction():
                await recorder.record(
                    con,
                    Kind.ERASE_SUBJECT,
                    object_ref=erasure_journal.PERSON,
                    sub=ADA,
                    reason="art17",
                )
            await pool.execute("DELETE FROM flow_api.erasure_applied")  # the backup

            assert (await _replay(r.env, journal)).applied == 1

            assert await trace_debug.appointer(pool, "hello", "P-dep") is None
            await deputies.set("hello", "P-dep", actor=BERT)
            (row,) = await pool.fetch("SELECT * FROM flow_api.workflow_deputies")
            assert ADA not in row.values()
            assert await pool.fetchval("SELECT count(*) FROM flow_api.rate_buckets") == 1

    run(body())


def test_without_a_target_the_local_copy_is_applied_again(
    dsn: str,  # noqa: F811
    journal: dict[str, str],
    tmp_path: Path,
) -> None:
    """The core keeps no journal at a target: the deletion after the restore
    point is applied from the local copy, and the row for papaia-ctl says so."""
    (tmp_path / "target").rmdir()
    copy = LocalCopy(tmp_path / "local")

    async def body() -> None:
        async with api_rig(dsn) as r:
            configure(r)
            await r.apply(QUICK)
            about = await _finished(r, {"customer": {"mail": MARKER}})
            await _journaled(r.env.pool, journal, about)
            await r.env.pool.execute("DELETE FROM flow_api.erasure_applied")
            assert (await r.env.layer.run(about)).input is not None

            # Without the word of the core the missing target stays a fault.
            with pytest.raises(stack_restore.ActionError) as caught:
                await _replay(r.env, journal)
            assert (caught.value.code, caught.value.hint) == ("journal_unavailable", "")
            assert (await r.env.layer.run(about)).input is not None

            done = await _replay(r.env, journal, copy)
            assert (done.applied, done.last_seq, done.by_kind) == (1, 1, {"erase": 1})
            assert (await r.env.layer.run(about)).input is None
            assert done.row["event"] == "erasure_replayed"
            assert done.row["result"] == "allowed"
            detail = done.row["detail"]
            assert isinstance(detail, dict)
            assert (detail["source"], detail["local_copy"]) == ("local_copy", "complete")
            assert detail["by_kind"] == {"erase": 1}
            (entry,) = [e for e in await _chain(r.env.pool) if e["action"].startswith("restore.")]
            assert entry["detail"]["local_copy"] == "complete"

    run(body())


def test_a_new_host_starts_and_later_deletions_are_not_skipped(
    dsn: str,  # noqa: F811
    journal: dict[str, str],
    tmp_path: Path,
) -> None:
    """The restore point knows five deletions, the new volume none: a new host,
    or a rollback of the core that deleted the volumes of the add-ons."""
    (tmp_path / "target").rmdir()
    copy = LocalCopy(tmp_path / "local")

    async def body() -> None:
        async with api_rig(dsn) as r:
            await erasure_journal.store_applied(r.env.pool, 5)
            done = await _replay(r.env, journal, copy)
            detail = done.row["detail"]
            assert isinstance(detail, dict)
            assert (detail["local_copy"], done.applied, done.by_kind) == ("missing", 0, {})
            assert await _journaled(r.env.pool, journal, 999_999) == 6  # noqa: PLR2004
            # The same restore point once more: the new deletion is applied.
            await r.env.pool.execute("UPDATE flow_api.erasure_applied SET seq = 5")
            again = await _replay(r.env, journal, copy)
            detail = again.row["detail"]
            assert isinstance(detail, dict)
            assert (detail["local_copy"], again.applied) == ("complete", 1)
            # An older one: lines 4 and 5 are lost, and no deletion is counted for them.
            await r.env.pool.execute("UPDATE flow_api.erasure_applied SET seq = 3")
            older = await _replay(r.env, journal, copy)
            detail = older.row["detail"]
            assert isinstance(detail, dict)
            assert (detail["local_copy"], older.by_kind) == ("behind", {"erase": 1})
            assert await erasure_journal.applied_seq(r.env.pool) == 6  # noqa: PLR2004

    run(body())


def test_a_deleted_volume_is_missing_even_if_the_database_knows_no_deletion(
    dsn: str,  # noqa: F811
    journal: dict[str, str],
    tmp_path: Path,
) -> None:
    """Deletions after the restore point were in the deleted volume only, so
    the answer is ``missing`` until Flow has started with the new one."""
    (tmp_path / "target").rmdir()
    copy = LocalCopy(tmp_path / "local")

    async def state(env: Any) -> object:
        detail = (await _replay(env, journal, copy)).row["detail"]
        assert isinstance(detail, dict)
        return detail["local_copy"]

    async def body() -> None:
        async with api_rig(dsn) as r:
            assert await state(r.env) == "missing"
            assert await state(r.env) == "missing"  # a retry before the start
            copy.start()
            assert await state(r.env) == "complete"
            assert await _journaled(r.env.pool, journal, 999_999) == 1

    run(body())


@pytest.mark.parametrize(("keep", "code"), [(1, "journal_gap"), (None, "journal_unreadable")])
def test_a_damaged_local_copy_keeps_flow_down_and_names_the_way_out(
    dsn: str,  # noqa: F811
    journal: dict[str, str],
    tmp_path: Path,
    keep: int | None,
    code: str,
) -> None:
    (tmp_path / "target").rmdir()
    copy = LocalCopy(tmp_path / "local")

    async def body() -> None:
        async with api_rig(dsn) as r:
            for ident in (1, 2):
                await _journaled(r.env.pool, journal, ident)
            lines = copy.journal.read_text(encoding="utf-8").splitlines()
            copy.journal.write_text(
                ("{broken}" if keep is None else lines[keep]) + "\n", encoding="utf-8"
            )
            damaged = copy.journal.read_bytes()
            await r.env.pool.execute("DELETE FROM flow_api.erasure_applied")
            with pytest.raises(stack_restore.ActionError) as caught:
                await _replay(r.env, journal, copy)
            assert caught.value.code == code
            assert "journal-set-aside" in caught.value.hint
            assert await erasure_journal.applied_seq(r.env.pool) == 0

            key = ErasureKey.from_file(Path(journal[erasure_journal.KEY_ENV]))
            kept = await stack_restore.set_aside(r.env.pool, copy, key)
            assert kept is not None
            assert (tmp_path / "local" / kept).read_bytes() == damaged
            (entry,) = await _entries(r.env.pool, "restore.journal_set_aside")
            assert (entry["object_kind"], entry["object"]) == ("erasure_journal", kept)
            assert entry["detail"] == {"module": "papaia-flow", "applied_seq": 0}
            done = await _replay(r.env, journal, copy)
            detail = done.row["detail"]
            assert isinstance(detail, dict)
            assert detail["local_copy"] == "missing"

    run(body())


@pytest.mark.parametrize("trigger", sorted(stack_restore.TRIGGERS))
def test_every_restore_command_of_the_core_runs_both_actions(
    dsn: str,  # noqa: F811
    journal: dict[str, str],
    trigger: str,
) -> None:
    """``recover-snapshot`` too: release 0.1.0 refused it in both actions."""
    env = {**journal, "FLOW_DSN": dsn, stack_restore.TRIGGER_ENV: trigger}

    async def body() -> None:
        async with rig(dsn) as (r, store, _clock):
            await store.grant(ANNA, OFFLINE, auth_time=_fresh())
            run_id = await _person_run(r.env, ANNA)
            await _journaled(r.env.pool, journal, 999_999)
            await r.env.pool.execute("DELETE FROM flow_api.erasure_applied")
            # The actions run while Flow is stopped.
            await r.env.leader.release()

            replayed = await stack_restore.run_action(stack_restore.ERASURE_REPLAY, env)
            assert (replayed["applied"], replayed["seq"]) == (1, 1)
            (entry,) = await _entries(r.env.pool, "restore.erasure_replayed")
            assert entry["detail"]["trigger"] == trigger

            done = await stack_restore.run_action(stack_restore.POST_RESTORE, env)
            assert done == {"delegations": 1, "runs": 1}
            assert await store.active(ANNA) is None
            assert (await r.env.layer.run(run_id)).error_class == "identity_revoked"
            assert len(await _entries(r.env.pool, "restore.post_restore_applied")) == 1

    run(body())


def test_no_entry_says_that_a_copy_was_set_aside_when_it_was_not(
    dsn: str,  # noqa: F811
    journal: dict[str, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    copy = LocalCopy(tmp_path / "local")
    key = ErasureKey.from_file(Path(journal[erasure_journal.KEY_ENV]))

    async def body() -> None:
        async with api_rig(dsn) as r:
            # Without a copy there is nothing to do and nothing to tell.
            assert await stack_restore.set_aside(r.env.pool, copy, key) is None
            await _journaled(r.env.pool, journal, 1)

            def full(*_: object) -> None:
                raise OSError("no space left on device")

            monkeypatch.setattr(LocalCopy, "set_aside", full)
            with pytest.raises(OSError, match="no space"):
                await stack_restore.set_aside(r.env.pool, copy, key)
            assert await _entries(r.env.pool, "restore.journal_set_aside") == []

    run(body())


@pytest.mark.parametrize("source", ["target", "local"])
def test_a_delegation_revoked_after_the_backup_stays_revoked_and_a_valid_one_continues(  # noqa: PLR0915
    dsn: str,  # noqa: F811
    journal: dict[str, str],
    tmp_path: Path,
    source: str,
) -> None:
    """FLO-29, PLT-58 with the key in the holder (ADR 0172): at the restore
    point Anna and Bert hold a delegation and a waiting run. Bert ended his
    delegation after the backup. After ``erasure-replay`` and
    ``post-restore`` Bert's delegation is revoked again, by him, and his run
    stays halted when he grants anew; Anna's run continues after her new
    grant. No call reaches the target for Bert's run. The same holds without
    a journal at a backup target, from the local copy."""
    copy = LocalCopy(tmp_path / "local") if source == "local" else None
    if copy is not None:
        (tmp_path / "target").rmdir()

    async def body() -> None:
        async with rig(dsn) as (r, store, _clock):
            idp = Idp()
            store.on_granted = r.env.layer.release_after_restore
            key_file = tmp_path / "delegation.key"
            key_file.write_bytes(SEALER.key)
            await store.grant(ANNA, OFFLINE, auth_time=_fresh())
            bert = await store.grant(BERT, "offline-material-of-bert.first", auth_time=_fresh())
            backed_up = await r.env.pool.fetchrow(
                "SELECT sealed_refresh, idle_expires_at"
                " FROM flow_delegation.delegations WHERE delegation_id = $1",
                bert.delegation_id,
            )
            # After the backup: Bert ends his delegation; the journal keeps it.
            await store.revoke(bert.delegation_id, owner=BERT)
            lines = (tmp_path / source / "papaia-flow.jsonl").read_text(encoding="utf-8")
            assert [json.loads(x)["object_ref"] for x in lines.splitlines()] == [
                f"delegation:{bert.delegation_id}"
            ]
            assert BERT not in lines

            # The restore of the backup: Bert's delegation is active again,
            # the applied seq is that of the backup, both runs wait.
            await _back_to_the_backup(r.env.pool, bert.delegation_id, backed_up)
            waiting = StepPlan("read", wait="timer", wait_seconds=600)
            anna_run = await _person_run(r.env, ANNA, waiting, StepPlan("write"))
            bert_run = await _person_run(r.env, BERT, waiting, StepPlan("write"))
            assert await r.env.layer.claim("w", 5) == []  # both wait
            assert {(await r.env.layer.run(i)).state for i in (anna_run, bert_run)} == {"waiting"}

            assert await store.active(BERT) is not None
            replayed = await _replay(r.env, journal, copy)
            assert replayed.by_kind == {"revoke": 1}
            assert await store.active(BERT) is None
            assert await store.active(ANNA) is not None
            done = await stack_restore.post_restore(r.env.pool, r.env.layer, key_file)
            # Only Anna's delegation was still in force; Bert's run halted already.
            assert (done.delegations, done.runs) == (1, 1)
            (bert_row,) = await store.of_person(BERT)
            assert (bert_row.state, bert_row.reason) == ("revoked", "person")
            (anna_row,) = await store.of_person(ANNA)
            assert (anna_row.state, anna_row.reason) == ("revoked", "restore")
            for run_id in (anna_run, bert_run):
                view = await r.env.layer.run(run_id)
                assert (view.state, view.error_class) == ("paused", "identity_revoked")
            material = await r.env.pool.fetchval(
                "SELECT count(*) FROM flow_delegation.delegations WHERE sealed_refresh IS NOT NULL"
            )
            assert material == 0

            # Both grant anew with the key post-restore made.
            store.sealer = Sealer.from_file(key_file)
            await store.grant(ANNA, "offline-material-of-anna.after", auth_time=_fresh())
            await store.grant(BERT, "offline-material-of-bert.after", auth_time=_fresh())

            vault = DelegationVault(store, idp, r.env.layer)
            assert (await r.env.layer.run(anna_run)).state == "running"
            assert await vault.subject(anna_run, "notes-mcp")
            view = await r.env.layer.run(bert_run)
            assert (view.state, view.error_class) == ("paused", "identity_revoked")
            with pytest.raises(DelegationError) as caught:
                await vault.subject(bert_run, "notes-mcp")
            assert caught.value.reason == "identity_revoked"
            assert "offline-material-of-bert.after" not in idp.seen
            assert await stack_restore.release_granted(r.env.pool, r.env.layer) == 0
            assert (await r.env.layer.run(bert_run)).state == "paused"

    run(body())


def test_a_revocation_by_the_person_after_the_restore_is_no_restore_halt(
    dsn: str,  # noqa: F811
    journal: dict[str, str],
    tmp_path: Path,
) -> None:
    async def body() -> None:
        async with rig(dsn) as (r, store, _clock):
            key_file = tmp_path / "delegation.key"
            key_file.write_bytes(SEALER.key)
            await store.grant(ANNA, OFFLINE, auth_time=_fresh())
            run_id = await _person_run(r.env, ANNA)
            await stack_restore.post_restore(r.env.pool, r.env.layer, key_file)
            store.sealer = Sealer.from_file(key_file)
            await store.grant(ANNA, "offline-material-of-anna.after", auth_time=_fresh())
            active = await store.active(ANNA)
            assert active is not None
            await store.revoke(active.delegation_id, owner=ANNA)

            vault = DelegationVault(store, Idp(), r.env.layer)
            with pytest.raises(DelegationError) as caught:
                await vault.subject(run_id, "notes-mcp")
            assert caught.value.reason == "identity_revoked"

    run(body())


def test_a_failed_release_keeps_the_grant_and_the_control_loop_releases_later(
    dsn: str,  # noqa: F811
    journal: dict[str, str],
    tmp_path: Path,
) -> None:
    async def body() -> None:
        async with rig(dsn) as (r, store, _clock):
            key_file = tmp_path / "delegation.key"
            key_file.write_bytes(SEALER.key)
            await store.grant(ANNA, OFFLINE, auth_time=_fresh())
            waiting = await _person_run(
                r.env, ANNA, StepPlan("read", wait="timer", wait_seconds=600), StepPlan("write")
            )
            await r.env.layer.claim("w", 1)
            await stack_restore.post_restore(r.env.pool, r.env.layer, key_file)
            assert await stack_restore.release_granted(r.env.pool, r.env.layer) == 0

            async def broken(_sub: str) -> list[int]:
                raise ConnectionError("database gone for a moment")

            store.on_granted = broken
            store.sealer = Sealer.from_file(key_file)
            granted = await store.grant(ANNA, "offline-material-of-anna.after", auth_time=_fresh())

            assert granted.state == "active"
            assert (await r.env.layer.run(waiting)).state == "paused"
            assert await stack_restore.release_granted(r.env.pool, r.env.layer) == 1
            assert (await r.env.layer.run(waiting)).state == "running"
            assert await stack_restore.release_granted(r.env.pool, r.env.layer) == 0

    run(body())


def test_a_revocation_goes_ahead_when_the_journal_cannot_be_written_and_is_parked(
    dsn: str,  # noqa: F811
    journal: dict[str, str],
    tmp_path: Path,
) -> None:
    """An emergency stop must end the delegation even when the local copy of
    the journal is not writable: the line is parked in the transaction of
    the revocation, flow-control is not ready, and the next round writes it."""

    async def body() -> None:
        async with rig(dsn) as (r, store, _clock):
            await store.grant(ANNA, OFFLINE, auth_time=_fresh())
            local = Path(journal[erasure_journal.LOCAL_ENV])
            await asyncio.to_thread(local.rmdir)

            (ended,) = await store.revoke_person(ANNA, by="ops", reason="emergency_stop")

            assert ended.state == "revoked"
            assert await store.active(ANNA) is None
            assert not (tmp_path / "target" / "papaia-flow.jsonl").exists()
            assert await erasure_journal.flush_parked(r.env.pool) == 1
            with pytest.raises(erasure_journal.JournalParkedError):
                await erasure_journal.parked_probe()

            await asyncio.to_thread(local.mkdir)
            assert await erasure_journal.flush_parked(r.env.pool) == 0
            await erasure_journal.parked_probe()
            text = (tmp_path / "target" / "papaia-flow.jsonl").read_text(encoding="utf-8")
            (line,) = [json.loads(x) for x in text.splitlines()]
            assert (line["kind"], line["object_ref"], line["reason"]) == (
                "revoke",
                f"delegation:{ended.delegation_id}",
                "emergency_stop",
            )
            assert ANNA not in text
            assert await erasure_journal.applied_seq(r.env.pool) == line["seq"]

    run(body())
