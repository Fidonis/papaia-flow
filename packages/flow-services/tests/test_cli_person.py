"""``flow person export`` and ``flow person erase``: the officer gives out and
erases what Flow holds about a person, and reads what is left (ADR 0087).
The database tests need ``FLOW_TEST_DSN``."""

from __future__ import annotations

import asyncio
import dataclasses
import datetime as dt
import io
import json
import string
import uuid
from pathlib import Path
from typing import Any

import pytest
from api_support import ALL, HELLO, ApiRig, api_rig, auth
from contract_support import KEY, ContractEnv, event
from engine_support import dsn, run  # noqa: F401 - fixture
from test_cli import bridge
from test_notifications import person
from test_subject_requests import ADA, DPO, MAIL, QUICK, _evidence, _finished, _start, configure

from papaia_flow_access.model import FolderRole, SubjectKind
from papaia_flow_contract.consumer import Consumer
from papaia_flow_contract.ingress import PgIngress
from papaia_flow_contract.registry import Binding
from papaia_flow_contract.spec import manifest_digest
from papaia_flow_engine.retry import Outcome
from papaia_flow_engine.run_identity import RunIdentity, for_run
from papaia_flow_interpreter.planner import BATCH_SOURCE
from papaia_flow_services import cli, cli_person, subject_rights
from papaia_flow_services.check_identity import CHECK_GROUP
from papaia_flow_services.directory import (
    FORGET_HOLD,
    Directory,
    NobodyListedError,
    Person,
    listing_failure,
)
from papaia_flow_services.failure_handler import FAILURE_SOURCE, SUBFLOW_SOURCE
from papaia_flow_services.recovery import retry_start

REF = ("--reference", "DSAR-7")


async def flow(r: ApiRig, *argv: str, sub: str = DPO) -> tuple[int, str, str]:
    http = bridge(r, "flow-member", sub=sub)
    out, err = io.StringIO(), io.StringIO()

    def call() -> int:
        return cli.main(argv, out=out, err=err, http=http)

    return await asyncio.to_thread(call), out.getvalue(), err.getvalue()


async def _everything(r: ApiRig) -> dict[str, int]:
    """One of each for Ada: runs of hers and of another, a draft, rights."""
    configure(r)
    pool = r.env.pool
    await r.apply(QUICK)
    await r.apply(HELLO)
    await person(pool, ADA, mail_to=MAIL, groups=(ALL, "/meter"), roles=("flow-user",))
    await person(pool, "P-other", groups=(ALL,))
    await pool.execute(
        "UPDATE flow_directory.persons SET user_name = 'ada', display_name = 'Ada Muster'"
        " WHERE person_id = $1",
        ADA,
    )
    mine = await _finished(r, {"note": "x"})
    about = await _finished(r, {"customer": {"mail": MAIL}})
    waiting = await _start(r, "hello", {})
    await pool.execute(
        "INSERT INTO flow_api.draft_scratch (workflow, person, definition) VALUES"
        " ('meter', $1, 'draft of Ada'), ('meter', 'P-other', 'draft of another')",
        ADA,
    )
    await pool.execute(
        "INSERT INTO flow_api.workflow_requests (title, requested_by) VALUES"
        " ('request of Ada', $1), ('request of another', 'P-other')",
        ADA,
    )
    folder = "/meter"
    await pool.execute(
        "INSERT INTO flow_access.folders (path, parent, created_by) VALUES ($1, '/', 'rig')", folder
    )
    await r.api.access.bind(SubjectKind.PERSON, ADA, folder, FolderRole.OWNER, "dev", "rig")
    for table, columns, values in (
        ("shares", "folder, kind, subject, level", "'/meter', 'person', $1, 'run'"),
        ("use_rights", "connection, kind, subject", "'meter', 'person', $1"),
        (
            "service_account_rights",
            'account, "right", kind, subject',
            "'svc-flow-a', 'use', 'person', $1",
        ),
    ):
        await pool.execute(
            f"INSERT INTO flow_access.{table} ({columns}, environment, created_by)"  # noqa: S608
            f" VALUES ({values}, 'dev', 'rig')",
            ADA,
        )
    await _evidence(r, ADA)
    return {"mine": mine, "about": about, "waiting": waiting}


async def _subflow(r: ApiRig, parent: int, child: int) -> None:
    await r.env.pool.execute(
        "INSERT INTO flow_api.subflows (parent_run, step, child_run, deployment_digest)"
        " VALUES ($1, 'sub', $2, $3)",
        parent,
        child,
        "sha256:" + "a" * 64,
    )


def test_the_export_is_complete_and_in_a_file_of_its_owner(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cli_person, "EXPORT_AT_ONCE", 1)  # one run per page

    async def body() -> None:
        async with api_rig(dsn) as r:
            runs = await _everything(r)
            target = tmp_path / "ada.json"
            args = ("person", "export", ADA, *REF, "--identifier", MAIL, "--out", str(target))
            status, out, err = await flow(r, *args)
            assert (status, json.loads(out)["runs"]) == (cli.OK, 3), err
            assert target.stat().st_mode & 0o777 == 0o600
            data = json.loads(target.read_text())
            assert {x["run_id"] for x in data["runs"]} == set(runs.values())
            assert data["truncated"] == []
            for part in ("shares", "use_rights", "service_account_rights", "drafts", "directory"):
                assert len(data[part]) == 1, part
            assert data["drafts"][0]["definition"] == "draft of Ada"
            (entry,) = data["directory"]
            assert (entry["display_name"], entry["groups"]) == ("Ada Muster", [ALL, "/meter"])
            assert "draft of another" not in target.read_text()
            assert [x["title"] for x in data["workflow_requests"]] == ["request of Ada"]
            assert "request of another" not in target.read_text()
            # Never over a file that is there, and nothing of it is lost.
            again = await flow(r, *args)
            assert again[0] == cli.USAGE
            assert json.loads(target.read_text()) == data
            # To standard output: the data alone there, the words beside it.
            status, out, err = await flow(r, *args[:-1], "-")
            assert (status, json.loads(out)["runs"][0]["run_id"]) == (
                cli.OK,
                max(runs.values()),
            )
            assert "Not in it" in err or "Nicht darin" in err

    run(body())


def test_a_long_part_is_named_and_never_cut_silently(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(subject_rights, "EXPORT_MAX", 1)

    async def body() -> None:
        async with api_rig(dsn) as r:
            await _everything(r)
            await _evidence(r, ADA)
            target = tmp_path / "ada.json"
            words = ("--output", "text", "--lang", "de")
            status, out, _ = await flow(
                r, *words, "person", "export", ADA, *REF, "--out", str(target)
            )
            assert status == cli_person.LEFT
            data = json.loads(target.read_text())
            assert "approval_evidence" in data["truncated"]
            assert len(data["approval_evidence"]) == 1
            assert "länger als die Auskunft fasst" in out and "approval_evidence" in out

    run(body())


def test_erase_asks_for_the_person_erases_and_says_what_is_left(
    dsn: str,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cli_person, "ERASE_AT_ONCE", 1)

    async def body() -> None:  # noqa: PLR0915 - one erasure, looked at from every side
        async with api_rig(dsn) as r:
            runs = await _everything(r)
            pool = r.env.pool
            # One more that has not ended.
            about = await _start(r, "hello", {"to": ADA})
            erase = ("person", "erase", ADA, *REF)
            before = await pool.fetchval("SELECT count(*) FROM flow_api.draft_scratch")
            for wrong in ((), ("--confirm", "Ada"), ("--confirm", "P-other"), ("--confirm", "")):
                status, _, err = await flow(r, *erase, *wrong)
                assert status == cli.USAGE, wrong
                assert "Nothing erased" in err or "Nichts gelöscht" in err
            assert await pool.fetchval("SELECT count(*) FROM flow_api.draft_scratch") == before
            assert (await r.env.layer.run(runs["mine"])).input is not None
            status, _, err = await flow(r, *erase, "--confirm", "ada", sub="adm")
            assert (status, "FLOW-SUBJECT-DPO-ONLY" in err) == (cli.FINDINGS, True)

            status, out, err = await flow(r, *erase, "--confirm", "ada")
            done = json.loads(out)
            assert status == cli_person.LEFT, err
            assert sorted(done["erased_runs"]) == sorted([runs["mine"], runs["about"]])
            items = {i["id"]: i for i in done["left"]}
            assert [i["id"] for i in done["left"] if i["todo"]] == [
                "runs_not_ended",
                "account_active",
                "sole_owner",
            ]
            assert items["runs_not_ended"]["runs"] == sorted([runs["waiting"], about])
            assert items["sole_owner"]["folders"] == [{"folder": "/meter", "environment": "dev"}]
            assert {"rights", "records", "request", "files", "backups"} <= set(items)
            for run_id in (runs["mine"], runs["about"]):
                assert (await r.env.layer.run(run_id)).input is None
            left = await pool.fetch("SELECT person FROM flow_api.draft_scratch")
            assert [x["person"] for x in left] == ["P-other"]
            asked = await pool.fetch("SELECT requested_by FROM flow_api.workflow_requests")
            assert [x["requested_by"] for x in asked] == ["P-other"]
            row = await pool.fetchrow(
                "SELECT * FROM flow_directory.persons WHERE person_id = $1", ADA
            )
            assert (row["user_name"], row["display_name"]) == (ADA, None)
            # Still active: the groups decide what the token may do until the lock.
            assert row["roles"] == ["flow-user"]
            addresses = "SELECT count(*) FROM flow_api.notification_addresses WHERE person_id = $1"
            assert await pool.fetchval(addresses, ADA) == 0

            # Locked, the run cancelled, another owner: nothing is left to do.
            for run_id in (runs["waiting"], about):
                await r.env.layer.cancel(run_id)
            await r.api.access.bind(
                SubjectKind.PERSON, "P-other", "/meter", FolderRole.OWNER, "dev", "rig"
            )
            await pool.execute(
                "UPDATE flow_directory.persons SET active = false WHERE person_id = $1", ADA
            )
            status, out, err = await flow(
                r, "--output", "text", "--lang", "de", *erase, "--confirm", ADA
            )
            assert status == cli.OK, out + err
            assert "Inhalt von Läufen: 2" in out
            # The question came after everything it is about.
            assert f"Nummer {about}, {runs['waiting']}" in out
            assert "Dazu gehören ihre Teil- und Unterläufe." in out
            assert "Das ist noch zu tun" not in out
            assert "Das bleibt und warum" in out and "Sicherungen" in out
            members = "SELECT count(*) FROM flow_directory.memberships WHERE person_id = $1"
            assert await pool.fetchval(members, ADA) == 0

    run(body())


def test_a_run_of_another_is_erased_only_when_it_is_named(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            configure(r)
            await r.apply(QUICK)
            await person(r.env.pool, "P-ben", groups=(ALL,))
            other = await _finished(r, {"to": "ben@example.org"})
            await r.env.pool.execute(
                "UPDATE flow_directory.persons SET active = false WHERE person_id = 'P-ben'"
            )
            erase = ("person", "erase", "P-ben", *REF, "--identifier", "ben@example.org")
            status, out, _ = await flow(r, *erase, "--confirm", "P-ben")
            done = json.loads(out)
            assert (status, done["erased_runs"]) == (cli_person.LEFT, [])
            assert [i["runs"] for i in done["left"] if i["id"] == "runs_of_others"] == [[other]]
            assert (await r.env.layer.run(other)).input is not None
            # A run that does not name the person is refused before any change.
            stranger = await _finished(r, {"to": "somebody"})
            words = ("--output", "text", "--lang", "de")
            status, out, err = await flow(
                r, *words, *erase, "--run", str(other), "--run", str(stranger), "--confirm", "P-ben"
            )
            assert (status, str(stranger) in err) == (cli.USAGE, True)
            for run_id in (other, stranger):
                assert (await r.env.layer.run(run_id)).input is not None
            status, out, _ = await flow(r, *erase, "--run", str(other), "--confirm", "P-ben")
            assert (status, json.loads(out)["erased_runs"]) == (cli.OK, [other])
            assert json.loads(out)["erased_state_entries"] == []

    run(body())


def test_a_run_whose_subflow_run_is_gone_is_erased_all_the_same(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            configure(r)
            await r.apply(QUICK)
            mine = await _finished(r, {"n": 1})
            named = await _finished(r, {"to": "ben@example.org"})
            await person(r.env.pool, "P-ben", groups=(ALL,))
            await r.env.pool.execute(
                "UPDATE flow_directory.persons SET active = false WHERE person_id = 'P-ben'"
            )
            for parent in (mine, named):
                await _subflow(r, parent, 10_000 + parent)  # its retention came first
            args = ("--identifier", "ben@example.org", "--run", str(named), "--confirm", "P-ben")
            status, out, err = await flow(r, "person", "erase", "P-ben", *REF, *args)
            assert (status, json.loads(out)["erased_runs"]) == (cli.OK, [named]), err
            assert (await r.env.layer.run(named)).input is None
            _, out, err = await flow(r, "person", "erase", ADA, *REF, "--confirm", ADA)
            assert json.loads(out)["erased_runs"] == [mine], err
            assert (await r.env.layer.run(mine)).input is None
            assert not [i for i in json.loads(out)["left"] if "runs" in i]

    run(body())


def test_what_is_found_again_is_left_and_never_called_not_ended() -> None:
    found: dict[str, Any] = {
        "person": {"id": "P-1", "account": "locked"},
        "held": dict.fromkeys(cli_person._HELD, 0),
        "periods": {"run_days": 7, "failed_run_days": 30, "request_years": 3},
        "sole_owner_of": [],
        "state_entries": [],
        "state_entries_cut": False,
        "runs": [
            {"run_id": 1, "started": True, "finished": True, "by_itself": False},
            {"run_id": 2, "started": True, "finished": False, "by_itself": False},
            {"run_id": 3, "started": False, "finished": True, "by_itself": False},
            {"run_id": 4, "started": False, "finished": False, "by_itself": False},
            {"run_id": 5, "started": True, "finished": True, "by_itself": True},
            {"run_id": 6, "started": False, "finished": True, "by_itself": True},
        ],
    }
    items = cli_person.left(found, [4], held_before=True)
    assert {i["id"]: i["runs"] for i in items if "runs" in i} == {
        "runs_not_ended": [2, 4],
        "runs_still_there": [1],
        "runs_by_event": [5],
        "runs_of_others": [3, 6],
    }


async def _by_event(
    r: ApiRig, ident: str, owner: str = ADA, more: dict[str, Any] | None = None
) -> int:
    """A run the consumer starts for an event, as the owner of the workflow
    (ADR 0214): the way of a shared mailbox. Without an owner
    it runs as the service account."""
    pool, sub = r.env.pool, f"quick.{ident}"
    row = await pool.fetchrow(
        "SELECT deployment_digest AS digest, folder FROM flow_api.deployments"
        " WHERE workflow = 'quick' ORDER BY id DESC LIMIT 1"
    )
    await r.registry.bind(
        Binding(
            id=sub,
            provider="demo",
            trigger="tick",
            workflow="quick",
            folder=row["folder"],
            deployment_digest=row["digest"],
            config={},
            source=f"urn:demo:{sub}",
        )
    )

    async def identify(_sub: str, _digest: str) -> RunIdentity:
        if owner:
            return for_run("event", "owner", owner=owner)
        return for_run("event", "service", service_account="svc-flow-events")

    async def ready(_person: str, _workflow: str) -> bool:
        return True

    digest = manifest_digest((await r.registry.target("demo")).manifest)
    contract = ContractEnv(r.env, PgIngress(pool, KEY), r.registry, digest)
    inst = await contract.instance()
    await contract.ingress.subscriptions(inst)
    await r.registry.assign_leases()
    subs = {s.id: s for s in (await contract.ingress.subscriptions(inst)).subscriptions}
    sent = event(ident, source=f"urn:demo:{sub}", data={"text": "sent by somebody else"})
    sent |= more or {}
    await contract.ingress.deliver(inst, sub, subs[sub].epoch, [sent], None)
    await Consumer(pool, r.env.layer, identify=identify, owner_ready=ready).run_once()
    run_id = max(x.run_id for x in await r.env.layer.runs())
    for _ in range(5):
        for claim in await r.env.layer.claim("w1", 1):
            await r.env.layer.mark(claim)
            await r.env.layer.report(claim, Outcome.OK, {})
    view = await r.env.layer.run(run_id)
    assert (view.finished, view.started_by) == (True, owner)
    return run_id


def test_runs_an_event_started_are_apart_and_go_only_when_they_are_named(
    dsn: str,  # noqa: F811
    tmp_path: Path,
) -> None:
    async def body() -> None:
        async with api_rig(dsn) as r:
            configure(r)
            await r.apply(QUICK)
            mine = await _finished(r, {"n": 1})
            first, second, third = [await _by_event(r, f"m-{n}") for n in range(3)]
            words = ("--output", "text", "--lang", "de")

            async def kept() -> list[int]:
                runs = (mine, first, second, third)
                return [n for n in runs if (await r.env.layer.run(n)).input is not None]

            # The export keeps them apart and says why.
            target = tmp_path / "ada.json"
            args = ("person", "export", ADA, *REF, "--out")
            status, out, _ = await flow(r, *words, *args, str(target))
            data = json.loads(target.read_text())
            assert (status, [x["run_id"] for x in data["runs"]]) == (cli.OK, [mine])
            assert [x["run_id"] for x in data["event_runs"]] == [third, second, first]
            assert f"(3): Nummer {third}, {second}, {first}" in out
            assert "Daten anderer Menschen" in out
            _, out, _ = await flow(r, *args, str(tmp_path / "again.json"))
            assert json.loads(out)["event_runs"] == [third, second, first]

            # Not along with the person's own runs, and said before the question.
            erase = ("person", "erase", ADA, *REF, "--confirm", ADA)
            status, out, err = await flow(r, *words, *erase)
            assert status == cli_person.LEFT, err
            assert await kept() == [first, second, third]
            stays, goes = out.index("Nicht gelöscht werden"), out.index("Das wird gelöscht:")
            assert stays < goes < out.index(f"Nummer {mine}\n") < out.index("rückgängig")
            assert f"(3): {third}, {second}, {first}." in out
            assert "--event-runs" in out and "30 Tage" in out

            # One by its number: an event started it, and the question says so.
            status, out, _ = await flow(r, *words, *erase, "--run", str(second))
            assert (status, await kept()) == (cli_person.LEFT, [first, third])
            assert f"gestartet hat (1): Nummer {second}" in out

            # All of them with the switch.
            status, out, _ = await flow(r, *words, *erase, "--event-runs")
            assert (status, await kept()) == (cli.OK, [])
            assert f"gestartet hat (2): Nummer {third}, {first}" in out
            assert "Achtung: Darin können Nachrichten und Daten anderer Menschen stehen." in out
            assert "Nicht gelöscht werden" not in out

    run(body())


def test_a_repetition_and_the_runs_below_such_a_run_stay_with_it(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            configure(r)
            await r.apply(QUICK)
            # Nobody's run, and Ada repeats it: it is still somebody else's message.
            parent = await _by_event(r, "m-1", owner="")
            start = retry_start(await r.env.layer.run(parent), ADA)
            again = await r.env.layer.start(start)
            assert start.identity is not None and start.identity.trigger == "manual"

            async def below(source: str, run_id: Any) -> int:
                """A run Flow built the input of, repeated by Ada's hand."""
                made = {"source": source, "data": {}, "parent": {"run_id": run_id}}
                return await r.env.layer.start(dataclasses.replace(start, input=made))

            part = await below(BATCH_SOURCE, again)
            nested = await below(SUBFLOW_SOURCE, part)
            direct = await below(SUBFLOW_SOURCE, parent)
            failure = await r.env.layer.start(
                dataclasses.replace(start, input={"source": FAILURE_SOURCE, "data": {}})
            )
            # What a person sends lies in ``data`` and decides nothing.
            sent = {"source": BATCH_SOURCE, "parent": {"run_id": parent}}
            mine = await _finished(r, sent)
            hers = await below(BATCH_SOURCE, mine)
            gone = await below(BATCH_SOURCE, 1_000_000)
            odd = [await below(BATCH_SOURCE, n) for n in (1e30, -1, "x", None)]

            async def found() -> dict[int, bool]:
                runs = await r.env.layer.find_runs(started_by=ADA)
                return {x.run_id: x.by_itself for x in runs}

            yes = (again, part, nested, direct, failure, gone, *odd)
            assert await found() == {**dict.fromkeys(yes, True), mine: False, hers: False}
            # A parent without its input: started or repeated by hand, nobody knows.
            for n in (mine, again):
                await r.env.layer.erase_run(n, actor="t", reason="t")
            assert await found() == dict.fromkeys((*yes[1:], hers), True)

    run(body())


def test_fields_an_event_brings_along_are_not_followed(dsn: str) -> None:  # noqa: F811
    """Only an input Flow built names a parent; an event is found as an event."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            configure(r)
            await r.apply(QUICK)
            first = await _by_event(r, "m-0")
            runs = [first]
            for n, parent in enumerate((first + 1, first + 3, first + 2, 1e30, "1e30"), start=1):
                more = {"type": "batch", "parent": {"run_id": parent}}
                runs.append(await _by_event(r, f"m-{n}", more=more))
            assert runs == list(range(first, first + 6))
            inputs = [(await r.env.layer.run(n)).input for n in runs[1:]]
            assert inputs[0]["type"] == "batch"
            assert inputs[0]["parent"] == {"run_id": runs[1]}

            async with asyncio.timeout(10):
                found = await r.env.layer.find_runs(started_by=ADA)
            assert {x.run_id: x.by_itself for x in found} == dict.fromkeys(runs, True)
            erase = ("person", "erase", ADA, *REF, "--confirm", ADA)
            status, out, err = await flow(r, *erase, "--event-runs")
            assert status in {cli.OK, cli_person.LEFT}, err
            assert sorted(json.loads(out)["erased_runs"]) == runs

    run(body())


def test_values_kept_between_runs_go_by_key_and_others_are_named(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            configure(r)
            for key, value in ((MAIL, {"n": 1}), ("list", {"who": [MAIL, "x"]}), ("z", {"n": 2})):
                await r.env.pool.execute(
                    "INSERT INTO flow_api.state_entries (workflow, key, value, size, last_key,"
                    " last_run) VALUES ('meter', $1, $2, 10, 'k', 1)",
                    key,
                    value,
                )

            async def keys() -> list[str]:
                rows = await r.env.pool.fetch("SELECT key FROM flow_api.state_entries ORDER BY key")
                return [x["key"] for x in rows]

            erase = ("person", "erase", "P-ben", *REF, "--identifier", MAIL, "--confirm", "P-ben")
            status, out, _ = await flow(r, *erase)
            assert status == cli_person.LEFT
            (named,) = [i for i in json.loads(out)["left"] if i["todo"]]
            assert named["entries"] == [{"workflow": "meter", "key": "list"}]
            assert await keys() == ["list", "z"]
            # One that does not name the person: nothing at all is erased.
            status, _, err = await flow(r, *erase, "--state", "meter", "z")
            assert (status, "meter/z" in err, await keys()) == (cli.USAGE, True, ["list", "z"])
            status, out, err = await flow(r, *erase, "--state", "meter", "list")
            assert status == cli.OK, err
            gone = json.loads(out)["erased_state_entries"]
            assert gone == [{"workflow": "meter", "key": "list"}]
            assert await keys() == ["z"]

    run(body())


def test_an_id_nobody_has_is_said_and_changes_nothing(
    dsn: str,  # noqa: F811
    tmp_path: Path,
) -> None:
    async def body() -> None:
        async with api_rig(dsn) as r:
            configure(r)
            await r.apply(QUICK)
            await person(r.env.pool, "P-ben", groups=(ALL,))
            await r.env.pool.execute("UPDATE flow_directory.persons SET user_name = 'ben'")
            about = await _finished(r, {"to": MAIL})
            words = ("--output", "text", "--lang", "de")
            erase = (*words, "person", "erase", "Ben", *REF, "--confirm", "Ben")
            status, out, _ = await flow(r, *erase)
            assert status == cli.FINDINGS
            # The id of that user name is offered and not acted on.
            assert "Unter dieser Kennung hat papaia Flow nichts" in out and "P-ben" in out
            assert "Gelöscht" not in out
            # Found by another value only: still nothing under the id.
            status, out, _ = await flow(r, *erase, "--identifier", MAIL)
            assert status == cli.FINDINGS
            assert "Läufe anderer" in out and str(about) in out and "Gelöscht" not in out
            kinds = await r.env.pool.fetch("SELECT DISTINCT kind FROM flow_api.subject_requests")
            assert [k["kind"] for k in kinds] == ["access"]
            # A customer without an account: named runs go, nothing else is claimed.
            args = (*erase, "--identifier", MAIL, "--run", str(about))
            status, out, err = await flow(r, *args)
            assert status == cli.OK, out + err
            assert out.index("hat papaia Flow nichts") < out.index("nicht rückgängig")
            assert f"weil Sie sie genannt haben: Nummer {about}" in out
            assert "Unter der Kennung selbst war nichts" in out
            assert "die Daten der Person" not in out
            assert "Gelöscht werden nur der Inhalt der genannten Läufe" in out
            assert "Prüfkette" not in out and "Diese Anfrage" in out

            target = tmp_path / "none.json"
            status, out, _ = await flow(
                r, *words, "person", "export", "ben", *REF, "--out", str(target)
            )
            assert (status, "P-ben" in out) == (cli.FINDINGS, True)
            for bad in ("", "  "):
                status, _, _ = await flow(r, "person", "erase", bad, *REF, "--confirm", bad)
                assert status == cli.USAGE
            # Every look is on record.
            seen = await r.env.pool.fetch("SELECT body FROM flow_gov.chain")
            viewed = [
                x for x in seen if json.loads(x["body"])["action"] == "subject_request.viewed"
            ]
            assert len(viewed) >= 4  # noqa: PLR2004

    run(body())


def test_more_runs_than_one_page_are_all_found(
    dsn: str,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(subject_rights, "RUNS_MAX", 2)
    monkeypatch.setattr(cli_person, "ERASE_AT_ONCE", 2)

    async def body() -> None:
        async with api_rig(dsn) as r:
            configure(r)
            await r.apply(QUICK)
            runs = [await _finished(r, {"n": n}) for n in range(5)]
            _, out, err = await flow(r, "person", "erase", ADA, *REF, "--confirm", ADA)
            assert sorted(json.loads(out)["erased_runs"]) == runs, err

    run(body())


def test_the_overview_is_for_the_officer_and_checks_what_it_is_asked(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            configure(r)
            base = "/api/v1/data-subjects/requests"
            filed = await r.http.post(
                base,
                json={"kind": "access", "person_id": ADA, "reference": "x"},
                headers=auth("flow-member", sub=DPO, key=str(uuid.uuid4())),
            )
            path = f"{base}/{filed.json()['id']}/overview"
            seen = await r.http.get(path, headers=auth("flow-member", sub=DPO))
            assert (seen.status_code, seen.headers["cache-control"]) == (200, "no-store")
            other = await r.http.get(path, headers=auth("flow-admin", sub="adm"))
            assert other.status_code == 403  # noqa: PLR2004
            for bad in ("x", "0", "-1", "9" * 30):
                answer = await r.http.get(f"{path}?before={bad}", headers=auth("x", sub=DPO))
                assert answer.status_code in {400, 403}, bad
                answer = await r.http.get(
                    f"{path}?before={bad}", headers=auth("flow-member", sub=DPO)
                )
                assert answer.status_code == 400, bad  # noqa: PLR2004

    run(body())


def test_the_directory_forgets_who_is_gone_or_erased(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            pool = r.env.pool
            mails: dict[str, str | None] = {}

            async def told(p: Person) -> None:
                if p.mail is not None:
                    mails[p.person_id] = p.mail

            directory = Directory(pool, "idp", on_person=told)

            def listed(name: str, active: bool = True) -> Person:
                return Person(
                    f"P-{name}",
                    f"P-{name}",
                    name,
                    active,
                    (ALL,),
                    f"{name}@example.org",
                    f"{name} Muster",
                    roles=("flow-user",),
                )

            async def named() -> dict[str, tuple[str, str | None, bool]]:
                rows = await pool.fetch("SELECT * FROM flow_directory.persons")
                return {
                    x["person_id"]: (x["user_name"], x["display_name"], x["active"]) for x in rows
                }

            async def sync(*persons: Person) -> None:
                """One round of flow-control: the listing, then the locks."""
                await directory.reconcile(persons)
                await directory.apply_locks()

            await sync(listed("ann"), listed("ben"), listed("cem"), listed("dan"))
            # Ben is locked and keeps his name; Cem has no account any more:
            # locked in this round, without a name from the next one on.
            now = (listed("ann"), listed("ben", active=False), listed("dan"))
            await sync(*now)
            assert (await named())["P-cem"] == ("cem", "cem Muster", False)
            assert mails["P-cem"] == "cem@example.org"
            await sync(*now)
            assert await named() == {
                "P-ann": ("ann", "ann Muster", True),
                "P-ben": ("ben", "ben Muster", False),
                "P-cem": ("P-cem", None, False),
                "P-dan": ("dan", "dan Muster", True),
            }
            assert mails["P-cem"] == ""
            # Ben deleted long after the lock: gone at once.
            await sync(listed("ann"), listed("dan"))
            assert (await named())["P-ben"] == ("P-ben", None, False)
            # Missing in one answer and back in the next: nothing was lost.
            await sync(listed("ann"))
            await sync(listed("ann"), listed("dan"))
            assert (await named())["P-dan"] == ("dan", "dan Muster", True)
            # Listed again later: named again.
            await sync(listed("ann"), listed("cem"), listed("dan"))
            assert (await named())["P-cem"] == ("cem", "cem Muster", True)

            # Erased on request while the account is active: the name is back
            # with the next reconciliation and goes for good with the lock.
            async with pool.acquire() as con:
                from papaia_flow_services import directory as module  # noqa: PLC0415

                assert await module.forget(con, "P-ann")
                assert not await module.forget(con, "P-nobody")
            assert (await named())["P-ann"] == ("P-ann", None, True)
            await directory.reconcile([listed("ann"), listed("cem")])
            assert (await named())["P-ann"] == ("ann", "ann Muster", True)
            for _ in range(2):
                await directory.reconcile([listed("ann", active=False), listed("cem")])
                assert (await named())["P-ann"] == ("P-ann", None, False)
                assert mails["P-ann"] == ""
            groups = "SELECT count(*) FROM flow_directory.memberships WHERE person_id = 'P-ann'"
            assert await pool.fetchval(groups) == 0

    run(body())


def test_an_answer_without_persons_or_with_few_takes_no_name(
    dsn: str,  # noqa: F811
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def body() -> None:
        async with api_rig(dsn) as r:
            pool, now = r.env.pool, dt.datetime.now(dt.UTC)
            clock = [now]
            directory = Directory(pool, "idp", clock=lambda: clock[0])
            # Nobody at all before the first person: nothing to protect.
            assert (await directory.reconcile([]))["persons"] == 0
            everyone = [Person(f"P-{n}", f"P-{n}", f"name-{n}", True) for n in range(5)]
            await directory.reconcile(everyone)

            async def names() -> list[str]:
                rows = await pool.fetch(
                    "SELECT user_name FROM flow_directory.persons ORDER BY person_id"
                )
                return [x["user_name"] for x in rows]

            # 200 [] of the identity provider: an error, and nobody is locked.
            with pytest.raises(NobodyListedError):
                await directory.reconcile([])
            assert listing_failure(NobodyListedError(), None) == "no person listed"
            active = "SELECT count(*) FROM flow_directory.persons WHERE active"
            assert await pool.fetchval(active) == 5  # noqa: PLR2004

            # Only the check persons of the smoke test listed: no better.
            checks = [
                Person("P-c", "P-c", "check", True, (CHECK_GROUP,)),
                Person("P-a", "P-a", "check-account", True),
            ]
            directory.check_accounts = frozenset({"check-account"})
            with pytest.raises(NobodyListedError):
                await directory.reconcile(checks)
            assert await pool.fetchval(active) == 5  # noqa: PLR2004

            # Three of five gone at once: locked as before, the names stay.
            for _ in range(3):
                await directory.reconcile(everyone[:2])
                await directory.apply_locks()
            assert await pool.fetchval(active) == 2  # noqa: PLR2004
            assert await names() == [f"name-{n}" for n in range(5)]
            assert "3 accounts went at once and 2 are left" in caplog.text
            # Still gone after the period: then they are.
            clock[0] = now + FORGET_HOLD + dt.timedelta(minutes=1)
            await directory.reconcile(everyone[:2])
            assert await names() == ["name-0", "name-1", "P-2", "P-3", "P-4"]

    run(body())


def test_every_text_has_both_languages_with_the_same_values() -> None:
    texts = cli_person.say.__closure__[0].cell_contents  # type: ignore[index]
    for german, english in texts.values():
        fields = [{f for _, f, _, _ in string.Formatter().parse(t) if f} for t in (german, english)]
        assert fields[0] == fields[1], german
    for item in cli_person.TODO:
        assert f"left.{item}" in texts


def test_typed_confirmation(monkeypatch: pytest.MonkeyPatch) -> None:
    """At a terminal the person is asked for; an empty line erases nothing."""
    found: dict[str, Any] = {"person": {"id": "P-1", "user_name": "ada"}}
    for typed, passes in (("ada\n", True), ("P-1\n", True), ("\n", False), ("y\n", False)):
        stdin = io.StringIO(typed)
        monkeypatch.setattr(stdin, "isatty", lambda: True, raising=False)
        monkeypatch.setattr("sys.stdin", stdin)
        args = cli.build_parser().parse_args(
            ["--output", "text", "--lang", "de", "person", "erase", "P-1", *REF]
        )
        ctx = cli.Context(args, io.StringIO(), io.StringIO(), None)
        if passes:
            cli_person._confirmed(args, ctx, found)
        else:
            with pytest.raises(cli.CliError, match="Nichts gelöscht"):
                cli_person._confirmed(args, ctx, found)
