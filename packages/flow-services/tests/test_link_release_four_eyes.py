"""Release of a link with four eyes (FL-20, FLO-58, E-18, Ä-54; ADR 0141):
with the setting on (always under ``kritis``) a second person releases what
a first one asked for, never the same person; with it off one person
releases alone and the chain flags ``selbstfreigabe: true``, whatever the
data class of a function (ADR 0205). Checked against stand-in add-on directories. Needs
``FLOW_TEST_DSN``."""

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

from papaia_flow_services import governance, link_install, links
from papaia_flow_services.api import PREFIX
from papaia_flow_services.commands import LocalControl

ADDON = "crm-standin"
INSIDE = {"FLOW_LINK_INTERNAL_HOSTS": "crm-standin"}
ON = {**INSIDE, "FLOW_LINK_APPROVE_AT_INSTALL": "on"}


def _crm(add_note: str = "internal") -> dict[str, Any]:
    declaration = copy.deepcopy(CRM)
    declaration["actions"][0]["data_class_max"] = add_note
    return declaration


def _links(r: ApiRig, four_eyes: bool, **settings: str) -> links.Links:
    control = r.api.control
    assert isinstance(control, LocalControl)  # noqa: S101 - the rig builds it
    registry = control.links
    registry.install = link_install.policy_from({**ON, **settings})
    registry.four_eyes = lambda: four_eyes
    return registry


async def _shown(r: ApiRig) -> dict[str, Any]:
    answer = await r.http.get(f"{PREFIX}/links/{ADDON}", headers=auth("flow-admin"))
    assert answer.status_code == 200, answer.text  # noqa: PLR2004
    shown: dict[str, Any] = answer.json()
    return shown


async def _install(r: ApiRig, sub: str = "adm", roles: tuple[str, ...] = ("flow-admin",)) -> Any:
    shown = await _shown(r)
    return await r.http.post(
        f"{PREFIX}/links/{ADDON}/install-approval",
        json={
            "declaration_digest": shown["declaration_digest"],
            "addon_version": shown["addon_version"],
            "reason": "installed",
        },
        headers=auth(*roles, sub=sub, key=str(uuid.uuid4())),
    )


async def _decide(
    r: ApiRig,
    sub: str,
    decision: str = "approve",
    roles: tuple[str, ...] = ("flow-reviewer",),
) -> Any:
    shown = await _shown(r)
    return await r.http.post(
        f"{PREFIX}/links/{ADDON}/decision",
        json={
            "decision": decision,
            "reason": "checked",
            "declaration_digest": shown["decision_digest"],
        },
        headers=auth(*roles, sub=sub, key=str(uuid.uuid4())),
    )


async def _entries(r: ApiRig, action: str) -> list[dict[str, Any]]:
    entries, _ = await governance.load(r.env.pool)
    bodies = [json.loads(e.body) for e in entries]
    return [b for b in bodies if b["action"] == action]


def _refused_as_same_person(answer: Any) -> None:
    assert (answer.status_code, answer.json()["code"]) == (403, "FLOW-LINK-SAME-PERSON")


def test_four_eyes_on_refuses_a_release_by_the_person_who_asked(
    dsn: str,  # noqa: F811
    tmp_path: Path,
) -> None:
    async def body() -> None:
        async with api_rig(dsn) as r:
            _links(r, four_eyes=True)
            write_addon(tmp_path, ADDON, _crm())
            await control_scan(r, tmp_path)
            digest = (await _shown(r))["declaration_digest"]
            # The installing administrator asks; nothing is released yet.
            asked = await _install(r, roles=("flow-admin", "flow-reviewer"))
            assert asked.status_code == 200, asked.text  # noqa: PLR2004
            assert asked.json() == {
                "addon": ADDON,
                "state": "proposed",
                "pending": True,
                "approved_at_install": False,
                "reasons": ["four_eyes"],
                "widened": [],
                "awaiting": "second_person",
                "requested_by": "P-adm",
                "functions": ["add_note", "find-customer"],
            }
            shown = await _shown(r)
            assert (shown["state"], shown["release_requested_by"]) == ("proposed", "P-adm")
            [request] = await _entries(r, "link.release_requested")
            assert (request["actor"], request["detail"]) == (
                "P-adm",
                {
                    "digest": digest,
                    "reasons": ["four_eyes"],
                    "at_install": True,
                    "functions": ["add_note", "find-customer"],
                },
            )
            # The same person, also as reviewer and administrator: refused (Ä-54).
            _refused_as_same_person(await _decide(r, "adm", roles=("flow-admin", "flow-reviewer")))
            assert (await _shown(r))["state"] == "proposed"
            assert await _entries(r, "link.released") == []
            # A second person releases.
            done = await _decide(r, "rev")
            assert done.status_code == 200, done.text  # noqa: PLR2004
            assert done.json() == {
                "addon": ADDON,
                "state": "active",
                "pending": False,
                "released_by": ["P-adm", "P-rev"],
                "selbstfreigabe": False,
                "functions": ["add_note", "find-customer"],
                "kept": [],
            }
            [released] = await _entries(r, "link.released")
            assert (released["actor"], released["detail"]) == (
                "P-rev",
                {
                    "digest": digest,
                    "version": "1.2.0",
                    "persons": ["P-adm", "P-rev"],
                    "four_eyes": True,
                    "selbstfreigabe": False,
                    "at_install": False,
                    "functions": ["add_note", "find-customer"],
                    "kept": [],
                },
            )
            assert (await _shown(r))["release_requested_by"] is None

    run(body())


def test_four_eyes_on_needs_two_persons_on_the_decision_route(
    dsn: str,  # noqa: F811
    tmp_path: Path,
) -> None:
    async def body() -> None:
        async with api_rig(dsn) as r:
            registry = _links(r, four_eyes=True)
            write_addon(tmp_path, ADDON, _crm())
            await registry.scan(tmp_path)
            first = await _decide(r, "rev")
            assert first.status_code == 200, first.text  # noqa: PLR2004
            assert first.json() == {
                "addon": ADDON,
                "state": "proposed",
                "pending": True,
                "awaiting": "second_person",
                "reasons": ["four_eyes"],
                "requested_by": "P-rev",
                "functions": ["add_note", "find-customer"],
            }
            _refused_as_same_person(await _decide(r, "rev"))
            # A rejection by anybody ends the request.
            rejected = await _decide(r, "rev2", decision="reject")
            assert rejected.status_code == 200, rejected.text  # noqa: PLR2004
            assert (await _shown(r))["release_requested_by"] is None

            # A changed declaration is a new proposal: an earlier request
            # never counts for it.
            write_addon(tmp_path, ADDON, _crm(add_note="public"), version="1.3.0")
            assert await registry.scan(tmp_path) == {"proposed": 1}
            assert (await _decide(r, "rev")).json()["awaiting"] == "second_person"
            write_addon(tmp_path, ADDON, _crm(add_note="partner_contact"), version="1.4.0")
            assert await registry.scan(tmp_path) == {"proposed": 1}
            assert (await _shown(r))["release_requested_by"] is None
            assert (await _decide(r, "rev2")).json()["awaiting"] == "second_person"
            done = await _decide(r, "rev")
            assert done.json()["released_by"] == ["P-rev2", "P-rev"]

    run(body())


def test_four_eyes_off_one_person_releases_and_the_chain_flags_it(
    dsn: str,  # noqa: F811
    tmp_path: Path,
) -> None:
    async def body() -> None:
        async with api_rig(dsn) as r:
            registry = _links(r, four_eyes=False)
            write_addon(tmp_path, ADDON, _crm())
            await registry.scan(tmp_path)
            digest = (await _shown(r))["declaration_digest"]
            done = await _install(r)
            assert done.status_code == 200, done.text  # noqa: PLR2004
            assert (done.json()["approved_at_install"], done.json()["selbstfreigabe"]) == (
                True,
                True,
            )
            [entry] = await _entries(r, "link.approved_at_install")
            assert entry["actor"] == "P-adm"
            assert entry["detail"] == {
                "digest": digest,
                "version": "1.2.0",
                "person": "P-adm",
                "persons": ["P-adm"],
                "ceiling": "internal",
                "widened": [],
                "four_eyes": False,
                "selbstfreigabe": True,
                "functions": ["add_note", "find-customer"],
                "kept": [],
            }

            # The decision route: one reviewer alone, flagged as well.
            write_addon(tmp_path, ADDON, _crm(add_note="public"), version="1.3.0")
            await registry.scan(tmp_path)
            alone = await _decide(r, "rev")
            assert alone.json() == {
                "addon": ADDON,
                "state": "active",
                "pending": False,
                "released_by": ["P-rev"],
                "selbstfreigabe": True,
                "functions": ["add_note"],
                "kept": [],
            }
            [released] = await _entries(r, "link.released")
            assert released["detail"]["selbstfreigabe"] is True
            assert (await _shown(r))["approved_by"] == "P-rev"

    run(body())


def test_the_release_at_install_is_off_by_default_and_the_entry_stays_a_proposal(
    dsn: str,  # noqa: F811
    tmp_path: Path,
) -> None:
    async def body() -> None:
        async with api_rig(dsn) as r:
            registry = _links(r, four_eyes=False, FLOW_LINK_APPROVE_AT_INSTALL="")
            write_addon(tmp_path, ADDON, _crm())
            await registry.scan(tmp_path)
            answer = (await _install(r)).json()
            assert (answer["approved_at_install"], answer["reasons"]) == (False, ["switched_off"])
            shown = await _shown(r)
            assert (shown["state"], shown["release_requested_by"]) == ("proposed", None)
            assert await _entries(r, "link.release_requested") == []

    run(body())


@pytest.mark.parametrize("mode", ["off", "on", "kritis"])
def test_a_confidential_write_follows_the_setting(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    mode: str,
) -> None:
    """ADR 0205: a write function from the class confidential up is released
    by one person while four eyes are off, by two while on or under kritis."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            profile = {"FLOW_SECURITY_PROFILE": "kritis"} if mode == "kritis" else {}
            registry = _links(r, four_eyes=mode == "on", FLOW_LINK_APPROVE_AT_INSTALL="", **profile)
            write_addon(tmp_path, ADDON, _crm(add_note="confidential"))
            await registry.scan(tmp_path)
            first = await _decide(r, "adm", roles=("flow-admin", "flow-reviewer"))
            assert first.status_code == 200, first.text  # noqa: PLR2004
            if mode == "off":
                assert (first.json()["released_by"], first.json()["selbstfreigabe"]) == (
                    ["P-adm"],
                    True,
                )
                [released] = await _entries(r, "link.released")
                assert released["detail"]["selbstfreigabe"] is True
                return
            assert (first.json()["awaiting"], first.json()["reasons"]) == (
                "second_person",
                ["four_eyes"],
            )
            _refused_as_same_person(await _decide(r, "adm", roles=("flow-admin", "flow-reviewer")))
            assert (await _shown(r))["state"] == "proposed"
            done = await _decide(r, "rev")
            assert done.json()["released_by"] == ["P-adm", "P-rev"]
            assert done.json()["selbstfreigabe"] is False

    run(body())


async def control_scan(r: ApiRig, directory: Path) -> None:
    control = r.api.control
    assert isinstance(control, LocalControl)  # noqa: S101 - the rig builds it
    assert await control.links.scan(directory) == {"proposed": 1}
