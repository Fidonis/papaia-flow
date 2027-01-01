"""Break-glass in Flow and the support view (SE-27, SE-55, SE-63; ADR 0060).

T-35: break-glass for payloads by the administrator alone, a support view
without a reason or in a foreign folder are refused. The activating person
confirms the payloads only while four eyes are off (ADR 0205).
"""

from __future__ import annotations

import json
import uuid
from typing import Any

import pytest
from api_support import HELLO, ApiRig, api_rig, auth, classed
from engine_support import dsn, run  # noqa: F401 - fixture

from papaia_flow_access.model import FolderRole, SubjectKind
from papaia_flow_services import four_eyes
from papaia_flow_services.api import PREFIX
from papaia_flow_services.emergency import class_allowed, support_max_class
from papaia_flow_services.problems import ApiError

BEA = {"sub": "bea", "groups": ()}  # flow-breakglass, no binding
SUE = {"sub": "sue", "groups": ()}  # flow-user, folder role support
INACTIVE = "FLOW-ACCESS-NO-ROLE"


async def post(r: ApiRig, path: str, body: Any, *roles: str, **kw: Any) -> Any:
    return await r.http.post(
        PREFIX + path, json=body, headers=auth(*roles, key=str(uuid.uuid4()), **kw)
    )


async def get(r: ApiRig, path: str, *roles: str, **kw: Any) -> Any:
    return await r.http.get(PREFIX + path, headers=auth(*roles, **kw))


async def chain(r: ApiRig) -> list[dict[str, Any]]:
    rows = await r.env.pool.fetch("SELECT body FROM flow_gov.chain ORDER BY seq")
    return [json.loads(row["body"]) for row in rows]


def actions(entries: list[dict[str, Any]]) -> list[str]:
    return [e["action"] for e in entries]


def test_breakglass_needs_activation_and_a_second_person(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await r.apply()
            run_id = await r.start()
            # The realm role alone grants nothing.
            assert (await get(r, f"/runs/{run_id}", "flow-breakglass", **BEA)).json()[
                "code"
            ] == INACTIVE
            # T-35: the administrator cannot activate, a service account neither.
            admin = await post(r, "/breakglass", {"reason": "x", "minutes": 30}, "flow-admin")
            assert admin.status_code == 403  # noqa: PLR2004
            service = await post(
                r, "/breakglass", {"reason": "x", "minutes": 30}, "flow-breakglass", person=""
            )
            assert service.json()["detail"] == "person_required"
            long = await post(
                r, "/breakglass", {"reason": "x", "minutes": 241}, "flow-breakglass", **BEA
            )
            assert long.json()["detail"] == "too_long"
            blank = await post(
                r, "/breakglass", {"reason": " ", "minutes": 30}, "flow-breakglass", **BEA
            )
            assert blank.json()["detail"] == "reason_required"

            made = await post(
                r, "/breakglass", {"reason": "incident 7", "minutes": 30}, "flow-breakglass", **BEA
            )
            assert made.status_code == 201, made.text  # noqa: PLR2004
            activation = made.json()["id"]
            again = await post(
                r, "/breakglass", {"reason": "again", "minutes": 30}, "flow-breakglass", **BEA
            )
            assert again.json()["detail"] == "already_active"
            # Metadata now; payloads only after a second person.
            seen = (await get(r, f"/runs/{run_id}", "flow-breakglass", **BEA)).json()
            assert (seen["payload_view"], seen["input"]) == ("withheld", None)
            own = await post(
                r, f"/breakglass/{activation}/confirm", {"reason": "ok"}, "flow-breakglass", **BEA
            )
            assert own.json()["detail"] == "second_person"
            user = await post(r, f"/breakglass/{activation}/confirm", {"reason": "ok"}, "flow-user")
            assert user.status_code == 403  # noqa: PLR2004
            confirmed = await post(
                r,
                f"/breakglass/{activation}/confirm",
                {"reason": "seen ticket"},
                "flow-admin",
                sub="adm",
            )
            assert confirmed.status_code == 200, confirmed.text  # noqa: PLR2004
            assert confirmed.json()["payload_confirmed_by"] == "P-adm"
            full = (await get(r, f"/runs/{run_id}", "flow-breakglass", **BEA)).json()
            assert full["payload_view"] == "full"

            entries = await chain(r)
            activated = next(e for e in entries if e["action"] == "breakglass.activated")
            assert activated["detail"]["notify"] == ["isb", "dpo", "works_council"]
            # The free-text reason stays in Flow, not in the exported chain.
            assert "incident 7" not in json.dumps(entries)
            assert {"breakglass.payload_confirmed", "breakglass.payload_viewed"} <= set(
                actions(entries)
            )

            # Listing: own activations; the auditor sees all; others nothing.
            mine = (await get(r, "/breakglass", "flow-breakglass", **BEA)).json()
            assert [a["id"] for a in mine["activations"]] == [activation]
            assert len((await get(r, "/breakglass", "flow-auditor")).json()["activations"]) == 1
            assert (await get(r, "/breakglass", "flow-user")).status_code == 403  # noqa: PLR2004

            # Ending: only the person; afterwards the role grants nothing again.
            other = await post(r, f"/breakglass/{activation}/end", None, "flow-breakglass")
            assert other.status_code == 404  # noqa: PLR2004
            ended = await post(r, f"/breakglass/{activation}/end", None, "flow-breakglass", **BEA)
            assert ended.status_code == 200  # noqa: PLR2004
            assert (await get(r, f"/runs/{run_id}", "flow-breakglass", **BEA)).json()[
                "code"
            ] == INACTIVE

    run(body())


@pytest.mark.parametrize("mode", ["off", "on", "kritis"])
def test_the_activating_person_confirms_only_with_four_eyes_off(
    dsn: str,  # noqa: F811
    mode: str,
) -> None:
    """ADR 0205: flow-api follows what flow-control recorded."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            await r.apply()
            run_id = await r.start()
            setting = four_eyes.Setting(kritis=mode == "kritis", catalog=lambda: mode == "on")
            await four_eyes.record(r.env.pool, on=setting.on())
            made = await post(
                r, "/breakglass", {"reason": "incident", "minutes": 30}, "flow-breakglass", **BEA
            )
            activation = made.json()["id"]
            own = await post(
                r, f"/breakglass/{activation}/confirm", {"reason": "ok"}, "flow-breakglass", **BEA
            )
            if mode != "off":
                assert own.json()["detail"] == "second_person", own.text
                return
            assert own.status_code == 200, own.text  # noqa: PLR2004
            assert own.json()["payload_confirmed_by"] == "P-bea"
            full = (await get(r, f"/runs/{run_id}", "flow-breakglass", **BEA)).json()
            assert full["payload_view"] == "full"
            confirmed = next(
                e for e in await chain(r) if e["action"] == "breakglass.payload_confirmed"
            )
            assert confirmed["detail"]["selbstfreigabe"] is True

    run(body())


def test_breakglass_expires(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await r.apply()
            run_id = await r.start()
            made = await post(
                r, "/breakglass", {"reason": "incident", "minutes": 5}, "flow-breakglass", **BEA
            )
            await r.env.pool.execute(
                "UPDATE flow_access.breakglass SET created_at = now() - interval '2 hours',"
                " until = now() - interval '1 second' WHERE id = $1",
                made.json()["id"],
            )
            assert (await get(r, f"/runs/{run_id}", "flow-breakglass", **BEA)).json()[
                "code"
            ] == INACTIVE
            # A new activation closes the expired one.
            again = await post(
                r, "/breakglass", {"reason": "next", "minutes": 5}, "flow-breakglass", **BEA
            )
            assert again.status_code == 201, again.text  # noqa: PLR2004

    run(body())


def test_support_view_with_reason_in_own_folder(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await r.apply()
            run_id = await r.start()
            await r.api.access.bind(
                SubjectKind.PERSON, "P-sue", "/", FolderRole.SUPPORT, "dev", "rig"
            )
            before = (await get(r, f"/runs/{run_id}", "flow-user", **SUE)).json()
            assert (before["payload_view"], before["input"]) == ("withheld", None)
            # T-35: without a reason.
            blank = await post(
                r, f"/runs/{run_id}/support-view", {"reason": " "}, "flow-user", **SUE
            )
            assert blank.json()["detail"] == "reason_required"
            # T-35: a person without support in the folder does not even see the run.
            foreign = await post(
                r,
                f"/runs/{run_id}/support-view",
                {"reason": "x"},
                "flow-user",
                sub="sam",
                groups=(),
            )
            assert foreign.status_code == 404  # noqa: PLR2004
            opened = await post(
                r, f"/runs/{run_id}/support-view", {"reason": "ticket 42"}, "flow-user", **SUE
            )
            assert opened.status_code == 201, opened.text  # noqa: PLR2004
            assert opened.json()["data_class"] == "internal"
            after = (await get(r, f"/runs/{run_id}", "flow-user", **SUE)).json()
            assert after["payload_view"] == "full"
            entries = await chain(r)
            assert {"support.view_opened", "support.payload_viewed"} <= set(actions(entries))
            assert "ticket 42" not in json.dumps(entries)

            # After 60 minutes the view is closed again.
            await r.env.pool.execute(
                "UPDATE flow_access.support_views SET created_at = now() - interval '2 hours',"
                " until = now() - interval '61 minutes'"
            )
            late = (await get(r, f"/runs/{run_id}", "flow-user", **SUE)).json()
            assert late["payload_view"] == "withheld"

            # Monthly report for the auditor only.
            # Of the month the view now lies in: two hours ago can be the month before.
            month = await r.env.pool.fetchval(
                "SELECT to_char(created_at AT TIME ZONE 'UTC', 'YYYY-MM')"
                " FROM flow_access.support_views"
            )
            report = (await get(r, f"/support-views?month={month}", "flow-auditor")).json()
            assert list(report["counts"].values()) == [1]
            assert report["views"][0]["reason"] == "ticket 42"
            assert (await get(r, "/support-views", "flow-user", **SUE)).status_code == 403  # noqa: PLR2004
            bad = await get(r, "/support-views?month=2026-13", "flow-auditor")
            assert bad.json()["code"] == "FLOW-API-INVALID-REQUEST"

    run(body())


def test_support_view_respects_the_data_class_bound(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await r.apply(classed(HELLO, "employee"))
            run_id = await r.start()
            await r.api.access.bind(
                SubjectKind.PERSON, "P-sue", "/", FolderRole.SUPPORT, "dev", "rig"
            )
            refused = await post(
                r, f"/runs/{run_id}/support-view", {"reason": "ticket"}, "flow-user", **SUE
            )
            assert refused.json()["detail"] == "data_class"

    run(body())


def test_support_class_configuration() -> None:
    assert support_max_class(None, None) == "personal"
    assert support_max_class("employee", "DPO and works council, 2026-11-01") == "employee"
    with pytest.raises(ValueError, match="FLOW_SUPPORT_DECISION"):
        support_max_class("employee", "")
    with pytest.raises(ValueError, match="data class"):
        support_max_class("secret", None)
    assert class_allowed("personal", "personal")
    assert not class_allowed("employee", "personal")
    assert not class_allowed("unknown", "professional_secret")


def test_installation_switches_only_under_breakglass(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            switch = {"scope": "provider:demo", "on": True, "reason": "incident"}
            admin = await post(r, "/switches", switch, "flow-admin", sub="adm")
            assert admin.status_code == 403  # noqa: PLR2004
            made = await post(
                r, "/breakglass", {"reason": "incident", "minutes": 30}, "flow-breakglass", **BEA
            )
            assert made.status_code == 201  # noqa: PLR2004
            on = await post(r, "/switches", switch, "flow-breakglass", **BEA)
            assert on.status_code == 200, on.text  # noqa: PLR2004
            assert "provider:demo" in await r.env.layer.kill_switches()
            off = await post(r, "/switches", {**switch, "on": False}, "flow-breakglass", **BEA)
            assert off.status_code == 200, off.text  # noqa: PLR2004
            # The global switch of a restore hold stays for flow-restore release.
            await r.env.pool.execute("UPDATE flow_gov.hold SET held = true")
            glob = {"scope": "global", "on": False, "reason": "incident"}
            held = await post(r, "/switches", glob, "flow-breakglass", **BEA)
            assert held.json()["code"] == "FLOW-API-CONFLICT"
            # flow-control checks the activation itself.
            await r.env.pool.execute(
                "UPDATE flow_access.breakglass SET ended_at = now(), ended_by = 'x'"
            )
            args = {"scope": "global", "on": True, "reason": "x", "actor": "P-bea"}
            with pytest.raises(ApiError) as refused:
                await r.api.control.send("kill_switch", args, uuid.uuid4().hex * 2)
            assert refused.value.code == "FLOW-ACCESS-BREAKGLASS-INACTIVE"

    run(body())
