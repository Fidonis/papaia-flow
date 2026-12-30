"""Links from the platform catalog in the registry (FLO-26, PLT-49; ADR
0136): a new entry is a proposal, an approved one offers its blocks and
triggers, a removed one is no longer available, a changed capability gets no
call before it is approved again. Needs ``FLOW_TEST_DSN``."""

from __future__ import annotations

import base64
import json
import time
import uuid
from pathlib import Path
from typing import Any

import catalog_support as cs
from api_support import ApiRig, api_rig, auth
from engine_support import dsn, run  # noqa: F401 - fixture
from link_support import CRM, write_addon
from papaia_kit import events as kit_events

from papaia_flow_contract import link
from papaia_flow_contract.ingress import PgIngress
from papaia_flow_contract.registry import Binding
from papaia_flow_contract.signing import sign
from papaia_flow_interpreter.evaluator import Evaluator
from papaia_flow_services import file_paths, governance, links, platform_catalog
from papaia_flow_services.api import PREFIX
from papaia_flow_services.api_store import Deployments
from papaia_flow_services.commands import LocalControl
from papaia_flow_services.link_receiver import LinkReceiver

TYPES = {
    "probe_items/read_item@1",
    "probe_items/write_item@1",
    "probe_items/delete_item@1",
    "probe_items/item_added@1",
}


def _links(r: ApiRig) -> links.Links:
    control = r.api.control
    assert isinstance(control, LocalControl)  # noqa: S101 - the rig builds it
    return control.links


def _paths(r: ApiRig, catalog: Path, addons: Path | None = None) -> file_paths.FilePaths:
    control = r.api.control
    assert isinstance(control, LocalControl)  # noqa: S101 - the rig builds it

    async def registry() -> object:
        return await control._registry()  # noqa: SLF001 - the planning registry

    async def environment() -> object:
        return control.environment

    return file_paths.FilePaths(
        r.env.pool,
        Deployments(r.env.pool),
        r.registry,
        registry,  # type: ignore[arg-type]
        environment,  # type: ignore[arg-type]
        (("addon", addons),) if addons else (),
        links=control.links,
        catalog=platform_catalog.PlatformCatalog(catalog),
    )


async def _get(r: ApiRig, path: str) -> Any:
    answer = await r.http.get(PREFIX + path, headers=auth("flow-user"))
    assert answer.status_code == 200, answer.text
    return answer.json()


async def _decide(r: ApiRig, addon: str, sub: str = "rev", decision: str = "approve") -> None:
    shown = await _get(r, f"/links/{addon}")
    answer = await r.http.post(
        f"{PREFIX}/links/{addon}/decision",
        json={
            "decision": decision,
            "reason": "checked",
            "declaration_digest": shown["decision_digest"],
        },
        headers=auth("flow-reviewer", sub=sub, key=str(uuid.uuid4())),
    )
    assert answer.status_code == 200, answer.text


async def _approve(r: ApiRig, addon: str, sub: str = "rev") -> None:
    await _decide(r, addon, sub)


async def _reject(r: ApiRig, addon: str, sub: str = "rev") -> None:
    await _decide(r, addon, sub, "reject")


async def _offered(r: ApiRig) -> set[str]:
    return {e["type"] for e in (await _get(r, "/catalogue"))["entries"]}


async def _chain(r: ApiRig) -> list[tuple[str, str, str]]:
    entries, _ = await governance.load(r.env.pool)
    bodies = [json.loads(e.body) for e in entries]
    return [
        (b["action"], b["object"], b["actor"]) for b in bodies if b["action"].startswith("link.")
    ]


def test_an_entry_of_the_catalog_is_a_proposal_and_after_approval_blocks_and_trigger(
    dsn: str,  # noqa: F811
    tmp_path: Path,
) -> None:
    async def body() -> None:
        async with api_rig(dsn) as r:
            catalog = cs.write(tmp_path / "platform" / "services.json", cs.surface())
            paths = _paths(r, catalog)
            assert await paths.scan() == {}
            # The connection is installed: nothing of Flow is touched.
            cs.write(catalog, cs.surface(), cs.entry("probe.items"))
            assert await paths.scan() == {"link.proposed": 1}
            assert await paths.scan() == {"link.unchanged": 1}
            shown = await _get(r, "/links/probe-items")
            assert (shown["state"], shown["pending"]) == ("proposed", True)
            assert shown["proposed_by"] == "catalog:probe-items"
            assert shown["addon_version"] == "0.1.0"
            assert not await _offered(r) & TYPES
            await _approve(r, "probe-items")
            assert await _offered(r) >= TYPES
            entries = {e["type"]: e for e in (await _get(r, "/catalogue"))["entries"]}
            write = entries["probe_items/write_item@1"]
            assert (write["kind"], write["origin"], write["effect"], write["identity"]) == (
                "action",
                "link",
                "write",
                "person",
            )
            assert write["data_class_max"] == "internal"
            assert entries["probe_items/item_added@1"]["kind"] == "trigger"
            refusal = _links(r).refusal
            assert await refusal("probe_items", "write_item", "internal", "caller") == ""
            chain = await _chain(r)
            assert ("link.proposed", "probe-items", "flow-control") in chain
            assert ("link.decided", "probe-items=approve", "P-rev") in chain

    run(body())


def test_a_changed_capability_gets_no_call_before_it_is_approved_again(
    dsn: str,  # noqa: F811
    tmp_path: Path,
) -> None:
    """FLO-26-A4, PLT-49-A4."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            catalog = cs.write(tmp_path / "services.json", cs.entry("probe.items"))
            paths = _paths(r, catalog)
            await paths.scan()
            await _approve(r, "probe-items")
            changed = [
                cs.operation("read_item", "write", resource=dict(cs.RESOURCE)),
                cs.operation("write_item", "write"),
            ]
            cs.write(catalog, cs.entry("probe.items", operations=changed, state="stopped"))
            assert await paths.scan() == {"link.proposed": 1}
            refusal = _links(r).refusal
            assert await refusal("probe_items", "read_item", "internal", "caller") == "link_changed"
            # Taken back by the new description: no call either.
            assert await refusal("probe_items", "delete_item", "internal", "caller") == (
                "link_changed"
            )
            # What did not change stays usable.
            assert await refusal("probe_items", "write_item", "internal", "caller") == ""
            assert link.REFUSAL_CODES["link_changed"] == "FLOW-CAPABILITY-CHANGED"
            await _approve(r, "probe-items", sub="rev2")
            assert await refusal("probe_items", "read_item", "internal", "caller") == ""
            assert await refusal("probe_items", "delete_item", "internal", "caller") == (
                "link_action"
            )
            entries = {e["type"]: e for e in (await _get(r, "/catalogue"))["entries"]}
            assert entries["probe_items/read_item@1"]["effect"] == "write"

    run(body())


def _changed() -> list[dict[str, Any]]:
    """``read_item`` writes now, ``delete_item`` is taken back."""
    return [
        cs.operation("read_item", "write", resource=dict(cs.RESOURCE)),
        cs.operation("write_item", "write"),
    ]


async def _held(r: ApiRig) -> None:
    """The changed and the withdrawn capability get no call and are not
    offered with the description that was approved; the rest is usable."""
    refusal = _links(r).refusal
    assert await refusal("probe_items", "read_item", "internal", "caller") == "link_changed"
    assert await refusal("probe_items", "delete_item", "internal", "caller") == "link_changed"
    assert await refusal("probe_items", "write_item", "internal", "caller") == ""
    offered = await _offered(r)
    assert not offered & {"probe_items/read_item@1", "probe_items/delete_item@1"}
    assert offered >= {"probe_items/write_item@1", "probe_items/item_added@1"}
    control = r.api.control
    assert isinstance(control, LocalControl)  # noqa: S101 - the rig builds it
    planned = {d.name for d in (await control._registry()).descriptors}  # noqa: SLF001
    assert not planned & {"read_item", "delete_item"}
    assert "write_item" in planned


def test_a_rejected_change_opens_nothing(dsn: str, tmp_path: Path) -> None:  # noqa: F811
    """FLO-26-A4, PLT-49-A4: the cautious decision is no approval. After a
    person rejects the changed declaration the capability is still not
    called with the description approved earlier, whatever ``pending`` says;
    only the catalog going back to what was approved lifts it."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            catalog = cs.write(tmp_path / "services.json", cs.entry("probe.items"))
            paths = _paths(r, catalog)
            await paths.scan()
            await _approve(r, "probe-items")
            cs.write(catalog, cs.entry("probe.items", operations=_changed()))
            assert await paths.scan() == {"link.proposed": 1}
            await _held(r)
            await _reject(r, "probe-items", sub="rev2")
            shown = await _get(r, "/links/probe-items")
            assert (shown["state"], shown["pending"]) == ("active", False)
            assert shown["rejected_digest"] == shown["declaration_digest"]
            await _held(r)
            # The next passes change nothing about it.
            assert await paths.scan() == {"link.unchanged": 1}
            await _held(r)
            assert "probe_items/read_item@1" not in shown["types"]
            assert "probe_items/write_item@1" in shown["types"]
            # The add-on declares again what was approved: usable as approved.
            cs.write(catalog, cs.entry("probe.items"))
            assert await paths.scan() == {"link.unchanged": 1}
            refusal = _links(r).refusal
            for name in ("read_item", "write_item", "delete_item"):
                assert await refusal("probe_items", name, "internal", "caller") == ""
            assert await _offered(r) >= TYPES
            entries = {e["type"]: e for e in (await _get(r, "/catalogue"))["entries"]}
            assert entries["probe_items/read_item@1"]["effect"] == "read"

    run(body())


def test_an_approval_after_a_rejection_lifts_the_hold(dsn: str, tmp_path: Path) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            catalog = cs.write(tmp_path / "services.json", cs.entry("probe.items"))
            paths = _paths(r, catalog)
            await paths.scan()
            await _approve(r, "probe-items")
            cs.write(catalog, cs.entry("probe.items", operations=_changed()))
            await paths.scan()
            await _reject(r, "probe-items", sub="rev2")
            await _held(r)
            # A further change is a proposal again; its approval decides.
            cs.write(catalog, cs.entry("probe.items", version="0.2.0", operations=_changed()))
            assert await paths.scan() == {"link.unchanged": 1}
            await _held(r)
            again = [*_changed(), cs.operation("delete_item", "delete")]
            cs.write(catalog, cs.entry("probe.items", version="0.2.0", operations=again))
            assert await paths.scan() == {"link.proposed": 1}
            refusal = _links(r).refusal
            assert await refusal("probe_items", "read_item", "internal", "caller") == "link_changed"
            assert await refusal("probe_items", "delete_item", "internal", "caller") == ""
            await _approve(r, "probe-items", sub="rev3")
            for name in ("read_item", "write_item", "delete_item"):
                assert await refusal("probe_items", name, "internal", "caller") == ""
            entries = {e["type"]: e for e in (await _get(r, "/catalogue"))["entries"]}
            assert entries["probe_items/read_item@1"]["effect"] == "write"

    run(body())


def test_a_link_of_a_copied_manifest_gets_no_call_while_the_catalog_proposes_it(
    dsn: str,  # noqa: F811
    tmp_path: Path,
) -> None:
    """Migration: a link approved from a section carries no description
    digest. Once the catalog declares the same name, nothing of the earlier
    declaration is called or offered before a person decided, also after a
    rejection."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            addons = tmp_path / "addons"
            write_addon(addons, "probe-items", dict(CRM, source="urn:papaia:addon:probe-items"))
            control = r.api.control
            assert isinstance(control, LocalControl)  # noqa: S101 - the rig builds it
            assert await control.links.scan(addons) == {"proposed": 1}
            await _approve(r, "probe-items")
            refusal = _links(r).refusal
            assert await refusal("probe_items", "add_note", "internal", "service") == ""
            catalog = cs.write(tmp_path / "services.json", cs.entry("probe.items"))
            paths = _paths(r, catalog, addons)
            assert await paths.scan() == {"link.proposed": 1, "link.shadowed": 1}
            assert await refusal("probe_items", "add_note", "internal", "service") == (
                "link_changed"
            )
            assert "probe_items/add_note@1" not in await _offered(r)
            await _reject(r, "probe-items", sub="rev2")
            assert await refusal("probe_items", "add_note", "internal", "service") == (
                "link_changed"
            )
            # A section that changes keeps the rule of sections: the approved
            # declaration stays in force until the decision.
            write_addon(addons, "crm-standin", CRM)
            await paths.scan()
            await _approve(r, "crm-standin")
            write_addon(addons, "crm-standin", dict(CRM, actions=CRM["actions"][:1]))
            await paths.scan()
            assert await refusal("crm_standin", "add_note", "internal", "service") == ""

    run(body())


def test_a_removed_entry_is_no_longer_available(dsn: str, tmp_path: Path) -> None:  # noqa: F811
    """FLO-26-A3."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            catalog = cs.write(tmp_path / "services.json", cs.entry("probe.items"))
            paths = _paths(r, catalog)
            await paths.scan()
            await _approve(r, "probe-items")
            cs.write(catalog, cs.surface())
            assert await paths.scan() == {"link.suspended": 1}
            shown = await _get(r, "/links/probe-items")
            assert (shown["state"], shown["suspended_reason"]) == ("suspended", "removed")
            assert not await _offered(r) & TYPES
            refusal = _links(r).refusal
            assert await refusal("probe_items", "read_item", "internal", "caller") == "link_gone"
            assert link.REFUSAL_CODES["link_gone"] == "FLOW-BLOCK-GONE"
            # Installed again: a proposal, never in force by itself.
            cs.write(catalog, cs.entry("probe.items"))
            assert await paths.scan() == {"link.proposed": 1}
            assert await refusal("probe_items", "read_item", "internal", "caller") == "link_gone"
            await _approve(r, "probe-items", sub="rev2")
            assert await refusal("probe_items", "read_item", "internal", "caller") == ""

    run(body())


def test_an_unreadable_catalog_suspends_nothing(dsn: str, tmp_path: Path) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            catalog = cs.write(tmp_path / "services.json", cs.entry("probe.items"))
            await _paths(r, catalog).scan()
            await _approve(r, "probe-items")
            # A new process that finds a file it cannot use knows nothing.
            catalog.write_bytes(b"not json")
            assert await _paths(r, catalog).scan() == {"link.busy": 1}
            assert (await _get(r, "/links/probe-items"))["state"] == "active"

    run(body())


def test_a_catalog_file_that_is_not_there_at_the_start_suspends_nothing(
    dsn: str,  # noqa: F811
    tmp_path: Path,
) -> None:
    """A restart of flow-control before the core rendered the file costs no
    approval: nothing is known then, the pass does not run."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            catalog = cs.write(tmp_path / "services.json", cs.entry("probe.items"))
            await _paths(r, catalog).scan()
            await _approve(r, "probe-items")
            catalog.unlink()
            paths = _paths(r, catalog)
            assert await paths.scan() == {"link.busy": 1}
            assert (await _get(r, "/links/probe-items"))["state"] == "active"
            # The file is back: the same process goes on, nothing to decide.
            cs.write(catalog, cs.entry("probe.items"))
            assert await paths.scan() == {"link.unchanged": 1}
            # An empty catalog that is there is an answer: the entry is gone.
            cs.write(catalog, cs.surface())
            assert await paths.scan() == {"link.suspended": 1}

    run(body())


def test_the_catalog_comes_before_a_section_of_the_same_name(
    dsn: str,  # noqa: F811
    tmp_path: Path,
) -> None:
    """A delivery may still bring ``flow:`` sections; the catalog wins, and
    neither source suspends what the other declares."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            addons = tmp_path / "addons"
            write_addon(addons, "crm-standin", CRM)
            twin = dict(CRM, source="urn:papaia:addon:probe-items")
            write_addon(addons, "probe-items", twin)
            catalog = cs.write(tmp_path / "services.json", cs.entry("probe.items"))
            paths = _paths(r, catalog, addons)
            assert await paths.scan() == {"link.proposed": 2, "link.shadowed": 1}
            assert (await _get(r, "/links/probe-items"))["proposed_by"] == "catalog:probe-items"
            assert (await _get(r, "/links/crm-standin"))["proposed_by"] == (
                "file:addon/crm-standin/papaia-app.yaml"
            )
            assert await paths.scan() == {"link.unchanged": 2, "link.shadowed": 1}

    run(body())


ACTIONS = ("read_item", "write_item", "delete_item")


async def _all_held(r: ApiRig) -> None:
    """No action of the approved declaration gets a call or is offered: the
    catalog declares the link, and what it declares has no description."""
    refusal = _links(r).refusal
    for name in ACTIONS:
        assert await refusal("probe_items", name, "internal", "caller") == "link_changed", name
    offered = await _offered(r)
    assert not offered & {f"probe_items/{name}@1" for name in ACTIONS}
    shown = await _get(r, "/links/probe-items")
    assert shown["state"] == "active"
    assert not {f"probe_items/{name}@1" for name in ACTIONS} & set(shown["types"])
    control = r.api.control
    assert isinstance(control, LocalControl)  # noqa: S101 - the rig builds it
    planned = {d.name for d in (await control._registry()).descriptors}  # noqa: SLF001
    assert not planned & set(ACTIONS)


async def _all_usable(r: ApiRig) -> None:
    refusal = _links(r).refusal
    for name in ACTIONS:
        assert await refusal("probe_items", name, "internal", "caller") == "", name
    assert await _offered(r) >= TYPES


def _outside_reference() -> list[dict[str, Any]]:
    schema = {"$ref": "https://schemas.example.org/item.json"}
    return [*_changed()[:1], cs.operation("write_item", "write", input_schema=schema)]


def _other_spelling() -> dict[str, Any]:
    return {"operations": _changed(), "events": [cs.event("item..added")]}


def test_a_changed_entry_beside_a_second_entry_of_the_same_name_gets_no_call(
    dsn: str,  # noqa: F811
    tmp_path: Path,
) -> None:
    """FLO-26-A4, PLT-49-A4: an upgrade that changes a capability while a
    second entry takes the same link name leaves no declaration at all.
    The earlier description is not used meanwhile, by any process and
    after a restart; the approved state coming back lifts it."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            catalog = cs.write(tmp_path / "services.json", cs.entry("probe.items"))
            paths = _paths(r, catalog)
            await paths.scan()
            await _approve(r, "probe-items")
            await _all_usable(r)
            twin = cs.entry("probe_items", operations=[cs.operation("read_item", "read")])
            cs.write(catalog, cs.entry("probe.items", operations=_changed()), twin)
            assert await paths.scan() == {"link.invalid": 1}
            await _all_held(r)
            shown = await _get(r, "/links/probe-items")
            assert shown["source_unsound"] == "name"
            # Nothing to decide: there is no declaration a person could read.
            assert (shown["pending"], shown["decision_digest"]) == (False, None)
            # The next passes, and a process that starts anew, keep it.
            assert await paths.scan() == {}
            assert await _paths(r, catalog).scan() == {}
            _links(r)._invalid.clear()  # noqa: SLF001 - what a restart forgets
            await paths.scan()
            await _all_held(r)
            # The trigger is not this rule's business (ADR 0136, open points).
            assert "probe_items/item_added@1" in await _offered(r)
            # The second entry is gone, the change stays: a proposal, and
            # only what changed is held.
            cs.write(catalog, cs.entry("probe.items", operations=_changed()))
            assert await paths.scan() == {"link.proposed": 1}
            assert (await _get(r, "/links/probe-items"))["source_unsound"] is None
            await _held(r)
            # Both at once again, then the approved state alone.
            cs.write(catalog, cs.entry("probe.items", operations=_changed()), twin)
            await paths.scan()
            await _all_held(r)
            cs.write(catalog, cs.entry("probe.items"))
            assert await paths.scan() == {"link.unchanged": 1}
            await _all_usable(r)
            chain = await _chain(r)
            assert ("link.invalid", "probe-items", "flow-control") in chain

    run(body())


def test_a_changed_entry_without_a_declaration_gets_no_call(
    dsn: str,  # noqa: F811
    tmp_path: Path,
) -> None:
    """The same for every other reason an entry has no declaration: a
    schema that refers outside itself, an event in another spelling. An
    approved new declaration lifts it."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            catalog = cs.write(tmp_path / "services.json", cs.entry("probe.items"))
            paths = _paths(r, catalog)
            await paths.scan()
            await _approve(r, "probe-items")
            cs.write(catalog, cs.entry("probe.items", operations=_outside_reference()))
            assert await paths.scan() == {"link.invalid": 1}
            await _all_held(r)
            assert (await _get(r, "/links/probe-items"))["source_unsound"] in ("schema", "source")
            cs.write(catalog, cs.entry("probe.items", **_other_spelling()))
            assert await paths.scan() == {"link.invalid": 1}
            await _all_held(r)
            assert (await _get(r, "/links/probe-items"))["source_unsound"] == "name"
            # A sound new declaration: a proposal; its approval decides.
            cs.write(catalog, cs.entry("probe.items", operations=_changed()))
            assert await paths.scan() == {"link.proposed": 1}
            await _held(r)
            await _approve(r, "probe-items", sub="rev2")
            refusal = _links(r).refusal
            assert await refusal("probe_items", "read_item", "internal", "caller") == ""
            assert await refusal("probe_items", "write_item", "internal", "caller") == ""
            entries = {e["type"]: e for e in (await _get(r, "/catalogue"))["entries"]}
            assert entries["probe_items/read_item@1"]["effect"] == "write"

    run(body())


def test_an_entry_without_a_declaration_takes_over_no_approved_section_and_frees_no_section(
    dsn: str,  # noqa: F811
    tmp_path: Path,
) -> None:
    """The catalog names a link a section was approved for, but what it
    declares has no description: nothing of the section is called. A
    section that is not sound, with no catalog entry of its name, keeps the
    rule of sections (ADR 0115)."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            addons = tmp_path / "addons"
            write_addon(addons, "probe-items", dict(CRM, source="urn:papaia:addon:probe-items"))
            write_addon(addons, "crm-standin", CRM)
            catalog = cs.write(tmp_path / "services.json", cs.surface())
            paths = _paths(r, catalog, addons)
            assert await paths.scan() == {"link.proposed": 2}
            await _approve(r, "probe-items")
            await _approve(r, "crm-standin")
            refusal = _links(r).refusal
            cs.write(catalog, cs.entry("probe.items", operations=_outside_reference()))
            (addons / "crm-standin" / "papaia-app.yaml").write_text("flow: [", encoding="utf-8")
            assert await paths.scan() == {"link.invalid": 2, "link.shadowed": 1}
            assert await refusal("probe_items", "add_note", "internal", "service") == (
                "link_changed"
            )
            assert "probe_items/add_note@1" not in await _offered(r)
            assert await refusal("crm_standin", "add_note", "internal", "service") == ""
            assert "crm_standin/add_note@1" in await _offered(r)
            assert (await _get(r, "/links/crm-standin"))["source_unsound"] is None

    run(body())


def test_a_catalog_link_takes_an_event_as_the_platforms_contract_signs_it(
    dsn: str,  # noqa: F811
    tmp_path: Path,
) -> None:
    """papaia-kit contract/events.md (add-on API generation 23): Standard Webhooks
    over the body without the target, source = entry id, type = entry/event@version.
    The sender here is the kit's own code, so both sides read one contract."""
    secret = base64.b64encode(b"e" * 32).decode()

    def kit_delivery(**change: Any) -> tuple[bytes, dict[str, str]]:
        event = kit_events.cloud_event(
            entry="probe.items",
            name="item.added",
            version=1,
            data={"item_id": "i-1"},
            event_id=str(uuid.uuid4()),
        )
        event.update(change)
        raw = json.dumps(event, separators=(",", ":")).encode()
        return raw, dict(kit_events.headers(secret, event["id"], raw))

    async def body() -> None:
        async with api_rig(dsn) as r:
            catalog = cs.write(tmp_path / "services.json", cs.entry("probe.items"))
            assert await _paths(r, catalog).scan() == {"link.proposed": 1}
            await _approve(r, "probe-items")
            registry = _links(r)
            await registry.set_secret("probe-items", secret, actor="P-adm")
            evaluator = Evaluator()
            try:
                receiver = LinkReceiver(
                    r.env.pool,
                    PgIngress(r.env.pool, b"k" * 32),
                    evaluator,
                    registry.signing_secrets,
                )

                async def post(raw: bytes, headers: dict[str, str]) -> tuple[int, Any]:
                    answer = await receiver.receive("probe-items", "item.added", headers, raw)
                    return answer.status, answer.handed_over

                assert await post(*kit_delivery()) == (202, True)
                # Another entry's id, or a type of another event, is refused.
                refused = await post(*kit_delivery(source="probe.other"))
                assert refused[0] == 403  # noqa: PLR2004
                wrong_type = await post(*kit_delivery(type="probe.items/item.removed@1"))
                assert wrong_type[0] == 403  # noqa: PLR2004
                # The body changed after signing: no signature.
                raw, headers = kit_delivery()
                assert (await post(raw.replace(b"i-1", b"i-2"), headers))[0] == 401  # noqa: PLR2004
                # A delivery signed for the target, the profile before, still counts.
                message_id = str(uuid.uuid4())
                event = {
                    "specversion": "1.0",
                    "id": message_id,
                    "source": link.SOURCE_PREFIX + "probe-items",
                    "type": "item.added",
                    "data": {"item_id": "i-3"},
                }
                raw = json.dumps(event).encode()
                bound = sign(
                    raw,
                    msg_id=message_id,
                    timestamp=time.time(),
                    secret=base64.b64decode(secret),
                    bound="probe-items/item.added",
                )
                assert await post(raw, dict(bound)) == (202, True)

                # ADR 0230: what a provider reads of the event that started a
                # run. The origin is the ENTRY by its id, the type is the
                # declared name without entry and version, the id the sender's.
                await r.registry.bind(
                    Binding(
                        id="sort.added",
                        provider="probe_items",
                        trigger="item_added",
                        workflow="sort",
                        folder="demo",
                        deployment_digest="sha256:" + "a" * 64,
                        config={},
                        source="urn:papaia:flow:sort:added",
                    )
                )

                async def stated(raw: bytes, headers: dict[str, str]) -> Any:
                    assert await post(raw, headers) == (202, True)
                    seq = await r.env.pool.fetchval("SELECT max(seq) FROM flow_providers.events")
                    return await r.registry.starting_event(0, seq)

                raw, headers = kit_delivery()
                assert json.loads(raw)["type"] == "probe.items/item.added@1"
                assert await stated(raw, headers) == {
                    "origin": "catalog:probe.items",
                    "provider": "probe_items",
                    "type": "item.added",
                    "subscription": "sort.added",
                    "id": json.loads(raw)["id"],
                }
                # A second entry whose id gives the same link name gets no link
                # of its own, but its events pass the approved one: the provider
                # is the same, the origin is not.
                cs.write(catalog, cs.entry("probe.items"), cs.entry("probe_items"))
                assert await _paths(r, catalog).scan() == {"link.invalid": 1}
                twin = await stated(
                    *kit_delivery(source="probe_items", type="probe_items/item.added@1")
                )
                assert (twin["origin"], twin["provider"]) == ("catalog:probe_items", "probe_items")
                # The profile before names no entry; it is not taken for one.
                event["id"] = message_id = str(uuid.uuid4())
                raw = json.dumps(event).encode()
                unnamed = await stated(
                    raw,
                    dict(
                        sign(
                            raw,
                            msg_id=message_id,
                            timestamp=time.time(),
                            secret=base64.b64decode(secret),
                            bound="probe-items/item.added",
                        )
                    ),
                )
                assert (unnamed["origin"], unnamed["provider"]) == (
                    "link:probe-items",
                    "probe_items",
                )
            finally:
                evaluator.close()

    run(body())
