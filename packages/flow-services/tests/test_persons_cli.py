"""``flow-persons``: folder binding and audit row of a person (FLO-17, FLO-52).

The checks of the arguments need no database; the binding, the sessions and
the audit rows need ``FLOW_TEST_DSN`` (``make test-db``).
"""

from __future__ import annotations

import asyncio
import io
import json
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

import pytest
from api_support import reset_api, reset_governance
from engine_support import dsn  # noqa: F401 - fixture

from papaia_flow_access.model import FolderRole, SubjectKind
from papaia_flow_engine import pool as engine_pool
from papaia_flow_services import governance, persons_cli, platform_audit
from papaia_flow_services.access_store import AccessStore, AccessStoreError, migrate_access
from papaia_flow_services.console_state import ConsoleState, PgRows

ANNA = "4b3c2d1e-0f9a-4b8c-9d7e-6f5a4b3c2d1e"
ADMIN = "0b9c2f6e-6f0a-4c59-9a55-2f5f1d6f7a10"
CEM = "9e8d7c6b-5a49-4382-a1b0-c9d8e7f6a5b4"
# A value that must never reach a row: the first password of the person.
PLANTED = "Kz8pQ2mW7vXr4LtN9sYb3Hd5"  # noqa: S105 - planted value of the test


def _ns(*argv: str) -> Any:
    return persons_cli.parser().parse_args(list(argv))


def _record(*more: str, action: str = "add") -> persons_cli.Record:
    return persons_cli.record_of(
        _ns("record", action, "--user", "anna", "--person", ANNA, "--role-before", "-",
            "--role-after", "flow-author", *more)
    )  # fmt: skip


def test_a_record_is_checked_before_the_database() -> None:
    entry = _record("--folder", "/finanzen", "--binding", "editor")
    assert entry == persons_cli.Record(
        "add", "anna", ANNA, None, "flow-author", "/finanzen", "editor"
    )


@pytest.mark.parametrize(
    "more",
    [
        ("--folder", "/finanzen"),  # binding missing
        ("--binding", "editor"),  # folder missing
        ("--folder", "/finanzen", "--binding", "owner"),  # not a binding of persons
        ("--folder", "Finanzen", "--binding", "editor"),
        ("--folder", "/a/b/c/d/e", "--binding", "editor"),  # deeper than four
        ("--folder", "/pruefordner", "--binding", "editor"),  # the check folder
    ],
)
def test_a_wrong_folder_or_binding_is_refused(more: tuple[str, ...]) -> None:
    with pytest.raises(persons_cli.UsageError):
        _record(*more)


@pytest.mark.parametrize(
    "argv",
    [
        ("--user", "Anna", "--person", ANNA),
        ("--user", "anna", "--person", "x;y"),
    ],
)
def test_a_wrong_user_or_person_is_refused(argv: tuple[str, ...]) -> None:
    with pytest.raises(persons_cli.UsageError):
        persons_cli.record_of(
            _ns("record", "add", *argv, "--role-before", "-", "--role-after", "flow-author")
        )


def test_a_role_outside_the_catalog_is_refused() -> None:
    with pytest.raises(persons_cli.UsageError, match="role"):
        persons_cli.record_of(
            _ns("record", "set", "--user", "anna", "--person", ANNA, "--role-before", "-",
                "--role-after", "flow-operator")
        )  # fmt: skip


def test_remove_takes_no_folder() -> None:
    with pytest.raises(persons_cli.UsageError, match="no folder"):
        _record("--folder", "/finanzen", "--binding", "editor", action="remove")


def test_an_unknown_action_or_extra_argument_exits_2() -> None:
    for argv in (["record", "grant"], ["list", "--user", "anna"], ["check-folder"]):
        with pytest.raises(SystemExit) as stop:
            persons_cli.parser().parse_args(argv)
        assert stop.value.code == persons_cli.EX_USAGE


def test_the_person_list_is_read_in_its_one_form() -> None:
    rows = persons_cli.read_persons(io.StringIO(f"anna\t{ANNA}\tflow-author\taktiv\n"))
    assert rows == [("anna", ANNA, "flow-author", "aktiv")]
    with pytest.raises(persons_cli.UsageError):
        persons_cli.read_persons(io.StringIO("anna;rm -rf\tx\ty\tz\n"))


def test_a_person_with_two_roles_is_named_with_both() -> None:
    """A conflict at the identity provider (two roles of Flow) is recorded as
    it was; a role outside the catalog never passes."""
    entry = persons_cli.record_of(
        _ns("record", "set", "--user", "anna", "--person", ANNA, "--role-before",
            "flow-admin,flow-author", "--role-after", "flow-author", "--end-sessions")
    )  # fmt: skip
    assert (entry.role_before, entry.end_sessions) == ("flow-admin,flow-author", True)
    with pytest.raises(persons_cli.UsageError, match="role"):
        persons_cli.record_of(
            _ns("record", "set", "--user", "anna", "--person", ANNA, "--role-before",
                "flow-admin,flow-operator", "--role-after", "flow-author")
        )  # fmt: skip
    rows = persons_cli.read_persons(io.StringIO(f"anna\t{ANNA}\tflow-admin,flow-author\taktiv\n"))
    assert rows == [("anna", ANNA, "flow-admin,flow-author", "aktiv")]


def test_more_than_a_thousand_persons_are_read() -> None:
    lines = "".join(f"p{n}\t{ANNA}\tflow-member\taktiv\n" for n in range(1500))
    assert len(persons_cli.read_persons(io.StringIO(lines))) == 1500  # noqa: PLR2004


def test_the_rows_are_role_changes_of_the_audit() -> None:
    for action in ("person.added", "person.changed", "person.removed"):
        assert platform_audit.EVENTS[action] == "role_changed"


# --- against the database ---------------------------------------------------------


@asynccontextmanager
async def stack(url: str) -> AsyncIterator[tuple[Any, AccessStore]]:
    await reset_api(url)
    await reset_governance(url)
    con = await engine_pool.connect(url)
    try:
        await con.execute(
            "DROP SCHEMA IF EXISTS flow_access CASCADE;"
            " DROP SCHEMA IF EXISTS flow_directory CASCADE;"
            " DROP TABLE IF EXISTS public.flow_access_migrations"
        )
        await migrate_access(con)
    finally:
        await con.close()
    pool = await engine_pool.create_pool(url, min_size=1, max_size=4, application_name="flow-api")
    try:
        store = AccessStore(pool)
        await store.bootstrap(ADMIN, actor="bootstrap")
        # The rules of the console: a shared folder has two owners.
        for path in ("/finanzen", "/einkauf"):
            await store.create_folder(path, actor="setup")
            for owner in (ADMIN, CEM):
                await store.bind(SubjectKind.PERSON, owner, path, FolderRole.OWNER, "prod", "setup")
        await store.create_folder("/allein", actor="setup")
        await store.bind(SubjectKind.PERSON, ADMIN, "/allein", FolderRole.OWNER, "prod", "setup")
        yield pool, store
    finally:
        await pool.close()


def go(url: str, body: Callable[[Any, AccessStore], Awaitable[None]]) -> None:
    async def main() -> None:
        async with stack(url) as (pool, store):
            await body(pool, store)

    asyncio.run(main())


async def _rows(pool: Any, prefix: str = "person.") -> list[dict[str, Any]]:
    found = await pool.fetch("SELECT body FROM flow_gov.chain ORDER BY seq")
    bodies = [json.loads(r["body"]) if isinstance(r["body"], str) else r["body"] for r in found]
    return [b for b in bodies if str(b.get("action", "")).startswith(prefix)]


async def _everything(pool: Any) -> str:
    rows = await pool.fetch("SELECT body::text AS t FROM flow_gov.chain")
    return "\n".join(r["t"] for r in rows)


def _entry(action: str, before: str | None, after: str | None, **more: Any) -> persons_cli.Record:
    return persons_cli.Record(action, "anna", ANNA, before, after, **more)


def test_add_binds_the_person_and_writes_one_row(dsn: str) -> None:  # noqa: F811
    async def body(pool: Any, store: AccessStore) -> None:
        assert await persons_cli.folder_known(pool, "/finanzen")
        assert not await persons_cli.folder_known(pool, "/gibt-es-nicht")
        entry = _entry("add", None, "flow-author", folder="/finanzen", binding="editor")
        await persons_cli.record(pool, store, entry, environment="prod")
        bound = await store.bindings("/finanzen", "prod")
        assert [(b.subject, b.role) for b in bound if b.subject == ANNA] == [
            (ANNA, FolderRole.EDITOR)
        ]
        rows = await _rows(pool)
        assert len(rows) == 1
        row = rows[0]
        assert row["action"] == "person.added"
        assert row["actor"] == persons_cli.ACTOR
        detail = row["detail"]
        assert detail["user"] == "anna"
        assert detail["role_before"] is None
        assert detail["role_after"] == "flow-author"
        assert detail["bindings_before"] == []
        assert detail["bindings_after"] == ["editor:/finanzen"]

    go(dsn, body)


def test_check_folder_applies_the_rules_of_the_console(dsn: str) -> None:  # noqa: F811
    async def body(pool: Any, store: AccessStore) -> None:
        check = persons_cli.folder_check
        assert await check(pool, store, "/finanzen", "editor", "prod") is None
        assert await check(pool, store, "/gibt-es-nicht", "editor", "prod") == "folder_unknown"
        # One owner: a second subject makes the folder shared.
        assert (
            await check(pool, store, "/allein", "reviewer", "prod")
            == "shared_folder_needs_two_owners"
        )
        await store.create_folder("/leer", actor="setup")
        assert await check(pool, store, "/leer", "editor", "prod") == "folder_without_owner"
        assert await _rows(pool) == []

    go(dsn, body)


def test_a_binding_to_a_folder_that_does_not_exist_is_refused(dsn: str) -> None:  # noqa: F811
    async def body(pool: Any, store: AccessStore) -> None:
        entry = _entry("add", None, "flow-author", folder="/gibt-es-nicht", binding="editor")
        with pytest.raises(AccessStoreError, match="folder_unknown"):
            await persons_cli.record(pool, store, entry, environment="prod")
        assert await _rows(pool) == []

    go(dsn, body)


def test_set_moves_the_binding_and_names_before_and_after(dsn: str) -> None:  # noqa: F811
    async def body(pool: Any, store: AccessStore) -> None:
        add = _entry("add", None, "flow-author", folder="/finanzen", binding="editor")
        await persons_cli.record(pool, store, add, environment="prod")
        change = _entry(
            "set", "flow-author", "flow-reviewer", folder="/einkauf", binding="reviewer"
        )
        await persons_cli.record(pool, store, change, environment="prod")
        mine = await persons_cli.person_bindings(pool, ANNA, "prod")
        assert [(f, r) for _, f, r in mine] == [("/einkauf", "reviewer")]
        rows = await _rows(pool)
        assert [r["action"] for r in rows] == ["person.added", "person.changed"]
        detail = rows[1]["detail"]
        assert (detail["role_before"], detail["role_after"]) == ("flow-author", "flow-reviewer")
        assert detail["bindings_before"] == ["editor:/finanzen"]
        assert detail["bindings_after"] == ["reviewer:/einkauf"]
        # A change of the role alone keeps the binding.
        await persons_cli.record(pool, store, _entry("set", "flow-reviewer", "flow-member"),
                                 environment="prod")  # fmt: skip
        assert (await _rows(pool))[2]["detail"]["bindings_after"] == ["reviewer:/einkauf"]

    go(dsn, body)


def test_a_new_role_ends_the_console_sessions_a_new_binding_alone_does_not(
    dsn: str,  # noqa: F811
) -> None:
    async def body(pool: Any, store: AccessStore) -> None:
        add = _entry("add", None, "flow-author", folder="/finanzen", binding="editor")
        await persons_cli.record(pool, store, add, environment="prod")
        state = ConsoleState(PgRows(pool))
        await state.put("session", "cookie-a", "cookie-a", {"t": "x"}, ends=time.time() + 60,
                        limit=10, sid="sid-a", subject=ANNA)  # fmt: skip
        moved = _entry("set", "flow-author", "flow-author", folder="/einkauf", binding="editor")
        detail = await persons_cli.record(pool, store, moved, environment="prod")
        assert detail["sessions_ended"] == 0
        assert await state.get("session", "cookie-a", "cookie-a") == {"t": "x"}
        lower = _entry("set", "flow-author", "flow-member")
        detail = await persons_cli.record(pool, store, lower, environment="prod")
        assert detail["sessions_ended"] == 1
        assert await state.get("session", "cookie-a", "cookie-a") is None
        assert (await _rows(pool))[-1]["detail"]["sessions_ended"] == 1

    go(dsn, body)


def test_a_repeated_set_ends_the_console_sessions_and_names_the_role_before(
    dsn: str,  # noqa: F811
) -> None:
    """flowctl repeats a set whose record failed with the role before the
    first attempt and --end-sessions: the IdP already holds the new role, yet
    the old console session ends and the row names the real change."""

    async def body(pool: Any, store: AccessStore) -> None:
        add = _entry("add", None, "flow-admin", folder="/finanzen", binding="editor")
        await persons_cli.record(pool, store, add, environment="prod")
        state = ConsoleState(PgRows(pool))
        await state.put("session", "cookie-a", "cookie-a", {"t": "x"}, ends=time.time() + 60,
                        limit=10, sid="sid-a", subject=ANNA)  # fmt: skip
        retry = _entry("set", "flow-admin", "flow-member", end_sessions=True)
        detail = await persons_cli.record(pool, store, retry, environment="prod")
        assert detail["sessions_ended"] == 1
        assert await state.get("session", "cookie-a", "cookie-a") is None
        row = (await _rows(pool))[-1]
        assert (row["detail"]["role_before"], row["detail"]["role_after"]) == (
            "flow-admin",
            "flow-member",
        )
        # The same role with --end-sessions ends the sessions too.
        await state.put("session", "cookie-b", "cookie-b", {"t": "y"}, ends=time.time() + 60,
                        limit=10, sid="sid-b", subject=ANNA)  # fmt: skip
        same = _entry("set", "flow-member", "flow-member", end_sessions=True)
        assert (await persons_cli.record(pool, store, same, environment="prod"))[
            "sessions_ended"
        ] == 1

    go(dsn, body)


def test_every_entry_of_one_call_carries_its_correlation_id(
    dsn: str,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The binding entries and the person entry of one flowctl call share
    the correlation id."""
    seen: list[tuple[str, str | None]] = []
    original = governance.append

    async def spy(*args: Any, **kwargs: Any) -> Any:
        seen.append((str(args[1]), platform_audit.current_correlation()))
        return await original(*args, **kwargs)

    async def body(pool: Any, store: AccessStore) -> None:
        add = _entry("add", None, "flow-author", folder="/finanzen", binding="editor")
        await persons_cli.record(pool, store, add, environment="prod")
        monkeypatch.setattr(governance, "append", spy)
        cid = "7f1c9a2e-3b4d-4e5f-8a6b-1c2d3e4f5a6b"
        move = _entry("set", "flow-author", "flow-reviewer", folder="/einkauf", binding="reviewer")
        await persons_cli.record(pool, store, move, environment="prod", correlation_id=cid)
        assert [a for a, _ in seen] == ["binding.created", "binding.revoked", "person.changed"]
        assert {c for _, c in seen} == {cid}

    go(dsn, body)


def test_remove_revokes_every_binding_and_ends_the_console_sessions(dsn: str) -> None:  # noqa: F811
    async def body(pool: Any, store: AccessStore) -> None:
        add = _entry("add", None, "flow-author", folder="/finanzen", binding="editor")
        await persons_cli.record(pool, store, add, environment="prod")
        state = ConsoleState(PgRows(pool))
        await state.put("session", "cookie-a", "cookie-a", {"t": "x"}, ends=time.time() + 60,
                        limit=10, sid="sid-a", subject=ANNA)  # fmt: skip
        await state.put("session", "cookie-b", "cookie-b", {"t": "y"}, ends=time.time() + 60,
                        limit=10, sid="sid-b", subject=ADMIN)  # fmt: skip
        await persons_cli.record(pool, store, _entry("remove", "flow-author", None),
                                 environment="prod")  # fmt: skip
        assert await persons_cli.person_bindings(pool, ANNA, "prod") == []
        assert await state.get("session", "cookie-a", "cookie-a") is None
        assert await state.get("session", "cookie-b", "cookie-b") == {"t": "y"}
        row = (await _rows(pool))[-1]
        assert row["action"] == "person.removed"
        assert row["detail"]["bindings_before"] == ["editor:/finanzen"]
        assert row["detail"]["bindings_after"] == []
        assert row["detail"]["role_after"] is None
        assert row["detail"]["sessions_ended"] == 1
        # The first administrator keeps the root.
        root = await store.bindings("/", "prod")
        assert any(b.subject == ADMIN and b.role == FolderRole.OWNER for b in root)

    go(dsn, body)


def test_no_password_reaches_a_row(dsn: str) -> None:  # noqa: F811
    async def body(pool: Any, store: AccessStore) -> None:
        for entry in (
            _entry("add", None, "flow-author", folder="/finanzen", binding="editor"),
            _entry("set", "flow-author", "flow-reviewer"),
            _entry("remove", "flow-reviewer", None),
        ):
            await persons_cli.record(pool, store, entry, environment="prod")
        assert len(await _rows(pool)) == 3  # noqa: PLR2004 - one row per action
        assert PLANTED not in await _everything(pool)

    go(dsn, body)


def test_the_list_shows_the_bindings(dsn: str) -> None:  # noqa: F811
    async def body(pool: Any, store: AccessStore) -> None:
        add = _entry("add", None, "flow-author", folder="/finanzen", binding="editor")
        await persons_cli.record(pool, store, add, environment="prod")
        lines = await persons_cli.listing(
            pool,
            [("anna", ANNA, "flow-author", "aktiv"), ("erika", ADMIN, "flow-admin", "aktiv")],
            "prod",
        )
        assert lines == [
            "anna\tflow-author\taktiv\teditor:/finanzen",
            "erika\tflow-admin\taktiv\towner:/, owner:/finanzen, owner:/einkauf, owner:/allein",
        ]

    go(dsn, body)
