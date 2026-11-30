"""Approval of a link at the installation of its add-on (ADR 0122): the
installing administrator approves the declaration they were shown, bound to
its digest and to the version of the add-on, when the policy of the
installation allows it; otherwise the declaration stays a proposal for a
second person. Checked against stand-in add-on directories. Needs
``FLOW_TEST_DSN``."""

from __future__ import annotations

import copy
import json
import shutil
import uuid
from pathlib import Path
from typing import Any

import pytest
from api_support import ApiRig, api_rig, auth
from engine_support import dsn, run  # noqa: F401 - fixture
from link_support import CRM, write_addon
from test_cli import aflow, bridge

from papaia_flow_services import governance, link_install, links, security_profile
from papaia_flow_services.api import PREFIX
from papaia_flow_services.commands import LocalControl

ADDON = "crm-standin"
INTERNAL = "internal"
# The installation names the services inside it an action may call (ADR 0122).
INSIDE = {"FLOW_LINK_INTERNAL_HOSTS": "crm-standin"}
# The release at install is off unless switched on (FLO-58, ADR 0141).
ON = {**INSIDE, "FLOW_LINK_APPROVE_AT_INSTALL": "on"}


def _crm(**changes: Any) -> dict[str, Any]:
    """The stand-in CRM with both actions at most ``internal`` and only
    names inside the installation."""
    declaration = copy.deepcopy(CRM)
    for action in declaration["actions"]:
        action["data_class_max"] = INTERNAL
    declaration.update(changes)
    return declaration


def _links(r: ApiRig) -> links.Links:
    control = r.api.control
    assert isinstance(control, LocalControl)  # noqa: S101 - the rig builds it
    return control.links


def _inside(r: ApiRig, **settings: str) -> None:
    """The policy of an installation that releases at install and names the
    stand-in CRM as one of its services; four eyes are off."""
    _links(r).install = link_install.policy_from({**ON, **settings})


async def _shown(r: ApiRig, addon: str = ADDON) -> dict[str, Any]:
    answer = await r.http.get(f"{PREFIX}/links/{addon}", headers=auth("flow-admin"))
    assert answer.status_code == 200, answer.text  # noqa: PLR2004
    shown: dict[str, Any] = answer.json()
    return shown


async def _install(
    r: ApiRig,
    digest: str | None = None,
    version: str | None = None,
    roles: tuple[str, ...] = ("flow-admin",),
    sub: str = "adm",
) -> Any:
    """What the installer of the core sends after the administrator
    confirmed the summary of ``flow link show``."""
    if digest is None or version is None:
        shown = await _shown(r)
        digest = digest or shown["declaration_digest"]
        version = version or shown["addon_version"]
    return await r.http.post(
        f"{PREFIX}/links/{ADDON}/install-approval",
        json={"declaration_digest": digest, "addon_version": version, "reason": "installed"},
        headers=auth(*roles, sub=sub, key=str(uuid.uuid4())),
    )


async def _entries(r: ApiRig, action: str) -> list[dict[str, Any]]:
    entries, _ = await governance.load(r.env.pool)
    bodies = [json.loads(e.body) for e in entries]
    return [b for b in bodies if b["action"] == action]


def test_the_installing_administrator_approves_within_the_ceiling_bound_to_the_digest(
    dsn: str,  # noqa: F811
    tmp_path: Path,
) -> None:
    async def body() -> None:
        async with api_rig(dsn) as r:
            _inside(r)
            write_addon(tmp_path, ADDON, _crm())
            assert await _links(r).scan(tmp_path) == {"proposed": 1}
            shown = await _shown(r)
            # Only the declaration that was shown, of the version installed.
            stale = await _install(r, digest="sha256:" + "0" * 64)
            assert (stale.status_code, stale.json()["code"]) == (
                409,
                "FLOW-LINK-DECLARATION-CHANGED",
            )
            older = await _install(r, version="1.1.0")
            assert (older.status_code, older.json()["code"]) == (
                409,
                "FLOW-LINK-DECLARATION-CHANGED",
            )
            # Only an administrator: neither a reviewer nor a user.
            for roles in (("flow-reviewer",), ("flow-user",), ("flow-author",)):
                refused = await _install(r, roles=roles)
                assert refused.status_code == 403, roles  # noqa: PLR2004
            assert (await _shown(r))["state"] == "proposed"
            assert await _entries(r, "link.approved_at_install") == []

            done = await _install(r)
            assert done.status_code == 200, done.text  # noqa: PLR2004
            assert done.json() == {
                "addon": ADDON,
                "state": "active",
                "pending": False,
                "approved_at_install": True,
                "reasons": [],
                "widened": [],
                "released_by": ["P-adm"],
                "selbstfreigabe": True,
                "functions": ["add_note", "find-customer"],
                "kept": [],
            }
            now = await _shown(r)
            assert (now["state"], now["approved_by"], now["approved_digest"]) == (
                "active",
                "P-adm",
                shown["declaration_digest"],
            )
            assert now["types"] == ["crm_standin/add_note@1", "crm_standin/find_customer@1"]
            [entry] = await _entries(r, "link.approved_at_install")
            assert (entry["object"], entry["actor"]) == (ADDON, "P-adm")
            assert entry["detail"] == {
                "digest": shown["declaration_digest"],
                "version": "1.2.0",
                "person": "P-adm",
                "persons": ["P-adm"],
                "ceiling": INTERNAL,
                "widened": [],
                "four_eyes": False,
                "selbstfreigabe": True,
                "functions": ["add_note", "find-customer"],
                "kept": [],
            }
            # Approved means decided: a second call has nothing to decide.
            again = await _install(r)
            assert (again.status_code, again.json()["code"]) == (409, "FLOW-LINK-NOT-PROPOSED")

    run(body())


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        # The stand-in as it is: add_note may run in workflows up to personal.
        ({"data_class_max": "personal"}, "data_class:add_note"),
        # No limit is no limit: every class.
        ({"data_class_max": None}, "data_class:add_note"),
        # An address with a domain or a number leaves the installation.
        (
            {
                "via": "rest",
                "base_url": "https://crm.example.com",
                "method": "POST",
                "path": "/notes",
            },
            "egress:add_note",
        ),
        (
            {
                "via": "rest",
                "base_url": "https://10.0.0.7:8443",
                "method": "POST",
                "path": "/notes",
            },
            "egress:add_note",
        ),
        # A message to third parties leaves the installation whatever the address.
        ({"effect": "send"}, "egress:add_note"),
    ],
)
def test_a_function_above_the_ceiling_or_leaving_the_installation_stays_a_proposal(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    change: dict[str, Any],
    reason: str,
) -> None:
    async def body() -> None:
        async with api_rig(dsn) as r:
            _inside(r)
            declaration = _crm()
            action = declaration["actions"][0]
            for key, value in change.items():
                if value is None:
                    action.pop(key, None)
                else:
                    action[key] = value
            for key in ("server", "tool") if "base_url" in change else ():
                action.pop(key)
            write_addon(tmp_path, ADDON, declaration)
            assert await _links(r).scan(tmp_path) == {"proposed": 1}
            answer = await _install(r)
            assert answer.status_code == 200, answer.text  # noqa: PLR2004
            # FLO-58-A2: that function stays a proposal; the read is released.
            assert answer.json()["approved_at_install"] is True
            assert answer.json()["reasons"] == [reason]
            assert (answer.json()["functions"], answer.json()["kept"]) == (
                ["find-customer"],
                ["add_note"],
            )
            shown = await _shown(r)
            assert (shown["state"], shown["pending"], shown["approved_by"]) == (
                "active",
                True,
                "P-adm",
            )
            assert {f["name"]: f["state"] for f in shown["functions"]} == {
                "add_note": "proposed",
                "find-customer": "released",
            }
            assert shown["types"] == ["crm_standin/find_customer@1"]
            # The second person decides the rest as before.
            approved = await r.http.post(
                f"{PREFIX}/links/{ADDON}/decision",
                json={
                    "decision": "approve",
                    "reason": "checked",
                    "declaration_digest": shown["decision_digest"],
                },
                headers=auth("flow-reviewer", sub="rev", key=str(uuid.uuid4())),
            )
            assert approved.status_code == 200, approved.text  # noqa: PLR2004

    run(body())


def test_the_ceiling_is_a_setting_of_the_installation(
    dsn: str,  # noqa: F811
    tmp_path: Path,
) -> None:
    async def body() -> None:
        async with api_rig(dsn) as r:
            _inside(r)
            write_addon(tmp_path, ADDON, CRM)  # add_note writes up to personal, find-customer open
            await _links(r).scan(tmp_path)
            # The ceiling holds for writes; find-customer reads, up to any class.
            answer = (await _install(r)).json()
            assert (answer["approved_at_install"], answer["reasons"], answer["kept"]) == (
                True,
                ["data_class:add_note"],
                ["add_note"],
            )
            _inside(r, FLOW_LINK_INSTALL_MAX_CLASS="personal", FLOW_LINK_APPROVE_AT_INSTALL="off")
            assert (await _install(r)).json()["reasons"] == ["switched_off"]
            _inside(r, FLOW_LINK_INSTALL_MAX_CLASS="personal")
            assert (await _install(r)).json()["approved_at_install"] is True

    run(body())


def test_kritis_keeps_four_eyes_and_refuses_the_switch() -> None:
    kritis = link_install.policy_from({"FLOW_SECURITY_PROFILE": "kritis"})
    assert (kritis.enabled, kritis.kritis) == (False, True)
    assert link_install.reasons(_crm(), kritis) == ["kritis"]
    standard = link_install.policy_from(ON)
    assert (standard.enabled, standard.ceiling, standard.kritis) == (True, INTERNAL, False)
    assert link_install.reasons(_crm(), standard) == []
    # Without the list nothing is known to be inside: the REST action leaves.
    switched_on = link_install.policy_from({"FLOW_LINK_APPROVE_AT_INSTALL": "on"})
    assert link_install.reasons(_crm(), switched_on) == ["egress:find-customer"]
    # Switched on under kritis: the process does not start.
    env = {"FLOW_SECURITY_PROFILE": "kritis", "FLOW_LINK_APPROVE_AT_INSTALL": "on"}
    assert [f.variable for f in security_profile.findings(env)] == ["FLOW_LINK_APPROVE_AT_INSTALL"]
    with pytest.raises(security_profile.ProfileError):
        security_profile.enforce(env)
    assert security_profile.findings({"FLOW_LINK_APPROVE_AT_INSTALL": "off"}) == []
    # A typing error never falls back to a wider setting.
    for wrong in (
        {"FLOW_LINK_INSTALL_MAX_CLASS": "secret"},
        {"FLOW_LINK_APPROVE_AT_INSTALL": "perhaps"},
        # Only plain names of services, never an address in any form.
        {"FLOW_LINK_INTERNAL_HOSTS": "crm.example.com"},
        {"FLOW_LINK_INTERNAL_HOSTS": "134744072"},
        {"FLOW_LINK_INTERNAL_HOSTS": "0x8080808"},
        {"FLOW_LINK_INTERNAL_HOSTS": "crm-standin,10.0.0.7"},
        {"FLOW_LINK_INTERNAL_HOSTS": "crm-standin,,"},
    ):
        with pytest.raises(ValueError, match="FLOW_LINK_"):
            link_install.policy_from(wrong)


def test_an_upgrade_is_checked_again_and_a_widening_is_never_inherited(  # noqa: PLR0915
    dsn: str,  # noqa: F811
    tmp_path: Path,
) -> None:
    async def body() -> None:
        async with api_rig(dsn) as r:
            _inside(r)
            write_addon(tmp_path, ADDON, _crm())
            await _links(r).scan(tmp_path)
            first = await _shown(r)
            assert (await _install(r)).json()["approved_at_install"] is True

            # Version 1.3.0 changes a title: a new digest, decided again at its install.
            retitled = _crm()
            retitled["actions"][0]["title"] = {"en": "Add a note", "de": "Notiz hinzufügen"}
            write_addon(tmp_path, ADDON, retitled, version="1.3.0")
            assert await _links(r).scan(tmp_path) == {"proposed": 1}
            stale = await _install(r, digest=first["declaration_digest"], version="1.3.0")
            assert stale.status_code == 409  # noqa: PLR2004
            upgraded = (await _install(r)).json()
            assert (upgraded["approved_at_install"], upgraded["widened"]) == (True, [])
            assert (await _shown(r))["approved_version"] == "1.3.0"

            # Version 1.4.0 raises the class of add_note and adds an action
            # that reaches out: what is in force stays, nothing is inherited.
            wider = _crm()
            wider["actions"][0]["data_class_max"] = "confidential"
            wider["actions"].append(
                {
                    **copy.deepcopy(wider["actions"][1]),
                    "name": "send-letter",
                    "base_url": "https://post.example.com",
                    "effect": "send",
                }
            )
            write_addon(tmp_path, ADDON, wider, version="1.4.0")
            await _links(r).scan(tmp_path)
            kept = (await _install(r)).json()
            assert kept["approved_at_install"] is False
            assert kept["reasons"] == ["data_class:add_note", "egress:send-letter"]
            assert kept["widened"] == ["data_class:add_note", "action_added:send-letter"]
            shown = await _shown(r)
            assert (shown["state"], shown["pending"], shown["approved_version"]) == (
                "active",
                True,
                "1.3.0",
            )
            assert "crm_standin/send_letter@1" not in shown["types"]
            assert len(await _entries(r, "link.approved_at_install")) == 2  # noqa: PLR2004

            # Identity and address are widenings of their own.
            moved = _crm()
            moved["actions"][1]["identity"] = "service"
            moved["actions"][1].pop("audience")
            moved["actions"][1]["base_url"] = "https://crm-other:8443"
            assert link_install.widened(retitled, moved) == [
                "identity:find-customer",
                "egress:find-customer",
            ]
            # Any other identity or address is a change of who acts where.
            assert link_install.widened(moved, retitled) == [
                "identity:find-customer",
                "egress:find-customer",
            ]
            # A lower class and a narrower effect widen nothing.
            narrower = _crm()
            narrower["actions"][0]["data_class_max"] = "public"
            narrower["actions"][0]["effect"] = "read"
            assert link_install.widened(retitled, narrower) == []
            assert link_install.widened(None, retitled) == []

    run(body())


def test_a_removed_add_on_is_suspended_and_a_suspension_is_not_lifted_by_an_install(
    dsn: str,  # noqa: F811
    tmp_path: Path,
) -> None:
    async def body() -> None:
        async with api_rig(dsn) as r:
            _inside(r)
            write_addon(tmp_path, ADDON, _crm())
            await _links(r).scan(tmp_path)
            assert (await _install(r)).json()["approved_at_install"] is True
            # Uninstalled: the core removes its copy of the manifest.
            shutil.rmtree(tmp_path / ADDON)
            assert await _links(r).scan(tmp_path) == {"suspended": 1}
            assert (await _shown(r))["suspended_reason"] == links.REMOVED
            # Installed again: a new proposal, approved at that install.
            write_addon(tmp_path, ADDON, _crm(), version="1.2.1")
            assert await _links(r).scan(tmp_path) == {"proposed": 1}
            assert (await _install(r)).json()["approved_at_install"] is True
            assert (await _shown(r))["state"] == "active"

            # A person stopped the link; an upgrade does not start it again.
            await _links(r).suspend(ADDON, actor="P-ops", reason="incident")
            # An upgrade with the same section has nothing to decide.
            write_addon(tmp_path, ADDON, _crm(), version="1.2.2")
            assert await _links(r).scan(tmp_path) == {"unchanged": 1}
            # The installer waits for the version it installs; what is in
            # force keeps the version that was approved.
            same = await _shown(r)
            assert (same["addon_version"], same["approved_version"]) == ("1.2.2", "1.2.1")
            assert (same["pending"], same["state"]) == (False, "suspended")
            retitled = _crm()
            retitled["actions"][0]["title"] = {"en": "Add a note"}
            write_addon(tmp_path, ADDON, retitled, version="1.2.3")
            assert await _links(r).scan(tmp_path) == {"proposed": 1}
            answer = (await _install(r)).json()
            assert (answer["approved_at_install"], answer["reasons"]) == (False, ["suspended"])
            assert (await _shown(r))["state"] == "suspended"

    run(body())


def test_flow_link_approve_at_install_from_the_command_line(
    dsn: str,  # noqa: F811
    tmp_path: Path,
) -> None:
    async def body() -> None:
        async with api_rig(dsn) as r:
            _inside(r)
            write_addon(tmp_path, ADDON, _crm())
            await _links(r).scan(tmp_path)
            shown = await _shown(r)
            admin = bridge(r, "flow-admin", sub="adm")
            reviewer = bridge(r, "flow-reviewer", sub="rev")
            args = (
                "link",
                "approve",
                ADDON,
                "--at-install",
                "--digest",
                shown["declaration_digest"],
                "--addon-version",
                "1.2.0",
                "--reason",
                "installed with the add-on",
            )
            status, _, err = await aflow(*args, http=reviewer)
            assert (status, "FLOW-ACCESS" in err) == (1, True)
            status, out, _ = await aflow(*args, http=admin)
            assert (status, out["approved_at_install"], out["state"]) == (0, True, "active")
            # Without the version of the add-on an approval at install is no request.
            status, _, err = await aflow(*args[:-4], "--reason", "x", http=admin)
            assert (status, "--addon-version" in err) == (2, True)

    run(body())


def _rest(base_url: str) -> dict[str, Any]:
    return {"name": "x", "via": "rest", "base_url": base_url, "effect": "read"}


@pytest.mark.parametrize(
    "base_url",
    [
        # Numbers in every form the resolver of the system reads as an address.
        "http://134744072",
        "http://0x8080808",
        "http://0X8080808",
        "http://010.0.0.1",
        "http://8.8.8.8",
        "http://10.0.0.7:8443",
        "http://127.1",
        "http://0",
        # Names of the outside world and names the installation does not know.
        "https://crm.example.com",
        "https://crm-standin.",
        "https://crm-standin.example.com",
        "https://other-service:8443",
        "http://localhost",
        "http://",
    ],
)
def test_only_the_services_the_installation_names_stay_inside(base_url: str) -> None:
    internal = link_install.policy_from(INSIDE).internal_hosts
    assert link_install.leaves(_rest(base_url), internal)
    # Without a list everything that is called over REST leaves.
    assert link_install.leaves(_rest(base_url))


def test_a_named_service_stays_inside_in_any_case_and_port() -> None:
    internal = link_install.policy_from({"FLOW_LINK_INTERNAL_HOSTS": " CRM-Standin , tickets "})
    assert internal.internal_hosts == frozenset({"crm-standin", "tickets"})
    for base_url in ("https://crm-standin:8443", "http://CRM-STANDIN", "https://tickets"):
        assert not link_install.leaves(_rest(base_url), internal.internal_hosts)
    assert link_install.leaves(_rest("https://crm-standin"))
    # A tool server is named; its address is the operator's.
    tools = {"name": "x", "via": "tools", "server": "crm-tools", "tool": "t", "effect": "write"}
    assert not link_install.leaves(tools)
    # A message to third parties leaves whatever the address.
    send = {**_rest("https://crm-standin"), "effect": "send"}
    assert link_install.leaves(send, internal.internal_hosts)
