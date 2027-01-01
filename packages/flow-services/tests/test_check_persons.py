"""Check persons of the smoke test in the directory and in the access check (FLO-20, BE-33).

The bundled smoke creates two persons in the realm group ``flow-check``; an
external issuer brings two check accounts of the operator
(``FLOW_CHECK_ACCOUNTS``). Both get the check grant only: the group
``/flow-check``, which holds the check grant of the check folder (ADR 0176),
and nothing else. The sync never adds a bundled check person
to the person list, and a check person the identity provider no longer
lists is gone from Flow after the next sync.
"""

from __future__ import annotations

import datetime as dt
import json
import uuid
from typing import Any

import pytest
from api_support import HELLO, ApiRig, api_rig, auth
from engine_support import dsn, run  # noqa: F401 - fixture
from test_oidc import token

from papaia_flow_access.model import CHECK_FOLDER, CHECK_ROLES, FolderRole, SubjectKind
from papaia_flow_access.model import Principal as AccessPrincipal
from papaia_flow_services.access_store import AccessStore
from papaia_flow_services.api import PREFIX, Call, FlowApi
from papaia_flow_services.check_identity import CHECK_GROUP, accounts_of
from papaia_flow_services.directory import Directory, Person
from papaia_flow_services.guard import Guard
from papaia_flow_services.oidc import Principal as TokenPrincipal

TEAM = "/flow/team-a"
ALICE = Person("P-alice", "P-alice", "alice", True, (TEAM,))
CHECK_ONE = Person("P-check-1", "P-check-1", "flow-check-1", True, (CHECK_GROUP,))
CHECK_TWO = Person("P-check-2", "P-check-2", "flow-check-2", True, (CHECK_GROUP,))


def test_the_check_accounts_setting() -> None:
    assert accounts_of({}) == frozenset()
    assert accounts_of({"FLOW_CHECK_ACCOUNTS": ""}) == frozenset()
    assert accounts_of({"FLOW_CHECK_ACCOUNTS": "ops-check-1,ops.check@example.org,ops-3"}) == {
        "ops-check-1",
        "ops.check@example.org",
        "ops-3",
    }
    # Exactly three: A submits, B reviews, C is the data owner of the check folder.
    for bad in ("one two", "a,a,b", "a,b", "a,b,c,d", "a,b,", "x" * 65 + ",b,c", "a;b;c"):
        with pytest.raises(ValueError, match="FLOW_CHECK_ACCOUNTS"):
            accounts_of({"FLOW_CHECK_ACCOUNTS": bad})


def test_admin_details_follow_the_access_principal_not_the_token() -> None:
    """A check account with flow-admin at the issuer sees no technical run
    details and decides no connection as administrator (FLO-08-A2)."""
    now = dt.datetime.now(dt.UTC)
    issued = TokenPrincipal(
        subject="s-ops", roles=frozenset({"flow-admin"}), name="ops-check-1", person_id="P-ops"
    )
    # As the access store gives it: no role of its own, the check grant.
    confined = AccessPrincipal(subject="s-ops", person_id="P-ops", roles=frozenset(), check=True)
    call = Call(issued, {}, {}, {}, Guard(confined, "dev", now))
    assert not FlowApi._admin(call)
    assert not FlowApi._technical(call)
    # flow-admin with a check grant of its own acts as a check identity too.
    granted = AccessPrincipal(
        subject="s-ops", person_id="P-ops", roles=frozenset({"flow-admin"}), check=True
    )
    assert not FlowApi._admin(Call(issued, {}, {}, {}, Guard(granted, "dev", now)))
    admin = AccessPrincipal(subject="s-adm", person_id="P-adm", roles=frozenset({"flow-admin"}))
    assert FlowApi._admin(Call(issued, {}, {}, {}, Guard(admin, "dev", now)))


async def _person_ids(r: ApiRig) -> list[str]:
    rows = await r.env.pool.fetch("SELECT person_id FROM flow_directory.persons ORDER BY 1")
    return [row["person_id"] for row in rows]


async def _check_ids(r: ApiRig) -> list[str]:
    rows = await r.env.pool.fetch("SELECT person_id FROM flow_directory.check_persons ORDER BY 1")
    return [row["person_id"] for row in rows]


async def _chain_kinds(r: ApiRig) -> list[tuple[str, dict[str, Any]]]:
    rows = await r.env.pool.fetch("SELECT body FROM flow_gov.chain ORDER BY seq")
    bodies = [json.loads(row["body"]) for row in rows]
    return [(b["action"], b) for b in bodies if str(b.get("action", "")).startswith("check_person")]


def test_a_sync_during_the_smoke_keeps_the_check_persons_out_of_the_person_list(
    dsn: str,  # noqa: F811
) -> None:
    async def body() -> None:
        async with api_rig(dsn) as r:
            directory = Directory(r.env.pool, "idp")
            await directory.reconcile([ALICE])
            before = await _person_ids(r)
            # The smoke created both persons; the sync runs in the middle of it.
            counts = await directory.reconcile([ALICE, CHECK_ONE, CHECK_TWO])
            assert await _person_ids(r) == before == ["P-alice"]
            assert counts["check_persons"] == 2  # noqa: PLR2004
            assert await _check_ids(r) == ["P-check-1", "P-check-2"]
            # A second sync while they exist changes nothing.
            await directory.reconcile([ALICE, CHECK_ONE, CHECK_TWO])
            assert await _check_ids(r) == ["P-check-1", "P-check-2"]
            # The smoke removed them: the next sync forgets them, the person
            # list and the locks are as before.
            await directory.reconcile([ALICE])
            assert await _check_ids(r) == []
            assert await _person_ids(r) == before
            assert await directory.apply_locks() == 0
            events = [event for event, _ in await _chain_kinds(r)]
            assert events == ["check_person.seen", "check_person.seen"] + [
                "check_person.gone",
                "check_person.gone",
            ]

    run(body())


def test_a_check_person_with_a_synthetic_profile_gains_no_standing(
    dsn: str,  # noqa: F811
) -> None:
    """FLOW-105: the bundled check persons carry email, first and last name
    (test data under ``.invalid``) so that the identity provider asks for no
    profile step. The directory treats them as before: by the check group,
    out of the person list, with neither address nor name stored."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            directory = Directory(r.env.pool, "idp")
            await directory.reconcile([ALICE])
            before = await _person_ids(r)
            profiled = [
                Person(f"P-check-{n}", f"P-check-{n}", f"flow-check-{n}", True, (CHECK_GROUP,),
                       mail=f"flow-check-{n}@check.invalid", display=f"Check flow-check-{n}")
                for n in (1, 2, 3)
            ]  # fmt: skip
            counts = await directory.reconcile([ALICE, *profiled])
            assert counts["persons"] == 1
            assert counts["check_persons"] == 3  # noqa: PLR2004
            assert await _person_ids(r) == before == ["P-alice"]
            assert await _check_ids(r) == ["P-check-1", "P-check-2", "P-check-3"]
            stored = await r.env.pool.fetch(
                "SELECT * FROM flow_directory.check_persons ORDER BY person_id"
            )
            # An asyncpg record iterates over its values; its keys name the columns.
            columns = {tuple(row.keys()) for row in stored}
            assert columns == {("person_id", "user_name", "seen_at")}
            persons = await r.env.pool.fetch("SELECT * FROM flow_directory.persons")
            assert not [row for row in persons if "check.invalid" in str(dict(row))]
            await directory.reconcile([ALICE])
            assert await _check_ids(r) == []
            assert await _person_ids(r) == before

    run(body())


def test_a_left_over_check_person_is_gone_after_the_next_start(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            directory = Directory(r.env.pool, "idp")
            # A smoke that crashed left one person in the identity provider.
            await directory.reconcile([ALICE, CHECK_ONE])
            assert await _check_ids(r) == ["P-check-1"]
            # The next smoke start removed it and made two new ones.
            fresh = Person("P-check-3", "P-check-3", "flow-check-1", True, (CHECK_GROUP,))
            await directory.reconcile([ALICE, fresh, CHECK_TWO])
            assert await _check_ids(r) == ["P-check-2", "P-check-3"]
            assert await _person_ids(r) == ["P-alice"]

    run(body())


def test_a_bundled_check_person_gets_the_check_grant_only(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            access = r.api.access
            await access.bind(SubjectKind.GROUP, CHECK_GROUP, "/", FolderRole.VIEWER, "dev", "rig")
            await access.bind(SubjectKind.GROUP, TEAM, "/", FolderRole.OWNER, "dev", "rig")
            await access.bind(SubjectKind.PERSON, "P-check-1", "/", FolderRole.OWNER, "dev", "rig")
            await Directory(r.env.pool, "idp").reconcile([ALICE, CHECK_ONE])
            # As the bundled provider issues it: no flow-* role at all.
            issued = TokenPrincipal(
                subject="s-check-1",
                roles=frozenset(),
                name="flow-check-1",
                person_id="P-check-1",
                groups=frozenset({TEAM}),
            )
            assert await access.is_check_identity(issued)
            found = await access.principal(issued, "dev")
            # The check grant of the group (ADR 0176) and nothing else: a
            # binding, even one of the check group, counts for nothing.
            assert found.check
            assert found.roles == frozenset()
            assert found.groups == frozenset({CHECK_GROUP})
            assert found.bindings == ()
            assert found.use_rights == frozenset()
            assert found.service_accounts == frozenset()
            assert found.shares == ()
            assert found.breakglass is None

    run(body())


def test_nobody_else_claims_the_check_group_with_a_token(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            access = r.api.access
            await access.bind(SubjectKind.GROUP, CHECK_GROUP, "/", FolderRole.OWNER, "dev", "rig")
            issued = TokenPrincipal(
                subject="s-mallory",
                roles=frozenset({"flow-user"}),
                name="flow-check-9",
                person_id="P-mallory",
                groups=frozenset({CHECK_GROUP, TEAM}),
            )
            assert not await access.is_check_identity(issued)
            found = await access.principal(issued, "dev")
            assert found.groups == frozenset({TEAM})
            assert found.bindings == ()
            assert found.roles == frozenset({"flow-user"})
            assert not found.check

    run(body())


def test_an_external_check_account_gets_the_check_grant_only(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await r.api.access.bind(
                SubjectKind.GROUP, CHECK_GROUP, "/", FolderRole.VIEWER, "dev", "rig"
            )
            await r.api.access.bind(SubjectKind.GROUP, TEAM, "/", FolderRole.OWNER, "dev", "rig")
            access = AccessStore(r.env.pool, check_accounts=frozenset({"ops-check-1"}))
            issued = TokenPrincipal(
                subject="s-ops",
                roles=frozenset({"flow-admin"}),
                name="ops-check-1",
                person_id="P-ops",
                groups=frozenset({TEAM}),
            )
            assert await access.is_check_identity(issued)
            found = await access.principal(issued, "dev")
            assert found.check
            assert found.roles == frozenset()
            assert found.groups == frozenset({CHECK_GROUP})
            assert found.bindings == ()

    run(body())


def test_a_check_account_is_known_by_its_person_id_without_a_name_in_the_token(
    dsn: str,  # noqa: F811
) -> None:
    async def body() -> None:
        async with api_rig(dsn) as r:
            accounts = frozenset({"ops-check-1"})
            account = Person("P-ops", "P-ops", "ops-check-1", True, (CHECK_GROUP,))
            await Directory(r.env.pool, "idp", check_accounts=accounts).reconcile([ALICE, account])
            access = AccessStore(r.env.pool, check_accounts=accounts)

            def issued(person_id: str, name: str = "") -> TokenPrincipal:
                return TokenPrincipal(
                    subject=f"s-{person_id}",
                    roles=frozenset({"flow-admin"}),
                    name=name,
                    person_id=person_id,
                    groups=frozenset({CHECK_GROUP}),
                )

            found = await access.principal(issued("P-ops"), "dev")
            assert found.check
            assert found.roles == frozenset()
            # Another person, one the directory does not know, and a name in
            # the token that is no check account: none of them is one.
            for other in (issued("P-alice"), issued("P-unknown"), issued("P-ops", "someone")):
                assert not await access.is_check_identity(other), other
            # Without configured accounts the name in the directory says nothing.
            assert not await AccessStore(r.env.pool).is_check_identity(issued("P-ops"))

    run(body())


def test_a_check_account_in_the_directory_keeps_the_check_group_only(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            directory = Directory(r.env.pool, "idp", check_accounts=frozenset({"ops-check-1"}))
            account = Person("P-ops", "P-ops", "ops-check-1", True, (TEAM,))
            await directory.reconcile([ALICE, account])
            # The account existed before the smoke: it stays in the list,
            # with the check group as its only group.
            assert await _person_ids(r) == ["P-alice", "P-ops"]
            stored = await directory.person("P-ops")
            assert stored is not None
            assert stored.groups == (CHECK_GROUP,)
            assert await _check_ids(r) == []

    run(body())


# -- through the API: authenticate and invoke (FLO-20-A1) ---------------------------

# Level T in the check folder (ADR 0176): the reviewer slot only, run as the
# caller, no wait.
SMOKE = (
    HELLO.replace("folder: demo", "folder: " + CHECK_FOLDER.lstrip("/"))
    .replace("name: hello", "name: smoke-example")
    .replace("{mode: service, identity: svc-flow-demo}", "{mode: caller}")
    .replace("type: wait@1\n      duration: 1h", "type: set@1\n      values: {n: 1}")
)


def _bearer(person: Person, *, roles: tuple[str, ...] = (), key: bool = False) -> dict[str, str]:
    """A token as the issuer gives it to ``person``: by default no flow-* role."""
    claims: dict[str, Any] = {
        "sub": f"s-{person.person_id}",
        "preferred_username": person.user_name,
        "person_id": person.person_id,
        "realm_access": {"roles": list(roles)},
        "kc_groups": list(person.groups),
    }
    headers = {"Authorization": "Bearer " + token(**claims)}
    return headers | ({"Idempotency-Key": str(uuid.uuid4())} if key else {})


async def _check_rig(r: ApiRig) -> None:
    """Both check persons known to the directory, as after the smoke's
    create; the migration gives their group the check grant (ADR 0176)."""
    await Directory(r.env.pool, "idp").reconcile([ALICE, CHECK_ONE, CHECK_TWO])


def test_role_less_check_persons_build_and_approve_through_the_api(dsn: str) -> None:  # noqa: F811
    """The check persons carry no flow-* role; authenticate lets them in, the
    check grant lets them act in the check folder: one submits, the second
    approves, the first may not approve its own work."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            await _check_rig(r)
            tasks = await r.http.get(PREFIX + "/me/tasks", headers=_bearer(CHECK_ONE))
            assert tasks.status_code == 200, tasks.text  # noqa: PLR2004
            submitted = await r.http.post(
                PREFIX + "/releases",
                json={"definition": SMOKE},
                headers=_bearer(CHECK_ONE, key=True),
            )
            assert submitted.status_code == 201, submitted.text  # noqa: PLR2004
            release = submitted.json()
            assert release["slots"] == ["reviewer"]
            decision = {"slot": "reviewer", "decision": "approve"}
            path = f"{PREFIX}/releases/{release['id']}/decision"
            own = await r.http.post(path, json=decision, headers=_bearer(CHECK_ONE, key=True))
            assert own.status_code == 403, own.text  # noqa: PLR2004
            second = await r.http.post(path, json=decision, headers=_bearer(CHECK_TWO, key=True))
            assert second.status_code == 200, second.text  # noqa: PLR2004
            assert second.json()["state"] == "approved"

    run(body())


def test_a_check_person_reaches_nothing_outside_the_check_folder(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await _check_rig(r)
            outside = await r.http.post(
                PREFIX + "/releases",
                json={"definition": SMOKE.replace("folder: pruefordner", "folder: demo")},
                headers=_bearer(CHECK_ONE, key=True),
            )
            assert outside.status_code == 403, outside.text  # noqa: PLR2004

    run(body())


def test_a_person_without_a_flow_role_who_is_no_check_person_stays_refused(
    dsn: str,  # noqa: F811
) -> None:
    async def body() -> None:
        async with api_rig(dsn) as r:
            await _check_rig(r)
            # Alice is in the directory but has no flow-* role; carrying the
            # check group in her token changes nothing.
            for person in (ALICE, Person("P-alice", "P-alice", "alice", True, (CHECK_GROUP,))):
                answer = await r.http.get(PREFIX + "/me/tasks", headers=_bearer(person))
                assert answer.status_code == 403, answer.text  # noqa: PLR2004
                assert answer.json()["code"] == "FLOW-API-FORBIDDEN"

    run(body())


def test_an_external_check_account_with_admin_at_the_issuer_is_no_admin(
    dsn: str,  # noqa: F811
) -> None:
    async def body() -> None:
        async with api_rig(dsn) as r:
            await _check_rig(r)
            r.api.access.check_accounts = frozenset({"ops-check-1"})
            account = Person("P-ops", "P-ops", "ops-check-1", True, (TEAM,))
            path = PREFIX + "/connections/c1/secrets"
            # An installation-wide right of flow-admin: refused for the account,
            # while a real administrator passes the access check.
            refused = await r.http.get(path, headers=_bearer(account, roles=("flow-admin",)))
            assert refused.status_code == 403, refused.text  # noqa: PLR2004
            admin = await r.http.get(path, headers=auth("flow-admin", sub="adm"))
            assert admin.status_code != 403, admin.text  # noqa: PLR2004

    run(body())


def test_the_check_roles_build_run_and_approve_and_nothing_more() -> None:
    assert frozenset({"flow-user", "flow-author", "flow-reviewer"}) == CHECK_ROLES
