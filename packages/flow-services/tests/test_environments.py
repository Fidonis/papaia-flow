"""Environments, promotion and rollback (M2 WP7, ADR 0049).

AR-36: an installation serves one environment; a run in `test` can use
neither connection, state nor service identity of `prod`. AR-37: promotion
moves the definition digest, the lock file is made anew in the target, and
the way to `prod` is a submission approved there. AR-38: rollback to an
earlier deployment digest only after a check against the current policy; a
valid rollback is in the governance chain.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import asyncpg
import pytest
from api_support import HELLO, ApiRig, api_rig, auth
from cryptography.hazmat.primitives.asymmetric import ec
from engine_support import dsn, run  # noqa: F401 - fixture

from papaia_flow_access.model import FolderRole, SubjectKind
from papaia_flow_contract.context import (
    AssertionRefusedError,
    ContextAssertions,
    ContextVerifier,
    jwks_keys,
)
from papaia_flow_release.environment import ConnectionBinding, Environment
from papaia_flow_services.api import PREFIX
from papaia_flow_services.api_store import (
    InstallationError,
    check_installation,
    claim_installation,
)

A5 = (Path(__file__).resolve().parents[3] / "deploy/reference/a5-continuous.yaml").read_text(
    encoding="utf-8"
)
A5_LONGER = A5.replace("timeout: 10m", "timeout: 20m")  # a behaviour change
FILES = {"dev-files": ConnectionBinding("dev-files", "files@1", "provider-files")}


def environment(name: str, connections: bool = True) -> Environment:
    return Environment(name, connections=dict(FILES) if connections else {})


async def post(r: ApiRig, path: str, body: Any, *roles: str, sub: str, **kw: Any) -> Any:
    return await r.http.post(
        PREFIX + path, json=body, headers=auth(*roles, sub=sub, key=str(uuid.uuid4()), **kw)
    )


async def get(r: ApiRig, path: str, *roles: str, sub: str, **kw: Any) -> Any:
    return await r.http.get(PREFIX + path, headers=auth(*roles, sub=sub, **kw))


async def chain_entries(r: ApiRig, action: str) -> list[dict[str, Any]]:
    bodies = await r.env.pool.fetch("SELECT body FROM flow_gov.chain ORDER BY seq")
    entries = [json.loads(b["body"]) for b in bodies]
    return [e for e in entries if e.get("action") == action]


def _other_database(url: str, name: str) -> str:
    parts = urlsplit(url)
    return urlunsplit(parts._replace(path=f"/{name}"))


@asynccontextmanager
async def second_database(url: str) -> AsyncIterator[str]:
    """A second, empty database on the same server: a second installation."""
    name = "flow_test_prod"
    con = await asyncpg.connect(url)
    try:
        await con.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
        await con.execute(f"CREATE DATABASE {name}")
    finally:
        await con.close()
    try:
        yield _other_database(url, name)
    finally:
        con = await asyncpg.connect(url)
        try:
            await con.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
        finally:
            await con.close()


# -- AR-36 ------------------------------------------------------------------------------


def test_installation_serves_one_environment(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r, r.env.pool.acquire() as con:
            with pytest.raises(InstallationError, match="no environment yet"):
                await check_installation(con, "prod")
            await claim_installation(con, "prod")
            await claim_installation(con, "prod")  # the next start of prod
            await check_installation(con, "prod")
            for other in ("test", "dev"):
                with pytest.raises(InstallationError, match="AR-36"):
                    await claim_installation(con, other)
                with pytest.raises(InstallationError, match="AR-36"):
                    await check_installation(con, other)
            assert await con.fetchval("SELECT count(*) FROM flow_api.installation") == 1

    run(body())


def test_a_run_in_test_uses_nothing_of_prod(dsn: str) -> None:  # noqa: F811
    async def body() -> None:  # AR-36 acceptance
        async with second_database(dsn) as prod_dsn:
            async with api_rig(prod_dsn, environment("prod"), shipped=("files",)) as prod:
                async with prod.env.pool.acquire() as con:
                    await claim_installation(con, "prod")
                await prod.apply(A5)
                prod_active = await prod.api.deployments.active("a5-continuous")
                assert prod_active is not None
                await prod.apply()
                prod_run = await prod.start()
                assert [x.run_id for x in await prod.env.layer.runs()] == [prod_run]
                prod_key = prod_active["deployment_digest"]
            # test: its own database, its own environment without the connection.
            async with api_rig(
                dsn, environment("test", connections=False), shipped=("files",)
            ) as t:
                async with t.env.pool.acquire() as con:
                    await claim_installation(con, "test")
                # Connection: the binding of prod does not exist in test.
                planned = await post(
                    t, "/workflows/plan", {"definition": A5}, "flow-author", sub="anna"
                )
                assert planned.json()["ok"] is False
                assert any("dev-files" in str(i) for i in planned.json()["issues"])
                # State and runs: nothing of prod is in the database of test.
                assert await t.api.deployments.active("a5-continuous") is None
                assert await t.env.layer.runs() == []
                assert await t.api.deployments.active("hello") is None
                # The database of prod refuses to serve as test.
                pool = await asyncpg.connect(prod_dsn)
                try:
                    with pytest.raises(InstallationError, match="AR-36"):
                        await check_installation(pool, "test")
                finally:
                    await pool.close()
            # Service identity: each installation signs with its own key; an
            # assertion of test is not valid for a provider of prod (ADR 0056).
            test_signer = ContextAssertions(
                ec.generate_private_key(ec.SECP256R1()), "k", "urn:flow", "test"
            )
            prod_signer = ContextAssertions(
                ec.generate_private_key(ec.SECP256R1()), "k", "urn:flow", "prod"
            )
            assertion = test_signer.issue(
                audience="files",
                subject="s",
                workflow="w",
                digest="d",
                scope="tool:files/x:read",
                bearer="b",
            )
            prod_verifier = ContextVerifier("urn:flow", "files", jwks_keys(prod_signer.jwks()))
            with pytest.raises(AssertionRefusedError, match="signature"):
                prod_verifier.verify(assertion, "b")
            assert prod_key.startswith("sha256:")

    run(body())


# -- AR-38 rollback ---------------------------------------------------------------------


async def _two_versions(r: ApiRig) -> tuple[dict[str, Any], dict[str, Any]]:
    await r.apply(A5)
    first = await r.api.deployments.active("a5-continuous")
    await r.apply(A5_LONGER)
    second = await r.api.deployments.active("a5-continuous")
    assert first is not None
    assert second is not None
    assert first["deployment_digest"] != second["deployment_digest"]
    return first, second


def test_rollback_to_an_earlier_digest_is_checked_and_audited(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn, environment("dev"), shipped=("files",)) as r:
            first, second = await _two_versions(r)
            path = "/workflows/a5-continuous/rollback"
            target = {"deployment_digest": first["deployment_digest"]}
            author = await post(r, path, target, "flow-author", sub="anna")
            assert author.json()["code"] == "FLOW-ACCESS-STAGE-G-ONLY"
            done = await post(r, path, target, "flow-operator", sub="otto")
            assert done.status_code == 201, done.text  # noqa: PLR2004
            active = await r.api.deployments.active("a5-continuous")
            assert active is not None
            assert active["deployment_digest"] == first["deployment_digest"]
            releases = {x["deployment_digest"]: x for x in await r.api.releases.listing(None)}
            assert releases[first["deployment_digest"]]["state"] == "active"
            assert releases[second["deployment_digest"]]["state"] == "superseded"
            chain = await chain_entries(r, "release.rolled_back")
            assert len(chain) == 1
            assert chain[0]["detail"]["digest"] == first["deployment_digest"]
            assert chain[0]["actor"]
            # Rolling back to what is active, or to an unknown digest.
            again = await post(r, path, target, "flow-operator", sub="otto")
            assert again.json()["code"] == "FLOW-API-CONFLICT"
            unknown = await post(
                r, path, {"deployment_digest": "sha256:" + "0" * 64}, "flow-operator", sub="otto"
            )
            assert unknown.json()["code"] == "FLOW-API-NOT-FOUND"

    run(body())


def test_retire_stops_triggers_and_rollback_brings_the_workflow_back(
    dsn: str,  # noqa: F811
) -> None:
    async def body() -> None:
        async with api_rig(dsn, environment("dev"), shipped=("files",)) as r:
            await r.apply(A5)
            first = await r.api.deployments.active("a5-continuous")
            assert first is not None
            path = "/workflows/a5-continuous/retire"
            author = await post(r, path, {"reason": "end"}, "flow-author", sub="anna")
            assert author.json()["code"] == "FLOW-ACCESS-STAGE-G-ONLY"
            empty = await post(r, path, {"reason": " "}, "flow-operator", sub="otto")
            assert empty.json()["code"] == "FLOW-API-INVALID-REQUEST"
            done = await post(r, path, {"reason": "test ended"}, "flow-operator", sub="otto")
            assert done.status_code == 200, done.text  # noqa: PLR2004
            assert done.json()["state"] == "retired"
            assert done.json()["subscriptions"]["deactivated"] == ["a5-continuous.new-file"]
            assert await r.api.deployments.active("a5-continuous") is None
            active_subs = await r.env.pool.fetchval(
                "SELECT count(*) FROM flow_providers.subscriptions"
                " WHERE workflow = 'a5-continuous' AND active"
            )
            assert active_subs == 0
            states = {x["state"] for x in await r.api.releases.listing("a5-continuous")}
            assert "active" not in states
            chain = await chain_entries(r, "workflow.retired")
            assert [e["detail"]["reason"] for e in chain] == ["test ended"]
            again = await post(r, path, {"reason": "again"}, "flow-operator", sub="otto")
            assert again.json()["code"] == "FLOW-API-NOT-FOUND"
            # A rollback to the retired digest is the way back (AR-38 checks apply).
            back = await post(
                r,
                "/workflows/a5-continuous/rollback",
                {"deployment_digest": first["deployment_digest"]},
                "flow-operator",
                sub="otto",
            )
            assert back.status_code == 201, back.text  # noqa: PLR2004
            assert back.json()["subscriptions"]["active"] == ["a5-continuous.new-file"]

    run(body())


@pytest.mark.parametrize(
    "block",
    ["capability:tool:files/move_file:write", "provider:files", "suspended"],
    ids=["capability", "provider-switch", "provider-suspended"],
)
def test_rollback_to_a_blocked_capability_is_refused(dsn: str, block: str) -> None:  # noqa: F811
    async def body() -> None:  # AR-38 acceptance
        async with api_rig(dsn, environment("dev"), shipped=("files",)) as r:
            first, second = await _two_versions(r)
            if block == "suspended":
                await r.env.pool.execute(
                    "UPDATE flow_providers.providers SET state = 'suspended' WHERE name = 'files'"
                )
            else:
                await r.env.layer.set_kill_switch(block, True, reason="t", actor="t")
            refused = await post(
                r,
                "/workflows/a5-continuous/rollback",
                {"deployment_digest": first["deployment_digest"]},
                "flow-operator",
                sub="otto",
            )
            assert refused.json()["code"] == "FLOW-ROLLBACK-BLOCKED", refused.text
            active = await r.api.deployments.active("a5-continuous")
            assert active is not None
            assert active["deployment_digest"] == second["deployment_digest"]

    run(body())


def test_rollback_after_a_policy_change_needs_a_new_submission(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn, environment("dev"), shipped=("files",)) as r:
            first, _ = await _two_versions(r)
            # The lock file of the old definition is different today (another
            # contract of the connection), so its approval no longer covers it.
            changed = Environment(
                "dev", connections={"dev-files": ConnectionBinding("dev-files", "files@2", "x")}
            )
            # The installation file changes; approved connections are added per request.
            r.api.base_environment = changed
            r.api.control.base_environment = changed  # type: ignore[attr-defined]
            refused = await post(
                r,
                "/workflows/a5-continuous/rollback",
                {"deployment_digest": first["deployment_digest"]},
                "flow-operator",
                sub="otto",
            )
            assert refused.json()["code"] == "FLOW-ROLLBACK-POLICY-CHANGED", refused.text

    run(body())


# -- AR-37 promotion ----------------------------------------------------------------------


def bundle(text: str, source: str = "test", **over: Any) -> dict[str, Any]:
    from papaia_flow_definition.validator import validate_text  # noqa: PLC0415

    out = {
        "kind": "FlowBundle",
        "workflow": "a5-continuous",
        "environment": source,
        "definition": text,
        "definition_digest": validate_text(text).definition_digest,
        "deployment_digest": "sha256:" + hashlib.sha256(b"source").hexdigest(),
        "authors": ["P-anna"],
    }
    out.update(over)
    return out


def test_export_names_digest_definition_and_authors(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn, environment("test"), shipped=("files",)) as r:
            await r.apply(A5)
            active = await r.api.deployments.active("a5-continuous")
            assert active is not None
            got = await get(r, "/workflows/a5-continuous/export", "flow-operator", sub="otto")
            assert got.status_code == 200, got.text  # noqa: PLR2004
            out = got.json()
            assert out["kind"] == "FlowBundle"
            assert out["environment"] == "test"
            assert out["definition"] == A5
            assert out["definition_digest"] == active["definition_digest"]
            assert out["deployment_digest"] == active["deployment_digest"]
            assert "P-adm" in out["authors"]
            hidden = await get(
                r, "/workflows/a5-continuous/export", "flow-user", sub="x", groups=()
            )
            assert hidden.json()["code"] == "FLOW-API-NOT-FOUND"

    run(body())


def test_promotion_to_prod_is_a_submission_approved_there(dsn: str) -> None:  # noqa: F811
    async def body() -> None:  # AR-37, T-09, T-25
        async with api_rig(dsn, environment("prod"), shipped=("files",)) as r:
            # The CI identity and an author cannot promote; an operator can.
            deployer = await post(
                r, "/promotions", bundle(A5), "flow-deployer", sub="ci", person=""
            )
            assert deployer.json()["code"] == "FLOW-ACCESS-NO-ROLE"
            author = await post(r, "/promotions", bundle(A5), "flow-author", sub="anna")
            assert author.json()["code"] == "FLOW-ACCESS-NO-ROLE"
            # A5 writes: the promotion names its deputy here (GV-18, ADR 0167).
            deputy = await r.deputy()
            promoted = await post(
                r, "/promotions", bundle(A5, deputy=deputy), "flow-operator", sub="otto"
            )
            assert promoted.status_code == 201, promoted.text  # noqa: PLR2004
            release = promoted.json()
            assert release["state"] == "submitted"
            assert release["environment"] == "prod"
            assert release["promoted_from"]["environment"] == "test"
            # The lock file is made anew in prod: another deployment digest.
            assert release["deployment_digest"] != bundle(A5)["deployment_digest"]
            assert release["definition_digest"] == bundle(A5)["definition_digest"]
            # Authors of the source and the promoter never approve (SE-12).
            assert {"P-anna", "P-otto"} <= set(release["authors"])
            nothing_active = await r.api.deployments.active("a5-continuous")
            assert nothing_active is None
            own = await post(
                r,
                f"/releases/{release['id']}/decision",
                {"slot": "reviewer", "decision": "approve"},
                "flow-reviewer",
                sub="anna",
            )
            assert own.json()["code"] == "FLOW-REVIEW-SELF"
            for slot, sub in (
                ("reviewer", "rev"),
                ("data_owner", "dob"),
                ("service_account", "sao"),
            ):
                decided = await post(
                    r,
                    f"/releases/{release['id']}/decision",
                    {"slot": slot, "decision": "approve"},
                    "flow-reviewer",
                    sub=sub,
                )
                assert decided.status_code == 200, decided.text  # noqa: PLR2004
            activated = await post(
                r, f"/releases/{release['id']}/activate", None, "flow-operator", sub="otto"
            )
            assert activated.status_code == 201, activated.text  # noqa: PLR2004
            promoted_entries = await chain_entries(r, "release.promoted")
            assert [e["detail"]["from_environment"] for e in promoted_entries] == ["test"]

    run(body())


def test_a_service_account_slot_no_one_can_fill_is_named_on_the_review(
    dsn: str,  # noqa: F811
) -> None:
    """Round 2, no. 11: the only person with ``assign`` for the account
    decided the reviewer slot; the slot ``service_account`` can no longer be
    filled, and the review says so instead of waiting without end."""

    async def body() -> None:
        async with api_rig(dsn, environment("prod"), shipped=("files",)) as r:
            deputy = await r.deputy()
            promoted = await post(
                r, "/promotions", bundle(A5, deputy=deputy), "flow-operator", sub="otto"
            )
            assert promoted.status_code == 201, promoted.text  # noqa: PLR2004
            release = promoted.json()
            path = f"/releases/{release['id']}"
            fresh = await get(r, path, "flow-reviewer", sub="rev")
            assert fresh.json()["review"]["unfillable"] is None, fresh.text
            decided = await post(
                r,
                f"{path}/decision",
                {"slot": "reviewer", "decision": "approve"},
                "flow-reviewer",
                sub="sao",
            )
            assert decided.status_code == 200, decided.text  # noqa: PLR2004
            stuck = await get(r, path, "flow-reviewer", sub="rev")
            unfillable = stuck.json()["review"]["unfillable"]
            assert unfillable is not None, stuck.text
            assert unfillable["slot"] == "service_account"
            assert unfillable["account"].startswith("svc-flow-")

    run(body())


def test_promotion_checks_and_stores_the_deputy_it_names(dsn: str) -> None:  # noqa: F811
    """GV-18 (ADR 0167): prod has no version of the workflow yet, so the
    deputy comes with the promotion; the owner's own person or a person who
    is not active is refused, a valid one is stored and enters the chain."""

    async def body() -> None:
        async with api_rig(dsn, environment("prod"), shipped=("files",)) as r:
            for deputy, reason in (("P-otto", "deputy_is_owner"), ("P-nobody", "deputy_inactive")):
                refused = await post(
                    r, "/promotions", bundle(A5, deputy=deputy), "flow-operator", sub="otto"
                )
                assert refused.status_code == 422, refused.text  # noqa: PLR2004
                assert refused.json()["code"] == "FLOW-DEPUTY-REQUIRED"
                assert refused.json()["reason"] == reason
            assert await r.env.val("SELECT count(*) FROM flow_api.releases") == 0
            deputy = await r.deputy()
            promoted = await post(
                r, "/promotions", bundle(A5, deputy=deputy), "flow-operator", sub="otto"
            )
            assert promoted.status_code == 201, promoted.text  # noqa: PLR2004
            stored = "SELECT deputy FROM flow_api.workflow_deputies WHERE workflow = $1"
            assert await r.env.val(stored, "a5-continuous") == deputy
            entries = await chain_entries(r, "workflow.deputy_set")
            assert [e["detail"]["via"] for e in entries] == ["promotion"]

    run(body())


LEVEL_G = (
    HELLO.replace("folder: demo", "folder: mine")
    .replace("{mode: service, identity: svc-flow-demo}", "{mode: caller}")
    .replace("type: wait@1\n      duration: 1h", "type: set@1\n      values: {n: 1}")
)


def test_promotion_needs_a_confirmation_even_at_level_g(dsn: str) -> None:  # noqa: F811
    async def body() -> None:  # AR-37: every way to prod is a submission
        async with api_rig(dsn, environment("prod")) as r:
            await r.api.access.create_folder("/mine", actor="t")
            await r.api.access.bind(
                SubjectKind.PERSON, "P-anna", "/mine", FolderRole.OWNER, "prod", "t"
            )
            promoted = await post(
                r, "/promotions", bundle(LEVEL_G, workflow="hello"), "flow-operator", sub="otto"
            )
            assert promoted.status_code == 201, promoted.text  # noqa: PLR2004
            release = promoted.json()
            assert release["risk_level"] == "G"
            assert release["state"] == "submitted"
            assert release["slots"] == ["confirm"]
            path = f"/releases/{release['id']}/confirm"
            # Not through the decision of a release slot, and not by an author.
            wrong = await post(
                r,
                f"/releases/{release['id']}/decision",
                {"slot": "confirm", "decision": "approve"},
                "flow-reviewer",
                sub="rev",
            )
            assert wrong.json()["code"] == "FLOW-API-INVALID-REQUEST"
            own = await post(r, path, {"decision": "approve"}, "flow-reviewer", sub="anna")
            assert own.json()["code"] == "FLOW-ACCESS-OWN-WORK"
            operator = await post(r, path, {"decision": "approve"}, "flow-operator", sub="ole")
            assert operator.json()["code"] == "FLOW-ACCESS-NO-ROLE"
            # The administrator may confirm a promotion (3.3).
            confirmed = await post(r, path, {"decision": "approve"}, "flow-admin", sub="adm")
            assert confirmed.status_code == 200, confirmed.text  # noqa: PLR2004
            assert confirmed.json()["state"] == "approved"
            # A release that is not a promotion has nothing to confirm.
            other = await r.approve(HELLO)
            assert other is not None
            none = await post(
                r,
                f"/releases/{other['id']}/confirm",
                {"decision": "approve"},
                "flow-admin",
                sub="adm2",
            )
            assert none.json()["code"] == "FLOW-API-CONFLICT"

    run(body())


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"definition_digest": "sha256:" + "1" * 64}, "FLOW-PROMOTION-DIGEST-MISMATCH"),
        ({"environment": "prod"}, "FLOW-PROMOTION-SAME-ENVIRONMENT"),
        ({"environment": "staging"}, "FLOW-API-INVALID-REQUEST"),
        ({"kind": "Other"}, "FLOW-API-INVALID-REQUEST"),
    ],
    ids=["digest", "same-environment", "unknown-environment", "kind"],
)
def test_a_bundle_that_does_not_hold_is_refused(
    dsn: str,  # noqa: F811
    change: dict[str, Any],
    code: str,
) -> None:
    async def body() -> None:
        async with api_rig(dsn, environment("prod"), shipped=("files",)) as r:
            refused = await post(
                r, "/promotions", bundle(A5, **change), "flow-operator", sub="otto"
            )
            assert refused.json()["code"] == code, refused.text
            assert await r.api.releases.listing(None) == []

    run(body())
