"""``flow person export`` and ``flow person erase``: the officer gives out and
erases what Flow holds about a person, and reads what is left (ADR 0087).
The database tests need ``FLOW_TEST_DSN``."""

from __future__ import annotations

import asyncio
import io
import json
import string
import uuid
from pathlib import Path
from typing import Any

import pytest
from api_support import ALL, HELLO, ApiRig, api_rig, auth
from engine_support import dsn, run  # noqa: F401 - fixture
from test_cli import bridge
from test_notifications import person
from test_subject_requests import ADA, DPO, MAIL, QUICK, _evidence, _finished, _start, configure

from papaia_flow_access.model import FolderRole, SubjectKind
from papaia_flow_services import cli, cli_person, subject_rights
from papaia_flow_services.directory import Directory, Person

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
            status, out, _ = await flow(r, *erase, "--run", str(other), "--confirm", "P-ben")
            assert (status, json.loads(out)["erased_runs"]) == (cli.OK, [other])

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
            status, _, err = await flow(r, *erase, "--state", "meter", "list")
            assert status == cli.OK, err
            assert await keys() == ["z"]

    run(body())


def test_an_id_nobody_has_is_said_and_changes_nothing(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            configure(r)
            await person(r.env.pool, "P-ben", groups=(ALL,))
            words = ("--output", "text", "--lang", "de")
            status, out, _ = await flow(
                r, *words, "person", "erase", "ben", *REF, "--confirm", "ben"
            )
            assert status == cli.FINDINGS
            assert "nicht der Benutzername" in out
            kinds = await r.env.pool.fetch("SELECT kind FROM flow_api.subject_requests")
            assert [k["kind"] for k in kinds] == ["access"]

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

            await directory.reconcile([listed("ann"), listed("ben"), listed("cem")])
            # Ben is locked and keeps his name; Cem has no account any more.
            await directory.reconcile([listed("ann"), listed("ben", active=False)])
            assert await named() == {
                "P-ann": ("ann", "ann Muster", True),
                "P-ben": ("ben", "ben Muster", False),
                "P-cem": ("P-cem", None, False),
            }
            assert mails["P-cem"] == ""
            # Ben deleted after the lock: gone as well.
            await directory.reconcile([listed("ann")])
            assert (await named())["P-ben"] == ("P-ben", None, False)
            # Listed again, by mistake or on purpose: named again.
            await directory.reconcile([listed("ann"), listed("cem")])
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
