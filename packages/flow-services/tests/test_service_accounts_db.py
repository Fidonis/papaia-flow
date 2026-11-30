"""Rights on service accounts and the release path that names one (FL-14;
FLO-27-A4, FLO-27-A5; ADR 0152).

Needs ``FLOW_TEST_DSN`` (``make test-db``).
"""

from __future__ import annotations

import json
import uuid
from typing import Any

import pytest
from api_support import ALL, HELLO, ApiRig, api_rig, auth
from engine_support import dsn, run  # noqa: F401 - fixture

from papaia_flow_services import governance
from papaia_flow_services.api import PREFIX
from papaia_flow_services.problems import ApiError
from papaia_flow_services.service_accounts import (
    SLOT,
    ServiceAccountError,
    ServiceAccountRights,
)

D1 = "svc-flow-restricted"
WITH_D1 = HELLO.replace("identity: svc-flow-demo", f"identity: {D1}")


async def post(r: ApiRig, path: str, body: Any, *roles: str, sub: str, **kw: Any) -> Any:
    return await r.http.post(
        PREFIX + path, json=body, headers=auth(*roles, sub=sub, key=str(uuid.uuid4()), **kw)
    )


async def get(r: ApiRig, path: str, *roles: str, sub: str) -> Any:
    return await r.http.get(PREFIX + path, headers=auth(*roles, sub=sub))


def test_rights_are_granted_revoked_and_recorded(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            rights = ServiceAccountRights(r.env.pool)
            use = await rights.grant(D1, "use", "group", "/flow/team", "dev", actor="P-adm")
            await rights.grant(D1, "assign", "person", "P-dora", "dev", actor="P-adm")
            with pytest.raises(ServiceAccountError) as twice:
                await rights.grant(D1, "use", "group", "/flow/team", "dev", actor="P-adm")
            assert twice.value.code == "FLOW-API-CONFLICT"
            with pytest.raises(ServiceAccountError):
                await rights.grant(D1, "assign", "group", "/flow/team", "dev", actor="P-adm")
            usable = await rights.usable(
                service=False,
                subject="u",
                person_id="P-x",
                groups=["/flow/team"],
                environment="dev",
            )
            assert D1 in usable
            other_env = await rights.usable(
                service=False,
                subject="u",
                person_id="P-x",
                groups=["/flow/team"],
                environment="prod",
            )
            assert D1 not in other_env
            async with r.env.pool.acquire() as con:
                assert await rights.may_assign(con, D1, "P-dora", "dev")
                assert not await rights.may_assign(con, D1, "P-x", "dev")
                assert not await rights.may_assign(con, D1, "", "dev")
            assert await rights.revoke(use, actor="P-adm")
            assert not await rights.revoke(use, actor="P-adm")
            assert [x["right"] for x in await rights.of_account(D1)] == ["assign"]
            entries, _ = await governance.load(r.env.pool)
            bodies = [json.loads(e.body) for e in entries]
            actions = [b["action"] for b in bodies if D1 in str(b["object"])]
            assert actions == [
                "service_account_right.granted",
                "service_account_right.granted",
                "service_account_right.revoked",
            ]
            # The revocation says which environment's right it ended.
            revoked = [b for b in bodies if b["action"] == "service_account_right.revoked"]
            assert revoked[0]["detail"]["environment"] == "dev"

    run(body())


def test_an_account_without_a_right_of_use_is_not_offered_and_refused(dsn: str) -> None:  # noqa: F811
    """FLO-27-A5: Anna may not use D1: not offered; draft and release 403."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            listed = await get(r, "/service-accounts", "flow-author", sub="anna")
            assert listed.status_code == 200  # noqa: PLR2004
            assert D1 not in listed.json()["service_accounts"]
            assert "svc-flow-demo" in listed.json()["service_accounts"]
            for body in ({"definition": WITH_D1, "state": "draft"},):
                draft = await post(r, "/workflows", body, "flow-author", sub="anna")
                assert (draft.status_code, draft.json()["code"]) == (
                    403,
                    "FLOW-SERVICE-ACCOUNT-NOT-ALLOWED",
                )
            release = await post(r, "/releases", {"definition": WITH_D1}, "flow-author", sub="anna")
            assert (release.status_code, release.json()["code"]) == (
                403,
                "FLOW-SERVICE-ACCOUNT-NOT-ALLOWED",
            )
            # flow-admin is no exception: the right of use decides.
            admin = await post(
                r, "/workflows", {"definition": WITH_D1, "state": "draft"}, "flow-admin", sub="adm"
            )
            assert admin.json()["code"] == "FLOW-SERVICE-ACCOUNT-NOT-ALLOWED"

    run(body())


def test_a_release_with_an_account_is_approved_by_a_person_who_may_assign_it(dsn: str) -> None:  # noqa: F811
    """FLO-27-A4: submission needs a second person with the right to assign
    D1; the run acts as D1 and its view names D1."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            granted = await post(
                r,
                f"/service-accounts/{D1}/rights",
                {"right": "use", "kind": "person", "subject": "P-anna"},
                "flow-admin",
                sub="adm",
            )
            assert granted.status_code == 201, granted.text  # noqa: PLR2004
            await post(
                r,
                f"/service-accounts/{D1}/rights",
                {"right": "assign", "kind": "person", "subject": "P-dora"},
                "flow-admin",
                sub="adm",
            )
            unknown = await post(
                r,
                f"/service-accounts/{D1}/rights",
                {"right": "use", "kind": "person", "subject": "P-x", "note": "x"},
                "flow-admin",
                sub="adm",
            )
            assert unknown.json()["code"] == "FLOW-API-INVALID-REQUEST"
            by_author = await post(
                r,
                f"/service-accounts/{D1}/rights",
                {"right": "use", "kind": "person", "subject": "P-anna"},
                "flow-author",
                sub="anna",
            )
            assert by_author.status_code == 403  # noqa: PLR2004
            listed = await get(r, "/service-accounts", "flow-author", sub="anna")
            assert D1 in listed.json()["service_accounts"]

            submitted = await post(
                r, "/releases", {"definition": WITH_D1}, "flow-author", sub="anna"
            )
            assert submitted.status_code == 201, submitted.text  # noqa: PLR2004
            release = submitted.json()
            assert SLOT in release["slots"] and "self" not in release["slots"]
            rid = release["id"]

            async def decide(slot: str, sub: str) -> Any:
                body = {"slot": slot, "decision": "approve"}
                return await post(r, f"/releases/{rid}/decision", body, "flow-reviewer", sub=sub)

            assert (await decide(SLOT, "anna")).json()["code"] == "FLOW-ACCESS-OWN-WORK"
            assert (await decide(SLOT, "rev")).json()["code"] == "FLOW-RELEASE-NOT-DESIGNATED"
            # The rig's assigner of the other accounts may not assign D1.
            assert (await decide(SLOT, "sao")).json()["code"] == "FLOW-RELEASE-NOT-DESIGNATED"
            assert (await decide("reviewer", "rev")).status_code == 200  # noqa: PLR2004
            assert (await decide("data_owner", "dob")).json()["state"] == "submitted"
            done = await decide(SLOT, "dora")
            assert done.status_code == 200, done.text  # noqa: PLR2004
            assert done.json()["state"] == "approved"

            activated = await post(r, f"/releases/{rid}/activate", None, "flow-operator", sub="o")
            assert activated.status_code == 201, activated.text  # noqa: PLR2004
            started = await post(r, "/runs", {"workflow": "hello"}, "flow-user", sub="u-1")
            assert started.status_code == 201, started.text  # noqa: PLR2004
            view = await get(r, f"/runs/{started.json()['run_id']}", "flow-operator", sub="o")
            identity = view.json()["identity"]
            # The run view names the identity as the console shows it (FL-07).
            assert (identity["kind"], identity["subject"]) == ("service", D1)

    run(body())


def test_a_release_with_an_account_takes_no_express_path(dsn: str) -> None:  # noqa: F811
    """FLO-27-A4 with SE-56 d: an express submission naming an account is
    refused at flow-api and at flow-control, and a reviewer alone never
    brings a release naming an account to ``approved``."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            sent = await post(
                r, "/releases", {"definition": HELLO, "express": True}, "flow-author", sub="anna"
            )
            assert (sent.status_code, sent.json()["code"]) == (
                409,
                "FLOW-RELEASE-EXPRESS-NOT-ALLOWED",
            )
            args = {
                "definition": HELLO,
                "actor": "P-anna",
                "person": "P-anna",
                "service": False,
                "use_rights": [],
                "service_accounts": ["svc-flow-demo"],
                "express": True,
            }
            with pytest.raises(ApiError) as refused:
                await r.api.control.send("submit_release", args, "e" * 64)
            assert refused.value.code == "FLOW-RELEASE-EXPRESS-NOT-ALLOWED"
            assert await r.env.pool.fetchval("SELECT count(*) FROM flow_api.releases") == 0

            # Even a release marked express in the store needs the assigner.
            release = await post(r, "/releases", {"definition": HELLO}, "flow-author", sub="anna")
            rid = release.json()["id"]
            await r.env.pool.execute(
                "UPDATE flow_api.releases SET express = true WHERE id = $1", rid
            )
            body = {"slot": "reviewer", "decision": "approve"}
            alone = await post(r, f"/releases/{rid}/decision", body, "flow-reviewer", sub="rev")
            assert alone.status_code == 200, alone.text  # noqa: PLR2004
            assert alone.json()["state"] == "submitted"

    run(body())


def test_without_a_right_of_use_a_group_member_cannot_name_the_account(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            rights = ServiceAccountRights(r.env.pool)
            right = await rights.grant(D1, "use", "group", ALL, "dev", actor="P-adm")
            ok = await post(
                r,
                "/workflows",
                {"definition": WITH_D1, "state": "draft"},
                "flow-author",
                sub="anna",
            )
            assert ok.status_code == 201, ok.text  # noqa: PLR2004
            revoked = await post(
                r, f"/service-account-rights/{right}/revoke", None, "flow-admin", sub="adm"
            )
            assert revoked.status_code == 200, revoked.text  # noqa: PLR2004
            again = await post(
                r,
                "/workflows",
                {"definition": WITH_D1, "state": "draft"},
                "flow-author",
                sub="anna",
            )
            assert again.json()["code"] == "FLOW-SERVICE-ACCOUNT-NOT-ALLOWED"

    run(body())
