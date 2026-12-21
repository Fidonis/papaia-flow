"""Signed bundles, the trust store, import and clone (ADR 0114).

Two installations are two rigs one after the other on the test database:
the first exports, the second starts empty with its own key and imports.
"""

from __future__ import annotations

import base64
import json
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import asyncpg
import pytest
from api_support import APPROVERS, FOUR_EYES_MODES, HELLO, ApiRig, api_rig, auth, follow_four_eyes
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from engine_support import dsn, run  # noqa: F401 - fixture
from test_api_process import separate
from test_cli import aflow, bridge, write
from test_subflows import CHILD, parent

from papaia_flow_access.model import FolderRole, SubjectKind
from papaia_flow_contract.signing import public_key_text
from papaia_flow_definition.validator import validate_text
from papaia_flow_release import bundle as bundle_format
from papaia_flow_release.environment import ConnectionBinding, Environment
from papaia_flow_services.api import PREFIX
from papaia_flow_services.commands import LocalControl
from papaia_flow_services.federation import unb64
from papaia_flow_services.problems import ApiError

A5 = (Path(__file__).resolve().parents[3] / "deploy/reference/a5-continuous.yaml").read_text(
    encoding="utf-8"
)
FILES = {"dev-files": ConnectionBinding("dev-files", "files@1", "provider-files.internal")}
ADMIN = ("flow-admin",)


@asynccontextmanager
async def installation(
    url: str, *, files: bool = False, key: Ed25519PrivateKey | None = None
) -> AsyncIterator[ApiRig]:
    """A fresh installation with its own export key; ``files`` adds the
    provider ``files`` and the connection ``dev-files``."""
    environment = Environment("dev", connections=dict(FILES) if files else {})
    async with api_rig(url, environment, shipped=("files",) if files else ()) as r:
        control = r.api.control
        assert isinstance(control, LocalControl)
        control.export_key = key or Ed25519PrivateKey.generate()
        yield r


async def post(r: ApiRig, path: str, body: Any, *roles: str, sub: str = "adm", **kw: Any) -> Any:
    return await r.http.post(
        PREFIX + path,
        json=body,
        headers=auth(*(roles or ADMIN), sub=sub, key=str(uuid.uuid4()), **kw),
    )


async def get(r: ApiRig, path: str, *roles: str, sub: str = "adm", **kw: Any) -> Any:
    return await r.http.get(PREFIX + path, headers=auth(*(roles or ADMIN), sub=sub, **kw))


async def exported(r: ApiRig, name: str, query: str = "") -> str:
    answer = await get(r, f"/workflows/{name}/bundle{query}")
    assert answer.status_code == 200, answer.text  # noqa: PLR2004
    text: str = answer.content.decode("utf-8")
    return text


async def chain(r: ApiRig, action: str) -> list[dict[str, Any]]:
    bodies = await r.env.pool.fetch("SELECT body FROM flow_gov.chain ORDER BY seq")
    return [e for e in (json.loads(b["body"]) for b in bodies) if e.get("action") == action]


async def drafts(r: ApiRig) -> int:
    count: int = await r.env.pool.fetchval(
        "SELECT count(*) FROM flow_api.deployments WHERE state = 'draft'"
    )
    return count


async def bundle_of(url: str, text: str, *, files: bool = False) -> tuple[str, dict[str, Any]]:
    """Export ``text`` from an installation of its own: the bundle and its public key."""
    async with installation(url, files=files) as a:
        await a.apply(text)
        name = bundle_format.parse(await exported(a, _name(text)))["content"]["workflow"]
        return await exported(a, name), (await get(a, "/export-key")).json()


def _name(text: str) -> str:
    return "a5-continuous" if text is A5 else "hello"


# -- export ---------------------------------------------------------------------------


def test_export_is_reproducible_signed_and_names_no_person(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with installation(dsn, files=True) as r:
            await r.apply(A5)
            # Anna may use the connection of the draft's steps (FLO-04-A4).
            await r.env.pool.execute(
                "INSERT INTO flow_access.use_rights (connection, kind, subject, environment,"
                " created_by) VALUES ('dev-files', 'person', 'P-anna', 'dev', 'P-adm')"
            )
            drafted = await post(
                r,
                "/workflows",
                {
                    "definition": A5.replace("timeout: 1m", "timeout: 2m"),
                    "state": "draft",
                },
                "flow-author",
                sub="anna",
            )
            assert drafted.status_code == 201, drafted.text  # noqa: PLR2004
            await r.approve(A5.replace("timeout: 1m", "timeout: 2m"))
            second = await post(
                r,
                "/workflows",
                {
                    "definition": A5.replace("timeout: 1m", "timeout: 2m"),
                    "change_note": "more time to move a file",
                },
            )
            assert second.json()["version"] == "1.1", second.text
            first = await get(r, "/workflows/a5-continuous/bundle")
            assert first.status_code == 200, first.text  # noqa: PLR2004
            assert first.headers["content-type"] == "application/json"
            again = await get(r, "/workflows/a5-continuous/bundle")
            assert again.content == first.content  # byte for byte
            text = first.content.decode("utf-8")
            document = bundle_format.parse(text)
            assert bundle_format.verify_digests(document) == document["content"]
            assert first.headers["x-flow-bundle-digest"] == bundle_format.digest_of(
                document["manifest"]
            )

            # The signature holds against the public key of the installation.
            key = (await get(r, "/export-key", "flow-user", sub="u-9")).json()
            assert key["algorithm"] == "ed25519"
            assert document["signature"]["key_id"] == key["key_id"]
            public = Ed25519PublicKey.from_public_bytes(base64.b64decode(key["public_key"]))
            public.verify(
                unb64(document["signature"]["value"]),
                bundle_format.signed_message(document["manifest"]),
            )

            content = document["content"]
            assert (content["workflow"], content["version"]) == ("a5-continuous", "1.1")
            assert content["origin"]["installation"] == key["installation"]
            assert [c["version"] for c in content["changelog"]] == ["1.0", "1.1"]
            assert content["changelog"][1]["change_note"] == "more time to move a file"
            assert content["changelog"][1]["changes"] == ["step 'move' changed"]
            assert content["requires"] == {
                "actions": ["files/move_file@1"],
                "triggers": ["files/new_file@1"],
                "connections": [{"name": "dev-files", "contract": "files@1"}],
                "roles": ["flow-operator"],
            }
            assert content["data_class"] == "internal"
            assert "tool:files/move_file:write" in content["capabilities"]
            # Authors are a count; no person id, address or value of the
            # connection is anywhere in the file.
            assert content["authors"] >= 2  # noqa: PLR2004 - anna and the administrator
            persons = await r.env.pool.fetch(
                "SELECT DISTINCT created_by AS p FROM flow_api.deployments UNION"
                " SELECT submitter FROM flow_api.releases UNION"
                " SELECT person FROM flow_api.release_decisions"
            )
            assert {"P-anna", "P-adm"} <= {x["p"] for x in persons}
            for word in [x["p"] for x in persons] + ["provider-files.internal", "@"]:
                assert word not in text.replace("@1", ""), word

            # An earlier version by its number; the old export answers as before.
            earlier = bundle_format.parse(await exported(r, "a5-continuous", "?version=1.0"))
            assert earlier["content"]["version"] == "1.0"
            assert [c["version"] for c in earlier["content"]["changelog"]] == ["1.0"]
            old = (await get(r, "/workflows/a5-continuous/export")).json()
            assert old["kind"] == "FlowBundle" and "authors" in old and "format" not in old
            assert (await chain(r, "workflow.exported"))[-1]["object"] == "a5-continuous"

    run(body())


def test_export_needs_sight_of_the_workflow_and_a_key(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with installation(dsn) as r:
            await r.apply()
            outsider = await get(r, "/workflows/hello/bundle", "flow-user", sub="eve", groups=())
            assert outsider.status_code == 404  # noqa: PLR2004
            assert (await get(r, "/workflows/none/bundle")).status_code == 404  # noqa: PLR2004
            assert (await get(r, "/workflows/hello/bundle?version=9.9")).status_code == 404  # noqa: PLR2004
            viewer = await get(r, "/workflows/hello/bundle", "flow-user", sub="u-2")
            assert viewer.status_code == 200  # noqa: PLR2004
            control = r.api.control
            assert isinstance(control, LocalControl)
            control.export_key = None
            assert (await get(r, "/workflows/hello/bundle")).json()["code"] == "FLOW-BUNDLE-NO-KEY"

    run(body())


def test_export_needs_sight_of_every_definition_in_the_bundle(dsn: str) -> None:  # noqa: F811
    """Review finding 5: a bundle carries the definitions of the subflows the
    workflow pins; sight of the workflow is not sight of them."""

    async def body() -> None:
        async with installation(dsn) as r:
            await r.apply(CHILD.replace("folder: demo", "folder: payroll"))
            child = await r.api.deployments.active("child")
            assert child is not None
            await r.apply(parent(child["deployment_digest"]))
            both = bundle_format.parse(await exported(r, "parent"))["content"]["definitions"]
            assert [(d["workflow"], d["role"]) for d in both] == [
                ("parent", "root"),
                ("child", "subflow"),
            ]
            # A person who sees the folder of the parent only.
            for folder in ("/demo", "/payroll"):
                if folder not in await r.api.access.folders():
                    await r.api.access.create_folder(folder, actor="rig")
                for owner in ("P-own", "P-own2"):
                    await r.api.access.bind(
                        SubjectKind.PERSON, owner, folder, FolderRole.OWNER, "dev", "rig"
                    )
            await r.api.access.bind(
                SubjectKind.PERSON, "P-vic", "/demo", FolderRole.VIEWER, "dev", "rig"
            )
            before = len(await chain(r, "workflow.exported"))
            partial = await get(r, "/workflows/parent/bundle", "flow-user", sub="vic", groups=())
            assert partial.status_code == 403, partial.text  # noqa: PLR2004
            assert partial.json()["code"].startswith("FLOW-ACCESS-")
            # The refusal names nothing of what the person may not see.
            assert "child" not in partial.text and "payroll" not in partial.text
            assert len(await chain(r, "workflow.exported")) == before
            # flow-control builds nothing beyond what flow-api checked.
            control = r.api.control
            assert isinstance(control, LocalControl)
            with pytest.raises(ApiError) as refused:
                await control.send(
                    "export_bundle",
                    {
                        "workflow": "parent",
                        "version": None,
                        "actor": "P-vic",
                        "checked": ["parent"],
                    },
                    "c" * 64,
                )
            assert refused.value.code == "FLOW-API-CONFLICT"
            # With sight of both folders the bundle is complete.
            await r.api.access.bind(
                SubjectKind.PERSON, "P-vic", "/payroll", FolderRole.VIEWER, "dev", "rig"
            )
            full = await get(r, "/workflows/parent/bundle", "flow-user", sub="vic", groups=())
            assert full.status_code == 200, full.text  # noqa: PLR2004
            assert len(bundle_format.parse(full.text)["content"]["definitions"]) == 2  # noqa: PLR2004

    run(body())


# -- import ---------------------------------------------------------------------------


def test_a_changed_bundle_is_refused_and_recorded(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with installation(dsn) as r:
            await r.apply()
            text = await exported(r, "hello")
            place = text.index("duration: 1h")
            sig = bundle_format.parse(text)["signature"]["value"]
            # Half a surrogate pair, as a JSON escape in the request.
            lone = await r.http.post(
                PREFIX + "/imports",
                content=json.dumps({"bundle": text[:place] + "\ud800" + text[place:]}).encode(),
                headers={
                    **auth(*ADMIN, sub="adm", key=str(uuid.uuid4())),
                    "content-type": "application/json",
                },
            )
            assert lone.status_code == 422, lone.text  # noqa: PLR2004
            assert lone.json()["code"] == "FLOW-BUNDLE-INVALID"
            assert [e["detail"]["reason"] for e in await chain(r, "bundle.refused")] == ["syntax"]
            cases = {
                "definition": text[:place] + "duration: 2h" + text[place + 12 :],
                "signature": text.replace(sig, ("B" if sig[0] != "B" else "C") + sig[1:]),
                "white space": text.replace('{"content":', '{ "content":', 1),
            }
            before = await drafts(r)
            for what, altered in cases.items():
                assert altered != text
                refused = await post(r, "/imports", {"bundle": altered, "accept_untrusted": True})
                assert refused.status_code == 422, (what, refused.text)  # noqa: PLR2004
                expected = (
                    "FLOW-BUNDLE-INVALID" if what == "white space" else "FLOW-BUNDLE-TAMPERED"
                )
                assert refused.json()["code"] == expected, what
            assert await drafts(r) == before
            assert await r.env.pool.fetchval("SELECT count(*) FROM flow_api.imports") == 0
            entries = await chain(r, "bundle.refused")
            assert [e["detail"]["code"] for e in entries] == [
                "FLOW-BUNDLE-INVALID",
                "FLOW-BUNDLE-TAMPERED",
                "FLOW-BUNDLE-TAMPERED",
                "FLOW-BUNDLE-INVALID",
            ]
            assert {e["actor"] for e in entries} == {"P-adm"}
            # The unchanged file of the own installation is trusted.
            done = await post(r, "/imports", {"bundle": text})
            assert done.status_code == 201, done.text  # noqa: PLR2004
            assert done.json()["untrusted_origin"] is False
            assert done.json()["signer"]["trust"] == "own"

    run(body())


def test_an_unknown_signer_needs_an_explicit_decision_and_marks_the_draft(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        text, key = await bundle_of(dsn, HELLO)
        unsigned = json.loads(text)
        unsigned["signature"] = None
        async with installation(dsn) as b:
            for candidate in (text, bundle_format.text_of(unsigned)):
                refused = await post(b, "/imports", {"bundle": candidate})
                assert refused.status_code == 403, refused.text  # noqa: PLR2004
                assert refused.json()["code"] == "FLOW-BUNDLE-UNKNOWN-SIGNER"
            assert await drafts(b) == 0
            assert len(await chain(b, "bundle.refused")) == 2  # noqa: PLR2004
            # Accepting an unknown origin is the folder owner's decision, not an author's.
            await b.api.access.bind(
                SubjectKind.PERSON, "P-anna", "/", FolderRole.EDITOR, "dev", "rig"
            )
            author = await post(
                b,
                "/imports",
                {"bundle": text, "accept_untrusted": True},
                "flow-author",
                sub="anna",
                groups=(),
            )
            assert author.status_code == 403, author.text  # noqa: PLR2004
            assert await drafts(b) == 0
            done = await post(b, "/imports", {"bundle": text, "accept_untrusted": True})
            assert done.status_code == 201, done.text  # noqa: PLR2004
            result = done.json()
            assert result["untrusted_origin"] is True
            assert result["signer"] == {"key_id": key["key_id"], "name": None, "trust": "none"}
            (draft,) = result["drafts"]
            assert (draft["workflow"], draft["state"]) == ("hello", "draft")
            assert await b.api.deployments.active("hello") is None
            assert (
                await b.env.pool.fetchval("SELECT count(*) FROM flow_providers.subscriptions") == 0
            )
            origin = await b.env.pool.fetchrow("SELECT * FROM flow_api.deployment_origins")
            assert (origin["untrusted"], origin["imported_by"], origin["kind"]) == (
                True,
                "P-adm",
                "import",
            )
            assert (await chain(b, "bundle.imported"))[-1]["detail"]["untrusted"] is True
            shown = (await get(b, "/workflows/hello")).json()["history"][0]
            assert shown["origin"]["untrusted_origin"] is True

            # The release of the draft shows the mark; the importer cannot approve it.
            submitted = await post(b, "/releases", {"definition": HELLO}, "flow-author", sub="ben")
            assert submitted.status_code == 201, submitted.text  # noqa: PLR2004
            release = submitted.json()
            assert release["untrusted_origin"] is True
            assert "P-adm" in release["authors"]
            own = await post(
                b,
                f"/releases/{release['id']}/decision",
                {"slot": "reviewer", "decision": "approve"},
                "flow-reviewer",
                sub="adm",
            )
            assert own.status_code == 403, own.text  # noqa: PLR2004
            assert own.json()["code"] == "FLOW-REVIEW-SELF"
            other = await post(
                b,
                f"/releases/{release['id']}/decision",
                {"slot": "reviewer", "decision": "approve"},
                "flow-reviewer",
                sub=APPROVERS["reviewer"],
            )
            assert other.status_code == 200, other.text  # noqa: PLR2004
            assert (await get(b, f"/releases/{release['id']}")).json()["untrusted_origin"] is True

    run(body())


def test_a_publisher_key_is_trusted_after_a_second_person_accepted_it(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        text, key = await bundle_of(dsn, HELLO)
        async with installation(dsn) as b:
            proposal = {"name": "Test installation", "public_key": key["public_key"]}
            refused = await post(b, "/bundle-publishers", proposal, "flow-author", sub="anna")
            assert refused.status_code == 403  # noqa: PLR2004
            proposed = await post(b, "/bundle-publishers", proposal)
            assert proposed.status_code == 201, proposed.text  # noqa: PLR2004
            assert proposed.json() == {"key_id": key["key_id"], "state": "proposed"}
            assert (await post(b, "/imports", {"bundle": text})).status_code == 403  # noqa: PLR2004
            path = f"/bundle-publishers/{key['key_id']}/decision"
            decision = {"decision": "approve", "reason": "key compared by phone"}
            same = await post(b, path, decision, "flow-reviewer", sub="adm")
            assert same.json()["code"] == "FLOW-PUBLISHER-SAME-PERSON"
            accepted = await post(b, path, decision, "flow-reviewer", sub="rev")
            assert accepted.status_code == 200, accepted.text  # noqa: PLR2004
            assert accepted.json()["state"] == "accepted"
            again = await post(b, path, decision, "flow-reviewer", sub="rev2")
            assert again.json()["code"] == "FLOW-PUBLISHER-NOT-PROPOSED"
            (listed,) = (await get(b, "/bundle-publishers")).json()["publishers"]
            assert (listed["name"], listed["state"], listed["approved_by"]) == (
                "Test installation",
                "accepted",
                "P-rev",
            )
            done = await post(b, "/imports", {"bundle": text})
            assert done.status_code == 201, done.text  # noqa: PLR2004
            assert done.json()["untrusted_origin"] is False
            assert done.json()["signer"] == {
                "key_id": key["key_id"],
                "name": "Test installation",
                "trust": "publisher",
            }
            actions = [e["action"] for e in await chain(b, "publisher.proposed")]
            actions += [e["action"] for e in await chain(b, "publisher.decided")]
            assert "publisher.proposed" in actions and "publisher.decided" in actions
            # Taking trust away needs one person only.
            revoked = await post(b, path, {"decision": "reject", "reason": "left"}, "flow-reviewer")
            assert revoked.json()["state"] == "rejected"

    run(body())


def test_an_import_reports_what_is_missing_and_blocks_the_activation(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        text, _key = await bundle_of(dsn, A5, files=True)
        async with installation(dsn) as b:
            body_ = {"bundle": text, "accept_untrusted": True}
            done = await post(b, "/imports", body_)
            assert done.status_code == 201, done.text  # noqa: PLR2004
            result = done.json()
            assert result["ready"] is False
            report = result["report"]
            assert report["missing_actions"] == ["files/move_file@1"]
            assert report["missing_triggers"] == ["files/new_file@1"]
            assert report["unbound_connections"] == [{"name": "dev-files", "contract": "files@1"}]
            # flow-operator is a role of every installation, never a group
            # (addendum to ADR 0077): it is not unknown here.
            assert report["unknown_roles"] == []
            assert report["unknown_groups"] == []
            assert report["name_collisions"] == []
            assert "tool:files/move_file:write" in report["capabilities"]
            (draft,) = result["drafts"]
            assert draft["deployment_digest"] is None
            assert await drafts(b) == 1

            # The same bundle again: the first result, no second draft.
            again = await post(b, "/imports", body_, sub="adm2")
            assert (again.status_code, again.json()) == (201, result)
            assert await drafts(b) == 1
            assert await b.env.pool.fetchval("SELECT count(*) FROM flow_api.imports") == 1

            # Activation and submission name what is missing.
            for path, payload in (
                ("/workflows", {"definition": A5, "state": "active"}),
                ("/releases", {"definition": A5}),
            ):
                refused = await post(b, path, payload)
                assert refused.status_code == 409, refused.text  # noqa: PLR2004
                problem = refused.json()
                assert problem["code"] == "FLOW-IMPORT-REQUIREMENTS-UNMET"
                assert problem["missing_actions"] == ["files/move_file@1"]
                assert problem["missing_triggers"] == ["files/new_file@1"]
                assert problem["unbound_connections"] == ["dev-files"]
            assert await b.api.deployments.active("a5-continuous") is None
            # A definition that did not come from a bundle is refused as before.
            plain = await post(
                b, "/workflows", {"definition": A5.replace("a5-continuous", "a5-own")}
            )
            assert plain.json()["code"] == "FLOW-API-DEFINITION-INVALID"

        # Where everything is there, the import is ready and plans.
        async with installation(dsn, files=True) as c:
            ready = (await post(c, "/imports", {"bundle": text, "accept_untrusted": True})).json()
            assert ready["ready"] is True
            assert ready["report"]["missing_actions"] == []
            assert ready["report"]["unbound_connections"] == []
            assert ready["drafts"][0]["deployment_digest"].startswith("sha256:")

    run(body())


def test_import_needs_the_right_to_write_drafts_in_the_folder(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with installation(dsn) as r:
            await r.apply()
            text = await exported(r, "hello")
            for roles, kw in (
                (("flow-user",), {}),  # no author
                (("flow-author",), {"groups": ()}),  # author without a binding in the folder
            ):
                refused = await post(r, "/imports", {"bundle": text}, *roles, sub="eve", **kw)
                assert refused.status_code == 403, refused.text  # noqa: PLR2004
            assert await drafts(r) == 0
            author = await post(r, "/imports", {"bundle": text}, "flow-author", sub="anna")
            assert author.status_code == 201, author.text  # noqa: PLR2004
            assert author.json()["report"]["name_collisions"] == ["hello"]
            for bad in ({}, {"bundle": 7}, {"bundle": text, "accept_untrusted": "yes"}):
                answer = await post(r, "/imports", bad)
                assert answer.json()["code"] == "FLOW-API-INVALID-REQUEST", bad

    run(body())


# -- clone ----------------------------------------------------------------------------


def test_clone_is_a_draft_under_a_new_name_that_knows_where_it_comes_from(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with installation(dsn) as r:
            first = await r.apply()
            cloned = await post(
                r,
                "/workflows/hello/clone",
                {"new_name": "hello-two", "folder": "team"},
                "flow-author",
                sub="anna",
            )
            assert cloned.status_code == 201, cloned.text  # noqa: PLR2004
            result = cloned.json()
            assert result["derived_from"] == {
                "workflow": "hello",
                "version": "1.0",
                "definition_digest": first["definition_digest"],
                "deployment_digest": first["deployment_digest"],
            }
            (draft,) = result["drafts"]
            assert (draft["workflow"], draft["folder"], draft["state"]) == (
                "hello-two",
                "team",
                "draft",
            )
            history = (await get(r, "/workflows/hello-two")).json()
            assert history["active"] is None
            assert [h["state"] for h in history["history"]] == ["draft"]
            assert history["history"][0]["origin"]["derived_from"]["version"] == "1.0"
            # Apart from name and folder it is the same definition.
            stored = await r.env.pool.fetchval(
                "SELECT definition FROM flow_api.deployments WHERE workflow = 'hello-two'"
            )
            back = stored.replace("name: hello-two", "name: hello").replace(
                "folder: team", "folder: demo"
            )
            assert back == HELLO
            assert validate_text(back).definition_digest == first["definition_digest"]
            assert (await get(r, "/workflows/hello-two/versions")).json()["versions"] == []
            assert (
                await r.env.pool.fetchval("SELECT count(*) FROM flow_providers.subscriptions") == 0
            )
            assert (await chain(r, "workflow.cloned"))[-1]["object"] == "hello-two"

            taken = await post(r, "/workflows/hello/clone", {"new_name": "hello-two"})
            assert taken.status_code == 409  # noqa: PLR2004
            assert taken.json()["code"] == "FLOW-CLONE-NAME-TAKEN"
            same = await post(r, "/workflows/hello/clone", {"new_name": "hello"})
            assert same.json()["code"] == "FLOW-CLONE-NAME-TAKEN"
            bad = await post(r, "/workflows/hello/clone", {"new_name": "Not A Name"})
            assert bad.json()["code"] == "FLOW-API-INVALID-REQUEST"
            # Sight of the source and the right to write drafts in the target folder.
            blind = await post(
                r,
                "/workflows/hello/clone",
                {"new_name": "hello-three"},
                "flow-author",
                sub="eve",
                groups=(),
            )
            assert blind.status_code == 404  # noqa: PLR2004
            await r.api.access.bind(
                SubjectKind.PERSON, "P-vic", "/", FolderRole.VIEWER, "dev", "rig"
            )
            viewer = await post(
                r,
                "/workflows/hello/clone",
                {"new_name": "hello-three"},
                "flow-author",
                sub="vic",
                groups=(),
            )
            assert viewer.status_code == 403  # noqa: PLR2004
            assert await drafts(r) == 1

    run(body())


# -- command line ---------------------------------------------------------------------


def test_history_bundle_import_clone_and_rollback_on_the_command_line(  # noqa: PLR0915
    dsn: str,  # noqa: F811
    tmp_path: Path,
) -> None:
    async def body() -> None:
        async with installation(dsn) as r:
            await r.apply()
            longer = write(tmp_path, "longer.yaml", HELLO.replace("duration: 1h", "duration: 2h"))
            await r.approve(HELLO.replace("duration: 1h", "duration: 2h"))
            admin = bridge(r, "flow-admin", sub="adm")
            status, applied, err = await aflow(
                "workflow", "apply", longer, "--note", "waits longer", "--label", "stable",
                http=admin,
            )  # fmt: skip
            assert status == 0, err
            assert applied["version"] == "1.1"
            status, history, err = await aflow("workflow", "history", "hello", http=admin)
            assert status == 0, err
            assert [(v["version"], v["change_note"], v["labels"]) for v in history["versions"]] == [
                ("1.1", "waits longer", ["stable"]),
                ("1.0", "", []),
            ]

            # The file on disk is the bundle byte for byte.
            target = tmp_path / "hello.bundle.json"
            status, _, err = await aflow(
                "workflow", "bundle", "hello", "--output", str(target), http=admin
            )
            assert status == 0, err
            assert target.read_bytes() == (await get(r, "/workflows/hello/bundle")).content
            status, printed, err = await aflow(
                "workflow", "bundle", "hello", "--version", "1.0", http=admin
            )
            assert status == 0 and printed["content"]["version"] == "1.0", err

            status, result, err = await aflow("workflow", "import", str(target), http=admin)
            assert status == 0, err
            assert result["drafts"][0]["workflow"] == "hello"
            broken = write(tmp_path, "broken.json", target.read_text("utf-8").replace("2h", "3h"))
            status, _, err = await aflow(
                "workflow", "import", broken, "--accept-untrusted", http=admin
            )
            assert status == 1
            assert "FLOW-BUNDLE-TAMPERED" in err

            status, cloned, err = await aflow(
                "workflow", "clone", "hello", "hello-copy", "--folder", "team", http=admin
            )
            assert status == 0, err
            assert cloned["derived_from"]["version"] == "1.1"
            assert cloned["drafts"][0]["folder"] == "team"

            operator = bridge(r, "flow-operator", sub="otto")
            status, back, err = await aflow("workflow", "rollback", "hello", "1.0", http=operator)
            assert status == 0, err
            assert back["version"] == "1.0"

            status, key, err = await aflow("publisher", "key", http=admin)
            assert status == 0 and key["key_id"].startswith("ed25519:"), err
            other = Ed25519PrivateKey.generate()
            status, proposed, err = await aflow(
                "publisher", "propose", "--name", "Partner", "--public-key",
                public_key_text(other), http=admin,
            )  # fmt: skip
            assert status == 0 and proposed["state"] == "proposed", err
            reviewer = bridge(r, "flow-reviewer", sub="rev")
            status, decided, err = await aflow(
                "publisher", "accept", proposed["key_id"], "--reason", "compared", http=reviewer
            )
            assert status == 0 and decided["state"] == "accepted", err
            status, listed, err = await aflow("publisher", "list", http=admin)
            assert [p["name"] for p in listed["publishers"]] == ["Partner"], err

    run(body())


# -- separate flow-api process --------------------------------------------------------


def test_the_api_process_exports_imports_and_clones_with_its_own_role(
    dsn: str,  # noqa: F811
    tmp_path: Path,
) -> None:
    """flow-api holds no key and writes drafts only: flow-control signs, and
    versions, publisher keys and origins are out of the reach of its role."""

    async def body() -> None:
        async with separate(dsn, tmp_path) as s:
            local = s.owner.api.control
            assert isinstance(local, LocalControl)
            local.export_key = Ed25519PrivateKey.generate()
            await s.owner.apply()
            text = await exported(s.api, "hello")
            assert bundle_format.parse(text)["content"]["version"] == "1.0"
            done = await post(s.api, "/imports", {"bundle": text})
            assert done.status_code == 201, done.text  # noqa: PLR2004
            assert done.json()["signer"]["trust"] == "own"
            cloned = await post(s.api, "/workflows/hello/clone", {"new_name": "hello-two"})
            assert cloned.status_code == 201, cloned.text  # noqa: PLR2004
            altered = text.replace("duration: 1h", "duration: 9h")
            refused = await post(s.api, "/imports", {"bundle": altered})
            assert refused.json()["code"] == "FLOW-BUNDLE-TAMPERED"
            assert len(await chain(s.owner, "bundle.refused")) == 1
            async with s.pool.acquire() as con:
                for forbidden in (
                    "INSERT INTO flow_api.workflow_versions (workflow, major, minor,"
                    " definition_digest, bump) VALUES ('x', 9, 0, 'sha256:00', 'major')",
                    "INSERT INTO flow_api.workflow_labels VALUES ('hello', 'stable', 1, 0)",
                    "UPDATE flow_api.bundle_publishers SET state = 'accepted'",
                    "INSERT INTO flow_api.bundle_publishers (key_id, public_key, name, state,"
                    " proposed_by) VALUES ('ed25519:0000000000000000', 'x', 'x', 'accepted', 'x')",
                    "INSERT INTO flow_api.export_keys VALUES ('ed25519:0000000000000000', 'x')",
                    "UPDATE flow_api.deployment_origins SET untrusted = false",
                    "DELETE FROM flow_api.deployment_origins",
                    "DELETE FROM flow_api.imports",
                ):
                    with pytest.raises(asyncpg.InsufficientPrivilegeError):
                        await con.execute(forbidden)

    run(body())


SMALL = (
    HELLO.replace("folder: demo", "folder: mine")
    .replace("{mode: service, identity: svc-flow-demo}", "{mode: caller}")
    .replace("type: wait@1\n      duration: 1h", "type: set@1\n      values: {n: 1}")
)


def test_a_draft_of_unknown_origin_is_never_activated_by_one_person(dsn: str) -> None:  # noqa: F811
    """Review finding 9: level G needs no release, so the person who accepted
    a bundle of an unknown signer could activate it alone. The first
    activation of such a draft takes a reviewer who is not that person."""

    async def mine(r: ApiRig) -> None:
        # A folder of one person: what is in it is level G.
        await r.api.access.create_folder("/mine", actor="t")
        await r.api.access.bind(SubjectKind.PERSON, "P-adm", "/mine", FolderRole.OWNER, "dev", "t")

    async def body() -> None:
        async with installation(dsn) as a:
            await mine(a)
            first = await post(a, "/workflows", {"definition": SMALL})
            assert first.status_code == 201, first.text  # noqa: PLR2004
            assert first.json()["risk_level"] == "G", first.text
            text = await exported(a, "hello")
        async with installation(dsn) as b:
            await mine(b)
            done = await post(b, "/imports", {"bundle": text, "accept_untrusted": True})
            assert done.status_code == 201, done.text  # noqa: PLR2004
            assert done.json()["untrusted_origin"] is True
            # The importer does not activate it alone.
            alone = await post(b, "/workflows", {"definition": SMALL})
            assert alone.status_code == 409, alone.text  # noqa: PLR2004
            assert alone.json()["code"] == "FLOW-RELEASE-APPROVAL-REQUIRED"
            assert (alone.json()["risk"]["level"], alone.json()["risk"]["slots"]) == (
                "G",
                ["reviewer"],
            )
            assert await b.api.deployments.active("hello") is None
            # flow-control holds the rule itself, whatever path flow-api names.
            control = b.api.control
            assert isinstance(control, LocalControl)
            for path in ("self", "adopt"):
                with pytest.raises(ApiError) as refused:
                    await control.send(
                        "activate",
                        {
                            "definition": SMALL,
                            "actor": "P-adm",
                            "person": "P-adm",
                            "service": False,
                            "use_rights": [],
                            "path": path,
                        },
                        uuid.uuid4().hex * 2,
                    )
                assert refused.value.code == "FLOW-RELEASE-APPROVAL-REQUIRED", refused.value.detail
            submitted = await post(b, "/releases", {"definition": SMALL})
            assert submitted.status_code == 201, submitted.text  # noqa: PLR2004
            release = submitted.json()
            assert (release["risk_level"], release["slots"]) == ("G", ["reviewer"])
            assert release["untrusted_origin"] is True
            assert "P-adm" in release["authors"]
            decision = {"slot": "reviewer", "decision": "approve"}
            path = f"/releases/{release['id']}/decision"
            own = await post(b, path, decision, "flow-reviewer")
            assert own.json()["code"] == "FLOW-REVIEW-SELF", own.text
            other = await post(b, path, decision, "flow-reviewer", sub=APPROVERS["reviewer"])
            assert (other.status_code, other.json()["state"]) == (200, "approved"), other.text
            active = await post(b, "/workflows", {"definition": SMALL})
            assert active.status_code == 201, active.text  # noqa: PLR2004
            # After that first activation the workflow is the installation's own.
            changed = SMALL.replace("{n: 1}", "{n: 2}")
            later = await post(b, "/workflows", {"definition": changed})
            assert later.status_code == 201, later.text  # noqa: PLR2004
            evidence = await b.api.releases.evidence(release_id=later.json()["release"])
            assert [(e["slot"], e["decision"]) for e in evidence] == [("self", "self")]

    run(body())


@pytest.mark.parametrize("mode", FOUR_EYES_MODES)
def test_the_proposer_accepts_a_publisher_key_only_with_four_eyes_off(
    dsn: str,  # noqa: F811
    mode: str,
) -> None:
    """ADR 0205: the publisher key follows the four-eyes setting."""

    async def body() -> None:
        _, key = await bundle_of(dsn, HELLO)
        async with installation(dsn) as b:
            await follow_four_eyes(b, mode)
            proposal = {"name": "Test installation", "public_key": key["public_key"]}
            assert (await post(b, "/bundle-publishers", proposal)).status_code == 201  # noqa: PLR2004
            path = f"/bundle-publishers/{key['key_id']}/decision"
            decision = {"decision": "approve", "reason": "key compared by phone"}
            own = await post(b, path, decision, "flow-admin", "flow-reviewer", sub="adm")
            if mode != "off":
                assert own.json()["code"] == "FLOW-PUBLISHER-SAME-PERSON", own.text
                return
            assert (own.status_code, own.json()["state"]) == (200, "accepted"), own.text
            assert own.json()["selbstfreigabe"] is True

    run(body())
