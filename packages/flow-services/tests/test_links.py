"""Links of add-ons (ADR 0115, OP-108): a ``flow:`` section in an add-on
manifest is a proposal; nothing of it is usable before a second person
approved it; a changed declaration is a new proposal while the approved one
stays in force; a removed add-on suspends its link. Checked against stand-in
add-on directories. Needs ``FLOW_TEST_DSN``."""

from __future__ import annotations

import base64
import copy
import dataclasses
import json
import threading
import time
import uuid
from pathlib import Path
from typing import Any

import pytest
from api_support import ApiRig, api_rig, auth
from engine_support import dsn, run  # noqa: F401 - fixture
from link_support import ARCHIVE, CRM, write_addon

from papaia_flow_contract import link
from papaia_flow_contract.registry import Binding
from papaia_flow_services import file_paths, governance, links
from papaia_flow_services.api import PREFIX
from papaia_flow_services.api_store import Deployments
from papaia_flow_services.commands import LocalControl
from papaia_flow_services.secret_store import CONNECTION

FILE_ACTOR = "file:addon/crm-standin/papaia-app.yaml"
NOTE_FLOW = """\
apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata: {name: note-on-document, folder: demo}
spec:
  data_class: internal
  run_as: {mode: service, identity: svc-flow-demo}
  triggers:
    - {id: added, type: archive_standin/document_added@1}
  steps:
    - id: note
      type: crm_standin/add_note@1
      input: {customer: c-1, text: "Document ${trigger.data.document_id} was added"}
"""
TYPES = {"archive_standin/document_added@1", "crm_standin/add_note@1"}


def _links(r: ApiRig) -> links.Links:
    control = r.api.control
    assert isinstance(control, LocalControl)  # noqa: S101 - the rig builds it
    return control.links


def _key() -> dict[str, Any]:
    return {"key": str(uuid.uuid4())}


async def _get(r: ApiRig, path: str, *roles: str) -> Any:
    answer = await r.http.get(PREFIX + path, headers=auth(*(roles or ("flow-user",))))
    assert answer.status_code == 200, answer.text  # noqa: PLR2004
    return answer.json()


async def _decide(
    r: ApiRig, addon: str, decision: str = "approve", sub: str = "rev", digest: str | None = None
) -> Any:
    """Decide as a reviewer who read the link just now (or, with ``digest``,
    some time ago)."""
    if digest is None:
        shown = await _get(r, f"/links/{addon}")
        digest = shown["decision_digest"] or shown["declaration_digest"]
    return await r.http.post(
        f"{PREFIX}/links/{addon}/decision",
        json={"decision": decision, "reason": "checked", "declaration_digest": digest},
        headers=auth("flow-reviewer", sub=sub, **_key()),
    )


async def _approve_both(r: ApiRig, root: Path) -> None:
    write_addon(root, "archive-standin", ARCHIVE)
    write_addon(root, "crm-standin", CRM)
    await _links(r).scan(root)
    for addon in ("archive-standin", "crm-standin"):
        assert (await _decide(r, addon)).status_code == 200  # noqa: PLR2004


async def _plan(r: ApiRig, text: str = NOTE_FLOW) -> dict[str, Any]:
    answer = await r.http.post(
        PREFIX + "/workflows/plan", json={"definition": text}, headers=auth("flow-author")
    )
    assert answer.status_code == 200, answer.text  # noqa: PLR2004
    planned: dict[str, Any] = answer.json()
    return planned


async def _chain(r: ApiRig, prefix: str = "link.") -> list[tuple[str, str, str]]:
    entries, _ = await governance.load(r.env.pool)
    bodies = [json.loads(e.body) for e in entries]
    return [
        (b["action"], b["object"], b["actor"]) for b in bodies if b["action"].startswith(prefix)
    ]


async def _proposer_refused(r: ApiRig, digest: str) -> str:
    """The reason the proposer is refused with four eyes on (ADR 0205)."""
    registry = _links(r)
    registry.four_eyes = lambda: True
    try:
        with pytest.raises(links.LinkError) as refused:
            await registry.decide(
                "crm-standin", approve=True, actor=FILE_ACTOR, reason="x", digest=digest
            )
    finally:
        registry.four_eyes = None
    return refused.value.reason


def test_the_address_of_a_bridge_set_after_the_approval_is_taken(
    dsn: str,  # noqa: F811
    tmp_path: Path,
) -> None:
    """A bridge starts with the approved declaration, so its address is set
    after the approval; the next start of flow-control takes it."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            await _approve_both(r, tmp_path)
            registry = _links(r)

            async def addresses() -> dict[str, str | None]:
                rows = await registry.pool.fetch(
                    "SELECT name, endpoint FROM flow_providers.providers"
                )
                return {row["name"]: row["endpoint"] for row in rows}

            before = await addresses()
            assert before["crm_standin"] is None
            registry.endpoint = links.endpoints_from("crm_standin=https://bridge:8443,demo=x")
            await registry.adopt_endpoints()
            # Links only: a provider of its own keeps its address.
            assert await addresses() == {**before, "crm_standin": "https://bridge:8443"}

    run(body())


def test_a_scanned_declaration_is_a_proposal_until_a_second_person_approves(  # noqa: PLR0915
    dsn: str,  # noqa: F811
    tmp_path: Path,
) -> None:
    async def body() -> None:
        async with api_rig(dsn) as r:
            write_addon(tmp_path, "archive-standin", ARCHIVE)
            write_addon(tmp_path, "crm-standin", CRM)
            write_addon(tmp_path, "plain-addon", None)  # no flow section: no link
            assert await _links(r).scan(tmp_path) == {"proposed": 2}
            assert await _links(r).scan(tmp_path) == {"unchanged": 2}
            listing = (await _get(r, "/links"))["links"]
            assert [(e["addon"], e["state"], e["pending"]) for e in listing] == [
                ("archive-standin", "proposed", True),
                ("crm-standin", "proposed", True),
            ]
            shown = await _get(r, "/links/crm-standin")
            assert shown["proposed_by"] == FILE_ACTOR
            assert shown["addon_version"] == "1.2.0"
            assert shown["approved_digest"] is None
            assert shown["types"] == []
            # Nothing of an unapproved link is usable.
            offered = {e["type"] for e in (await _get(r, "/catalogue"))["entries"]}
            assert not offered & TYPES
            planned = await _plan(r)
            assert {i["code"] for i in planned["issues"]} == {"FLOW-REL-UNKNOWN-CAPABILITY"}
            assert await r.api.catalog.providers() == [
                p for p in await r.api.catalog.providers() if p["name"] == "demo"
            ]
            # The proposer cannot approve while four eyes are on (ADR 0205),
            # nor a person without the right.
            assert await _proposer_refused(r, shown["declaration_digest"]) == "same_person"
            admin = await r.http.post(
                PREFIX + "/links/crm-standin/decision",
                json={
                    "decision": "approve",
                    "reason": "mine",
                    "declaration_digest": shown["declaration_digest"],
                },
                headers=auth("flow-admin", sub="adm", **_key()),
            )
            assert admin.status_code == 403  # noqa: PLR2004
            for addon in ("archive-standin", "crm-standin"):
                decided = await _decide(r, addon)
                assert decided.status_code == 200, decided.text  # noqa: PLR2004
                assert decided.json()["state"] == "active"
            shown = await _get(r, "/links/crm-standin")
            assert (shown["state"], shown["pending"], shown["approved_by"]) == (
                "active",
                False,
                "P-rev",
            )
            assert shown["approved_digest"] == shown["declaration_digest"]
            assert shown["types"] == ["crm_standin/add_note@1", "crm_standin/find_customer@1"]
            # Now validation, plan and the catalogue know the types.
            planned = await _plan(r)
            assert planned["ok"], planned["issues"]
            assert planned["capabilities"] == [
                "tool:archive_standin/document_added:read",
                "tool:crm_standin/add_note:write",
            ]
            entries = {e["type"]: e for e in (await _get(r, "/catalogue"))["entries"]}
            note = entries["crm_standin/add_note@1"]
            assert (note["kind"], note["origin"], note["effect"], note["identity"]) == (
                "action",
                "link",
                "write",
                "service",
            )
            assert note["title"] == {"de": "Notiz anlegen", "en": "Add note"}
            assert note["data_class_max"] == "personal"
            assert note["repeatability"] == "at_most_once"
            added = entries["archive_standin/document_added@1"]
            assert (added["kind"], added["trust"], added["data_class_hint"]) == (
                "trigger",
                "untrusted",
                "personal",
            )
            assert added["output_schema"]["required"] == ["document_id", "title"]
            # Built-in types and providers are listed with their origin.
            assert entries["wait@1"]["origin"] == "builtin"
            assert entries["manual@1"]["kind"] == "trigger"
            assert entries["demo/tick@1"]["origin"] == "provider"
            again = await _decide(r, "crm-standin")
            assert (again.status_code, again.json()["code"]) == (409, "FLOW-LINK-NOT-PROPOSED")
            chain = await _chain(r)
            assert ("link.proposed", "crm-standin", "flow-control") in chain
            assert ("link.decided", "crm-standin=approve", "P-rev") in chain

    run(body())


def test_a_changed_declaration_is_a_new_proposal_while_the_old_one_stays_in_force(
    dsn: str,  # noqa: F811
    tmp_path: Path,
) -> None:
    async def body() -> None:
        async with api_rig(dsn) as r:
            await _approve_both(r, tmp_path)
            before = await _get(r, "/links/crm-standin")
            wider = copy.deepcopy(CRM)
            wider["actions"][0]["effect"] = "send"
            wider["actions"][0]["data_class_max"] = "special"
            write_addon(tmp_path, "crm-standin", wider, version="1.3.0")
            assert await _links(r).scan(tmp_path) == {"proposed": 1, "unchanged": 1}
            pending = await _get(r, "/links/crm-standin")
            assert (pending["state"], pending["pending"]) == ("active", True)
            assert pending["approved_digest"] == before["approved_digest"]
            assert pending["declaration_digest"] != before["approved_digest"]
            assert (pending["addon_version"], pending["approved_version"]) == ("1.3.0", "1.2.0")
            # The approved declaration stays in force: effect and data class.
            assert (await _plan(r))["capabilities"][1] == "tool:crm_standin/add_note:write"
            entries = {e["type"]: e for e in (await _get(r, "/catalogue"))["entries"]}
            assert entries["crm_standin/add_note@1"]["data_class_max"] == "personal"
            # A rejection keeps it; the rejected file is not proposed again.
            rejected = await _decide(r, "crm-standin", "reject")
            assert rejected.json()["state"] == "active"
            assert (await _get(r, "/links/crm-standin"))["pending"] is False
            assert await _links(r).scan(tmp_path) == {"unchanged": 2}
            # Another change, approved, replaces what is in force.
            wider["actions"][0]["data_class_max"] = "confidential"
            write_addon(tmp_path, "crm-standin", wider, version="1.3.1")
            assert await _links(r).scan(tmp_path) == {"proposed": 1, "unchanged": 1}
            # Sending confidential data: one person while four eyes are off (ADR 0205).
            alone = (await _decide(r, "crm-standin")).json()
            assert (alone["state"], alone["selbstfreigabe"]) == ("active", True)
            assert (await _plan(r))["capabilities"][1] == "tool:crm_standin/add_note:send"

    run(body())


def test_a_removed_add_on_suspends_its_link_and_names_the_affected_workflows(  # noqa: PLR0915
    dsn: str,  # noqa: F811
    tmp_path: Path,
) -> None:
    async def body() -> None:
        async with api_rig(dsn) as r:
            await _approve_both(r, tmp_path)
            planned = await _plan(r)
            await Deployments(r.env.pool).add(
                workflow="note-on-document",
                folder="demo",
                state="active",
                definition=NOTE_FLOW,
                definition_digest=planned["definition_digest"],
                deployment_digest=planned["deployment_digest"],
                lock=planned["lock"],
                capabilities=planned["capabilities"],
                actor="rig",
            )
            await r.registry.bind(
                Binding(
                    id="note-on-document.added",
                    provider="archive_standin",
                    trigger="document_added",
                    workflow="note-on-document",
                    folder="demo",
                    deployment_digest=planned["deployment_digest"],
                    config={},
                    source="urn:papaia:flow:note-on-document:added",
                )
            )
            # The section disappears from one manifest, the other directory goes.
            write_addon(tmp_path, "archive-standin", None)
            (tmp_path / "crm-standin" / "papaia-app.yaml").unlink()
            (tmp_path / "crm-standin").rmdir()
            assert await _links(r).scan(tmp_path) == {"suspended": 2}
            for addon in ("archive-standin", "crm-standin"):
                shown = await _get(r, f"/links/{addon}")
                assert (shown["state"], shown["suspended_by"], shown["suspended_reason"]) == (
                    "suspended",
                    "flow-control",
                    "removed",
                )
                assert shown["affected_workflows"] == ["note-on-document"]
            providers = {p["name"]: p["state"] for p in await r.api.catalog.providers()}
            assert providers["archive_standin"] == providers["crm_standin"] == "suspended"
            offered = {e["type"] for e in (await _get(r, "/catalogue"))["entries"]}
            assert not offered & TYPES
            # A step of the suspended link is refused with a typed reason.
            assert await _links(r).refusal("crm_standin", "add_note", "internal", "service") == (
                "link_suspended"
            )
            # Nothing to resume while the declaration is gone.
            gone = await _decide(r, "crm-standin")
            assert (gone.status_code, gone.json()["code"]) == (409, "FLOW-LINK-NOT-PROPOSED")
            # Within the grace time nothing else happens; after it the link is retired.
            assert await _links(r).scan(tmp_path) == {}
            _links(r).grace_s = 0.0
            assert await _links(r).scan(tmp_path) == {"retired": 2}
            assert (await _get(r, "/links/crm-standin"))["state"] == "retired"
            active = await r.env.pool.fetchval(
                "SELECT active FROM flow_providers.subscriptions"
                " WHERE id = 'note-on-document.added'"
            )
            assert active is False
            chain = await _chain(r)
            assert ("link.suspended", "crm-standin", "flow-control") in chain
            assert ("link.retired", "crm-standin", "flow-control") in chain
            # The add-on comes back: a proposal again, decided by a person.
            write_addon(tmp_path, "crm-standin", CRM)
            assert await _links(r).scan(tmp_path) == {"proposed": 1}
            assert (await _get(r, "/links/crm-standin"))["state"] == "retired"
            assert (await _decide(r, "crm-standin")).json()["state"] == "active"

    run(body())


def test_declarations_that_are_not_sound_have_no_effect(
    dsn: str,  # noqa: F811
    tmp_path: Path,
) -> None:
    async def body() -> None:
        async with api_rig(dsn) as r:
            foreign = copy.deepcopy(CRM)
            foreign["source"] = "urn:papaia:addon:archive-standin"
            write_addon(tmp_path, "crm-standin", foreign)
            unknown = copy.deepcopy(CRM)
            unknown["actions"][0]["via"] = "shell"
            write_addon(tmp_path, "other-addon", unknown)
            # The name of a registered provider is not taken over.
            taken = copy.deepcopy(CRM)
            taken["source"] = "urn:papaia:addon:demo"
            write_addon(tmp_path, "demo", taken)
            # A schema file outside the add-on is not read.
            outside = copy.deepcopy(ARCHIVE)
            write_addon(tmp_path, "archive-standin", outside)
            schema = tmp_path / "archive-standin/integration/flow/schemas/document-added.v1.json"
            schema.unlink()
            schema.symlink_to(tmp_path / "crm-standin" / "papaia-app.yaml")
            # A linked add-on directory is skipped without a trace.
            write_addon(tmp_path / "elsewhere", "linked", CRM)
            (tmp_path / "linked").symlink_to(tmp_path / "elsewhere" / "linked")
            assert await _links(r).scan(tmp_path) == {"invalid": 4}
            assert (await _get(r, "/links"))["links"] == []
            assert sorted((a, o) for a, o, _ in await _chain(r)) == [
                ("link.invalid", "archive-standin"),
                ("link.invalid", "crm-standin"),
                ("link.invalid", "demo"),
                ("link.invalid", "other-addon"),
            ]
            # The same unsound file again leaves no second entry.
            assert await _links(r).scan(tmp_path) == {}
            missing = await r.http.get(PREFIX + "/links/nope", headers=auth("flow-user"))
            assert missing.status_code == 404  # noqa: PLR2004

    run(body())


@pytest.mark.parametrize("mode", ["off", "on", "kritis"])
def test_an_administrator_suspends_and_a_reviewer_resumes(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    mode: str,
) -> None:
    """The suspending person resumes only while four eyes are off (ADR 0205)."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            await _approve_both(r, tmp_path)
            registry = _links(r)
            registry.four_eyes = lambda: mode == "on"
            registry.install = dataclasses.replace(registry.install, kritis=mode == "kritis")
            url = PREFIX + "/links/crm-standin/suspend"
            reviewer = await r.http.post(
                url, json={"reason": "incident"}, headers=auth("flow-reviewer", **_key())
            )
            assert reviewer.status_code == 403  # noqa: PLR2004
            done = await r.http.post(
                url, json={"reason": "incident"}, headers=auth("flow-admin", sub="adm", **_key())
            )
            assert (done.status_code, done.json()["state"]) == (200, "suspended")
            shown = await _get(r, "/links/crm-standin")
            assert (shown["suspended_by"], shown["suspended_reason"]) == ("P-adm", "incident")
            assert (await _plan(r))["ok"] is False
            # A scan does not bring it back.
            assert await _links(r).scan(tmp_path) == {"unchanged": 2}
            same = await _decide(r, "crm-standin", sub="adm")
            if mode == "off":
                # The suspending person resumes alone, flagged.
                assert (same.json()["state"], same.json()["selbstfreigabe"]) == ("active", True)
            else:
                assert (same.status_code, same.json()["code"]) == (403, "FLOW-LINK-SAME-PERSON")
                resumed = (await _decide(r, "crm-standin")).json()
                assert (resumed["state"], resumed["selbstfreigabe"]) == ("active", False)
            assert (await _plan(r))["ok"] is True
            chain = await _chain(r)
            assert ("link.suspended", "crm-standin", "P-adm") in chain

    run(body())


def test_the_signing_secret_is_set_by_an_administrator_and_never_shown(
    dsn: str,  # noqa: F811
    tmp_path: Path,
) -> None:
    async def body() -> None:
        async with api_rig(dsn) as r:
            await _approve_both(r, tmp_path)
            first = base64.b64encode(b"a" * 32).decode()
            second = base64.b64encode(b"b" * 32).decode()
            url = PREFIX + "/links/archive-standin/secret"
            short = await r.http.post(
                url,
                json={"value": base64.b64encode(b"short").decode()},
                headers=auth("flow-admin", sub="adm", **_key()),
            )
            assert short.status_code == 400  # noqa: PLR2004
            for value in (first, second):
                answer = await r.http.post(
                    url, json={"value": value}, headers=auth("flow-admin", sub="adm", **_key())
                )
                assert answer.status_code == 200, answer.text  # noqa: PLR2004
                assert value not in answer.text
            # The new secret and, for the change-over, the one before.
            assert await _links(r).signing_secrets("archive-standin") == (b"b" * 32, b"a" * 32)
            assert await _links(r).signing_secrets("crm-standin") == ()
            shown = await _get(r, "/links/archive-standin")
            assert shown["secret_set"] is True
            everything = json.dumps(shown) + json.dumps(await _chain(r))
            assert first not in everything and second not in everything
            stored = await r.env.pool.fetchval(
                "SELECT string_agg(answer::text, ' ') FROM flow_api.commands"
            )
            assert first not in stored and second not in stored
            assert ("link.secret_set", "archive-standin", "P-adm") in await _chain(r)

    run(body())


def test_steps_are_refused_by_identity_and_data_class(
    dsn: str,  # noqa: F811
    tmp_path: Path,
) -> None:
    async def body() -> None:
        async with api_rig(dsn) as r:
            await _approve_both(r, tmp_path)
            refusal = _links(r).refusal
            assert await refusal("crm_standin", "add_note", "personal", "service") == ""
            assert await refusal("crm_standin", "add_note", "special", "service") == (
                "link_data_class"
            )
            assert await refusal("crm_standin", "add_note", "internal", "caller") == (
                "link_identity"
            )
            assert await refusal("crm_standin", "find_customer", "special", "caller") == ""
            # Providers that are no link are none of its business.
            assert await refusal("demo", "anything", "special", "caller") == ""
            assert await refusal(None, None, "special", "caller") == ""
            # What is not known is refused (review finding 9): an action the
            # approved declaration does not hold, a data class nobody defined.
            assert await refusal("crm_standin", "drop_all", "internal", "service") == "link_action"
            assert await refusal("crm_standin", None, "internal", "service") == "link_action"
            for unknown in ("", "unheard-of"):
                assert await refusal("crm_standin", "add_note", unknown, "service") == (
                    "link_data_class"
                )
                assert await refusal("crm_standin", "find_customer", unknown, "caller") == (
                    "link_data_class"
                )
            assert link.REFUSAL_CODES["link_action"] == "FLOW-LINK-ACTION-NOT-DECLARED"
            # An action the add-on took back is refused at the claim once the
            # new declaration is approved, whatever a running bridge serves.
            smaller = copy.deepcopy(CRM)
            del smaller["actions"][0]
            write_addon(tmp_path, "crm-standin", smaller, version="1.3.0")
            await _links(r).scan(tmp_path)
            assert await refusal("crm_standin", "add_note", "internal", "service") == ""
            assert (await _decide(r, "crm-standin", sub="rev2")).status_code == 200  # noqa: PLR2004
            assert await refusal("crm_standin", "add_note", "internal", "service") == "link_action"
            assert await refusal("crm_standin", "find_customer", "internal", "caller") == ""

    run(body())


def test_an_action_as_the_person_without_a_run_token_is_refused(
    dsn: str,  # noqa: F811
    tmp_path: Path,
) -> None:
    """ADR 0123: a step that forwards the run's token gets no call when the
    installation lists its provider as no resource of run tokens."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            await _approve_both(r, tmp_path)
            refusal = _links(r).refusal
            for mode in ("service", "caller"):
                assert await refusal(
                    "crm_standin", "find_customer", "internal", mode, resource=False
                ) == ("link_token")
                assert (
                    await refusal("crm_standin", "find_customer", "internal", mode, resource=True)
                    == ""
                )
            # An action with the add-on's own key needs no run token.
            assert (
                await refusal("crm_standin", "add_note", "internal", "service", resource=False)
                == ""
            )
            # The other reasons come first.
            assert await refusal(
                "crm_standin", "find_customer", "unheard-of", "service", resource=False
            ) == ("link_data_class")
            assert link.REFUSAL_CODES["link_token"] == "FLOW-LINK-NO-RUN-TOKEN"

    run(body())


def test_the_file_reader_scans_add_on_manifests(dsn: str, tmp_path: Path) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            control = r.api.control
            assert isinstance(control, LocalControl)  # noqa: S101
            addons = tmp_path / "addons"
            write_addon(addons, "crm-standin", CRM)

            async def registry() -> object:
                return await control._registry()  # noqa: SLF001 - the planning registry

            async def environment() -> object:
                return control.environment

            paths = file_paths.FilePaths(
                r.env.pool,
                Deployments(r.env.pool),
                r.registry,
                registry,  # type: ignore[arg-type]
                environment,  # type: ignore[arg-type]
                (("addon", addons),),
                links=control.links,
            )
            assert await paths.scan() == {"link.proposed": 1}
            assert await paths.scan() == {"link.unchanged": 1}

    run(body())


def _alias_manifest(name: str, levels: int) -> str:
    """A manifest whose input schema doubles ``levels`` times through aliases."""
    lines = [
        f"name: {name}",
        "version: 1.0.0",
        "flow:",
        "  api: 1",
        f"  source: urn:papaia:addon:{name}",
        "  actions:",
        "    - name: act",
        "      version: 1",
        "      title: {en: Act}",
        "      via: tools",
        "      server: tools",
        "      tool: act",
        "      identity: service",
        "      effect: read",
        "      output_schema: {type: object}",
        "      input_schema:",
        "        type: object",
        "        a0: &a0 {x: 1}",
    ]
    lines += [f"        a{i}: &a{i} [*a{i - 1}, *a{i - 1}]" for i in range(1, levels + 1)]
    return "\n".join(lines) + "\n"


def test_a_manifest_with_aliases_or_an_oversized_declaration_is_not_read(tmp_path: Path) -> None:
    """Review finding 1: a file below 1 KiB must not expand into a tree the
    digest and the insert walk for seconds."""
    bomb = tmp_path / "bomb"
    bomb.mkdir()
    (bomb / "papaia-app.yaml").write_text(_alias_manifest("bomb", 22), encoding="utf-8")
    started = time.monotonic()
    found = links.read_addon(bomb)
    assert found is not None
    assert (found[1], found[2]) == (None, "alias")
    assert time.monotonic() - started < 1.0
    # Aliases in a manifest without the section stay none of Flow's business.
    plain = tmp_path / "plain"
    plain.mkdir()
    (plain / "papaia-app.yaml").write_text(
        "name: plain\nbase: &b {x: 1}\nother: *b\n", encoding="utf-8"
    )
    assert links.read_addon(plain) is None
    # The canonical form of a declaration has a size limit of its own.
    wide = copy.deepcopy(CRM)
    wide["source"] = "urn:papaia:addon:wide"
    wide["actions"][0]["input_schema"] = {
        "type": "object",
        "properties": {f"p{i}": {"description": "x" * 1000} for i in range(600)},
    }
    write_addon(tmp_path, "wide", wide)
    found = links.read_addon(tmp_path / "wide")
    assert found is not None
    assert (found[1], found[2]) == (None, "too_large")
    # The manifest itself is not read past its size limit.
    huge = tmp_path / "huge"
    huge.mkdir()
    (huge / "papaia-app.yaml").write_text(
        "name: huge\nflow: {}\n# " + "x" * links.FILE_MAX_BYTES, encoding="utf-8"
    )
    found = links.read_addon(huge)
    assert found is not None
    assert (found[1], found[2], found[3]) == (None, "too_large", b"")


def test_the_name_rule_of_an_add_on_is_the_one_the_table_keeps() -> None:
    """Review finding 1: a name the rule admits is a name the table takes;
    with the prefix of the signing secret it is a connection name."""
    longest = "a" * 53
    assert link.ADDON_NAME.match(longest)
    assert not link.ADDON_NAME.match(longest + "a")
    assert not link.ADDON_NAME.match("crm-standin\n")
    assert CONNECTION.match(links.SECRET_CONNECTION + longest)
    declaration = copy.deepcopy(CRM)
    declaration["source"] = "urn:papaia:addon:" + longest
    assert link.declaration_errors(declaration) == []
    declaration["source"] += "a"
    assert link.declaration_errors(declaration) == ["source: pattern"]


def test_one_bad_add_on_never_stops_the_scan_of_the_others(  # noqa: PLR0915
    dsn: str,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def body() -> None:
        async with api_rig(dsn) as r:
            registry = _links(r)
            await _approve_both(r, tmp_path)
            # The archive is removed; next to it appear an add-on whose name
            # is longer than the table takes, one with aliases, and a sound one.
            (tmp_path / "archive-standin" / "papaia-app.yaml").unlink()
            long_name = "b" * 60
            too_long = copy.deepcopy(CRM)
            too_long["source"] = "urn:papaia:addon:" + long_name
            write_addon(tmp_path, long_name, too_long)
            (tmp_path / "bomb").mkdir()
            (tmp_path / "bomb" / "papaia-app.yaml").write_text(
                _alias_manifest("bomb", 22), encoding="utf-8"
            )
            sound = copy.deepcopy(CRM)
            sound["source"] = "urn:papaia:addon:zz-sound"
            write_addon(tmp_path, "zz-sound", sound)
            assert await registry.scan(tmp_path) == {
                "invalid": 2,
                "unchanged": 1,
                "proposed": 1,
                "suspended": 1,
            }
            assert (await _get(r, "/links/archive-standin"))["state"] == "suspended"
            assert (await _get(r, "/links/zz-sound"))["pending"] is True
            invalid = sorted(o for a, o, _ in await _chain(r) if a == "link.invalid")
            assert invalid == [long_name, "bomb"]

            # An error nobody foresaw in one add-on is that add-on's alone.
            declared = links.Links._declared  # noqa: SLF001 - the step that is made to fail

            async def failing(self: links.Links, addon: str, *args: Any) -> str:
                if addon == "crm-standin":
                    raise RuntimeError("unforeseen")
                return await declared(self, addon, *args)

            monkeypatch.setattr(links.Links, "_declared", failing)
            (tmp_path / "zz-sound" / "papaia-app.yaml").unlink()
            assert await registry.scan(tmp_path) == {"error": 1, "withdrawn": 1}
            # The failing add-on is still there: its link stays in force.
            assert (await _get(r, "/links/crm-standin"))["state"] == "active"
            assert ("link.invalid", "crm-standin", "flow-control") in await _chain(r)

            # The file reader goes on to the workflow files when the links fail.
            control = r.api.control
            assert isinstance(control, LocalControl)  # noqa: S101

            async def reg() -> object:
                return await control._registry()  # noqa: SLF001 - the planning registry

            async def environment() -> object:
                return control.environment

            async def broken(self: links.Links, directory: Path) -> dict[str, int]:
                raise RuntimeError("unforeseen")

            monkeypatch.setattr(links.Links, "scan", broken)
            (tmp_path / "note.yaml").write_text(NOTE_FLOW, encoding="utf-8")
            paths = file_paths.FilePaths(
                r.env.pool,
                Deployments(r.env.pool),
                r.registry,
                reg,  # type: ignore[arg-type]
                environment,  # type: ignore[arg-type]
                (("addon", tmp_path),),
                links=registry,
            )
            counts = await paths.scan()
            assert counts["link.error"] == 1
            assert counts.get("draft", 0) + counts.get("invalid", 0) == 1

    run(body())


def test_reading_the_add_on_directory_never_holds_the_tick(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Review finding 1: the files are read off the event loop, with a
    deadline; a slow read is waited for by a later pass, never started twice."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            registry = _links(r)
            registry.read_deadline_s = 0.05
            write_addon(tmp_path, "crm-standin", CRM)
            read = links.read_directory
            release = threading.Event()
            reads: list[int] = []

            def slow(directory: Path) -> Any:
                reads.append(threading.get_ident())
                release.wait(10)
                return read(directory)

            monkeypatch.setattr(links, "read_directory", slow)
            started = time.monotonic()
            assert await registry.scan(tmp_path) == {"busy": 1}
            assert time.monotonic() - started < 1.0
            assert await registry.scan(tmp_path) == {"busy": 1}
            assert len(reads) == 1
            assert reads[0] != threading.get_ident()
            release.set()
            registry.read_deadline_s = 10.0
            assert await registry.scan(tmp_path) == {"proposed": 1}
            assert len(reads) == 1
            assert await registry.scan(tmp_path) == {"unchanged": 1}

    run(body())


def test_a_decision_is_bound_to_the_declaration_that_was_read(
    dsn: str,  # noqa: F811
    tmp_path: Path,
) -> None:
    """Review finding 3: the file may change between the reading and the
    decision; what was not read is neither approved nor rejected."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            write_addon(tmp_path, "crm-standin", CRM)
            await _links(r).scan(tmp_path)
            read = await _get(r, "/links/crm-standin")
            assert read["decision_digest"] == read["declaration_digest"]
            # The add-on changes its declaration after the reviewer read it.
            wider = copy.deepcopy(CRM)
            wider["actions"][0]["effect"] = "send"
            wider["actions"][0]["data_class_max"] = "special"
            write_addon(tmp_path, "crm-standin", wider, version="1.3.0")
            assert await _links(r).scan(tmp_path) == {"proposed": 1}
            for decision in ("approve", "reject"):
                stale = await _decide(r, "crm-standin", decision, digest=read["decision_digest"])
                assert stale.status_code == 409, stale.text  # noqa: PLR2004
                assert stale.json()["code"] == "FLOW-LINK-DECLARATION-CHANGED"
            shown = await _get(r, "/links/crm-standin")
            assert (shown["state"], shown["pending"]) == ("proposed", True)
            assert shown["rejected_digest"] is None
            # A decision names the declaration; none is no decision.
            for body_ in (
                {"decision": "approve", "reason": "x"},
                {"decision": "approve", "reason": "x", "declaration_digest": "latest"},
            ):
                bare = await r.http.post(
                    f"{PREFIX}/links/crm-standin/decision",
                    json=body_,
                    headers=auth("flow-reviewer", sub="rev", **_key()),
                )
                assert bare.status_code == 400, bare.text  # noqa: PLR2004
            with pytest.raises(links.LinkError) as refused:
                await _links(r).decide(
                    "crm-standin", approve=True, actor="P-rev", reason="x", digest=""
                )
            assert refused.value.reason == "changed"
            decided = await _decide(r, "crm-standin", digest=shown["decision_digest"])
            assert decided.status_code == 200, decided.text  # noqa: PLR2004
            # Sending special data: one person while four eyes are off (ADR 0205).
            assert decided.json()["released_by"] == ["P-rev"]
            active = await _get(r, "/links/crm-standin")
            assert active["approved_digest"] == shown["declaration_digest"]
            # Nothing to decide: no digest is offered.
            assert active["decision_digest"] is None
            # Resuming names what comes back into force: the approved one.
            stopped = await r.http.post(
                f"{PREFIX}/links/crm-standin/suspend",
                json={"reason": "incident"},
                headers=auth("flow-admin", sub="adm", **_key()),
            )
            assert stopped.status_code == 200, stopped.text  # noqa: PLR2004
            suspended = await _get(r, "/links/crm-standin")
            assert suspended["decision_digest"] == active["approved_digest"]
            other = await _decide(r, "crm-standin", digest=read["declaration_digest"])
            assert other.json()["code"] == "FLOW-LINK-DECLARATION-CHANGED"
            assert (await _decide(r, "crm-standin")).json()["state"] == "active"

    run(body())


def test_an_address_in_clear_text_is_no_proposal_for_the_persons_token(
    dsn: str,  # noqa: F811
    tmp_path: Path,
) -> None:
    """Review finding 9: over ``http://`` the token of the person would
    travel readable; under the profile ``kritis`` no action does."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            registry = _links(r)
            clear = copy.deepcopy(CRM)
            clear["actions"][1]["base_url"] = "http://crm-standin:8080"
            write_addon(tmp_path, "crm-standin", clear)
            assert await registry.scan(tmp_path) == {"invalid": 1}
            entries, _ = await governance.load(r.env.pool)
            bodies = [json.loads(e.body) for e in entries]
            assert [b["detail"] for b in bodies if b["action"] == "link.invalid"] == [
                {"reason": "clear_text"}
            ]
            # A service key over http is the operator's network to judge ...
            service = copy.deepcopy(clear)
            service["actions"][1].update(identity="service")
            del service["actions"][1]["audience"]
            write_addon(tmp_path, "crm-standin", service, version="1.2.1")
            registry.strict = True
            # ... but not under kritis.
            assert await registry.scan(tmp_path) == {"invalid": 1}
            registry.strict = False
            assert await registry.scan(tmp_path) == {"proposed": 1}

    run(body())
