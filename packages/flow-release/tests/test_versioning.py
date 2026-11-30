"""Human versions of a workflow: bump and changelog from the structure (ADR 0114)."""

from __future__ import annotations

import copy
from typing import Any

import pytest

from papaia_flow_release.versioning import (
    VersionError,
    assess,
    clean_label,
    clean_note,
    following,
    parse,
    text_of,
)

BASE: dict[str, Any] = {
    "apiVersion": "flow.papaia/v1beta1",
    "kind": "Workflow",
    "metadata": {"name": "orders", "folder": "sales"},
    "spec": {
        "data_class": "internal",
        "run_as": {"mode": "service", "identity": "svc-flow-sales"},
        "triggers": [
            {
                "id": "start",
                "type": "api@1",
                "input_schema": {
                    "type": "object",
                    "required": ["order"],
                    "properties": {"order": {"type": "string"}},
                },
            },
            {"id": "by-hand", "type": "manual@1"},
            {
                "id": "reply",
                "type": "webhook/receive@1",
                "signal": {"name": "answered", "correlation": "${event.data.key}"},
            },
        ],
        "steps": [
            {"id": "read", "type": "files/read@1", "connection": "share", "input": {"path": "a"}},
            {
                "id": "choose",
                "type": "switch@1",
                "cases": [
                    {
                        "when": "${steps.read.output.size > 0}",
                        "steps": [
                            {
                                "id": "wait",
                                "type": "wait_signal@1",
                                "signal": "answered",
                                "correlation": "${input.order}",
                            }
                        ],
                    }
                ],
            },
            {"id": "done", "type": "end@1", "outcome": "succeeded"},
        ],
    },
}
CAPS = ["connection:share:read", "tool:files/read:read"]


def changed(edit: Any) -> dict[str, Any]:
    new = copy.deepcopy(BASE)
    edit(new["spec"])
    return new


def test_versions_parse_print_and_follow() -> None:
    assert parse("1.0") == (1, 0)
    assert text_of((12, 3)) == "12.3"
    for bad in ("1", "1.0.0", "v1.0", "01.0", "1.-1", "0.1", ""):
        with pytest.raises(VersionError):
            parse(bad)
    assert following(None, "first") == (1, 0)
    assert following((1, 4), "minor") == (1, 5)
    assert following((1, 4), "major") == (2, 0)


def test_first_version_has_no_changes() -> None:
    result = assess(None, BASE, [], CAPS)
    assert result.bump == "first"
    assert result.reasons == ()
    assert result.changes == ()


def test_an_added_step_is_a_minor_change_told_in_words() -> None:
    new = changed(lambda s: s["steps"].insert(1, {"id": "note", "type": "set@1", "values": {}}))
    result = assess(BASE, new, CAPS, CAPS)
    assert result.bump == "minor"
    assert result.reasons == ()
    assert result.changes == ("step 'note' added",)


def test_a_change_inside_a_block_names_the_inner_step_only() -> None:
    def edit(spec: dict[str, Any]) -> None:
        spec["steps"][1]["cases"][0]["steps"][0]["correlation"] = "${input.other}"

    result = assess(BASE, changed(edit), CAPS, CAPS)
    assert result.bump == "minor"
    assert result.changes == ("step 'wait' changed",)


def test_a_removed_trigger_is_a_major_change() -> None:
    result = assess(BASE, changed(lambda s: s["triggers"].pop(1)), CAPS, CAPS)
    assert result.bump == "major"
    assert result.reasons == ("trigger_removed:by-hand",)
    assert "trigger 'by-hand' removed" in result.changes


def test_a_narrowed_input_schema_is_major_a_widened_one_minor() -> None:
    def narrow(spec: dict[str, Any]) -> None:
        schema = spec["triggers"][0]["input_schema"]
        schema["properties"]["customer"] = {"type": "string"}
        schema["required"] = ["order", "customer"]

    def widen(spec: dict[str, Any]) -> None:
        schema = spec["triggers"][0]["input_schema"]
        schema["properties"]["customer"] = {"type": "string"}

    def retype(spec: dict[str, Any]) -> None:
        spec["triggers"][0]["input_schema"]["properties"]["order"] = {"type": "integer"}

    def drop(spec: dict[str, Any]) -> None:
        del spec["triggers"][0]["input_schema"]

    def add(spec: dict[str, Any]) -> None:
        spec["triggers"][1]["input_schema"] = {"type": "object", "required": ["x"]}

    assert assess(BASE, changed(narrow), CAPS, CAPS).reasons == ("trigger_input_narrowed:start",)
    assert assess(BASE, changed(retype), CAPS, CAPS).reasons == ("trigger_input_narrowed:start",)
    assert assess(BASE, changed(add), CAPS, CAPS).reasons == ("trigger_input_narrowed:by-hand",)
    for edit in (widen, drop):
        result = assess(BASE, changed(edit), CAPS, CAPS)
        assert result.bump == "minor", result
        assert result.changes == ("trigger 'start' changed",)


def test_signals_outcomes_and_identity_are_part_of_the_promise() -> None:
    def signal(spec: dict[str, Any]) -> None:
        spec["triggers"][2]["signal"]["name"] = "replied"
        spec["steps"][1]["cases"][0]["steps"][0]["signal"] = "replied"

    def outcome(spec: dict[str, Any]) -> None:
        spec["steps"][2]["outcome"] = "skipped"

    def identity(spec: dict[str, Any]) -> None:
        spec["run_as"] = {"mode": "caller"}

    assert assess(BASE, changed(signal), CAPS, CAPS).reasons == ("signals_changed",)
    assert assess(BASE, changed(outcome), CAPS, CAPS).reasons == ("outcomes_changed",)
    assert assess(BASE, changed(identity), CAPS, CAPS).reasons == ("run_as_changed",)


def test_the_signals_a_wait_chooses_from_are_part_of_the_promise() -> None:
    def choice(names: list[str]) -> Any:
        def edit(spec: dict[str, Any]) -> None:
            wait = spec["steps"][1]["cases"][0]["steps"][0]
            del wait["signal"]
            wait["signals"] = names

        return edit

    both = changed(choice(["answered", "withdrawn"]))
    assert assess(BASE, both, CAPS, CAPS).reasons == ("signals_changed",)
    assert assess(both, both, CAPS, CAPS).bump == "minor"
    other = changed(choice(["answered", "expired"]))
    assert assess(both, other, CAPS, CAPS).reasons == ("signals_changed",)
    # The one signal of the trigger, named in a list: the same set of names.
    same = assess(BASE, changed(choice(["answered"])), CAPS, CAPS)
    assert (same.bump, same.reasons, same.changes) == ("minor", (), ("step 'wait' changed",))


def test_a_setting_taken_away_or_retyped_is_major_and_every_change_is_told() -> None:
    def settings(block: dict[str, Any] | None) -> dict[str, Any]:
        def edit(spec: dict[str, Any]) -> None:
            if block is not None:
                spec["settings"] = block

        return changed(edit)

    limit = {"type": "integer", "default": 10}
    region = {"type": "string", "enum": ["north", "south"], "default": "north"}
    old = settings({"limit": limit, "region": region})
    added = assess(BASE, old, CAPS, CAPS)
    assert (added.bump, added.changes) == (
        "minor",
        ("setting 'limit' added", "setting 'region' added"),
    )
    removed = assess(old, settings({"limit": limit}), CAPS, CAPS)
    assert (removed.bump, removed.reasons) == ("major", ("setting_removed:region",))
    assert removed.changes == ("setting 'region' removed",)
    assert assess(old, BASE, CAPS, CAPS).reasons == (
        "setting_removed:limit",
        "setting_removed:region",
    )
    retyped = assess(old, settings({"limit": {"type": "string"}, "region": region}), CAPS, CAPS)
    assert (retyped.bump, retyped.reasons) == ("major", ("setting_narrowed:limit",))
    assert retyped.changes == ("setting 'limit' changed",)
    # Fewer allowed values, or an enum where there was none: a stored value
    # may no longer fit.
    fewer = {"type": "string", "enum": ["north"], "default": "north"}
    assert assess(old, settings({"limit": limit, "region": fewer}), CAPS, CAPS).reasons == (
        "setting_narrowed:region",
    )
    bounded = {"type": "integer", "enum": [10, 20], "default": 10}
    assert assess(old, settings({"limit": bounded, "region": region}), CAPS, CAPS).reasons == (
        "setting_narrowed:limit",
    )
    # More allowed values, another default or title: every stored value fits.
    more = {"type": "string", "enum": ["north", "south", "west"], "default": "west"}
    wider = assess(old, settings({"limit": limit, "region": more}), CAPS, CAPS)
    assert (wider.bump, wider.changes) == ("minor", ("setting 'region' changed",))
    free = {"type": "string", "default": "north", "title": {"en": "Region"}}
    assert assess(old, settings({"limit": limit, "region": free}), CAPS, CAPS).bump == "minor"


def test_a_change_of_the_failure_handler_is_told() -> None:
    def handler(value: dict[str, Any] | None) -> dict[str, Any]:
        def edit(spec: dict[str, Any]) -> None:
            if value is not None:
                spec["on_failure"] = value

        return changed(edit)

    told = handler({"workflow": "tell-ops"})
    assert assess(BASE, told, CAPS, CAPS).changes == ("failure handler is now 'tell-ops'",)
    other = assess(told, handler({"workflow": "tell-sales"}), CAPS, CAPS)
    assert other.changes == ("failure handler is now 'tell-sales'",)
    channel = assess(told, handler({"workflow": "tell-ops", "channel": "ops-mail"}), CAPS, CAPS)
    assert (channel.bump, channel.changes) == ("minor", ("failure handler changed",))
    assert assess(told, BASE, CAPS, CAPS).changes == ("failure handler removed",)


def test_wider_capabilities_are_major_narrower_ones_minor() -> None:
    wider = assess(BASE, BASE, CAPS, [*CAPS, "tool:sql/execute:write"])
    assert wider.bump == "major"
    assert wider.reasons == ("capabilities_widened",)
    assert "capability 'tool:sql/execute:write' added" in wider.changes
    narrower = assess(BASE, BASE, CAPS, CAPS[:1])
    assert narrower.bump == "minor"
    assert narrower.changes == ("capability 'tool:files/read:read' removed",)


def test_a_new_connection_is_named() -> None:
    def edit(spec: dict[str, Any]) -> None:
        spec["steps"].insert(
            0, {"id": "load", "type": "files/read@1", "connection": "archive", "input": {}}
        )

    result = assess(BASE, changed(edit), CAPS, CAPS)
    assert result.changes == ("step 'load' added", "connection 'archive' is needed")


def test_change_note_and_label_are_bounded() -> None:
    assert clean_note(None) == ""
    assert clean_note("  fixes the due date  ") == "fixes the due date"
    for bad in ("two\nlines", "x" * 201, 7):
        with pytest.raises(VersionError):
            clean_note(bad)
    assert clean_label(None) == ""
    assert clean_label("stable") == "stable"
    for bad in ("Stable", "1.0", "a b", "x" * 33, 7):
        with pytest.raises(VersionError):
            clean_label(bad)
