"""Access store on PostgreSQL (M2 WP2): folders, bindings, owner rules.

Needs ``FLOW_TEST_DSN`` (``make test-db``).
"""

from __future__ import annotations

import asyncio
import datetime as dt
import re
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from engine_support import dsn  # noqa: F401 - fixture

from papaia_flow_access.matrix import Action, decide
from papaia_flow_access.model import FolderRole, SubjectKind, Target
from papaia_flow_engine import pool as engine_pool
from papaia_flow_services.access_store import AccessStore, AccessStoreError, migrate_access
from papaia_flow_services.governance import migrate_governance
from papaia_flow_services.oidc import Principal as TokenPrincipal

NOW = dt.datetime(2026, 11, 16, tzinfo=dt.UTC)
ROOT = Path(__file__).resolve().parents[3]


@asynccontextmanager
async def store(url: str) -> AsyncIterator[AccessStore]:
    con = await engine_pool.connect(url)
    try:
        await con.execute(
            "DROP SCHEMA IF EXISTS flow_access CASCADE;"
            " DROP SCHEMA IF EXISTS flow_directory CASCADE;"
            " DROP TABLE IF EXISTS public.flow_access_migrations"
        )
        await migrate_access(con)
        # Workflows other tests left in flow_api give folders by migration
        # (ADR 0210); these tests start from the root and the check folder.
        await con.execute("DELETE FROM flow_access.folders WHERE created_by = 'migration'")
        await con.execute(
            "DROP SCHEMA IF EXISTS flow_gov CASCADE;"
            " DROP TABLE IF EXISTS public.flow_gov_migrations"
        )
        await migrate_governance(con)
    finally:
        await con.close()
    pool = await engine_pool.create_pool(url, min_size=1, max_size=4, application_name="flow-api")
    try:
        yield AccessStore(pool)
    finally:
        await pool.close()


def go(url: str, body: Callable[[AccessStore], Awaitable[None]]) -> None:
    async def main() -> None:
        async with store(url) as s:
            await body(s)

    asyncio.run(main())


ADMIN = TokenPrincipal(subject="u-adm", roles=frozenset({"flow-admin"}), person_id="P-1")
ALICE = TokenPrincipal(
    subject="u-a", roles=frozenset({"flow-user"}), person_id="P-2", groups=frozenset({"/flow/fin"})
)
ROBOT = TokenPrincipal(subject="svc-ci", roles=frozenset({"flow-deployer"}), service=True)


def test_bootstrap_gives_the_first_admin_the_root_once(dsn: str) -> None:  # noqa: F811
    async def body(s: AccessStore) -> None:
        await s.bootstrap("P-1", actor="setup")
        principal = await s.principal(ADMIN)
        assert {(b.folder, b.role, b.environment) for b in principal.bindings} == {
            ("/", FolderRole.OWNER, env) for env in ("prod", "dev", "test")
        }
        assert decide(principal, Action.MANAGE_BINDINGS, Target("/x"), NOW).allowed
        with pytest.raises(AccessStoreError, match="bootstrap_done"):
            await s.bootstrap("P-9", actor="setup")

    go(dsn, body)


# The statement of the runbook "A first administrator that is no person".
def _runbook_delete() -> str:
    text = (ROOT / "docs/operations/recovery.md").read_text("utf-8")
    found = re.search(r'"(DELETE FROM flow_access\.bindings.*?)"', text, re.DOTALL)
    assert found is not None
    return found.group(1)


def test_the_runbook_removes_a_wrong_first_administrator(dsn: str) -> None:  # noqa: F811
    async def body(s: AccessStore) -> None:
        await s.bootstrap("CHANGE_ME", actor="bootstrap")
        with pytest.raises(AccessStoreError, match="bootstrap_done"):
            await s.bootstrap("P-1", actor="bootstrap")
        assert await s.pool.execute(_runbook_delete()) == "DELETE 3"
        await s.bootstrap("P-1", actor="bootstrap")
        assert decide(await s.principal(ADMIN), Action.MANAGE_BINDINGS, Target("/x"), NOW).allowed

    go(dsn, body)


def test_the_runbook_removes_nothing_once_another_binding_exists(dsn: str) -> None:  # noqa: F811
    async def body(s: AccessStore) -> None:
        await s.bootstrap("P-1", actor="bootstrap")
        await s.pool.execute(
            "INSERT INTO flow_access.bindings"
            " (kind, subject, folder, role, environment, created_by)"
            " VALUES ('person', 'P-2', '/', 'viewer', 'prod', 'P-1')"
        )
        assert await s.pool.execute(_runbook_delete()) == "DELETE 0"

    go(dsn, body)


def test_folders_form_a_tree_of_depth_four(dsn: str) -> None:  # noqa: F811
    async def body(s: AccessStore) -> None:
        await s.create_folder("/fin", actor="P-1")
        await s.create_folder("/fin/a", actor="P-1")
        await s.create_folder("/fin/a/b", actor="P-1")
        await s.create_folder("/fin/a/b/c", actor="P-1")
        with pytest.raises(AccessStoreError, match="folder_invalid"):
            await s.create_folder("/fin/a/b/c/d", actor="P-1")
        with pytest.raises(AccessStoreError, match="parent_missing"):
            await s.create_folder("/hr/x", actor="P-1")
        with pytest.raises(AccessStoreError, match="folder_exists"):
            await s.create_folder("/fin", actor="P-1")
        with pytest.raises(AccessStoreError, match="folder_exists"):
            await s.create_folder("/", actor="P-1")
        with pytest.raises(AccessStoreError, match="binding_invalid"):
            await s.bind(SubjectKind.PERSON, "P-2", "/fin", FolderRole.OWNER, "staging", "P-1")
        # The check folder of the migration is part of the tree (ADR 0176).
        assert await s.folders() == [
            "/",
            "/fin",
            "/fin/a",
            "/fin/a/b",
            "/fin/a/b/c",
            "/pruefordner",
        ]
        kinds = await s.pool.fetch("SELECT path, kind FROM flow_access.folders ORDER BY path")
        assert {r["path"]: r["kind"] for r in kinds} == {
            "/": "regular",
            "/fin": "regular",
            "/fin/a": "regular",
            "/fin/a/b": "regular",
            "/fin/a/b/c": "regular",
            "/pruefordner": "check",
        }

    go(dsn, body)


def test_owner_rules_are_enforced_on_every_change(dsn: str) -> None:  # noqa: F811
    async def body(s: AccessStore) -> None:
        await s.create_folder("/fin", actor="P-1")
        with pytest.raises(AccessStoreError, match="folder_without_owner"):
            await s.bind(SubjectKind.GROUP, "/flow/fin", "/fin", FolderRole.RUNNER, "prod", "P-1")
        first = await s.bind(SubjectKind.PERSON, "P-2", "/fin", FolderRole.OWNER, "prod", "P-1")
        with pytest.raises(AccessStoreError, match="shared_folder_needs_two_owners"):
            await s.bind(SubjectKind.GROUP, "/flow/fin", "/fin", FolderRole.RUNNER, "prod", "P-1")
        second = await s.bind(SubjectKind.PERSON, "P-3", "/fin", FolderRole.OWNER, "prod", "P-1")
        group = await s.bind(
            SubjectKind.GROUP, "/flow/fin", "/fin", FolderRole.RUNNER, "prod", "P-1"
        )
        with pytest.raises(AccessStoreError, match="shared_folder_needs_two_owners"):
            await s.revoke(second, actor="P-1")
        await s.revoke(group, actor="P-1")
        await s.revoke(second, actor="P-1")
        with pytest.raises(AccessStoreError, match="binding_unknown"):
            await s.revoke(second, actor="P-1")
        assert [b.subject for b in await s.bindings("/fin")] == ["P-2"]
        assert first != second
        with pytest.raises(AccessStoreError, match="binding_exists"):
            await s.bind(SubjectKind.PERSON, "P-2", "/fin", FolderRole.OWNER, "prod", "P-1")
        with pytest.raises(AccessStoreError, match="folder_unknown"):
            await s.bind(SubjectKind.PERSON, "P-2", "/nope", FolderRole.OWNER, "prod", "P-1")

    go(dsn, body)


def test_principal_gets_its_own_bindings_only(dsn: str) -> None:  # noqa: F811
    async def body(s: AccessStore) -> None:
        await s.create_folder("/fin", actor="P-1")
        await s.bind(SubjectKind.PERSON, "P-2", "/fin", FolderRole.OWNER, "prod", "P-1")
        await s.bind(SubjectKind.PERSON, "P-3", "/fin", FolderRole.OWNER, "prod", "P-1")
        await s.bind(SubjectKind.GROUP, "/flow/fin", "/fin", FolderRole.RUNNER, "prod", "P-1")
        await s.bind(SubjectKind.SERVICE, "svc-ci", "/fin", FolderRole.EDITOR, "prod", "P-1")
        await s.bind(SubjectKind.PERSON, "P-2", "/fin", FolderRole.OWNER, "test", "P-1")
        alice = await s.principal(ALICE)
        assert alice.person_id == "P-2"
        assert {(b.kind, b.role, b.environment) for b in alice.bindings} == {
            (SubjectKind.PERSON, FolderRole.OWNER, "prod"),
            (SubjectKind.PERSON, FolderRole.OWNER, "test"),
            (SubjectKind.GROUP, FolderRole.RUNNER, "prod"),
        }
        robot = await s.principal(ROBOT)
        assert robot.service
        assert [(b.kind, b.role) for b in robot.bindings] == [
            (SubjectKind.SERVICE, FolderRole.EDITOR)
        ]
        # A person whose token subject equals a service binding gets nothing from it.
        spoof = TokenPrincipal(subject="svc-ci", roles=frozenset(), person_id="P-7")
        assert (await s.principal(spoof)).bindings == ()

    go(dsn, body)


def test_a_folder_is_unshared_while_at_most_one_person_reaches_it(
    dsn: str,  # noqa: F811
) -> None:
    """ADR 0237: names of such a folder do not leave Flow, also when nobody is
    bound to it any more; ``private`` keeps its narrower meaning."""

    async def body(s: AccessStore) -> None:
        async def seen() -> tuple[bool, bool]:
            return await s.unshared("/fin/own", "prod"), await s.private("/fin/own", "prod")

        async def bound(kind: str, subject: str, folder: str) -> None:
            # Straight into the table: the rules on owners are not the point.
            await s.pool.execute(
                "INSERT INTO flow_access.bindings"
                " (kind, subject, folder, role, environment, created_by)"
                " VALUES ($1, $2, $3, 'viewer', 'prod', 'P-1')",
                kind,
                subject,
                folder,
            )

        await s.create_folder("/fin", actor="P-1")
        await s.create_folder("/fin/own", actor="P-1")
        await bound("group", "/admins", "/")
        assert await seen() == (True, False)  # nobody is bound
        await bound("person", "P-2", "/fin/own")
        assert await seen() == (True, True)
        await bound("service", "svc-ci", "/fin")
        assert await seen() == (True, False)
        await bound("group", "/fin", "/fin")
        assert await seen() == (False, False)
        await s.pool.execute(
            "UPDATE flow_access.bindings SET revoked_at = now(), revoked_by = 'P-1'"
            " WHERE folder <> '/'"
        )
        assert await seen() == (True, False)  # every right was taken back
        await bound("person", "P-2", "/fin/own")
        await bound("person", "P-3", "/fin")
        assert await seen() == (False, False)

    go(dsn, body)


def test_revocation_takes_effect_on_the_next_load(dsn: str) -> None:  # noqa: F811
    async def body(s: AccessStore) -> None:
        await s.create_folder("/fin", actor="P-1")
        owner = await s.bind(SubjectKind.PERSON, "P-2", "/fin", FolderRole.OWNER, "prod", "P-1")
        target = Target("/fin", "prod")
        assert decide(await s.principal(ALICE), Action.START_WORKFLOW, target, NOW).allowed
        await s.bind(SubjectKind.PERSON, "P-9", "/fin", FolderRole.OWNER, "prod", "P-1")
        await s.bind(SubjectKind.PERSON, "P-8", "/fin", FolderRole.OWNER, "prod", "P-1")
        await s.revoke(owner, actor="P-1")
        assert not decide(await s.principal(ALICE), Action.START_WORKFLOW, target, NOW).allowed

    go(dsn, body)


def test_concurrent_revocations_keep_two_owners(dsn: str) -> None:  # noqa: F811
    """Two revocations at the same time cannot both pass the owner check."""

    async def body(s: AccessStore) -> None:
        await s.create_folder("/fin", actor="P-1")
        a = await s.bind(SubjectKind.PERSON, "P-2", "/fin", FolderRole.OWNER, "prod", "P-1")
        b = await s.bind(SubjectKind.PERSON, "P-3", "/fin", FolderRole.OWNER, "prod", "P-1")
        await s.bind(SubjectKind.PERSON, "P-4", "/fin", FolderRole.OWNER, "prod", "P-1")
        await s.bind(SubjectKind.GROUP, "/flow/fin", "/fin", FolderRole.VIEWER, "prod", "P-1")
        results = await asyncio.gather(
            s.revoke(a, actor="P-1"), s.revoke(b, actor="P-1"), return_exceptions=True
        )
        assert sum(isinstance(r, AccessStoreError) for r in results) == 1
        owners = [x for x in await s.bindings("/fin") if x.role is FolderRole.OWNER]
        assert len(owners) == 2

    go(dsn, body)
