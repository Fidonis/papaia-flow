"""Release of a catalog entry per function under the four-eyes setting
(FLO-58-A1/A2, Ä-54, FLO-07, OPS-18-A4; ADR 0174): an entry stays
"Vorschlag" until it is released; the release at install releases what the
policy allows and keeps every other function a proposal; with four eyes on
only a second person releases, never the one who asked; with them off one
person releases and the chain flags ``selbstfreigabe``. The settings page
shows the settings in force. Needs ``FLOW_TEST_DSN``."""

from __future__ import annotations

import copy
import json
import uuid
from pathlib import Path
from typing import Any

import pytest
from api_support import ApiRig, api_rig, auth
from engine_support import dsn, run  # noqa: F401 - fixture
from link_support import CRM, write_addon
from test_cli import aflow, bridge

from papaia_flow_services import four_eyes, governance, link_install, links
from papaia_flow_services.api import PREFIX
from papaia_flow_services.commands import LocalControl

ADDON = "crm-standin"
INSIDE = {"FLOW_LINK_INTERNAL_HOSTS": "crm-standin"}
ON = {**INSIDE, "FLOW_LINK_APPROVE_AT_INSTALL": "on"}
OK = 200


def _links(r: ApiRig, *, four_eyes_on: bool, **settings: str) -> links.Links:
    control = r.api.control
    assert isinstance(control, LocalControl)  # noqa: S101 - the rig builds it
    registry = control.links
    registry.install = link_install.policy_from({**ON, **settings})
    registry.four_eyes = lambda: four_eyes_on
    return registry


async def _shown(r: ApiRig) -> dict[str, Any]:
    answer = await r.http.get(f"{PREFIX}/links/{ADDON}", headers=auth("flow-admin"))
    assert answer.status_code == OK, answer.text
    shown: dict[str, Any] = answer.json()
    return shown


def _states(shown: dict[str, Any]) -> dict[str, str]:
    return {f["name"]: f["state"] for f in shown["functions"]}


async def _install(r: ApiRig, sub: str = "adm") -> Any:
    shown = await _shown(r)
    return await r.http.post(
        f"{PREFIX}/links/{ADDON}/install-approval",
        json={
            "declaration_digest": shown["declaration_digest"],
            "addon_version": shown["addon_version"],
        },
        headers=auth("flow-admin", "flow-reviewer", sub=sub, key=str(uuid.uuid4())),
    )


async def _decide(
    r: ApiRig,
    sub: str,
    functions: list[str] | None = None,
    roles: tuple[str, ...] = ("flow-reviewer",),
    **extra: Any,
) -> Any:
    shown = await _shown(r)
    body: dict[str, Any] = {
        "decision": "approve",
        "reason": "checked",
        "declaration_digest": shown["decision_digest"],
        **extra,
    }
    if functions is not None:
        body["functions"] = functions
    return await r.http.post(
        f"{PREFIX}/links/{ADDON}/decision",
        json=body,
        headers=auth(*roles, sub=sub, key=str(uuid.uuid4())),
    )


async def _entries(r: ApiRig, action: str) -> list[dict[str, Any]]:
    entries, _ = await governance.load(r.env.pool)
    bodies = [json.loads(e.body) for e in entries]
    return [b for b in bodies if b["action"] == action]


def test_the_release_at_install_keeps_a_write_above_internal_a_proposal(
    dsn: str,  # noqa: F811
    tmp_path: Path,
) -> None:
    """FLO-58-A2: the switch on, an add-on with a write tool above
    ``internal``: that part stays a proposal, the read is released."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            registry = _links(r, four_eyes_on=False)
            write_addon(tmp_path, ADDON, CRM)  # add_note writes up to personal
            await registry.scan(tmp_path)
            assert _states(await _shown(r)) == {
                "add_note": "proposed",
                "find-customer": "proposed",
            }
            answer = await _install(r)
            assert answer.status_code == OK, answer.text
            assert answer.json() == {
                "addon": ADDON,
                "state": "active",
                "pending": True,
                "approved_at_install": True,
                "reasons": ["data_class:add_note"],
                "widened": [],
                "released_by": ["P-adm"],
                "selbstfreigabe": True,
                "functions": ["find-customer"],
                "kept": ["add_note"],
            }
            shown = await _shown(r)
            assert _states(shown) == {"add_note": "proposed", "find-customer": "released"}
            assert (shown["state"], shown["pending"]) == ("active", True)
            assert shown["types"] == ["crm_standin/find_customer@1"]
            [entry] = await _entries(r, "link.approved_at_install")
            assert (entry["detail"]["functions"], entry["detail"]["kept"]) == (
                ["find-customer"],
                ["add_note"],
            )
            # The kept part is released later, by a decision of its own.
            done = await _decide(r, "rev", ["add_note"])
            assert done.status_code == OK, done.text
            assert done.json() == {
                "addon": ADDON,
                "state": "active",
                "pending": False,
                "released_by": ["P-rev"],
                "selbstfreigabe": True,
                "functions": ["add_note"],
                "kept": [],
            }
            shown = await _shown(r)
            assert _states(shown) == {"add_note": "released", "find-customer": "released"}
            assert shown["approved_digest"] == shown["declaration_digest"]
            assert shown["types"] == ["crm_standin/add_note@1", "crm_standin/find_customer@1"]

    run(body())


def test_the_release_at_install_switched_off_keeps_the_entry_a_proposal(
    dsn: str,  # noqa: F811
    tmp_path: Path,
) -> None:
    """FLO-58-A1 (Ä-54): the switch off, the entry stays a proposal until it
    is released; with four eyes on only by a second person."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            registry = _links(r, four_eyes_on=True, FLOW_LINK_APPROVE_AT_INSTALL="off")
            write_addon(tmp_path, ADDON, CRM)
            await registry.scan(tmp_path)
            answer = (await _install(r)).json()
            assert (answer["approved_at_install"], answer["reasons"]) == (False, ["switched_off"])
            assert set(_states(await _shown(r)).values()) == {"proposed"}
            # The first person asks for one function; that one is requested.
            asked = await _decide(
                r, "adm", ["find-customer"], roles=("flow-admin", "flow-reviewer")
            )
            assert asked.status_code == OK, asked.text
            assert asked.json() == {
                "addon": ADDON,
                "state": "proposed",
                "pending": True,
                "awaiting": "second_person",
                "reasons": ["four_eyes"],
                "requested_by": "P-adm",
                "functions": ["find-customer"],
            }
            shown = await _shown(r)
            assert _states(shown) == {"add_note": "proposed", "find-customer": "requested"}
            assert shown["release_requested_functions"] == ["find-customer"]
            # Self-release refused, also as administrator (Ä-54).
            same = await _decide(r, "adm", ["find-customer"], roles=("flow-admin", "flow-reviewer"))
            assert (same.status_code, same.json()["code"]) == (403, "FLOW-LINK-SAME-PERSON")
            assert (await _shown(r))["state"] == "proposed"
            # The second person releases what was asked for: both in the chain.
            done = await _decide(r, "rev", ["find-customer"])
            assert done.status_code == OK, done.text
            assert (done.json()["released_by"], done.json()["selbstfreigabe"]) == (
                ["P-adm", "P-rev"],
                False,
            )
            [released] = await _entries(r, "link.released")
            assert released["detail"]["persons"] == ["P-adm", "P-rev"]
            assert released["detail"]["functions"] == ["find-customer"]
            assert released["detail"]["kept"] == ["add_note"]
            assert released["detail"]["selbstfreigabe"] is False
            assert _states(await _shown(r)) == {
                "add_note": "proposed",
                "find-customer": "released",
            }

    run(body())


def test_a_second_person_who_names_other_functions_asks_anew(
    dsn: str,  # noqa: F811
    tmp_path: Path,
) -> None:
    async def body() -> None:
        async with api_rig(dsn) as r:
            registry = _links(r, four_eyes_on=True)
            write_addon(tmp_path, ADDON, CRM)
            await registry.scan(tmp_path)
            await _decide(r, "rev", ["find-customer"])
            other = await _decide(r, "rev2")
            assert other.json()["awaiting"] == "second_person"
            assert other.json()["requested_by"] == "P-rev2"
            assert other.json()["functions"] == ["add_note", "find-customer"]
            done = await _decide(r, "rev")
            assert done.json()["released_by"] == ["P-rev2", "P-rev"]
            assert done.json()["pending"] is False

    run(body())


def test_a_confidential_write_needs_two_persons_also_with_four_eyes_off(
    dsn: str,  # noqa: F811
    tmp_path: Path,
) -> None:
    async def body() -> None:
        async with api_rig(dsn) as r:
            registry = _links(r, four_eyes_on=False)
            declaration = copy.deepcopy(CRM)
            declaration["actions"][0]["data_class_max"] = "confidential"
            write_addon(tmp_path, ADDON, declaration)
            await registry.scan(tmp_path)
            # The read alone: one person, flagged.
            alone = await _decide(r, "rev", ["find-customer"])
            assert (alone.json()["released_by"], alone.json()["selbstfreigabe"]) == (
                ["P-rev"],
                True,
            )
            asked = await _decide(r, "rev", ["add_note"])
            assert asked.json()["reasons"] == ["confidential_write:add_note"]
            same = await _decide(r, "rev", ["add_note"])
            assert same.status_code == 403  # noqa: PLR2004
            done = await _decide(r, "rev2", ["add_note"])
            assert done.json()["released_by"] == ["P-rev", "P-rev2"]

    run(body())


@pytest.mark.parametrize(
    ("extra", "functions"),
    [
        ({"unknown": 1}, None),
        ({}, ["no-such-function"]),
        ({}, ["find-customer", "find-customer"]),
        ({}, []),
        ({}, "find-customer"),
        ({}, [7]),
        ({"decision": "reject"}, ["find-customer"]),
    ],
)
def test_the_decision_checks_its_fields(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    extra: dict[str, Any],
    functions: Any,
) -> None:
    async def body() -> None:
        async with api_rig(dsn) as r:
            registry = _links(r, four_eyes_on=False)
            write_addon(tmp_path, ADDON, CRM)
            await registry.scan(tmp_path)
            answer = await _decide(r, "rev", functions, **extra)
            assert (answer.status_code, answer.json()["code"]) == (
                400,
                "FLOW-API-INVALID-REQUEST",
            )
            assert (await _shown(r))["state"] == "proposed"
            assert await _entries(r, "link.released") == []

    run(body())


def test_a_released_function_is_not_released_again(
    dsn: str,  # noqa: F811
    tmp_path: Path,
) -> None:
    async def body() -> None:
        async with api_rig(dsn) as r:
            registry = _links(r, four_eyes_on=False)
            write_addon(tmp_path, ADDON, CRM)
            await registry.scan(tmp_path)
            assert (await _decide(r, "rev", ["find-customer"])).status_code == OK
            again = await _decide(r, "rev", ["find-customer"])
            assert (again.status_code, again.json()["code"]) == (409, "FLOW-LINK-NOT-PROPOSED")

    run(body())


def test_the_settings_page_shows_the_settings_in_force(dsn: str) -> None:  # noqa: F811
    """FLO-58-A2: the settings page names the four-eyes setting and the
    release at install that flow-control follows."""

    async def body() -> None:
        async with api_rig(dsn) as r:

            async def approvals() -> dict[str, str]:
                answer = await r.http.get(
                    f"{PREFIX}/admin/settings", headers=auth("flow-admin", sub="dana")
                )
                assert answer.status_code == OK, answer.text
                shown: dict[str, str] = answer.json()["approvals"]
                return shown

            # Nothing recorded: four eyes on (fail closed), release at install off.
            assert await approvals() == {"four_eyes": "on", "release_at_install": "off"}
            assert await four_eyes.record(r.env.pool, on=False, release_at_install=True)
            assert await approvals() == {"four_eyes": "off", "release_at_install": "on"}
            assert not await four_eyes.record(r.env.pool, on=False, release_at_install=True)
            assert await four_eyes.record(r.env.pool, on=False, release_at_install=False)
            assert await approvals() == {"four_eyes": "off", "release_at_install": "off"}
            followed = await _entries(r, "release_at_install.followed")
            assert [(f["detail"]["old"], f["detail"]["new"]) for f in followed] == [
                ("none", "on"),
                ("on", "off"),
            ]

    run(body())


def test_flow_link_approve_releases_one_function_from_the_command_line(
    dsn: str,  # noqa: F811
    tmp_path: Path,
) -> None:
    async def body() -> None:
        async with api_rig(dsn) as r:
            registry = _links(r, four_eyes_on=False)
            write_addon(tmp_path, ADDON, CRM)
            await registry.scan(tmp_path)
            shown = await _shown(r)
            reviewer = bridge(r, "flow-reviewer", sub="rev")
            args = ("link", "approve", ADDON, "--digest", shown["decision_digest"])
            status, out, _ = await aflow(
                *args, "--reason", "read only", "--function", "find-customer", http=reviewer
            )
            assert (status, out["functions"], out["kept"]) == (0, ["find-customer"], ["add_note"])
            status, _, err = await aflow(
                *args,
                "--reason",
                "x",
                "--at-install",
                "--addon-version",
                "1.2.0",
                "--function",
                "add_note",
                http=reviewer,
            )
            assert (status, "--function" in err) == (2, True)

    run(body())
