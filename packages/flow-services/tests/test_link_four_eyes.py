"""Who releases a link of the catalog (FL-20, FLO-58, E-18, ADR 0141): the
rules without a database. The four-eyes setting comes from the platform
catalog and is always on under ``kritis``; write functions from the class
``confidential`` up always need a second person; at the installation reads
are released up to the highest class they declare, writes up to the
ceiling."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import catalog_support as cs
import pytest
from link_support import CRM

from papaia_flow_services import link_install, platform_catalog

INSIDE = {"FLOW_LINK_INTERNAL_HOSTS": "crm-standin"}
ON = {**INSIDE, "FLOW_LINK_APPROVE_AT_INSTALL": "on"}


def _crm(add_note: str | None = "internal", find_customer: str | None = None) -> dict[str, Any]:
    declaration = copy.deepcopy(CRM)
    for action, value in zip(declaration["actions"], (add_note, find_customer), strict=True):
        if value is None:
            action.pop("data_class_max", None)
        else:
            action["data_class_max"] = value
    return declaration


def test_the_release_at_install_is_off_unless_switched_on() -> None:
    # FLO-58: the setting defaults to off; an entry stays a proposal.
    assert link_install.policy_from(INSIDE).enabled is False
    assert link_install.reasons(_crm(), link_install.policy_from(INSIDE)) == ["switched_off"]
    assert link_install.policy_from(ON).enabled is True
    assert link_install.policy_from({**ON, "FLOW_LINK_APPROVE_AT_INSTALL": ""}).enabled is False


def test_reads_are_released_up_to_their_highest_class_writes_up_to_the_ceiling() -> None:
    policy = link_install.policy_from(ON)
    # find-customer reads without a limit, add_note writes internal data.
    assert link_install.reasons(_crm(), policy) == []
    assert link_install.reasons(_crm(find_customer="special"), policy) == []
    # A write above the ceiling stays a proposal (FLO-58-A2); no limit is every class.
    assert link_install.reasons(_crm(add_note="personal"), policy) == ["data_class:add_note"]
    assert link_install.reasons(_crm(add_note=None), policy) == ["data_class:add_note"]
    # Sending counts as writing, and it leaves the installation.
    sending = _crm()
    sending["actions"][1]["effect"] = "send"
    assert link_install.reasons(sending, policy) == [
        "data_class:find-customer",
        "egress:find-customer",
    ]
    # Events bring data in: released up to the class they name.
    events = {"events": [{"name": "item.added", "data_class_hint": "special"}]}
    assert link_install.reasons(events, policy) == []


@pytest.mark.parametrize("four_eyes", [False, True])
def test_a_confidential_write_always_needs_a_second_person(four_eyes: bool) -> None:
    base = ["four_eyes"] if four_eyes else []
    assert link_install.second_person(_crm(), four_eyes=four_eyes) == base
    # Reading confidential data is no write.
    assert link_install.second_person(_crm(find_customer="special"), four_eyes=four_eyes) == base
    for value in ("confidential", "special", "professional_secret", None):
        assert link_install.second_person(_crm(add_note=value), four_eyes=four_eyes) == [
            *base,
            "confidential_write:add_note",
        ], value
    # Below confidential one person may release when four eyes are off.
    assert link_install.second_person(_crm(add_note="employee"), four_eyes=four_eyes) == base
    sending = _crm(find_customer="confidential")
    sending["actions"][1]["effect"] = "send"
    assert link_install.second_person(sending, four_eyes=four_eyes) == [
        *base,
        "confidential_write:find-customer",
    ]


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        # Off is the default of every profile but kritis (E-18).
        ({}, False),
        ({"approvals": {}}, False),
        ({"approvals": {"four_eyes": "off"}}, False),
        ({"approvals": {"four_eyes": "on"}}, True),
        # Always on under kritis, whatever the file says.
        ({"security_profile": "kritis"}, True),
        ({"security_profile": "kritis", "approvals": {"four_eyes": "off"}}, True),
        ({"security_profile": "standard", "approvals": {"four_eyes": "off"}}, False),
        # A value that is not understood never falls back to off.
        ({"approvals": {"four_eyes": "perhaps"}}, True),
        ({"approvals": {"four_eyes": False}}, True),
        ({"approvals": "off"}, True),
        # The earlier field of the contract says nothing about four eyes.
        ({"approvals": {"single_admin_exception": False}}, False),
    ],
)
def test_the_setting_is_read_from_the_platform_catalog(
    data: dict[str, Any], expected: bool
) -> None:
    assert platform_catalog.four_eyes_of(data) is expected


def test_a_catalog_without_a_valid_state_keeps_four_eyes_on(tmp_path: Path) -> None:
    # Configured but never valid (not rendered yet, broken): fail closed.
    assert platform_catalog.PlatformCatalog(tmp_path / "services.json").four_eyes() is True
    (tmp_path / "services.json").write_text("{", "utf-8")
    assert platform_catalog.PlatformCatalog(tmp_path / "services.json").four_eyes() is True
    # A valid catalog of the profile standard that names no setting: off.
    cs.write(tmp_path / "valid" / "services.json", cs.entry("probe.items"))
    assert (
        platform_catalog.PlatformCatalog(tmp_path / "valid" / "services.json").four_eyes() is False
    )
