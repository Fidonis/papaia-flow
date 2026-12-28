"""Releases with approval (M2 WP5, ADR 0048).

T-09 separation of duties, T-36 and T-65 change classes, T-60 approval
evidence, T-61 folder change, T-02 author ceiling, SE-12 a unsigned CI
submissions, and the second check in flow-control.
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

import asyncpg
import pytest
from api_support import HELLO, ApiRig, api_rig, auth, classed
from engine_support import dsn, reset_schema, run  # noqa: F401 - fixture

from papaia_flow_access.model import FolderRole, SubjectKind
from papaia_flow_definition.compliance import Codetermination
from papaia_flow_definition.validator import validate_text
from papaia_flow_release.environment import ConnectionBinding, Environment
from papaia_flow_services import approval_rules, workflows
from papaia_flow_services.api import PREFIX
from papaia_flow_services.notifications import Notifications
from papaia_flow_services.problems import ApiError
from papaia_flow_services.releases import (
    block_overdue,
    escalate_and_remind,
    escalation_days,
    prepare,
)
from papaia_flow_services.responsibility import ceilings_from
from papaia_flow_services.service_accounts import ServiceAccountRights

CHANGED = HELLO.replace("duration: 1h", "duration: 2h")  # an expression, same capabilities
TITLED = HELLO.replace("  folder: demo\n", "  folder: demo\n  title: Hello\n")
ICONED = HELLO.replace("  folder: demo\n", "  folder: demo\n  icon: calendar\n")
MOVED = HELLO.replace("folder: demo", "folder: other")
# Level H without a service account, for the express path: a release naming
# an account takes none (ADR 0152).
CALLER_SET = HELLO.replace("{mode: service, identity: svc-flow-demo}", "{mode: caller}").replace(
    "type: wait@1\n      duration: 1h", "type: set@1\n      values: {n: 1}"
)
AS_CALLER = classed(CALLER_SET, "personal")
AS_CALLER_CHANGED = AS_CALLER.replace("{n: 1}", "{n: 2}")
A5 = (Path(__file__).resolve().parents[3] / "deploy/reference/a5-continuous.yaml").read_text(
    encoding="utf-8"
)


async def post(r: ApiRig, path: str, body: Any, *roles: str, sub: str, **kw: Any) -> Any:
    return await r.http.post(
        PREFIX + path, json=body, headers=auth(*roles, sub=sub, key=str(uuid.uuid4()), **kw)
    )


async def submit(r: ApiRig, text: str = HELLO, sub: str = "anna") -> dict[str, Any]:
    answer = await post(r, "/releases", {"definition": text}, "flow-author", sub=sub)
    assert answer.status_code == 201, answer.text  # noqa: PLR2004
    out: dict[str, Any] = answer.json()
    return out


async def decide(r: ApiRig, release_id: int, slot: str, *roles: str, sub: str, **kw: Any) -> Any:
    body = {"slot": slot, "decision": "approve"}
    return await post(r, f"/releases/{release_id}/decision", body, *roles, sub=sub, **kw)


def test_submission_names_level_slots_class_and_authors(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            draft = await post(
                r, "/workflows", {"definition": HELLO, "state": "draft"}, "flow-author", sub="arne"
            )
            assert draft.status_code == 201  # noqa: PLR2004
            release = await submit(r)
            assert release["state"] == "submitted"
            assert release["risk_level"] == "H"
            # The service account adds the slot of its assigner (ADR 0152).
            assert release["slots"] == ["reviewer", "data_owner", "service_account"]
            assert {"run_as:service", "shared_folder"} <= set(release["risk_reasons"])
            assert release["change_class"] == "new"
            # Every author in the diff: the submitter and who saved a draft (SE-12 a).
            assert release["authors"] == ["P-anna", "P-arne"]

    run(body())


def test_separation_of_duties(dsn: str) -> None:  # noqa: F811
    async def body() -> None:  # T-09
        async with api_rig(dsn) as r:
            await post(
                r, "/workflows", {"definition": HELLO, "state": "draft"}, "flow-author", sub="arne"
            )
            release = await submit(r)
            rid = release["id"]
            codes = {
                "submitter": await decide(r, rid, "reviewer", "flow-reviewer", sub="anna"),
                "author in the diff": await decide(r, rid, "reviewer", "flow-reviewer", sub="arne"),
                "second account": await decide(
                    r, rid, "reviewer", "flow-reviewer", sub="anna-2", person="P-anna"
                ),
                "administrator author": await decide(r, rid, "reviewer", "flow-admin", sub="arne"),
                "deployer": await decide(r, rid, "reviewer", "flow-deployer", sub="ci", person=""),
                "not designated": await decide(r, rid, "data_owner", "flow-reviewer", sub="rev"),
            }
            got = {k: v.json()["code"] for k, v in codes.items()}
            # Four eyes are on (E-18): the own version is a self review, also
            # for an administrator (FLO-07-A1 after Ä-54).
            assert got == {
                "submitter": "FLOW-REVIEW-SELF",
                "author in the diff": "FLOW-REVIEW-SELF",
                "second account": "FLOW-REVIEW-SELF",
                "administrator author": "FLOW-REVIEW-SELF",
                "deployer": "FLOW-ACCESS-NO-ROLE",
                "not designated": "FLOW-RELEASE-NOT-DESIGNATED",
            }
            ok = await decide(r, rid, "reviewer", "flow-reviewer", sub="rev")
            assert ok.json()["state"] == "submitted"
            twice = await decide(r, rid, "reviewer", "flow-reviewer", sub="rev2")
            assert twice.json()["code"] == "FLOW-RELEASE-SLOT-TAKEN"
            await r.api.access.designate("data_owner", "P-rev", "/", actor="t")
            same = await decide(r, rid, "data_owner", "flow-reviewer", sub="rev")
            assert same.json()["code"] == "FLOW-RELEASE-SAME-PERSON"
            owner = await decide(r, rid, "data_owner", "flow-reviewer", sub="dob")
            assert owner.json()["state"] == "submitted"
            done = await decide(r, rid, "service_account", "flow-reviewer", sub="sao")
            assert done.json()["state"] == "approved"
            again = await decide(r, rid, "data_owner", "flow-reviewer", sub="dob")
            assert again.json()["code"] == "FLOW-API-CONFLICT"

    run(body())


def test_rejection_ends_the_release(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            release = await submit(r)
            path = f"/releases/{release['id']}/decision"
            # A rejection names its reason (FL-06, FLO-07-A5).
            for blank in ({}, {"reason": "  "}, {"reason": 7}, {"reason": "x" * 1001}):
                body = {"slot": "reviewer", "decision": "reject", **blank}
                refused = await post(r, path, body, "flow-reviewer", sub="rev")
                assert (refused.status_code, refused.json()["code"]) == (
                    400,
                    "FLOW-API-INVALID-REQUEST",
                )
            body = {"slot": "reviewer", "decision": "reject", "reason": " Betrag fehlt. "}
            rejected = await post(r, path, body, "flow-reviewer", sub="rev")
            assert rejected.json()["state"] == "rejected"
            # The author sees the reason at the version; nothing is active.
            got = await r.http.get(
                PREFIX + f"/releases/{release['id']}", headers=auth("flow-admin", sub="adm")
            )
            assert [(d["decision"], d["reason"]) for d in got.json()["decisions"]] == [
                ("reject", "Betrag fehlt.")
            ]
            assert await r.env.val("SELECT count(*) FROM flow_api.deployments") == 0
            applied = await post(r, "/workflows", {"definition": HELLO}, "flow-admin", sub="adm")
            assert applied.json()["code"] == "FLOW-RELEASE-APPROVAL-REQUIRED"

    run(body())


def test_operator_activates_an_approved_release(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            release = await r.approve()
            assert release is not None
            path = f"/releases/{release['id']}/activate"
            # The page offers "Aktivieren" only to whom the guard lets through.
            shown = PREFIX + f"/releases/{release['id']}"
            seen = await r.http.get(shown, headers=auth("flow-author", sub="anna"))
            assert (seen.json()["may_activate"], seen.json()["title"]) == (False, "hello")
            seen = await r.http.get(shown, headers=auth("flow-operator", sub="otto"))
            assert seen.json()["may_activate"] is True
            author = await post(r, path, None, "flow-author", sub="anna")
            assert author.json()["code"] == "FLOW-ACCESS-STAGE-G-ONLY"
            done = await post(r, path, None, "flow-operator", sub="otto")
            assert done.status_code == 201, done.text  # noqa: PLR2004
            got = await r.api.releases.get(release["id"])
            assert got is not None
            assert got["state"] == "active"
            again = await post(r, path, None, "flow-operator", sub="otto")
            assert again.json()["code"] == "FLOW-API-CONFLICT"

    run(body())


def test_behaviour_change_needs_approval_and_old_release_stays(dsn: str) -> None:  # noqa: F811
    async def body() -> None:  # T-65, T-61 folder change
        async with api_rig(dsn) as r:
            first = await r.apply()
            for text in (CHANGED, MOVED):
                refused = await post(r, "/workflows", {"definition": text}, "flow-admin", sub="adm")
                assert refused.json()["code"] == "FLOW-RELEASE-APPROVAL-REQUIRED"
                assert refused.json()["change_class"] == "behaviour"
            active = await r.api.deployments.active("hello")
            assert active is not None
            assert active["id"] == first["id"]
            release = await submit(r, CHANGED)
            assert release["change_class"] == "behaviour"
            assert release["diff"]["definition_digest"] is not None
            assert release["diff"]["capabilities"] == {"added": [], "removed": []}

    run(body())


@pytest.mark.parametrize("cosmetic", [TITLED, ICONED], ids=["title", "symbol"])
def test_cosmetic_change_is_adopted_with_evidence(dsn: str, cosmetic: str) -> None:  # noqa: F811
    async def body() -> None:  # T-36 first case, SE-56 a
        async with api_rig(dsn) as r:
            await r.apply()
            body = {"definition": cosmetic}
            refused = await post(r, "/releases", body, "flow-author", sub="anna")
            assert refused.json()["code"] == "FLOW-RELEASE-NOT-NEEDED"
            adopted = await post(r, "/workflows", body, "flow-author", sub="anna")
            assert adopted.status_code == 201, adopted.text  # noqa: PLR2004
            release = await r.api.releases.get(adopted.json()["release"])
            assert release is not None
            assert (release["change_class"], release["state"]) == ("cosmetic", "active")
            evidence = await r.api.releases.evidence(release_id=release["id"])
            assert [(e["slot"], e["decision"], e["person"]) for e in evidence] == [
                ("adopt", "adopt", "P-anna")
            ]

    run(body())


async def _express_then_adopted(r: ApiRig) -> tuple[dict[str, Any], dict[str, Any]]:
    """An express release of level H goes live; a cosmetic change is adopted
    on top before the data owner reviewed. Returns both releases."""
    sent = await post(
        r, "/releases", {"definition": AS_CALLER, "express": True}, "flow-author", sub="anna"
    )
    assert sent.status_code == 201, sent.text  # noqa: PLR2004
    first = sent.json()
    await decide(r, first["id"], "reviewer", "flow-reviewer", sub="rev")
    activated = await post(
        r, f"/releases/{first['id']}/activate", None, "flow-operator", sub="otto"
    )
    assert activated.status_code == 201, activated.text  # noqa: PLR2004
    titled = AS_CALLER.replace("  folder: demo\n", "  folder: demo\n  title: Hello\n")
    adopted = await post(r, "/workflows", {"definition": titled}, "flow-author", sub="anna")
    assert adopted.status_code == 201, adopted.text  # noqa: PLR2004
    old = await r.api.releases.get(first["id"])
    new = await r.api.releases.get(adopted.json()["release"])
    assert old is not None and new is not None
    assert (old["state"], new["state"], new["change_class"]) == ("superseded", "active", "cosmetic")
    return old, new


def test_the_review_an_express_release_owes_passes_to_an_adopted_change(dsn: str) -> None:  # noqa: F811
    """SE-56 d: adopting a cosmetic change must not end the data owner's
    review; the version that runs owes it, with the first due time."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            old, new = await _express_then_adopted(r)
            assert new["review_due"] is not None
            assert new["review_due"] == old["review_due"]
            await r.env.pool.execute(
                "UPDATE flow_api.releases SET review_due = now() - interval '1 second'"
                " WHERE id = $1",
                new["id"],
            )
            assert await block_overdue(r.api.releases, r.env.layer) == 1
            assert "workflow:hello" in await r.env.layer.kill_switches()

    run(body())


def test_the_data_owner_reviews_the_adopted_change_that_runs(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            _, new = await _express_then_adopted(r)
            body = {"slot": "data_owner", "decision": "approve"}
            done = await post(
                r, f"/releases/{new['id']}/decision", body, "flow-reviewer", sub="dob"
            )
            assert done.status_code == 200, done.text  # noqa: PLR2004
            assert done.json()["review_due"] is None
            assert await block_overdue(r.api.releases, r.env.layer) == 0

    run(body())


def test_a_change_on_an_unreviewed_version_is_compared_with_the_last_reviewed_one(
    dsn: str,  # noqa: F811
) -> None:
    """SE-56 d: while the version that runs owes a review, the diff of the
    next version must not leave out what nobody reviewed."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            # No version met its requirement yet: the adopted change shows as
            # a new workflow, not as a new title alone.
            old, new = await _express_then_adopted(r)
            assert old["diff"] is None
            assert new["diff"] is None
            # The data owner reviews: the version that runs is the base again.
            done = await decide(r, new["id"], "data_owner", "flow-reviewer", sub="dob")
            assert done.status_code == 200, done.text  # noqa: PLR2004
            titled = AS_CALLER.replace("  folder: demo\n", "  folder: demo\n  title: Hello\n")
            changed = titled.replace("{n: 1}", "{n: 2}")
            second = await post(
                r, "/releases", {"definition": changed, "express": True}, "flow-author", sub="anna"
            )
            assert second.status_code == 201, second.text  # noqa: PLR2004
            behaviour = second.json()["diff"]
            assert behaviour is not None
            await decide(r, second.json()["id"], "reviewer", "flow-reviewer", sub="rev")
            live = await post(
                r, f"/releases/{second.json()['id']}/activate", None, "flow-operator", sub="otto"
            )
            assert live.status_code == 201, live.text  # noqa: PLR2004
            # A cosmetic change on top: still adopted, and its diff holds the
            # change of behaviour the data owner has not seen.
            renamed = changed.replace("title: Hello", "title: Hallo")
            adopted = await post(
                r, "/workflows", {"definition": renamed}, "flow-author", sub="anna"
            )
            assert adopted.status_code == 201, adopted.text  # noqa: PLR2004
            third = await r.api.releases.get(adopted.json()["release"])
            assert third is not None
            assert (third["state"], third["change_class"]) == ("active", "cosmetic")
            assert third["review_due"] is not None
            registry = await r.api._registry()  # noqa: SLF001 - the registry flow-api plans with
            env = r.api.environment
            assert third["diff"] != workflows.diff(changed, renamed, registry, env)
            assert third["diff"] == workflows.diff(titled, renamed, registry, env)

    run(body())


@pytest.mark.parametrize("ending", ["rejected", "overdue"])
def test_what_the_data_owner_refused_does_not_run_again_by_a_rollback(
    dsn: str,  # noqa: F811
    ending: str,
) -> None:
    """SE-56 d: the express version below an adopted change owes the same
    review. When that review is refused or runs out, a rollback to it is
    refused as well."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            old, new = await _express_then_adopted(r)
            if ending == "rejected":
                no = {"slot": "data_owner", "decision": "reject", "reason": "not like this"}
                done = await post(
                    r, f"/releases/{new['id']}/decision", no, "flow-reviewer", sub="dob"
                )
                assert done.status_code == 200, done.text  # noqa: PLR2004
            else:
                await r.env.pool.execute(
                    "UPDATE flow_api.releases SET review_due = now() - interval '1 second'"
                    " WHERE id = $1",
                    new["id"],
                )
                assert await block_overdue(r.api.releases, r.env.layer) == 1
            back = await post(
                r,
                "/workflows/hello/rollback",
                {"deployment_digest": old["deployment_digest"]},
                "flow-admin",
                sub="adm",
            )
            assert back.status_code == 404, back.text  # noqa: PLR2004
            first = await r.api.releases.get(old["id"])
            assert first is not None
            assert (first["state"], first["blocked_at"] is not None) == ("superseded", True)

    run(body())


NAMED_APPROVERS = {
    "tiers": {
        "T": {
            "mode": "before_use",
            "entries": [
                {
                    "alternatives": [
                        {"kind": "person", "id": "P-nora"},
                        {"kind": "group", "id": "/company/leads"},
                    ]
                },
                {"alternatives": [{"kind": "role", "id": "reviewer"}]},
            ],
        }
    }
}


def test_a_team_workflow_needs_no_approval_once_the_rules_say_so(dsn: str) -> None:  # noqa: F811
    """ADR 0218: without stored rules a team workflow waits for a reviewer;
    with the choice "none" its author puts it live, and the release names
    the rules it was prepared with."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            before = await post(
                r, "/workflows", {"definition": CALLER_SET}, "flow-author", sub="anna"
            )
            assert before.status_code == 409, before.text  # noqa: PLR2004
            assert before.json()["code"] == "FLOW-RELEASE-APPROVAL-REQUIRED"
            assert before.json()["risk"]["level"] == "T"
            async with r.env.pool.acquire() as con, con.transaction():
                rules = await approval_rules.store(
                    con, {"tiers": {"T": {"mode": "none"}}}, actor="P-adm"
                )
            assert rules.version == 1
            live = await post(
                r, "/workflows", {"definition": CALLER_SET}, "flow-author", sub="anna"
            )
            assert live.status_code == 201, live.text  # noqa: PLR2004
            release = await r.api.releases.get(live.json()["release"])
            assert release is not None
            assert (release["state"], release["risk_level"]) == ("active", "T")
            assert (release["slots"], release["rules_version"]) == (["self"], 1)
            # A version with personal data stays with its approvals.
            high = await post(r, "/workflows", {"definition": AS_CALLER}, "flow-author", sub="anna")
            assert high.status_code == 409, high.text  # noqa: PLR2004
            # Back to the default: the next change of behaviour waits again.
            async with r.env.pool.acquire() as con, con.transaction():
                assert (await approval_rules.store(con, {}, actor="P-adm")).version == 2  # noqa: PLR2004
            changed = CALLER_SET.replace("{n: 1}", "{n: 2}")
            again = await post(r, "/workflows", {"definition": changed}, "flow-author", sub="anna")
            assert again.status_code == 409, again.text  # noqa: PLR2004

    run(body())


def test_an_administrator_reads_and_sets_the_approval_rules(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:

            async def get(role: str, *, sub: str) -> Any:
                return await r.http.get(PREFIX + "/approval-rules", headers=auth(role, sub=sub))

            assert (await get("flow-author", sub="anna")).status_code == 403  # noqa: PLR2004
            first = await get("flow-admin", sub="adm")
            assert first.status_code == 200, first.text  # noqa: PLR2004
            assert (first.json()["version"], first.json()["document"]) == (0, {})
            rows = {row["level"]: row for row in first.json()["rows"]}
            assert rows["T"] == {
                "level": "T",
                "choices": ["before_use", "none"],
                "mode": "before_use",
                "entries": [],
                "entries_allowed": True,
                "two_persons": False,
            }
            assert [rows[level]["choices"] for level in "GHK"] == [
                ["none"],
                ["before_use"],
                ["before_use"],
            ]
            free = {"document": {"tiers": {"T": {"mode": "none"}}}}
            refused = await post(r, "/approval-rules", free, "flow-author", sub="anna")
            assert refused.status_code == 403, refused.text  # noqa: PLR2004
            for wrong in ({"tiers": {"H": {"mode": "none"}}}, {"tiers": {"T": {"mode": "x"}}}):
                bad = await post(r, "/approval-rules", {"document": wrong}, "flow-admin", sub="adm")
                assert bad.status_code == 400, bad.text  # noqa: PLR2004
            done = await post(r, "/approval-rules", free, "flow-admin", sub="adm")
            assert done.status_code == 200, done.text  # noqa: PLR2004
            assert (done.json()["version"], done.json()["changed_by"]) == (1, "P-adm")
            assert {row["level"]: row["mode"] for row in done.json()["rows"]}["T"] == "none"
            # A named person is shown by name where the directory has one.
            await r.env.pool.execute(
                "INSERT INTO flow_directory.persons"
                " (person_id, external_id, user_name, active, source, display_name)"
                " VALUES ('P-nora', 'P-nora', 'nora', true, 'idp', 'Nora Beispiel')"
            )
            named = await post(
                r, "/approval-rules", {"document": NAMED_APPROVERS}, "flow-admin", sub="adm"
            )
            assert named.status_code == 200, named.text  # noqa: PLR2004
            shown = {row["level"]: row for row in named.json()["rows"]}["T"]["entries"]
            assert [a["label"] for a in shown[0]["alternatives"]] == [
                "Nora Beispiel",
                "/company/leads",
            ]
            assert named.json()["document"] == NAMED_APPROVERS
            # Nobody of the first entry is known yet besides Nora; without her
            # and without a member of the group the page is told so.
            assert [e["known"] for e in shown] == [True, True]
            await r.env.pool.execute(
                "UPDATE flow_directory.persons SET active = false WHERE person_id = 'P-nora'"
            )
            again = await r.http.get(PREFIX + "/approval-rules", headers=auth("flow-admin"))
            entries = {row["level"]: row for row in again.json()["rows"]}["T"]["entries"]
            assert [e["known"] for e in entries] == [False, True]
            await r.env.pool.execute(
                "INSERT INTO flow_directory.persons"
                " (person_id, external_id, user_name, active, source, display_name)"
                " VALUES ('P-lea', 'P-lea', 'lea', true, 'idp', 'Lea')"
            )
            await r.env.pool.execute(
                "INSERT INTO flow_directory.memberships (person_id, group_name)"
                " VALUES ('P-lea', '/company/leads')"
            )
            again = await r.http.get(PREFIX + "/approval-rules", headers=auth("flow-admin"))
            entries = {row["level"]: row for row in again.json()["rows"]}["T"]["entries"]
            assert [e["known"] for e in entries] == [True, True]
            chained = await r.env.pool.fetchval(
                "SELECT count(*) FROM flow_gov.chain"
                " WHERE body::text LIKE '%approval_rules.changed%'"
            )
            assert chained == 2  # noqa: PLR2004 - both changes are recorded

    run(body())


def test_the_persons_the_rules_name_approve_a_team_workflow(dsn: str) -> None:  # noqa: F811
    """ADR 0218: the entries take the place of the reviewer slot and are
    frozen with the version. A named person decides without a role in the
    folder; a reviewer is no named person; later rules change nothing."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            async with r.env.pool.acquire() as con, con.transaction():
                await approval_rules.store(con, NAMED_APPROVERS, actor="P-adm")
            release = await submit(r, CALLER_SET)
            rid = release["id"]
            assert (release["risk_level"], release["slots"]) == ("T", ["entry:1", "entry:2"])
            assert release["rules_version"] == 1
            assert release["approvers"] == NAMED_APPROVERS["tiers"]["T"]["entries"]
            # Back to the default: the version keeps what it was prepared with.
            async with r.env.pool.acquire() as con, con.transaction():
                await approval_rules.store(con, {}, actor="P-adm")
            refused = {
                "reviewer, not named": await decide(r, rid, "entry:1", "flow-reviewer", sub="rev"),
                "nobody": await decide(r, rid, "entry:1", "flow-user", sub="otto"),
                "another group": await decide(
                    r, rid, "entry:1", "flow-user", sub="otto", groups=("/other/leads", "leads")
                ),
                "the old slot": await decide(r, rid, "reviewer", "flow-reviewer", sub="rev"),
                "no reviewer": await decide(r, rid, "entry:2", "flow-user", sub="otto"),
            }
            assert {k: v.status_code < 300 for k, v in refused.items()} == dict.fromkeys(  # noqa: PLR2004
                refused, False
            ), {k: v.text for k, v in refused.items()}
            by_group = await decide(
                r, rid, "entry:1", "flow-user", sub="ben", groups=("/company/leads",)
            )
            assert by_group.status_code == 200, by_group.text  # noqa: PLR2004
            assert by_group.json()["state"] == "submitted"
            twice = await decide(r, rid, "entry:1", "flow-user", sub="nora")
            assert twice.status_code >= 400, twice.text  # noqa: PLR2004
            second = await decide(r, rid, "entry:2", "flow-reviewer", sub="rev")
            assert second.status_code == 200, second.text  # noqa: PLR2004
            assert second.json()["state"] == "approved"

    run(body())


def test_a_named_person_decides_and_sees_the_task_without_a_role(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            async with r.env.pool.acquire() as con, con.transaction():
                await approval_rules.store(con, NAMED_APPROVERS, actor="P-adm")
            rid = (await submit(r, CALLER_SET))["id"]

            async def tasks(role: str, sub: str) -> set[str]:
                got = await r.http.get(PREFIX + "/me/tasks", headers=auth(role, sub=sub))
                assert got.status_code == 200, got.text  # noqa: PLR2004
                return {t["id"] for t in got.json()["tasks"] if t["kind"] == "release_slot"}

            assert await tasks("flow-user", "nora") == {f"flow:release:{rid}:entry:1"}
            assert await tasks("flow-user", "otto") == set()
            assert await tasks("flow-reviewer", "rev") == {f"flow:release:{rid}:entry:2"}
            seen = await r.http.get(
                PREFIX + f"/releases/{rid}", headers=auth("flow-user", sub="nora")
            )
            assert seen.status_code == 200, seen.text  # noqa: PLR2004
            done = await decide(r, rid, "entry:1", "flow-user", sub="nora")
            assert done.status_code == 200, done.text  # noqa: PLR2004
            assert await tasks("flow-user", "nora") == set()

    run(body())


def test_a_submission_tells_the_persons_who_can_decide_it(dsn: str) -> None:  # noqa: F811
    """Issue 189: the persons and the members of the groups the rules name
    are told once, with the way to the page of the release."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            for person in ("P-nora", "P-lea", "P-zoe"):
                await r.env.sql(
                    "INSERT INTO flow_directory.persons (person_id, external_id, user_name,"
                    " active, source) VALUES ($1, $1, $1, true, 'idp')",
                    person,
                )
            await r.env.sql(
                "INSERT INTO flow_directory.memberships (person_id, group_name)"
                " VALUES ('P-lea', '/company/leads')"
            )
            async with r.env.pool.acquire() as con, con.transaction():
                await approval_rules.store(con, NAMED_APPROVERS, actor="P-adm")
            rid = (await submit(r, CALLER_SET))["id"]
            notice = await r.env.pool.fetchrow(
                "SELECT id, kind, release_id, run_id FROM flow_api.notifications"
                " WHERE kind = 'release'"
            )
            assert (notice["release_id"], notice["run_id"]) == (rid, 0)
            told = await r.env.pool.fetch(
                "SELECT DISTINCT person_id FROM flow_api.notification_deliveries"
                " WHERE notification_id = $1 ORDER BY person_id",
                notice["id"],
            )
            assert [t["person_id"] for t in told] == ["P-lea", "P-nora"]
            listed = await r.http.get(
                PREFIX + "/me/notifications",
                headers=auth("flow-user", sub="nora", person="P-nora"),
            )
            (mine,) = listed.json()["notifications"]
            assert mine["kind"] == "release"
            assert mine["href"].endswith(f"/tasks/releases/{rid}")
            assert mine["title"] == "Version von „hello“ wartet auf Freigabe"

    run(body())


def test_a_submission_tells_the_designated_person_and_who_assigns_the_account(dsn: str) -> None:  # noqa: F811
    """Without rules: the data owner of the folder and the person who may
    assign the service account are told, each for a decision of their own."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            for person in ("P-dob", "P-sao", "P-zoe"):
                await r.env.sql(
                    "INSERT INTO flow_directory.persons (person_id, external_id, user_name,"
                    " active, source) VALUES ($1, $1, $1, true, 'idp') ON CONFLICT DO NOTHING",
                    person,
                )
            release = await submit(r)
            assert release["slots"] == ["reviewer", "data_owner", "service_account"]
            told = await r.env.pool.fetch(
                "SELECT DISTINCT d.person_id FROM flow_api.notification_deliveries d"
                " JOIN flow_api.notifications n ON n.id = d.notification_id"
                " WHERE n.kind = 'release' AND n.release_id = $1 ORDER BY 1",
                release["id"],
            )
            assert [t["person_id"] for t in told] == ["P-dob", "P-sao"]

    run(body())


def test_an_escalated_decision_reminds_who_can_decide_it(dsn: str) -> None:  # noqa: F811
    """Issue 189: a version that waited too long is escalated; who can
    decide it is reminded once per decision, with the way to the release."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            for person in ("P-dob", "P-sao"):
                await r.env.sql(
                    "INSERT INTO flow_directory.persons (person_id, external_id, user_name,"
                    " active, source) VALUES ($1, $1, $1, true, 'idp') ON CONFLICT DO NOTHING",
                    person,
                )
            release = await submit(r)
            await r.env.pool.execute(
                "UPDATE flow_api.releases SET created_at = now() - interval '10 days'"
                " WHERE id = $1",
                release["id"],
            )
            outbox = Notifications(r.env.pool)
            assert await escalate_and_remind(r.api.releases, outbox) == len(release["slots"])
            assert await escalate_and_remind(r.api.releases, outbox) == 0
            told = await r.env.pool.fetch(
                "SELECT n.dedup_key, d.person_id FROM flow_api.notifications n"
                " JOIN flow_api.notification_deliveries d ON d.notification_id = n.id"
                " WHERE n.kind = 'release_waiting' AND n.release_id = $1 ORDER BY 1, 2",
                release["id"],
            )
            assert {t["dedup_key"] for t in told} == {
                f"release:{release['id']}:waiting:{slot}" for slot in release["slots"]
            }
            assert {t["person_id"] for t in told} == {"P-dob", "P-sao"}
            page = await r.http.get(
                PREFIX + "/me/notifications", headers=auth("flow-reviewer", sub="dob")
            )
            first = page.json()["notifications"][0]
            assert first["kind"] == "release_waiting"
            assert first["href"] == f"/tasks/releases/{release['id']}"
            assert "wartet weiter" in first["title"]

    run(body())


def test_a_promoted_version_is_approved_by_the_persons_the_rules_name(dsn: str) -> None:  # noqa: F811
    """ADR 0218 with AR-37: a promotion is a submission here, so the rules of
    this installation name who approves it."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            async with r.env.pool.acquire() as con, con.transaction():
                await approval_rules.store(con, NAMED_APPROVERS, actor="P-adm")
            bundle = {
                "kind": "FlowBundle",
                "workflow": "hello",
                "environment": "test",
                "definition": CALLER_SET,
                "definition_digest": validate_text(CALLER_SET).definition_digest,
            }
            promoted = await post(r, "/promotions", bundle, "flow-operator", sub="otto")
            assert promoted.status_code == 201, promoted.text  # noqa: PLR2004
            release = promoted.json()
            assert release["slots"] == ["entry:1", "entry:2"], release
            assert release["approvers"] == NAMED_APPROVERS["tiers"]["T"]["entries"]
            rid = release["id"]
            plain = await decide(r, rid, "reviewer", "flow-reviewer", sub="rev")
            assert plain.status_code >= 400, plain.text  # noqa: PLR2004
            first = await decide(r, rid, "entry:1", "flow-user", sub="nora")
            assert first.status_code == 200, first.text  # noqa: PLR2004
            second = await decide(r, rid, "entry:2", "flow-reviewer", sub="rev")
            assert second.json()["state"] == "approved", second.text

    run(body())


def test_deployer_never_activates(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await r.api.access.bind(SubjectKind.SERVICE, "ci", "/", FolderRole.EDITOR, "dev", "t")
            await ServiceAccountRights(r.env.pool).grant(
                "svc-flow-demo", "use", "service", "ci", "dev", actor="t"
            )
            await r.apply()
            answer = await post(
                r, "/workflows", {"definition": TITLED}, "flow-deployer", sub="ci", person=""
            )
            assert answer.json()["code"] == "FLOW-RELEASE-APPROVAL-REQUIRED"
            # SE-12 a: an unsigned submission through CI is not allowed from level T on.
            sub = await post(
                r, "/releases", {"definition": CHANGED}, "flow-deployer", sub="ci", person=""
            )
            assert sub.json()["code"] == "FLOW-RELEASE-UNSIGNED-SUBMISSION"

    run(body())


def test_level_g_is_self_approved_and_inventoried(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await r.api.access.create_folder("/mine", actor="t")
            await r.api.access.bind(
                SubjectKind.PERSON, "P-anna", "/mine", FolderRole.OWNER, "dev", "t"
            )
            text = (
                HELLO.replace("folder: demo", "folder: mine")
                .replace("{mode: service, identity: svc-flow-demo}", "{mode: caller}")
                .replace("type: wait@1\n      duration: 1h", "type: set@1\n      values: {n: 1}")
            )
            refused = await post(r, "/releases", {"definition": text}, "flow-author", sub="anna")
            assert refused.json()["code"] == "FLOW-RELEASE-NOT-NEEDED"
            done = await post(r, "/workflows", {"definition": text}, "flow-author", sub="anna")
            assert done.status_code == 201, done.text  # noqa: PLR2004
            assert done.json()["risk_level"] == "G"
            evidence = await r.api.releases.evidence(release_id=done.json()["release"])
            assert [(e["slot"], e["decision"]) for e in evidence] == [("self", "self")]

    run(body())


def test_evidence_is_immutable_kept_and_restricted(dsn: str) -> None:  # noqa: F811
    async def body() -> None:  # T-60, SE-57
        async with api_rig(dsn) as r:
            release = await r.approve()
            assert release is not None
            path = f"/releases/{release['id']}/evidence"
            seen = await r.http.get(PREFIX + path, headers=auth("flow-auditor", sub="aude"))
            rows = seen.json()["evidence"]
            assert [(e["slot"], e["person"]) for e in rows] == [
                ("reviewer", "P-rev"),
                ("data_owner", "P-dob"),
                ("service_account", "P-sao"),
            ]
            assert set(rows[0]) == {
                "seq",
                "business_key",
                "release_id",
                "workflow",
                "folder",
                "environment",
                "slot",
                "decision",
                "person",
                "deputy",
                "deployment_digest",
                "parameter_hash",
                "risk_level",
                "decided_at",
                "pseudonymised_at",
            }  # no content of the definition or of any run
            key = rows[0]["business_key"]
            found = await r.http.get(
                PREFIX + "/evidence", params={"key": key}, headers=auth("flow-auditor", sub="a")
            )
            assert len(found.json()["evidence"]) == 3  # noqa: PLR2004
            owner = await r.http.get(PREFIX + path, headers=auth("flow-reviewer", sub="dob"))
            assert owner.status_code == 200  # noqa: PLR2004 - the data owner of the folder
            admin = await r.http.get(PREFIX + path, headers=auth("flow-admin", sub="adm"))
            assert admin.json()["code"] == "FLOW-ACCESS-NO-ROLE"
            await r.apply()
            await r.start()
            # All run data deleted: the evidence lives apart from it.
            await reset_schema(dsn)
            assert len(await r.api.releases.evidence(release_id=release["id"])) == 3  # noqa: PLR2004
            for sql in (
                "UPDATE flow_gov.approval_evidence SET person = 'x'",
                "DELETE FROM flow_gov.approval_evidence",
            ):
                with pytest.raises(asyncpg.PostgresError, match="immutable"):
                    await r.env.pool.execute(sql)

    run(body())


def test_flow_control_checks_again(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            control = r.api.control
            args = {"definition": HELLO, "actor": "P-x", "person": "P-x"}
            for path in ("approved", "self", "adopt"):
                with pytest.raises(ApiError) as caught:
                    await control.send("activate", {**args, "path": path}, uuid.uuid4().hex * 2)
                assert caught.value.code == "FLOW-RELEASE-APPROVAL-REQUIRED"

    run(body())


def test_author_ceiling_and_k(dsn: str) -> None:  # noqa: F811
    async def body() -> None:  # T-02
        async with api_rig(dsn) as r:
            env = Environment("dev", connections={"dev-files": ConnectionBinding("dev-files", "")})
            common = {
                "registry": workflows.shipped_registry(),
                "environment": env,
                "deployments": r.api.deployments,
                "access": r.api.access,
                "submitter": "P-anna",
            }
            without = await prepare(A5, **common)  # type: ignore[arg-type]
            assert without.release["author_ceiling"] == ["dev-files"]
            assert "author_ceiling:dev-files" in without.assessment.reasons
            assert without.assessment.level == "H"
            allowed = await prepare(A5, use_rights=frozenset({"dev-files"}), **common)  # type: ignore[arg-type]
            assert allowed.release["author_ceiling"] == []
            k = await prepare(classed(A5, "employee"), **common)  # type: ignore[arg-type]
            assert (k.assessment.level, k.assessment.slots) == (
                "K",
                ("reviewer", "data_owner", "dpo"),
            )

    run(body())


def test_express_path_reviews_afterwards_or_blocks(dsn: str) -> None:  # noqa: F811
    """SE-56 d: up to level H the reviewer approves at once; the data owner
    reviews within P-23, a late rejection or an overdue review blocks."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            sent = await post(
                r,
                "/releases",
                {"definition": AS_CALLER, "express": True},
                "flow-author",
                sub="anna",
            )
            assert sent.status_code == 201, sent.text  # noqa: PLR2004
            release = sent.json()
            assert release["express"] is True
            done = await decide(r, release["id"], "reviewer", "flow-reviewer", sub="rev")
            got = done.json()
            assert got["state"] == "approved"
            assert got["review_due"] is not None
            activated = await post(
                r, f"/releases/{release['id']}/activate", None, "flow-operator", sub="otto"
            )
            assert activated.status_code == 201, activated.text  # noqa: PLR2004
            body = {"slot": "data_owner", "decision": "reject", "reason": "purpose unclear"}
            late = await post(
                r, f"/releases/{release['id']}/decision", body, "flow-reviewer", sub="dob"
            )
            assert late.status_code == 200, late.text  # noqa: PLR2004
            assert late.json()["blocked_at"] is not None
            assert "workflow:hello" in await r.env.layer.kill_switches()

            # An overdue review blocks the next express release by itself.
            await r.env.layer.set_kill_switch("workflow:hello", False, reason="test", actor="t")
            second = await post(
                r,
                "/releases",
                {"definition": AS_CALLER_CHANGED, "express": True},
                "flow-author",
                sub="anna",
            )
            sid = second.json()["id"]
            await decide(r, sid, "reviewer", "flow-reviewer", sub="rev")
            await r.env.pool.execute(
                "UPDATE flow_api.releases SET review_due = now() - interval '1 second'"
                " WHERE id = $1",
                sid,
            )
            assert await block_overdue(r.api.releases, r.env.layer) == 1
            assert await block_overdue(r.api.releases, r.env.layer) == 0
            blocked = await post(r, f"/releases/{sid}/activate", None, "flow-operator", sub="otto")
            assert blocked.json()["code"] == "FLOW-RELEASE-APPROVAL-REQUIRED"

            # Never for level K; the ceiling of the author covers the class (ADR 0167).
            r.api.build_ceilings = ceilings_from("flow-author=special")
            k = classed(CALLER_SET, "special").replace("{n: 1}", "{n: 3}")
            refused = await post(
                r, "/releases", {"definition": k, "express": True}, "flow-author", sub="anna"
            )
            assert refused.json()["code"] == "FLOW-RELEASE-EXPRESS-NOT-ALLOWED"

    run(body())


def test_stalled_slot_without_deputy_is_escalated_once(dsn: str) -> None:  # noqa: F811
    """ADR 0059: an open slot after the escalation period becomes a due item
    for flow-admin, once, with an entry in the governance chain; a data owner
    with an active deputy for the folder is not escalated."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            release = await submit(r)
            rid = release["id"]
            assert release["escalations"] == []
            # Not yet due.
            assert await r.api.releases.escalate_stalled(3) == 0
            await r.env.pool.execute(
                "UPDATE flow_api.releases SET created_at = now() - interval '10 days'"
                " WHERE id = $1",
                rid,
            )
            # The designated data owner has a deputy for the folder.
            await r.env.pool.execute(
                "INSERT INTO flow_access.delegations (delegator, delegate, folder, environment,"
                " reason, created_by, until) VALUES ('P-dob', 'P-deb', '/', $1, 'leave',"
                " 'adm', now() + interval '5 days') RETURNING id",
                release["environment"],
            )
            # The reviewer and the assigner of the service account (ADR 0152).
            assert await r.api.releases.escalate_stalled(3) == 2  # noqa: PLR2004
            assert await r.api.releases.escalate_stalled(3) == 0
            got = (await r.http.get(PREFIX + f"/releases/{rid}", headers=auth("flow-admin"))).json()
            assert got["escalations"] == ["reviewer", "service_account"]
            due = await r.http.get(
                PREFIX + "/releases", params={"overdue": "true"}, headers=auth("flow-admin")
            )
            assert [x["id"] for x in due.json()["releases"]] == [rid]
            bad = await r.http.get(
                PREFIX + "/releases", params={"overdue": "yes"}, headers=auth("flow-admin")
            )
            assert bad.json()["code"] == "FLOW-API-INVALID-REQUEST"
            chain = [
                json.loads(c["body"])
                for c in await r.env.pool.fetch("SELECT body FROM flow_gov.chain ORDER BY seq")
            ]
            escalated = [c for c in chain if c.get("action") == "release.escalated"]
            assert [c["detail"]["slot"] for c in escalated] == [
                "reviewer",
                "service_account",
            ], chain[-1]

            # Without the deputy the data owner slot is escalated too.
            await r.env.pool.execute(
                "UPDATE flow_access.delegations SET ended_at = now(), ended_by = 'adm'"
            )
            assert await r.api.releases.escalate_stalled(3) == 1
            # Decided or rejected releases leave the list.
            await decide(r, rid, "reviewer", "flow-reviewer", sub="rev")
            await decide(r, rid, "data_owner", "flow-reviewer", sub="dob")
            await decide(r, rid, "service_account", "flow-reviewer", sub="sao")
            due = await r.http.get(
                PREFIX + "/releases", params={"overdue": "true"}, headers=auth("flow-admin")
            )
            assert due.json()["releases"] == []

    run(body())


def test_escalation_period_is_checked() -> None:
    assert escalation_days(None) == 3  # noqa: PLR2004
    assert escalation_days(" 5 ") == 5  # noqa: PLR2004
    for bad in ("0", "31", "x"):
        with pytest.raises(ValueError, match=r"."):
            escalation_days(bad)


# -- compliance guardrails (ADR 0073) ---------------------------------------------------

WORKS_COUNCIL = Codetermination(
    enabled=True,
    allowed=frozenset({"absence_statistics_aggregated"}),
    case_by_case=frozenset({"shift_coverage_aggregated"}),
)


def test_missing_compliance_statements_block_every_way_in(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            bare = classed(HELLO, "employee", compliance="{purpose: Test}")
            refused = await post(r, "/releases", {"definition": bare}, "flow-author", sub="anna")
            assert refused.status_code == 422, refused.text  # noqa: PLR2004
            answer = refused.json()
            assert answer["code"] == "FLOW-REL-COMPLIANCE-INCOMPLETE"
            assert {i["code"] for i in answer["issues"]} == {
                "FLOW-COMPLIANCE-MISSING",
                "FLOW-COMPLIANCE-PURPOSE-CATEGORY",
            }
            # The editor's validation shows the same codes as warnings.
            checked = await post(
                r, "/workflows/validate", {"definition": bare}, "flow-author", sub="anna"
            )
            assert {w["code"] for w in checked.json()["warnings"]} == {
                "FLOW-COMPLIANCE-MISSING",
                "FLOW-COMPLIANCE-PURPOSE-CATEGORY",
            }
            # flow-control checks again on its own.
            with pytest.raises(ApiError) as caught:
                await r.api.control.send(
                    "submit_release",
                    {"definition": bare, "actor": "P-anna", "person": "P-anna"},
                    uuid.uuid4().hex * 2,
                )
            assert caught.value.code == "FLOW-REL-COMPLIANCE-INCOMPLETE"

    run(body())


def test_forbidden_purpose_is_never_released(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            scoring = classed(HELLO, "employee").replace(
                "shift_coverage_aggregated", "employee_scoring"
            )
            refused = await post(r, "/releases", {"definition": scoring}, "flow-author", sub="anna")
            assert refused.json()["code"] == "FLOW-API-DEFINITION-INVALID"
            codes = {i["code"] for i in refused.json()["issues"]}
            assert codes == {"FLOW-COMPLIANCE-PURPOSE-FORBIDDEN"}

    run(body())


def test_works_council_decides_case_by_case_purposes(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            r.api.codetermination = WORKS_COUNCIL
            r.api.control.codetermination = WORKS_COUNCIL  # type: ignore[attr-defined]
            release = await submit(r, classed(HELLO, "employee"))
            assert release["slots"] == [
                "reviewer",
                "data_owner",
                "dpo",
                "works_council",
                "service_account",
            ]
            assert "codetermination:approval" in release["risk_reasons"]
            rid = release["id"]
            for slot, sub in (
                ("reviewer", "rev"),
                ("data_owner", "dob"),
                ("dpo", "dpo"),
                ("service_account", "sao"),
            ):
                done = await decide(r, rid, slot, "flow-reviewer", sub=sub)
                assert done.status_code == 200, done.text  # noqa: PLR2004
            assert done.json()["state"] == "submitted"
            refused = await decide(r, rid, "works_council", "flow-reviewer", sub="wil")
            assert refused.json()["code"] == "FLOW-RELEASE-NOT-DESIGNATED"
            await r.api.access.designate("works_council", "P-wil", "/", actor="t")
            tasks = await r.http.get(PREFIX + "/me/tasks", headers=auth("flow-reviewer", sub="wil"))
            (item,) = [t for t in tasks.json()["tasks"] if t["ref"].get("release_id") == rid]
            assert item["title"]["de"] == "Version von „hello“ freigeben (Betriebsrat)"
            agreed = await decide(r, rid, "works_council", "flow-reviewer", sub="wil")
            assert agreed.json()["state"] == "approved"
            explained = await r.http.get(
                PREFIX + f"/releases/{rid}", headers=auth("flow-reviewer", sub="wil")
            )
            assert explained.json()["explanation"]["de"][-1].endswith(
                "Betriebsrat: Zustimmung nötig."
            )
            feed = await r.http.get(
                PREFIX + "/works-council/feed", headers=auth("flow-reviewer", sub="wil")
            )
            (entry,) = feed.json()["items"]
            assert (entry["status"], entry["category"], entry["purpose_category"]) == (
                "agreed",
                "case_by_case",
                "shift_coverage_aggregated",
            )
            assert entry["summary"]["data_subjects"] == ["employees"]
            outsider = await r.http.get(
                PREFIX + "/works-council/feed", headers=auth("flow-user", sub="otto")
            )
            assert outsider.status_code == 403  # noqa: PLR2004

            activated = await post(
                r, f"/releases/{rid}/activate", None, "flow-operator", sub="otto"
            )
            assert activated.status_code == 201, activated.text  # noqa: PLR2004
            listed = await r.http.get(
                PREFIX + "/exports/records-of-processing", headers=auth("flow-user", sub="dpo")
            )
            assert listed.status_code == 200, listed.text  # noqa: PLR2004
            (record,) = listed.json()["records"]
            assert list(record)[:16] == listed.json()["columns"][:16]
            assert (record["record_id"], record["legal_basis"], record["data_class"]) == (
                "workflow:hello",
                "contract",
                "employee",
            )
            assert record["review"]["slots"][-2:] == ["works_council", "service_account"]
            refused_export = await r.http.get(
                PREFIX + "/exports/records-of-processing", headers=auth("flow-user", sub="otto")
            )
            assert refused_export.status_code == 403  # noqa: PLR2004

    run(body())


def test_allowed_purpose_informs_the_works_council_without_a_slot(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            r.api.codetermination = WORKS_COUNCIL
            r.api.control.codetermination = WORKS_COUNCIL  # type: ignore[attr-defined]
            text = classed(HELLO, "employee").replace(
                "shift_coverage_aggregated", "absence_statistics_aggregated"
            )
            release = await submit(r, text)
            assert release["slots"] == ["reviewer", "data_owner", "dpo", "service_account"]
            assert "codetermination:info" in release["risk_reasons"]

    run(body())
