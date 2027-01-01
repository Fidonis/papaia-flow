"""The ``flow:`` section of an add-on manifest (ADR 0115): strict schema,
digest, names and the provider registration derived from it. No database."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest
from link_support import ARCHIVE, CRM, resolved

from papaia_flow_contract_core import link, spec


def test_the_stand_in_declarations_are_valid() -> None:
    assert link.declaration_errors(ARCHIVE) == []
    assert link.declaration_errors(CRM) == []
    assert link.declaration_errors(resolved(ARCHIVE)) == []


def _event(**changes: Any) -> dict[str, Any]:
    decl = copy.deepcopy(ARCHIVE)
    decl["events"][0].update(changes)
    return decl


def _action(index: int = 0, **changes: Any) -> dict[str, Any]:
    decl = copy.deepcopy(CRM)
    decl["actions"][index].update(changes)
    return decl


@pytest.mark.parametrize(
    "decl",
    [
        {**ARCHIVE, "api": 2},
        {**ARCHIVE, "extra": True},
        {**ARCHIVE, "source": "urn:other:archive"},
        _event(auth="none"),  # no unsigned mode
        _event(delivery="poll"),  # v1: webhook only
        _event(unknown=1),
        _event(map={"subject": "input.body.id"}),  # the id is mandatory
        _event(data_schema="../outside.json"),
        _event(data_schema="/etc/schema.json"),
        _action(via="shell"),
        _action(identity="anyone"),
        _action(effect="delete"),
        _action(tool=None),  # via tools names server and tool
        _action(1, base_url="http://crm-standin:8080/api?x=1"),
        _action(1, path="api/customers"),
        _action(1, path="/api/../admin"),
        _action(1, method="TRACE"),
        _action(tags=["anything"]),  # a closed list (ADR 0194)
        _action(tags=["knowledge.store", "knowledge.store"]),
    ],
)
def test_strict_schema_refuses(decl: dict[str, Any]) -> None:
    for part in decl.get("actions", []) + decl.get("events", []):
        for key in [k for k, v in part.items() if v is None]:
            del part[key]
    assert link.declaration_errors(decl) != []


def test_an_action_may_say_it_stores_knowledge() -> None:
    """ADR 0194: the tag knowledge.store on an action."""
    assert link.declaration_errors(_action(tags=["knowledge.store"])) == []


def test_plain_format_needs_a_map_and_cloudevents_takes_none() -> None:
    decl = copy.deepcopy(ARCHIVE)
    del decl["events"][0]["map"]
    assert link.declaration_errors(decl) != []
    decl = copy.deepcopy(ARCHIVE)
    decl["events"][1]["map"] = {"id": "input.body.id"}
    assert link.declaration_errors(decl) != []


def test_names_of_types() -> None:
    assert link.provider_id("crm-standin") == "crm_standin"
    assert link.capability_id("document.added") == "document_added"
    assert link.capability_id("find-customer") == "find_customer"
    assert link.type_name("archive-standin", ARCHIVE["events"][0]) == (
        "archive_standin/document_added@1"
    )


def test_names_that_collide_under_the_name_rule_are_refused() -> None:
    decl = copy.deepcopy(ARCHIVE)
    decl["events"][1]["name"] = "document_added"
    assert any("collide" in e for e in link.declaration_errors(decl))


def test_source_is_bound_to_the_add_on() -> None:
    assert link.problems("archive-standin", resolved(ARCHIVE)) == []
    assert link.problems("crm-standin", resolved(ARCHIVE)) == ["source names another add-on"]
    assert link.problems("archive-standin", ARCHIVE) == ["data_schema of document.added is a file"]


def test_digest_is_stable_and_follows_every_field() -> None:
    first = link.digest(resolved(ARCHIVE))
    assert first == link.digest(copy.deepcopy(resolved(ARCHIVE)))
    assert first.startswith("sha256:")
    changed = resolved(ARCHIVE)
    changed["events"][0]["map"]["subject"] = "input.body.title"
    assert link.digest(changed) != first


def test_the_derived_registration_is_a_valid_provider_manifest() -> None:
    archive = link.manifest_of("archive-standin", "1.2.0", resolved(ARCHIVE))
    crm = link.manifest_of("crm-standin", "2024.1", CRM)
    assert spec.manifest_errors(archive) == []
    assert spec.manifest_errors(crm) == []
    assert archive["metadata"]["name"] == "archive_standin"
    assert crm["metadata"]["version"] == "0.0.0"  # not a semantic version
    trigger = archive["spec"]["triggers"][0]
    assert (trigger["name"], trigger["trust"], trigger["delivery"]) == (
        "document_added",
        "untrusted",
        "push",
    )
    assert trigger["events"][0]["type"] == "document.added"
    assert trigger["data_class_hint"] == "personal"
    note, find = crm["spec"]["actions"]
    # Without a declared repeatability an action is never repeated.
    assert (note["name"], note["effect"], note["retry"], note["timeout"]) == (
        "add_note",
        "write",
        "at_most_once",
        "10s",
    )
    assert (find["name"], find["effect"], find["retry"]) == ("find_customer", "read", "safe")
    # A service action takes its key from the connection of the step.
    assert crm["spec"]["connection"]["secrets"] == ["api_key"]
    assert "connection" not in archive["spec"]


def test_lookup_of_declared_capabilities() -> None:
    assert sorted(link.events(resolved(ARCHIVE))) == ["document_added", "document_changed"]
    assert link.actions(CRM)["find_customer"]["identity"] == "person"
    assert link.actions(ARCHIVE) == {}


def test_a_declared_schema_never_reads_outside_itself(tmp_path: Path) -> None:
    """Review finding 2: a ``$ref`` to a file or an address is neither
    fetched when data is checked nor accepted in a declaration."""
    secret = tmp_path / "secret.json"
    secret.write_text(json.dumps({"enum": ["the-content-of-a-local-file"]}), encoding="utf-8")
    for ref in (secret.as_uri(), "http://127.0.0.1:9/schema.json", "other.json"):
        schema = {"type": "object", "properties": {"x": {"$ref": ref}}}
        # Nothing is fetched: the schema admits nothing and tells nothing.
        assert link.schema_problem(schema, {"x": "probe"}) == "schema: unusable"
        assert link.schema_problem({"$id": secret.parent.as_uri() + "/", **schema}, {"x": 1}) == (
            "schema: unusable"
        )
        assert link.foreign_refs(schema) == [ref]
        assert link.declaration_errors(_action(input_schema=schema)) == [
            "actions/0/input_schema: $ref"
        ]
        assert link.declaration_errors(_action(output_schema=schema)) == [
            "actions/0/output_schema: $ref"
        ]
        assert link.declaration_errors(_event(data_schema=schema)) == ["events/0/data_schema: $ref"]
        # A schema file of the add-on is inlined after the first check.
        inlined = resolved(ARCHIVE)
        inlined["events"][0]["data_schema"] = schema
        assert "data_schema of document.added refers outside itself" in link.problems(
            "archive-standin", inlined
        )
    # References inside the schema stay usable.
    local = {
        "type": "object",
        "properties": {"x": {"$ref": "#/$defs/id"}},
        "$defs": {"id": {"type": "integer"}},
    }
    assert link.foreign_refs(local) == []
    assert link.declaration_errors(_action(input_schema=local)) == []
    assert link.schema_problem(local, {"x": 1}) is None
    assert link.schema_problem(local, {"x": "one"}) == "x: type"
    dynamic = {"$dynamicRef": "http://127.0.0.1:9/a.json#node"}
    assert link.foreign_refs(dynamic) == ["http://127.0.0.1:9/a.json#node"]


def test_a_place_that_is_filled_later_does_not_count() -> None:
    schema = {"properties": {"a": {"type": "string"}, "b": {"items": {"type": "integer"}}}}
    value = {"a": {}, "b": ["x"]}
    assert link.schema_problem(schema, value) == "a: type"
    assert link.schema_problem(schema, value, skip={("a",)}) == "b/0: type"
    assert link.schema_problem(schema, value, skip={("a",), ("b", 0)}) is None


def test_clear_text_addresses_are_named() -> None:
    """An action with the person's identity never calls ``http://``; with
    ``every`` no action does (profile kritis)."""
    assert link.clear_text(CRM) == []
    assert link.clear_text(CRM, every=True) == []
    clear = copy.deepcopy(CRM)
    clear["actions"][1]["base_url"] = "HTTP://crm-standin:8080"
    assert link.clear_text(clear) == ["find-customer"]
    assert link.problems("crm-standin", clear) == ["base_url of find-customer is clear text"]
    clear["actions"][1]["identity"] = "service"
    # A service action that names an audience carries a run token (ADR 0239),
    # an action that keeps a connection secret does not.
    assert link.clear_text(clear) == ["find-customer"]
    del clear["actions"][1]["audience"]
    assert link.clear_text(clear) == []
    assert link.clear_text(clear, every=True) == ["find-customer"]
