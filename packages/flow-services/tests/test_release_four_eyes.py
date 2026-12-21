"""Review of the own version under the four-eyes setting of the platform
(FLO-07-A1/A3 after Ä-54, OPS-18 after Ä-52, E-18; ADR 0151, ADR 0205).

With the setting on (always under ``kritis``) the author never reviews the
own version: the task is missing and the API answers 403
``FLOW-REVIEW-SELF``, also for ``flow-admin``. With it off the author with
``flow-reviewer`` or ``flow-admin`` reviews it and the chain flags
``selbstfreigabe: true``; so are the designated slots, one person in several
slots, and a version that writes data from the class ``confidential`` up or
comes from an unsigned bundle (ADR 0205). Needs ``FLOW_TEST_DSN``."""

from __future__ import annotations

import json
import uuid
from typing import Any

import pytest
from api_support import HELLO, ApiRig, api_rig, auth
from engine_support import dsn, run  # noqa: F401 - fixture

from papaia_flow_services import four_eyes, governance
from papaia_flow_services.api import PREFIX
from papaia_flow_services.commands import LocalControl

# Level T (shared folder): the reviewer slot only.
REVIEWED = HELLO.replace("{mode: service, identity: svc-flow-demo}", "{mode: caller}").replace(
    "type: wait@1\n      duration: 1h", "type: set@1\n      values: {n: 1}"
)
AUTHOR = ("flow-author", "flow-reviewer")


def _follow(r: ApiRig, setting: four_eyes.Setting) -> None:
    control = r.api.control
    assert isinstance(control, LocalControl)  # noqa: S101 - the rig builds it
    control.releases.four_eyes = setting


async def _set(r: ApiRig, *, on: bool, kritis: bool = False) -> None:
    """flow-control follows ``on`` and records it for flow-api, as its loop does."""
    setting = four_eyes.Setting(kritis=kritis, catalog=lambda: on)
    _follow(r, setting)
    await four_eyes.record(r.env.pool, on=setting.on())


async def _post(r: ApiRig, path: str, body: Any, *roles: str, sub: str) -> Any:
    return await r.http.post(
        PREFIX + path, json=body, headers=auth(*roles, sub=sub, key=str(uuid.uuid4()))
    )


async def _submit(r: ApiRig, *roles: str, sub: str, text: str = REVIEWED) -> dict[str, Any]:
    answer = await _post(r, "/releases", {"definition": text}, *roles, sub=sub)
    assert answer.status_code == 201, answer.text  # noqa: PLR2004
    release: dict[str, Any] = answer.json()
    assert release["slots"] == ["reviewer"], release
    return release


async def _review(r: ApiRig, release_id: int, *roles: str, sub: str) -> Any:
    body = {"slot": "reviewer", "decision": "approve"}
    return await _post(r, f"/releases/{release_id}/decision", body, *roles, sub=sub)


async def _tasks(r: ApiRig, *roles: str, sub: str) -> list[str]:
    answer = await r.http.get(PREFIX + "/me/tasks", headers=auth(*roles, sub=sub))
    assert answer.status_code == 200, answer.text  # noqa: PLR2004
    return [t["id"] for t in answer.json()["tasks"] if t["id"].startswith("flow:release:")]


async def _decided(r: ApiRig) -> list[dict[str, Any]]:
    entries, _ = await governance.load(r.env.pool)
    bodies = [json.loads(e.body) for e in entries]
    return [b["detail"] for b in bodies if b["action"] == "release.decided"]


def _refused(answer: Any) -> None:
    assert (answer.status_code, answer.json()["code"]) == (403, "FLOW-REVIEW-SELF"), answer.text


@pytest.mark.parametrize("kritis", [False, True])
def test_four_eyes_on_refuses_the_own_version_also_as_admin(
    dsn: str,  # noqa: F811
    kritis: bool,
) -> None:
    """FLO-07-A1 (Ä-54): on by the setting, or under kritis whatever it says."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            await _set(r, on=not kritis, kritis=kritis)
            anna = await _submit(r, *AUTHOR, sub="anna")
            # The task is missing for the author, the API refuses.
            assert await _tasks(r, *AUTHOR, sub="anna") == []
            _refused(await _review(r, anna["id"], *AUTHOR, sub="anna"))
            # Also as administrator.
            dora = await _submit(
                r, "flow-admin", sub="dora", text=REVIEWED.replace("hello", "dora")
            )
            assert await _tasks(r, "flow-admin", sub="dora") == [
                f"flow:release:{anna['id']}:reviewer"
            ]
            _refused(await _review(r, dora["id"], "flow-admin", sub="dora"))
            assert await r.env.pool.fetchval("SELECT count(*) FROM flow_api.release_decisions") == 0
            # A second person decides; the chain names no self-approval.
            assert await _tasks(r, "flow-reviewer", sub="ben") == [
                f"flow:release:{dora['id']}:reviewer",
                f"flow:release:{anna['id']}:reviewer",
            ]
            ben = await _review(r, anna["id"], "flow-reviewer", sub="ben")
            assert ben.json()["state"] == "approved", ben.text
            dora_by_admin = await _review(r, dora["id"], "flow-admin", sub="adm")
            assert dora_by_admin.json()["state"] == "approved", dora_by_admin.text
            assert [(d["selbstfreigabe"], d["four_eyes"]) for d in await _decided(r)] == [
                (False, True),
                (False, True),
            ]

    run(body())


@pytest.mark.parametrize("roles", [AUTHOR, ("flow-admin",)])
def test_four_eyes_off_lets_the_author_review_the_own_version(
    dsn: str,  # noqa: F811
    roles: tuple[str, ...],
) -> None:
    """FLO-07-A3 (Ä-54), OPS-18-A4 (Ä-52): profile standard, setting off."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            await _set(r, on=False)
            release = await _submit(r, *roles, sub="anna")
            assert await _tasks(r, *roles, sub="anna") == [f"flow:release:{release['id']}:reviewer"]
            own = await _review(r, release["id"], *roles, sub="anna")
            assert own.status_code == 200, own.text  # noqa: PLR2004
            assert own.json()["state"] == "approved"
            [decision] = own.json()["decisions"]
            assert (decision["person"], decision["selbstfreigabe"]) == ("P-anna", True)
            [detail] = await _decided(r)
            assert (detail["selbstfreigabe"], detail["four_eyes"]) == (True, False)
            # The evidence names the person who decided (SE-57).
            evidence = await r.env.pool.fetch("SELECT person, slot FROM flow_gov.approval_evidence")
            assert [(e["person"], e["slot"]) for e in evidence] == [("P-anna", "reviewer")]

    run(body())


def test_four_eyes_off_keeps_the_role_and_the_designation(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await _set(r, on=False)
            # Without the reviewer role the author decides nothing (server side).
            plain = await _submit(r, "flow-author", sub="arne")
            answer = await _review(r, plain["id"], "flow-author", sub="arne")
            assert (answer.status_code, answer.json()["code"]) == (403, "FLOW-ACCESS-NO-ROLE")
            # A designated slot needs the designation, also for the author.
            both = await _post(r, "/releases", {"definition": HELLO}, *AUTHOR, sub="anna")
            body = {"slot": "data_owner", "decision": "approve"}
            owner = await _post(
                r, f"/releases/{both.json()['id']}/decision", body, *AUTHOR, sub="anna"
            )
            assert (owner.status_code, owner.json()["code"]) == (
                403,
                "FLOW-RELEASE-NOT-DESIGNATED",
            ), owner.text

    run(body())


@pytest.mark.parametrize(("on", "kritis"), [(False, False), (True, False), (True, True)])
def test_the_designated_slots_of_the_own_version_follow_the_setting(
    dsn: str,  # noqa: F811
    on: bool,
    kritis: bool,
) -> None:
    """ADR 0205: an author who holds the designation decides the data owner
    slot of the own version, and one person fills several slots, only while
    four eyes are off; on (and always under kritis) it is the own work."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            await _set(r, on=on, kritis=kritis)
            # HELLO acts as a service account, so its use takes a slot too (ADR 0152).
            both = await _post(r, "/releases", {"definition": HELLO}, *AUTHOR, sub="anna")
            assert both.json()["slots"] == ["reviewer", "data_owner", "service_account"], both.text
            rid = both.json()["id"]
            await r.api.access.designate("data_owner", "P-anna", "/", actor="t")
            await r.api.access.designate("data_owner", "P-rita", "/", actor="t")
            decision = {"slot": "data_owner", "decision": "approve"}
            owner = await _post(r, f"/releases/{rid}/decision", decision, *AUTHOR, sub="anna")
            if on:
                assert (owner.status_code, owner.json()["code"]) == (
                    403,
                    "FLOW-ACCESS-OWN-WORK",
                ), owner.text
                # One person fills one slot: the reviewer is not the data owner.
                ben = await _review(r, rid, "flow-reviewer", sub="rita")
                assert ben.status_code == 200, ben.text  # noqa: PLR2004
                twice = await _post(
                    r, f"/releases/{rid}/decision", decision, "flow-reviewer", sub="rita"
                )
                assert (twice.status_code, twice.json()["code"]) == (
                    403,
                    "FLOW-RELEASE-SAME-PERSON",
                ), twice.text
                assert [d["selbstfreigabe"] for d in await _decided(r)] == [False]
                return
            assert owner.status_code == 200, owner.text  # noqa: PLR2004
            # The same person also reviews: two slots, each a self-approval.
            reviewed = await _review(r, rid, *AUTHOR, sub="anna")
            assert reviewed.status_code == 200, reviewed.text  # noqa: PLR2004
            decisions = {d["slot"]: d for d in reviewed.json()["decisions"]}
            assert {s: d["selbstfreigabe"] for s, d in decisions.items()} == {
                "data_owner": True,
                "reviewer": True,
            }
            assert [(d["slot"], d["selbstfreigabe"]) for d in await _decided(r)] == [
                ("data_owner", True),
                ("reviewer", True),
            ]

    run(body())


@pytest.mark.parametrize("effect", ["write", "send"])
@pytest.mark.parametrize(("on", "kritis"), [(False, False), (True, False), (True, True)])
def test_a_confidential_write_follows_the_setting(
    dsn: str,  # noqa: F811
    effect: str,
    on: bool,
    kritis: bool,
) -> None:
    """ADR 0205: a version that writes or sends data from the class
    confidential up needs a second person only while four eyes are on."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            await _set(r, on=on, kritis=kritis)
            release = await _submit(r, *AUTHOR, sub="anna")
            # What flow-control derived for a version that writes confidential data.
            await r.env.pool.execute(
                "UPDATE flow_api.releases SET risk_reasons = $2, capabilities = $3,"
                " untrusted_origin = true WHERE id = $1",
                release["id"],
                ["data_class:confidential", f"effect:{effect}"],
                [f"tool:demo/add:{effect}"],
            )
            own = await _review(r, release["id"], *AUTHOR, sub="anna")
            if on:
                assert await _tasks(r, *AUTHOR, sub="anna") == []
                _refused(own)
                done = await _review(r, release["id"], "flow-reviewer", sub="ben")
                assert done.json()["state"] == "approved", done.text
                return
            assert own.json()["state"] == "approved", own.text
            [detail] = await _decided(r)
            assert (detail["selbstfreigabe"], detail["four_eyes"]) == (True, False)

    run(body())


def test_flow_api_shows_the_setting_flow_control_recorded(dsn: str) -> None:  # noqa: F811
    """flow-control alone reads the catalog; flow-api reads what it recorded,
    and on while nothing is recorded (fail closed)."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            _follow(r, four_eyes.Setting(catalog=lambda: False))
            release = await _submit(r, *AUTHOR, sub="anna")
            assert await four_eyes.in_force(r.env.pool) is True
            assert await _tasks(r, *AUTHOR, sub="anna") == []
            assert await four_eyes.record(r.env.pool, on=False) is True
            assert await four_eyes.record(r.env.pool, on=False) is False
            assert await four_eyes.in_force(r.env.pool) is False
            assert await _tasks(r, *AUTHOR, sub="anna") == [
                f"flow:release:{release['id']}:reviewer"
            ]
            assert await four_eyes.record(r.env.pool, on=True) is True
            assert await four_eyes.in_force(r.env.pool) is True
            # Each change of what Flow follows is in the chain, with both values.
            entries, _ = await governance.load(r.env.pool)
            followed = [
                json.loads(e.body)
                for e in entries
                if json.loads(e.body)["action"] == "four_eyes.followed"
            ]
            assert [(f["detail"]["old"], f["detail"]["new"]) for f in followed] == [
                ("none", "off"),
                ("off", "on"),
            ]
            assert {f["actor"] for f in followed} == {"flow-control"}
            # flow-control decides on what it reads itself, not on the record.
            own = await _review(r, release["id"], *AUTHOR, sub="anna")
            assert own.json()["state"] == "approved", own.text

    run(body())
