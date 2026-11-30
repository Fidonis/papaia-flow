"""The four-eyes setting of the platform as Flow follows it (E-18, Ä-52,
Ä-54; ADR 0151): read from the platform catalog with the kit, always on
under ``kritis``, off without a platform; the audit row of a self-approval
carries ``selbstfreigabe: true``. The rules without a database."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import catalog_support as cs
import pytest
from papaia_kit.audit import validate_event
from papaia_kit.catalog import four_eyes_required, parse_services

from papaia_flow_services import platform_audit, platform_catalog
from papaia_flow_services.four_eyes import Setting
from papaia_flow_services.problems import STATUS


def _catalog(path: Path, **top: Any) -> Path:
    document = json.loads(cs.services(cs.entry("probe.items")))
    document.update(top)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document), "utf-8")
    return path


@pytest.mark.parametrize(
    ("approvals", "expected"),
    [
        (None, False),
        ({}, False),
        ({"four_eyes": "off"}, False),
        ({"four_eyes": "on"}, True),
    ],
)
def test_the_catalog_of_the_core_is_read_with_the_setting(
    tmp_path: Path, approvals: dict[str, str] | None, expected: bool
) -> None:
    # The kit of the setting accepts a catalog that states it (CORE-026 always does).
    top = {} if approvals is None else {"approvals": approvals}
    source = platform_catalog.PlatformCatalog(_catalog(tmp_path / "services.json", **top))
    assert source.four_eyes() is expected
    assert source.status.ok and source.status.digest


@pytest.mark.parametrize("value", ["ON", "true", "", "off "])
def test_a_value_the_kit_refuses_keeps_four_eyes_on(tmp_path: Path, value: str) -> None:
    source = platform_catalog.PlatformCatalog(
        _catalog(tmp_path / "services.json", approvals={"four_eyes": value})
    )
    assert source.four_eyes() is True


def test_the_earlier_field_is_refused_and_keeps_four_eyes_on(tmp_path: Path) -> None:
    source = platform_catalog.PlatformCatalog(
        _catalog(tmp_path / "services.json", approvals={"single_admin_exception": True})
    )
    assert source.four_eyes() is True


def test_the_reader_follows_the_kit_helper() -> None:
    document = {**json.loads(cs.services()), "approvals": {"four_eyes": "off"}}
    off = parse_services(json.dumps(document).encode())
    assert platform_catalog.four_eyes_of(off.data) is False
    assert four_eyes_required(off) is False
    # Any profile but standard is on, whatever the field says (kit, fail closed).
    for profile in ("kritis", "klein", ""):
        data = {"security_profile": profile, "approvals": {"four_eyes": "off"}}
        assert platform_catalog.four_eyes_of(data) is True, profile
    assert platform_catalog.four_eyes_of({"approvals": {"four_eyes": "off"}}) is False


def test_the_setting_in_force() -> None:
    # Without a platform catalog the default off holds; kritis is always on.
    assert Setting().on() is False
    assert Setting(kritis=True).on() is True
    assert Setting(catalog=lambda: False).on() is False
    assert Setting(catalog=lambda: True).on() is True
    assert Setting(kritis=True, catalog=lambda: False).on() is True


def test_the_refusal_of_a_self_review_is_forbidden() -> None:
    assert STATUS["FLOW-REVIEW-SELF"] == 403  # noqa: PLR2004


def _row(action: str, **over: Any) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "object_kind": "workflow",
        "object_id": "hello",
        "actor": "P-anna",
        "writer": "flow/control",
    }
    return platform_audit.submission(action, **(fields | over))


def test_a_self_approval_flags_its_platform_row() -> None:
    row = _row("release.decided", self_approval=True)
    assert row["detail"] == {"selbstfreigabe": True}
    validate_event(row | {"source_seq": 1})
    for released in ("link.released", "link.approved_at_install"):
        validate_event(_row(released, self_approval=True) | {"source_seq": 1})
    # Without one, the row carries no detail (FLO-52-A7).
    assert "detail" not in _row("release.decided")
    assert "detail" not in _row("release.decided", self_approval=False)


def test_a_refused_row_never_carries_the_flag() -> None:
    # papaia.audit/1: the flag only on an allowed row.
    row = _row("bundle.refused", self_approval=True)
    assert row["result"] == "denied"
    assert "detail" not in row
    validate_event(row | {"source_seq": 1})
