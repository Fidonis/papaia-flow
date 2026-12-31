"""The third check person holds the data owner slot of the check folder (FLO-20-A1).

The example workflow of the smoke has a webhook trigger: risk level H, slots
``reviewer`` and ``data_owner``. ``data_owner`` is filled by a designated
person who is not the author and decided no other slot. Check person A
submits, B takes the reviewer slot, C takes the data owner slot (ADR 0176,
addendum of 2026-11-24). C is the configured third check identity: the
bundled check person ``flow-check-3`` or the third check account of an
external issuer. Its designation reaches the data owner slot of a version
in the check folder and nothing else; no row of ``flow_access.designations``
names the check folder, and the store and the database still refuse one.
Every rule of separation of duties stays: C is no author and decides no
other slot; A and B never take the slot.

Needs ``FLOW_TEST_DSN``.
"""

from __future__ import annotations

from typing import Any

import asyncpg
import pytest
from api_support import ApiRig, api_rig, auth
from engine_support import dsn, run  # noqa: F401 - fixture
from test_check_persons import ALICE, CHECK_ONE, CHECK_TWO, _bearer

from papaia_flow_access.model import CHECK_FOLDER
from papaia_flow_services.access_store import AccessStore, AccessStoreError
from papaia_flow_services.api import PREFIX
from papaia_flow_services.check_identity import (
    ACCOUNTS_ENV,
    BUNDLED_OWNER,
    CHECK_GROUP,
    accounts_of,
    owner_of,
)
from papaia_flow_services.commands import LocalControl
from papaia_flow_services.directory import Directory, Person
from papaia_flow_services.oidc import Principal as TokenPrincipal
from papaia_flow_services.releases import ReleaseError

CHECK_THREE = Person("P-check-3", "P-check-3", BUNDLED_OWNER, True, (CHECK_GROUP,))

# Level H in the check folder: a webhook trigger, one local step, done.
LEVEL_H = """\
apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata:
  name: smoke-owner-NUMBER
  folder: pruefordner
spec:
  data_class: internal
  run_as: {mode: caller}
  triggers:
    - id: call
      type: webhook@1
  steps:
    - id: mark
      type: set@1
      values: {checked: true}
    - id: done
      type: end@1
      outcome: succeeded
"""


def test_the_third_check_identity_is_the_data_owner() -> None:
    assert BUNDLED_OWNER == "flow-check-3"
    assert owner_of({}) == BUNDLED_OWNER
    assert owner_of({ACCOUNTS_ENV: ""}) == BUNDLED_OWNER
    accounts = "ops-check-1,ops-check-2,ops.owner@example.org"
    assert owner_of({ACCOUNTS_ENV: accounts}) == "ops.owner@example.org"
    assert accounts_of({ACCOUNTS_ENV: accounts}) == {
        "ops-check-1",
        "ops-check-2",
        "ops.owner@example.org",
    }
    for bad in ("a,b", "a,b,c,d", "a,b,a"):
        with pytest.raises(ValueError, match=ACCOUNTS_ENV):
            owner_of({ACCOUNTS_ENV: bad})


def _token(person: Person) -> TokenPrincipal:
    return TokenPrincipal(
        subject=f"s-{person.person_id}",
        roles=frozenset(),
        name=person.user_name,
        person_id=person.person_id,
        groups=frozenset(person.groups),
    )


async def _check_rig(r: ApiRig) -> None:
    await Directory(r.env.pool, "idp").reconcile([ALICE, CHECK_ONE, CHECK_TWO, CHECK_THREE])


def test_only_the_third_check_identity_is_the_check_owner(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            stray = Person("P-stray", "P-stray", "someone", True, (CHECK_GROUP,))
            await Directory(r.env.pool, "idp").reconcile(
                [ALICE, CHECK_ONE, CHECK_TWO, CHECK_THREE, stray]
            )
            access = AccessStore(r.env.pool)
            assert await access.is_check_owner(_token(CHECK_THREE))
            for other in (CHECK_ONE, CHECK_TWO, stray, ALICE):
                assert not await access.is_check_owner(_token(other)), other
            # The name alone is nothing: a person the reconciliation does not
            # list as a check person, or lists under another name.
            impostor = Person("P-x", "P-x", BUNDLED_OWNER, True, (CHECK_GROUP,))
            assert not await access.is_check_owner(_token(impostor))
            renamed = TokenPrincipal(
                subject="s-P-check-1", roles=frozenset(), name=BUNDLED_OWNER, person_id="P-check-1"
            )
            assert not await access.is_check_owner(renamed)
            service = TokenPrincipal(
                subject="svc", roles=frozenset(), name=BUNDLED_OWNER, service=True
            )
            assert not await access.is_check_owner(service)
            # An external issuer: the third check account only, never flow-check-3.
            env = {ACCOUNTS_ENV: "ops-check-1,ops-check-2,ops-owner"}
            external = AccessStore(
                r.env.pool, check_accounts=accounts_of(env), check_owner=owner_of(env)
            )
            owner = TokenPrincipal(
                subject="s-ops", roles=frozenset(), name="ops-owner", person_id="P-ops-3"
            )
            assert await external.is_check_owner(owner)
            assert not await external.is_check_owner(_token(CHECK_THREE))
            first = TokenPrincipal(
                subject="s-ops1", roles=frozenset(), name="ops-check-1", person_id="P-ops-1"
            )
            assert not await external.is_check_owner(first)
            # No stored designation anywhere, not even in the check folder.
            for person in ("P-check-3", "P-ops-3"):
                assert not await access.designated("data_owner", person, CHECK_FOLDER)
                assert not await access.data_owner_anywhere(person)

    run(body())


def test_the_check_owner_is_known_without_a_name_in_the_token(dsn: str) -> None:  # noqa: F811
    def nameless(person_id: str) -> TokenPrincipal:
        return TokenPrincipal(
            subject=f"s-{person_id}", roles=frozenset(), name="", person_id=person_id
        )

    async def body() -> None:
        async with api_rig(dsn) as r:
            await _check_rig(r)
            bundled = AccessStore(r.env.pool)
            assert await bundled.is_check_owner(nameless("P-check-3"))
            for other in ("P-check-1", "P-alice", "P-unknown", ""):
                assert not await bundled.is_check_owner(nameless(other)), other
            env = {ACCOUNTS_ENV: "ops-check-1,ops-check-2,ops-owner"}
            accounts = [
                Person(f"P-ops-{n}", f"P-ops-{n}", name, True, (CHECK_GROUP,))
                for n, name in enumerate(env[ACCOUNTS_ENV].split(","), start=1)
            ]
            await Directory(r.env.pool, "idp", check_accounts=accounts_of(env)).reconcile(
                [ALICE, *accounts]
            )
            external = AccessStore(
                r.env.pool, check_accounts=accounts_of(env), check_owner=owner_of(env)
            )
            assert await external.is_check_owner(nameless("P-ops-3"))
            for other in ("P-ops-1", "P-ops-2", "P-alice", "P-unknown"):
                assert not await external.is_check_owner(nameless(other)), other

    run(body())


async def _submitted(r: ApiRig, n: int, person: Person = CHECK_ONE) -> dict[str, Any]:
    answer = await r.http.post(
        PREFIX + "/releases",
        json={"definition": LEVEL_H.replace("NUMBER", str(n))},
        headers=_bearer(person, key=True),
    )
    assert answer.status_code == 201, answer.text  # noqa: PLR2004
    release: dict[str, Any] = answer.json()
    assert release["slots"] == ["reviewer", "data_owner"]
    return release


async def _decide(r: ApiRig, release: dict[str, Any], slot: str, person: Person) -> Any:
    return await r.http.post(
        f"{PREFIX}/releases/{release['id']}/decision",
        json={"slot": slot, "decision": "approve"},
        headers=_bearer(person, key=True),
    )


def test_c_takes_the_data_owner_slot_and_separation_of_duties_stays(
    dsn: str,  # noqa: F811
) -> None:
    async def body() -> None:
        async with api_rig(dsn) as r:
            await _check_rig(r)
            release = await _submitted(r, 1)
            # The author never; a check person who is not C never.
            for person in (CHECK_ONE, CHECK_TWO):
                refused = await _decide(r, release, "data_owner", person)
                assert refused.status_code == 403, refused.text  # noqa: PLR2004
            assert refused.json()["code"] == "FLOW-RELEASE-NOT-DESIGNATED", refused.text
            ok = 200
            assert (await _decide(r, release, "reviewer", CHECK_TWO)).status_code == ok
            owner = await _decide(r, release, "data_owner", CHECK_THREE)
            assert owner.status_code == ok, owner.text
            assert owner.json()["state"] == "approved", owner.text
            stored = await r.env.pool.fetch(
                "SELECT slot, person FROM flow_api.release_decisions WHERE release_id = $1"
                " ORDER BY slot DESC",
                release["id"],
            )
            assert [(s["slot"], s["person"]) for s in stored] == [
                ("reviewer", "P-check-2"),
                ("data_owner", "P-check-3"),
            ]
            # C who reviewed a version decides no second slot of it.
            second = await _submitted(r, 2)
            assert (await _decide(r, second, "reviewer", CHECK_THREE)).status_code == ok
            same = await _decide(r, second, "data_owner", CHECK_THREE)
            assert same.status_code == 403, same.text  # noqa: PLR2004
            # C's own work: C never fills a slot of it.
            mine = await _submitted(r, 3, CHECK_THREE)
            refused = await _decide(r, mine, "data_owner", CHECK_THREE)
            assert refused.status_code == 403, refused.text  # noqa: PLR2004

    run(body())


def test_the_mark_of_c_reaches_the_data_owner_slot_of_the_check_folder_only(
    dsn: str,  # noqa: F811
) -> None:
    """flow-control takes the mark of flow-api for the data owner slot of a
    version in the check folder only: outside it C needs a designation like
    everybody else, and a deputy never carries the mark."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            await _check_rig(r)
            control = r.api.control
            assert isinstance(control, LocalControl)
            demo = await r.http.post(
                PREFIX + "/releases",
                json={"definition": LEVEL_H.replace("pruefordner", "demo").replace("NUMBER", "5")},
                headers=auth("flow-author", sub="writer", key="k-demo"),
            )
            assert demo.status_code == 201, demo.text  # noqa: PLR2004
            assert demo.json()["slots"] == ["reviewer", "data_owner"]
            with pytest.raises(ReleaseError) as outside:
                await control.releases.decide(
                    demo.json()["id"],
                    slot="data_owner",
                    person="P-check-3",
                    decision="approve",
                    actor="test",
                    check_owner=True,
                )
            assert outside.value.code == "FLOW-RELEASE-NOT-DESIGNATED"
            release = await _submitted(r, 4)
            with pytest.raises(ReleaseError) as deputy:
                await control.releases.decide(
                    release["id"],
                    slot="data_owner",
                    person="P-check-3",
                    deputy="P-check-2",
                    decision="approve",
                    actor="test",
                    check_owner=True,
                )
            assert deputy.value.code != ""

    run(body())


def test_the_store_and_the_database_still_refuse_a_designation_in_the_check_folder(
    dsn: str,  # noqa: F811
) -> None:
    async def body() -> None:
        async with api_rig(dsn) as r:
            await _check_rig(r)
            with pytest.raises(AccessStoreError, match="check_folder"):
                await r.api.access.designate("data_owner", "P-check-3", CHECK_FOLDER, actor="adm")
            with pytest.raises(asyncpg.CheckViolationError):
                await r.env.pool.execute(
                    "INSERT INTO flow_access.designations (kind, person, folder, created_by)"
                    " VALUES ('data_owner', 'P-check-3', $1, 'service/flow-control')",
                    CHECK_FOLDER,
                )

    run(body())
