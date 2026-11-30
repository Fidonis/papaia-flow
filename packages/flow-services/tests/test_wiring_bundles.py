"""Bundles know settings, failure handlers and links of add-ons (ADR 0118).

A bundle names what the workflow declares; the importer computes what is
missing here. Add-ons are the stand-in directories of the link tests.
Needs ``FLOW_TEST_DSN``."""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

from api_support import ApiRig, auth
from engine_support import dsn, run  # noqa: F401 - fixture
from test_bundles import exported, get, installation, post
from test_links import _approve_both

from papaia_flow_release import bundle as bundle_format
from papaia_flow_services.api import PREFIX

HANDLER = """\
apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata: {name: tell-the-owner, folder: demo}
spec:
  data_class: internal
  run_as: {mode: service, identity: svc-flow-demo}
  triggers:
    - {id: failed, type: workflow@1}
  steps:
    - {id: tell, type: notify@1, to: {roles: [flow-operator]}, text: "a run failed"}
"""
NOTE = """\
apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata: {name: note-on-document, folder: demo}
spec:
  data_class: internal
  run_as: {mode: service, identity: svc-flow-demo}
  on_failure: {workflow: tell-the-owner}
  settings:
    customer: {type: string, default: c-1}
    owner_role: {type: role, default: archive-owners}
  triggers:
    - {id: added, type: archive_standin/document_added@1}
  steps:
    - id: note
      type: crm_standin/add_note@1
      input: {customer: "${settings.customer}", text: "added"}
"""


async def _set(r: ApiRig, name: str, values: dict[str, Any]) -> None:
    proposed = await r.http.put(
        f"{PREFIX}/workflows/{name}/settings",
        json={"values": values},
        headers=auth("flow-admin", sub="adm", key=str(uuid.uuid4())),
    )
    assert proposed.status_code in {200, 201}, proposed.text
    version = proposed.json()["version"]
    decided = await post(
        r,
        f"/workflows/{name}/settings/versions/{version}/decision",
        {"decision": "approve", "reason": "checked"},
        "flow-reviewer",
        sub="rev",
    )
    assert decided.status_code == 200, decided.text  # noqa: PLR2004


def test_a_bundle_names_settings_handler_and_links_and_the_import_says_what_is_missing(
    dsn: str,  # noqa: F811
    tmp_path: Path,
) -> None:
    async def body() -> None:
        async with installation(dsn) as a:
            await _approve_both(a, tmp_path)
            await a.apply(HANDLER)
            await a.apply(NOTE)
            await _set(a, "note-on-document", {"customer": "c-4711-of-this-installation"})
            text = await exported(a, "note-on-document")
            key = (await get(a, "/export-key")).json()
            # The same file comes in where everything is in place.
            home = (await post(a, "/imports", {"bundle": text})).json()
            assert home["report"]["missing_links"] == []
            assert home["report"]["missing_workflows"] == []
        content = bundle_format.parse(text)["content"]
        assert content["requires"]["settings"] == [
            {"workflow": "note-on-document", "name": "customer", "type": "string"},
            {"workflow": "note-on-document", "name": "owner_role", "type": "role"},
        ]
        assert content["requires"]["workflows"] == ["tell-the-owner"]
        assert content["requires"]["links"] == [
            {"addon": "archive-standin", "types": ["archive_standin/document_added@1"]},
            {"addon": "crm-standin", "types": ["crm_standin/add_note@1"]},
        ]
        # The declaration with its default travels; the value of the
        # installation never does.
        assert "default: c-1" in text
        assert "c-4711-of-this-installation" not in text

        async with installation(dsn) as b:
            proposed = await post(
                b, "/bundle-publishers", {"name": "head office", "public_key": key["public_key"]}
            )
            assert proposed.status_code == 201, proposed.text  # noqa: PLR2004
            accepted = await post(
                b,
                f"/bundle-publishers/{key['key_id']}/decision",
                {"decision": "approve", "reason": "known"},
                "flow-reviewer",
                sub="rev",
            )
            assert accepted.status_code == 200, accepted.text  # noqa: PLR2004
            done = await post(b, "/imports", {"bundle": text})
            assert done.status_code == 201, done.text  # noqa: PLR2004
            report = done.json()["report"]
            assert report["ready"] is False
            # A missing link is reported like a missing provider action, and by name.
            assert report["missing_actions"] == ["crm_standin/add_note@1"]
            assert report["missing_triggers"] == ["archive_standin/document_added@1"]
            assert report["missing_links"] == [
                {
                    "addon": "archive-standin",
                    "state": "absent",
                    "types": ["archive_standin/document_added@1"],
                },
                {"addon": "crm-standin", "state": "absent", "types": ["crm_standin/add_note@1"]},
            ]
            assert report["missing_workflows"] == ["tell-the-owner"]
            assert report["settings"] == [
                {
                    "workflow": "note-on-document",
                    "name": "customer",
                    "type": "string",
                    "default": "c-1",
                },
                {
                    "workflow": "note-on-document",
                    "name": "owner_role",
                    "type": "role",
                    "default": "archive-owners",
                },
            ]

    run(body())


def test_a_link_that_waits_for_its_decision_is_named_with_its_state(
    dsn: str,  # noqa: F811
    tmp_path: Path,
) -> None:
    async def body() -> None:
        from link_support import ARCHIVE, CRM, write_addon  # noqa: PLC0415
        from test_links import _links  # noqa: PLC0415

        async with installation(dsn) as a:
            await _approve_both(a, tmp_path)
            await a.apply(NOTE)
            text = await exported(a, "note-on-document")
        async with installation(dsn) as b:
            # Same key store is gone; the administrator accepts the unknown origin.
            write_addon(tmp_path / "b", "archive-standin", ARCHIVE)
            write_addon(tmp_path / "b", "crm-standin", CRM)
            await _links(b).scan(tmp_path / "b")
            done = await post(b, "/imports", {"bundle": text, "accept_untrusted": True})
            assert done.status_code == 201, done.text  # noqa: PLR2004
            report = done.json()["report"]
            assert [(m["addon"], m["state"]) for m in report["missing_links"]] == [
                ("archive-standin", "proposed"),
                ("crm-standin", "proposed"),
            ]
            # Activation names the link as well.
            draft = next(d for d in done.json()["drafts"] if d["role"] == "root")
            refused = await post(b, "/workflows", {"definition": NOTE, "state": "active"})
            assert refused.json()["code"] == "FLOW-IMPORT-REQUIREMENTS-UNMET", refused.text
            assert [m["addon"] for m in refused.json()["missing_links"]] == [
                "archive-standin",
                "crm-standin",
            ]
            assert draft["state"] == "draft"

    run(body())
