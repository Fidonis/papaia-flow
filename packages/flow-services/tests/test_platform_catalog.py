"""Triggers and blocks from the platform catalog (FLO-26, PLT-46, PLT-49,
PLT-05; ADR 0136): every declared operation of an entry is one block, every
declared event one trigger, nothing else; an entry nobody knows needs no
change in Flow. The registry side needs a database and lies in
``test_catalog_links.py``."""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

import catalog_support as cs
from papaia_kit import contract_dir
from papaia_kit.catalog import parse_services

from papaia_flow_contract import link, spec
from papaia_flow_services import links, names, platform_catalog, workflows


def _offered(*entries: dict[str, Any]) -> dict[str, links.Found]:
    return dict(platform_catalog.offered(parse_services(cs.services(*entries))))


def _types(name: str, found: links.Found) -> dict[str, Any]:
    version, declaration, reason, _ = found
    assert declaration is not None, reason
    registry = workflows.registry_of([link.manifest_of(name, version, declaration)])
    return {f"{d.provider}/{d.name}@{d.major}": d for d in registry.descriptors}


def test_a_connection_no_module_knows_appears_as_blocks_and_trigger() -> None:
    """PLT-49-A1, FLO-26-A2: the id is made up in the test; no file of Flow
    names it."""
    entry_id = f"probe-{uuid.uuid4().hex[:12]}.items"
    offered = _offered(cs.entry(entry_id), cs.surface())
    name = entry_id.replace(".", "-")
    assert list(offered) == [name]
    version, declaration, reason, _ = offered[name]
    assert (version, reason) == ("0.1.0", "")
    assert declaration is not None
    assert link.declaration_errors(declaration) == []
    assert link.problems(name, declaration) == []
    provider = name.replace("-", "_")
    types = _types(name, offered[name])
    assert sorted(types) == [
        f"{provider}/delete_item@1",
        f"{provider}/item_added@1",
        f"{provider}/read_item@1",
        f"{provider}/write_item@1",
    ]
    assert types[f"{provider}/item_added@1"].kind == "trigger"
    assert {t: d.effect for t, d in types.items() if d.kind == "action"} == {
        f"{provider}/read_item@1": "read",
        f"{provider}/write_item@1": "write",
        # The release model knows three effects; deleting is rated as writing.
        f"{provider}/delete_item@1": "write",
    }


def test_the_declaration_carries_what_the_catalog_declares() -> None:
    (found,) = _offered(cs.entry("probe.items")).values()
    declaration = found[1]
    assert declaration is not None
    assert declaration["source"] == "urn:papaia:addon:probe-items"
    read = link.actions(declaration)["read_item"]
    assert (read["via"], read["server"], read["tool"]) == ("tools", "probe-items", "read_item")
    assert (read["identity"], read["audience"]) == ("person", "mcp-probe")
    assert (read["retry"], read["data_class_max"]) == ("safe", "internal")
    assert read["title"] == {"de": "Probe read_item", "en": "Probe read_item"}
    assert read["input_schema"] == cs.ITEM_INPUT
    added = link.events(declaration)["item_added"]
    assert (added["delivery"], added["auth"], added["format"]) == ("webhook", "hmac", "cloudevents")
    assert added["data_schema"] == {"type": "object", "required": ["item_id"]}
    assert added["data_class_hint"] == "internal"
    # The declaration is plain data the registry can store and hash.
    assert json.loads(json.dumps(declaration)) == declaration
    assert link.digest(declaration).startswith("sha256:")


def test_exactly_the_declared_capabilities_and_no_others() -> None:
    """FLO-26-A6: no writing tool, no block; no event, no trigger; neither,
    no link at all."""
    reads = cs.entry("probe.reads", operations=[cs.operation("read_item", "read")], events=[])
    events = cs.entry("probe.events", operations=[])
    del reads["events"]
    silent = cs.entry("probe.silent", operations=[], events=[])
    offered = _offered(reads, events, silent, cs.surface())
    assert sorted(offered) == ["probe-events", "probe-reads"]
    assert sorted(_types("probe-reads", offered["probe-reads"])) == ["probe_reads/read_item@1"]
    assert sorted(_types("probe-events", offered["probe-events"])) == ["probe_events/item_added@1"]
    # The standard operations of a server are no blocks.
    standard = cs.entry("probe.std", standard_operations=["describe_access", "check_access"])
    assert len(_types("probe-std", _offered(standard)["probe-std"])) == 4


def test_every_declared_capability_of_the_contract_example_has_its_type() -> None:
    """FLO-26-A1, PLT-46-A1: 100 % of the declared operations and events of
    the example catalog of the platform contract, Flow's own entries aside."""
    raw = (contract_dir() / "examples" / "platform-services.example.json").read_bytes()
    catalog = parse_services(raw)
    offered = dict(platform_catalog.offered(catalog))
    expected = set()
    for entry in catalog.entries.values():
        if entry.data.get("audience") in names.AUDIENCES:
            continue
        provider = link.provider_id(entry.id.replace(".", "-"))
        for kind in ("operations", "events"):
            for item in entry.data.get(kind, ()):
                expected.add(f"{provider}/{link.capability_id(item['name'])}@{item['version']}")
    assert expected
    got = set()
    for name, found in offered.items():
        got |= set(_types(name, found))
    assert got == expected


def test_the_own_entry_of_flow_is_no_block() -> None:
    own = cs.entry("flow.runs", provider="papaia-flow", kind="rest", audience=names.API)
    assert _offered(own, cs.entry("probe.items")).keys() == {"probe-items"}


def test_the_entries_of_flow_api_with_their_own_audiences_are_no_block() -> None:
    """ADR 0183: flow.use and flow.me carry audiences of their own; they are
    still Flow's own entries and never a link of Flow."""
    use = cs.entry("flow.use", provider="papaia-flow", audience=names.USE)
    me = cs.entry("flow.me", provider="papaia-flow", kind="me", audience=names.ME)
    assert _offered(use, me, cs.entry("probe.items")).keys() == {"probe-items"}


def test_a_changed_capability_changes_its_description_and_the_digest() -> None:
    """PLT-49-A4, FLO-26-A4: what an approval is bound to changes with the
    capability, not with the state of the add-on."""
    before = _offered(cs.entry("probe.items"))["probe-items"][1]
    stopped = _offered(cs.entry("probe.items", state="stopped"))["probe-items"][1]
    changed_ops = [
        cs.operation("read_item", "write", resource=dict(cs.RESOURCE)),
        cs.operation("write_item", "write"),
        cs.operation("delete_item", "delete"),
    ]
    after = _offered(cs.entry("probe.items", operations=changed_ops))["probe-items"][1]
    assert before is not None and stopped is not None and after is not None
    assert link.digest(stopped) == link.digest(before)
    assert link.digest(after) != link.digest(before)
    was, now = link.actions(before), link.actions(after)
    assert was["read_item"]["described"] != now["read_item"]["described"]
    assert was["write_item"]["described"] == now["write_item"]["described"]
    # What the release model cannot tell apart still changes the description.
    deleting = [*changed_ops[:1], cs.operation("write_item", "delete"), changed_ops[2]]
    third = _offered(cs.entry("probe.items", operations=deleting))["probe-items"][1]
    assert third is not None
    assert link.actions(third)["write_item"]["effect"] == "write"
    assert link.actions(third)["write_item"]["described"] != now["write_item"]["described"]
    # Another audience is another target of the token of the person.
    moved = _offered(cs.entry("probe.items", audience="mcp-other"))["probe-items"][1]
    assert moved is not None
    assert link.actions(moved)["read_item"]["described"] != was["read_item"]["described"]


def test_what_cannot_be_named_is_refused_and_never_merged() -> None:
    twins = _offered(cs.entry("probe.items"), cs.entry("probe-items"))
    assert [(n, f[1], f[2]) for n, f in twins.items()] == [("probe-items", None, "name")]
    long = _offered(cs.entry("p" + "x" * 60))
    assert [(f[1], f[2]) for f in long.values()] == [(None, "name")]
    digit = _offered(cs.entry("9probe"))
    assert [(f[1], f[2]) for f in digit.values()] == [(None, "name")]
    same = _offered(
        cs.entry(
            "probe.items", operations=[cs.operation("Read", "read"), cs.operation("read", "read")]
        )
    )
    assert [(f[1], f[2]) for f in same.values()] == [(None, "schema")]
    outside = cs.operation("read_item", "read", input_schema={"$ref": "https://example.org/s.json"})
    foreign = _offered(cs.entry("probe.items", operations=[outside]))
    assert [(f[1], f[2]) for f in foreign.values()] == [(None, "schema")]


def test_an_operation_name_of_a_tool_keeps_its_spelling_in_the_call() -> None:
    (found,) = _offered(
        cs.entry("probe.items", operations=[cs.operation("Read.Item", "read")])
    ).values()
    assert found[1] is not None
    (action,) = found[1]["actions"]
    assert (action["name"], action["tool"]) == ("read.item", "Read.Item")


def test_the_reader_follows_the_file_and_keeps_the_last_valid_state(tmp_path: Path) -> None:
    path = tmp_path / "platform" / "services.json"
    source = platform_catalog.PlatformCatalog(path)
    # No file before the first valid read: nothing is known, so no pass
    # takes a link for removed (the core may not have rendered it yet).
    assert source.offered() is None
    assert (source.status.ok, source.status.absent) == (True, True)
    cs.write(path, cs.entry("probe.items"))
    assert [n for n, _ in source.offered() or []] == ["probe-items"]
    # A third connection is installed: no restart, no configuration.
    cs.write(path, cs.entry("probe.items"), cs.entry("probe.more"))
    assert [n for n, _ in source.offered() or []] == ["probe-items", "probe-more"]
    # A file that is not valid changes nothing.
    path.write_bytes(b'{"format": "papaia.platform-services/1", "services": [], "x": 1}')
    assert [n for n, _ in source.offered() or []] == ["probe-items", "probe-more"]
    assert source.status.ok is False
    cs.write(path, cs.entry("probe.more"))
    assert [n for n, _ in source.offered() or []] == ["probe-more"]


def test_an_invalid_file_before_the_first_valid_read_says_nothing(tmp_path: Path) -> None:
    """Nothing is known then: no link is taken for removed."""
    path = tmp_path / "services.json"
    path.write_bytes(b"not json")
    source = platform_catalog.PlatformCatalog(path)
    assert source.offered() is None
    assert source.status.ok is False


def test_the_catalog_is_named_by_its_setting() -> None:
    assert platform_catalog.from_env({}) is None
    assert platform_catalog.from_env({"FLOW_PLATFORM_CATALOG": "  "}) is None
    source = platform_catalog.from_env(
        {"FLOW_PLATFORM_CATALOG": " /etc/flow/platform/services.json "}
    )
    assert source is not None
    assert source.status.path == Path("/etc/flow/platform/services.json")


def test_the_section_of_a_link_knows_the_description_digest() -> None:
    (found,) = _offered(cs.entry("probe.items")).values()
    declaration = found[1]
    assert declaration is not None
    assert spec.schema(link.SCHEMA_FILE)["$defs"]["action"]["properties"]["described"]
    broken = json.loads(json.dumps(declaration))
    broken["actions"][0]["described"] = "sha256:short"
    assert link.declaration_errors(broken)


def test_a_link_whose_entry_has_no_declaration_holds_every_approved_action() -> None:
    """FLO-26-A4, PLT-49-A4: what the catalog declares for a link has no
    description (``source_unsound``); no action approved before is in use,
    although nothing new was proposed."""
    (found,) = _offered(cs.entry("probe.items")).values()
    declaration = found[1]
    assert declaration is not None
    digest = link.digest(declaration)
    row = {
        "declaration": declaration,
        "declaration_digest": digest,
        "approved_declaration": declaration,
        "approved_digest": digest,
        "proposed_by": "catalog:probe-items",
        "source_unsound": None,
    }
    assert links.held(row) == frozenset()
    assert links.held({**row, "source_unsound": "name"}) == {
        "read_item",
        "write_item",
        "delete_item",
    }
    # Never approved: nothing to hold.
    never = {**row, "approved_declaration": None, "approved_digest": None}
    assert links.held({**never, "source_unsound": "name"}) == frozenset()
