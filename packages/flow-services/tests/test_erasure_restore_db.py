"""An erased run leaves no trace in the database, and an erasure survives a
restore (PLT-66-A1 and A3 for Flow; DS-02, DS-09; ADR 0097, ADR 0106 and
ADR 0160).

The marker travels the ways run data takes in Flow: the event that started
a run (its envelope), the event that woke a waiting run (a signal), the
input and the step outputs of both runs, and an artifact a run put into the
store (``flow_providers.artifacts`` is Flow's file store). After the erasure
a dump of every table of the database names the marker nowhere.

The restore test takes a copy of every table as the backup, erases one run
by a data-subject request (journaled) and one by the retention purge (not
journaled), restores the copy and runs ``erasure-replay`` as the core does
before any Flow service starts. The first request after that, and a dump,
find no marker. Needs ``FLOW_TEST_DSN``.
"""

from __future__ import annotations

import datetime as dt
import json
import uuid
from collections.abc import Iterator
from pathlib import Path

import asyncpg
import pytest
from api_support import ApiRig, api_rig, auth
from engine_support import dsn, run  # noqa: F401 - fixture
from papaia_kit.erasure import ErasureKey, ReplayTrigger
from test_subject_requests import configure
from test_subject_rights import backdate_end

from papaia_flow_contract import artifact_holds
from papaia_flow_contract.consumer import Consumer
from papaia_flow_contract.ingress import PgIngress
from papaia_flow_engine.retry import Outcome
from papaia_flow_interpreter.executors import Call
from papaia_flow_services import erasure, erasure_journal, stack_restore, workflow_events
from papaia_flow_services.commands import LocalControl
from papaia_flow_services.control import trigger_filter, trigger_signal
from papaia_flow_services.retention import RunPurge
from papaia_flow_services.run_artifacts import RunArtifacts
from papaia_flow_services.workflow_events import WorkflowEvents

PREFIX = "/api/v1"
MARKER = "FLOW-078-MARKER-c41e"
KEY = "ab" * 32
BACKUP = "flow_078_restore_point"  # the copy of the tables, outside the dump
SYSTEM = ("pg_catalog", "information_schema", "pg_toast", BACKUP)
# What a journal line may carry (PLT-66-A3): its id, place and module, the
# kind, the object, the HMAC of the person, the time and the reason code.
LINE_FIELDS = {"id", "module", "seq", "kind", "object_ref", "subject_ref", "at", "reason"}

HEAD = """\
apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata: {name: %s, folder: sales}
spec:
  data_class: internal
  run_as: {mode: service, identity: svc-flow-demo}
"""
ORDERS = (
    HEAD % "orders"
    + """\
  triggers:
    - {id: start, type: manual@1}
  steps:
    - id: say
      type: emit@1
      event_type: order.placed
      subject: "${trigger.data.no}"
      data: {no: "${trigger.data.no}"}
"""
)
# Started by the event: its input is the envelope.
BILLING = (
    HEAD % "billing"
    + """\
  triggers:
    - id: placed
      type: workflow/event@1
      config: {workflow: orders, type: order.placed}
  steps:
    - {id: keep, type: set@1, values: {n: 1}}
"""
)
# Woken by the event: the step output holds the envelope.
DUNNING = (
    HEAD % "dunning"
    + """\
  triggers:
    - {id: start, type: manual@1}
    - id: placed
      type: workflow/event@1
      config: {workflow: orders}
      signal: {name: placed, correlation: "${trigger.data.no}"}
  steps:
    - id: hold
      type: wait_signal@1
      signal: placed
      correlation: A-9
      timeout: 1h
"""
)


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


# -- the dump ---------------------------------------------------------------------------------


async def _tables(con: asyncpg.Connection | asyncpg.Pool) -> list[tuple[str, str]]:
    rows = await con.fetch(
        "SELECT table_schema, table_name FROM information_schema.tables"
        " WHERE table_type = 'BASE TABLE' AND NOT (table_schema = ANY($1::text[]))"
        " ORDER BY 1, 2",
        list(SYSTEM),
    )
    return [(r["table_schema"], r["table_name"]) for r in rows]


def _quoted(schema: str, table: str) -> str:
    return '"' + schema.replace('"', '""') + '"."' + table.replace('"', '""') + '"'


async def found_in_dump(pool: asyncpg.Pool, marker: str) -> list[str]:
    """Every table whose rows name ``marker``, as text or as bytes (bytea
    is dumped as hex)."""
    hexed = marker.encode("utf-8").hex()
    hits = []
    for schema, table in await _tables(pool):
        rows = await pool.fetch(f"SELECT t::text AS r FROM {_quoted(schema, table)} t")  # noqa: S608
        text = "\n".join(str(r["r"]) for r in rows)
        if marker in text or hexed in text:
            hits.append(f"{schema}.{table}")
    return hits


def found_in_files(root: Path, marker: str) -> list[str]:
    return [str(p) for p in root.rglob("*") if p.is_file() and marker.encode() in p.read_bytes()]


# -- the backup -------------------------------------------------------------------------------


async def take_backup(pool: asyncpg.Pool) -> None:
    """A copy of every table, as the backup of the core holds it."""
    async with pool.acquire() as con, con.transaction():
        await con.execute(f'DROP SCHEMA IF EXISTS "{BACKUP}" CASCADE; CREATE SCHEMA "{BACKUP}"')
        for schema, table in await _tables(con):
            await con.execute(
                f'CREATE TABLE "{BACKUP}"."{schema}__{table}" AS'  # noqa: S608 - catalog names
                f" TABLE {_quoted(schema, table)}"
            )


async def restore_backup(pool: asyncpg.Pool) -> None:
    """Every table as it was at the backup; no trigger and no foreign key
    fires, as in a restore of a dump."""
    async with pool.acquire() as con, con.transaction():
        await con.execute("SET LOCAL session_replication_role = replica")
        for schema, table in await _tables(con):
            columns = [
                r["column_name"]
                for r in await con.fetch(
                    "SELECT column_name FROM information_schema.columns"
                    " WHERE table_schema = $1 AND table_name = $2 AND is_generated = 'NEVER'"
                    " ORDER BY ordinal_position",
                    schema,
                    table,
                )
            ]
            names = ", ".join('"' + c.replace('"', '""') + '"' for c in columns)
            await con.execute(f"DELETE FROM {_quoted(schema, table)}")  # noqa: S608
            await con.execute(
                f"INSERT INTO {_quoted(schema, table)} ({names}) OVERRIDING SYSTEM VALUE"  # noqa: S608
                f' SELECT {names} FROM "{BACKUP}"."{schema}__{table}"'
            )
    await pool.execute(f'DROP SCHEMA "{BACKUP}" CASCADE')


# -- the runs ---------------------------------------------------------------------------------


async def _emit(r: ApiRig) -> None:
    """The step ``say`` of a run of ``orders``: one event to each subscriber,
    with the marker in its data."""
    control = r.api.control
    assert isinstance(control, LocalControl)
    active = await control.deployments.active("orders")
    assert active is not None
    workflow = await control.interpreter.workflow(active["deployment_digest"])
    call = Call(
        run_id=7,
        step_id="say",
        type="emit@1",
        # The data the person entered, as the emitting run sends it on.
        config={
            "event_type": "order.placed",
            "subject": "A-9",
            "data": {"no": "A-9", "mail": MARKER},
        },
        idempotency_key="7:say:0",
        attempt=1,
        data_class="internal",
        run_as={},
    )
    events = WorkflowEvents(r.env.pool, PgIngress(r.env.pool, b"k" * 32))
    result = await events.execute(call, workflow, position=0)
    assert result.outcome is Outcome.OK, result.output


async def _consume(r: ApiRig) -> int:
    control = r.api.control
    assert isinstance(control, LocalControl)
    interp = control.interpreter
    consumer = Consumer(
        r.env.pool,
        r.env.layer,
        admit=trigger_filter(interp),
        signal=trigger_signal(interp),
        identify=interp.subscription_identity,
    )
    return await consumer.run_once()


async def _finish(r: ApiRig, run_id: int) -> None:
    for _ in range(5):
        if (await r.env.layer.run(run_id)).finished:
            return
        for claim in await r.env.layer.claim("w1", 5):
            await r.env.layer.mark(claim)
            await r.env.layer.report(claim, Outcome.OK, {"to": MARKER})
    assert (await r.env.layer.run(run_id)).finished


async def _runs(r: ApiRig) -> tuple[int, int, int, int]:
    """``billing`` started by the event and ``dunning`` woken by it, both
    ended; returns their ids and the sequence numbers of the two events."""
    await workflow_events.install(r.registry)
    for text in (ORDERS, BILLING, DUNNING):
        await r.apply(text)
    dunning = await r.start("dunning")
    assert await r.env.layer.claim("w1", 5) == []  # planned to its wait
    await _emit(r)
    assert await _consume(r) == 2  # noqa: PLR2004
    rows = await r.env.pool.fetch(
        "SELECT e.seq, e.run_id, s.workflow FROM flow_providers.events e"
        " JOIN flow_providers.subscriptions s ON s.id = e.subscription ORDER BY s.workflow"
    )
    (billed, dunned) = rows
    assert (billed["workflow"], dunned["workflow"]) == ("billing", "dunning")
    billing = int(billed["run_id"])
    assert dunned["run_id"] is None  # it woke a run, it started none
    # The step of billing puts the marker into the store (artifact.put@1).
    put = await RunArtifacts(r.env.pool, r.env.layer).execute(
        Call(
            run_id=billing,
            step_id="keep",
            type="artifact.put@1",
            config={"content": f"invoice for {MARKER}"},
            idempotency_key=f"{billing}:keep:0",
            attempt=1,
            data_class="internal",
            run_as={},
        ),
        origin_run=None,
        trigger=None,
    )
    assert put.outcome is Outcome.OK
    await _finish(r, billing)
    await _finish(r, dunning)
    return billing, dunning, int(billed["seq"]), int(dunned["seq"])


async def _erase_by_request(r: ApiRig, *run_ids: int) -> None:
    answer = await r.http.post(
        PREFIX + "/data-subjects/requests",
        json={"kind": "erasure", "run_ids": list(run_ids), "reference": "DSAR-78"},
        headers=auth("flow-reviewer", key=str(uuid.uuid4()), sub="dpo"),
    )
    assert answer.status_code == 201, answer.text


# -- tests ------------------------------------------------------------------------------------


def test_an_erased_run_leaves_no_marker_in_the_database_or_the_file_store(
    dsn: str,  # noqa: F811
) -> None:
    async def body() -> None:
        async with api_rig(dsn) as r:
            configure(r)
            billing, dunning, billed, dunned = await _runs(r)
            assert await found_in_dump(r.env.pool, MARKER)  # the marker is there

            await _erase_by_request(r, billing, dunning)

            assert await found_in_dump(r.env.pool, MARKER) == []
            # Both envelopes are tombstones; the signal event is released too.
            for seq in (billed, dunned):
                row = await r.env.pool.fetchrow(
                    "SELECT envelope, released_at FROM flow_providers.events WHERE seq = $1",
                    seq,
                )
                assert artifact_holds.erased(row["envelope"])
                assert row["released_at"] is not None

    run(body())


def test_a_signal_event_holds_its_payload_until_every_woken_run_is_erased(
    dsn: str,  # noqa: F811
) -> None:
    async def body() -> None:
        async with api_rig(dsn) as r:
            configure(r)
            billing, dunning, _billed, dunned = await _runs(r)
            assert await r.env.pool.fetchval(
                "SELECT array_agg(run_id) FROM flow_providers.signals WHERE seq = $1", dunned
            ) == [dunning]
            await _erase_by_request(r, billing)
            envelope = await r.env.pool.fetchval(
                "SELECT envelope FROM flow_providers.events WHERE seq = $1", dunned
            )
            # The woken run keeps its payload, so does the event that woke it.
            assert not artifact_holds.erased(envelope)
            await _erase_by_request(r, dunning)
            envelope = await r.env.pool.fetchval(
                "SELECT envelope FROM flow_providers.events WHERE seq = $1", dunned
            )
            assert artifact_holds.erased(envelope)

    run(body())


def test_leftovers_of_erasures_before_the_update_are_purged_once(
    dsn: str,  # noqa: F811
) -> None:
    async def body() -> None:
        async with api_rig(dsn) as r:
            configure(r)
            billing, dunning, _billed, _dunned = await _runs(r)
            # Erased the way it was done before ADR 0097: the engine only.
            for run_id in (billing, dunning):
                await erasure.erase_side_tables(r.env.pool, run_id)
                assert await r.env.layer.erase_run(run_id, actor="t", reason="art17")
            assert await found_in_dump(r.env.pool, MARKER) != []

            purge = RunPurge(r.env.pool, r.env.layer)
            await purge.sweep()

            assert await found_in_dump(r.env.pool, MARKER) == []
            chain = [
                json.loads(x["body"])
                for x in await r.env.pool.fetch("SELECT body FROM flow_gov.chain ORDER BY seq")
            ]
            (entry,) = [e for e in chain if e["action"] == "run.retention"]
            assert entry["detail"]["leftover_events"] == 2  # noqa: PLR2004
            assert entry["detail"]["artifacts"] == 1
            assert MARKER not in json.dumps(entry)
            # Once: the next sweep finds nothing to do and writes nothing.
            assert (
                await r.env.pool.fetchval(
                    "SELECT count(*) FROM flow_api.erasure_tasks WHERE name = 'leftovers'"
                )
                == 1
            )
            assert await purge.sweep() == (0, 0)
            after = await r.env.pool.fetchval(
                "SELECT count(*) FROM flow_gov.chain WHERE body::jsonb ->> 'action'"
                " = 'run.retention'"
            )
            assert after == 1

    run(body())


def test_an_erasure_survives_a_restore_before_the_first_request(
    dsn: str,  # noqa: F811
    journal: dict[str, str],
    tmp_path: Path,
) -> None:
    async def body() -> None:
        async with api_rig(dsn) as r:
            configure(r)
            billing, dunning, billed, dunned = await _runs(r)
            # dunning reaches the end of its retention after the backup.
            await backdate_end(r.env, dunning, "8 days")
            await take_backup(r.env.pool)

            # After the backup: a data-subject request erases billing
            # (journaled), the retention purge erases dunning.
            await _erase_by_request(r, billing)
            purge = RunPurge(r.env.pool, r.env.layer)
            assert (await purge.sweep())[0] == 1
            assert await found_in_dump(r.env.pool, MARKER) == []

            await restore_backup(r.env.pool)
            # The restore brought the marker back: run data, envelopes, file.
            assert set(await found_in_dump(r.env.pool, MARKER)) >= {
                "flow_providers.events",
                "flow_providers.artifacts",
            }
            for run_id in (billing, dunning):
                assert MARKER in repr(await r.env.layer.run(run_id))

            # The module action of the restore, before any service starts.
            recorder = erasure_journal.from_env(journal)
            assert recorder is not None
            key = ErasureKey.from_file(Path(journal[erasure_journal.KEY_ENV]))
            done = await stack_restore.erasure_replay(
                r.env.pool, r.env.layer, recorder, key, ReplayTrigger.RESTORE, purge=purge
            )
            assert (done.applied, done.retention_erased) == (1, 1)

            # The first request served after the restore.
            admin = auth("flow-admin", sub="adm")
            for path in (f"/runs/{billing}", f"/runs/{dunning}"):
                answer = await r.http.get(PREFIX + path, headers=admin)
                assert answer.status_code == 200, answer.text  # noqa: PLR2004
                assert MARKER not in answer.text
            for seq in (billed, dunned):
                answer = await r.http.get(f"{PREFIX}/events/{seq}", headers=admin)
                assert answer.status_code == 200, answer.text  # noqa: PLR2004
                assert MARKER not in answer.text
            assert await found_in_dump(r.env.pool, MARKER) == []

            # PLT-66-A3: the journal lies outside the restored data set and
            # holds no content: id, kind, object, time and reason code only.
            assert found_in_files(tmp_path, MARKER) == []
            text = (tmp_path / "target" / "papaia-flow.jsonl").read_text(encoding="utf-8")
            (line,) = [json.loads(x) for x in text.splitlines()]
            assert set(line) == LINE_FIELDS
            assert (line["kind"], line["object_ref"], line["reason"]) == (
                "erase",
                f"run:{billing}",
                "art17",
            )
            dt.datetime.fromisoformat(line["at"].replace("Z", "+00:00"))
            entry = [
                json.loads(x["body"])
                for x in await r.env.pool.fetch("SELECT body FROM flow_gov.chain ORDER BY seq")
                if json.loads(x["body"])["action"] == "restore.erasure_replayed"
            ][-1]
            assert entry["detail"]["retention_erased"] == 1

    run(body())


def test_parked_journal_lines_carry_no_person(dsn: str) -> None:  # noqa: F811
    """A parked line of a revocation names the delegation, not the person;
    the person's HMAC is computed when the line is written (PLT-66-A3)."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            columns = {
                row["column_name"]
                for row in await r.env.pool.fetch(
                    "SELECT column_name FROM information_schema.columns"
                    " WHERE table_schema = 'flow_api' AND table_name = 'erasure_parked'"
                )
            }
            assert columns == {"id", "kind", "object_ref", "reason", "parked_at"}

    run(body())
