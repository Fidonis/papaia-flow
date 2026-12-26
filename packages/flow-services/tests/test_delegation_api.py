"""Delegation and hand-over over the API (SE-28, SE-08, G4-14; T-20; ADR 0058).

Needs ``FLOW_TEST_DSN`` (``make test-db``).
"""

from __future__ import annotations

import datetime as dt
import time
import uuid
from typing import Any

from api_support import ApiRig, api_rig, auth, reset_broker
from engine_support import dsn, run  # noqa: F401 - fixture
from test_broker import CALLER_API
from test_oidc import token
from test_releases import CALLER_SET

from papaia_flow_access.model import FolderRole, SubjectKind
from papaia_flow_release.environment import ConnectionBinding, Environment
from papaia_flow_services import approval_rules
from papaia_flow_services.api import PREFIX
from papaia_flow_services.problems import ApiError

SOON = (dt.datetime.now(dt.UTC) + dt.timedelta(days=14)).isoformat()


async def post(r: ApiRig, path: str, body: Any, *roles: str, sub: str, **kw: Any) -> Any:
    return await r.http.post(
        PREFIX + path, json=body, headers=auth(*roles, sub=sub, key=str(uuid.uuid4()), **kw)
    )


async def delegate(
    r: ApiRig, *roles: str, sub: str, to: str, folder: str = "/", **extra: Any
) -> Any:
    body = {"delegate": to, "folder": folder, "until": SOON, "reason": "holiday", **extra}
    return await post(r, "/access/delegations", body, *roles, sub=sub)


def test_deputy_decides_for_the_data_owner(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            access = r.api.access
            await access.designate("data_owner", "P-dora", "/", actor="t")
            await access.bind(
                SubjectKind.PERSON, "P-dora", "/", FolderRole.REVIEWER, r.api.environment.name, "t"
            )
            made = await delegate(r, "flow-reviewer", sub="dora", to="P-xaver")
            assert made.status_code == 201, made.text  # noqa: PLR2004
            submitted = await post(
                r, "/releases", {"definition": _hello()}, "flow-author", sub="anna"
            )
            rid = submitted.json()["id"]
            ok = await post(
                r, f"/releases/{rid}/decision", {"slot": "reviewer", "decision": "approve"},
                "flow-reviewer", sub="rev",
            )  # fmt: skip
            assert ok.json()["state"] == "submitted", ok.text
            assigned = await post(
                r, f"/releases/{rid}/decision",
                {"slot": "service_account", "decision": "approve"}, "flow-reviewer", sub="sao",
            )  # fmt: skip
            assert assigned.json()["state"] == "submitted", assigned.text
            as_deputy = {"slot": "data_owner", "decision": "approve", "on_behalf_of": "P-dora"}
            # Nobody else acts for dora: no delegation, no chain (T-20).
            stranger = await post(
                r, f"/releases/{rid}/decision", as_deputy, "flow-reviewer", sub="zoe", groups=()
            )
            assert stranger.json()["code"] == "FLOW-ACCESS-NO-DELEGATION"
            # The deputy needs the reviewer capability of their own.
            weak = await post(
                r, f"/releases/{rid}/decision", as_deputy, "flow-user", sub="xaver", groups=()
            )
            assert weak.json()["code"] == "FLOW-ACCESS-NO-ROLE"
            done = await post(
                r, f"/releases/{rid}/decision", as_deputy, "flow-reviewer", sub="xaver", groups=()
            )
            assert done.json()["state"] == "approved", done.text
            evidence = await r.api.releases.evidence(release_id=rid)
            owner = next(e for e in evidence if e["slot"] == "data_owner")
            assert (owner["person"], owner["deputy"]) == ("P-dora", "P-xaver")
            chain = await r.env.pool.fetch(
                "SELECT body::jsonb->'detail' AS d FROM flow_gov.chain"
                " WHERE body::jsonb->>'action' = 'release.decided'"
            )
            assert any(c["d"].get("deputy_for") == "P-dora" for c in chain)

    run(body())


def _hello() -> str:
    from api_support import HELLO  # noqa: PLC0415 - shared fixture text

    return HELLO


def test_deputy_decides_for_a_person_the_approval_rules_name(dsn: str) -> None:  # noqa: F811
    """ADR 0218: an entry names a person; their deputy decides it for them,
    with the groups of the named person and no role of their own."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            rules = {"alternatives": [{"kind": "person", "id": "P-nora"}]}
            async with r.env.pool.acquire() as con, con.transaction():
                await approval_rules.store(
                    con, {"tiers": {"T": {"mode": "before_use", "entries": [rules]}}}, actor="P-adm"
                )
            # Without a binding of their own a named person has nothing to
            # hand on: a second name in the entry is their deputy then.
            bare = await delegate(r, "flow-user", sub="nora", to="P-xaver")
            assert bare.json()["code"] == "FLOW-API-DELEGATION-REFUSED", bare.text
            for person in ("P-nora", "P-otto"):
                await r.api.access.bind(
                    SubjectKind.PERSON, person, "/", FolderRole.REVIEWER,
                    r.api.environment.name, "t",
                )  # fmt: skip
            made = await delegate(r, "flow-user", sub="nora", to="P-xaver")
            assert made.status_code == 201, made.text  # noqa: PLR2004
            submitted = await post(
                r, "/releases", {"definition": CALLER_SET}, "flow-author", sub="anna"
            )
            assert submitted.json()["slots"] == ["entry:1"], submitted.text
            rid = submitted.json()["id"]
            as_deputy = {"slot": "entry:1", "decision": "approve", "on_behalf_of": "P-nora"}
            stranger = await post(
                r, f"/releases/{rid}/decision", as_deputy, "flow-user", sub="zoe", groups=()
            )
            assert stranger.json()["code"] == "FLOW-ACCESS-NO-DELEGATION"
            # A deputy of somebody the entry does not name decides nothing.
            other = await delegate(r, "flow-user", sub="otto", to="P-xaver")
            assert other.status_code == 201, other.text  # noqa: PLR2004
            unnamed = await post(
                r, f"/releases/{rid}/decision", {**as_deputy, "on_behalf_of": "P-otto"},
                "flow-reviewer", sub="xaver", groups=(),
            )  # fmt: skip
            assert unnamed.status_code >= 400, unnamed.text  # noqa: PLR2004
            done = await post(
                r, f"/releases/{rid}/decision", as_deputy, "flow-reviewer", sub="xaver", groups=()
            )
            assert done.status_code == 200, done.text  # noqa: PLR2004
            assert done.json()["state"] == "approved", done.text
            evidence = await r.api.releases.evidence(release_id=rid)
            entry = next(e for e in evidence if e["slot"] == "entry:1")
            assert (entry["person"], entry["deputy"]) == ("P-nora", "P-xaver")

    run(body())


def test_deputy_who_is_an_author_cannot_decide(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            access = r.api.access
            await access.designate("data_owner", "P-dora", "/", actor="t")
            await access.bind(
                SubjectKind.PERSON, "P-dora", "/", FolderRole.REVIEWER, r.api.environment.name, "t"
            )
            await delegate(r, "flow-reviewer", sub="dora", to="P-anna")
            submitted = await post(
                r, "/releases", {"definition": _hello()}, "flow-author", sub="anna"
            )
            body = {"slot": "data_owner", "decision": "approve", "on_behalf_of": "P-dora"}
            refused = await post(
                r, f"/releases/{submitted.json()['id']}/decision", body,
                "flow-reviewer", sub="anna", groups=(),
            )  # fmt: skip
            assert refused.json()["code"] == "FLOW-ACCESS-OWN-WORK"

    run(body())


def test_delegation_rules(dsn: str) -> None:  # noqa: F811
    async def body() -> None:  # T-20
        async with api_rig(dsn) as r:
            access = r.api.access
            await access.bind(
                SubjectKind.PERSON, "P-yvo", "/", FolderRole.REVIEWER, r.api.environment.name, "t"
            )
            await access.designate("data_owner", "P-dana", "/", actor="t")
            far = (dt.datetime.now(dt.UTC) + dt.timedelta(days=91)).isoformat()
            cases = {
                "beyond own rights": await delegate(r, "flow-reviewer", sub="bert", to="P-x"),
                "self": await delegate(r, "flow-reviewer", sub="yvo", to="P-yvo"),
                "too long": await delegate(r, "flow-reviewer", sub="yvo", to="P-x", until=far),
                "admin as deputy": await delegate(
                    r, "flow-admin", sub="adm2", to="P-adm2", delegator="P-dana"
                ),
                "admin for undesignated": await delegate(
                    r, "flow-admin", sub="adm2", to="P-x", delegator="P-yvo"
                ),
                "not admin for others": await delegate(
                    r, "flow-reviewer", sub="yvo", to="P-x", delegator="P-dana"
                ),
            }
            got = {k: (v.json()["code"], v.json().get("detail", "")) for k, v in cases.items()}
            assert got == {
                "beyond own rights": (
                    "FLOW-API-DELEGATION-REFUSED", "delegation_beyond_own_rights"
                ),
                "self": ("FLOW-API-DELEGATION-REFUSED", "delegation_self"),
                "too long": ("FLOW-API-DELEGATION-REFUSED", "delegation_too_long"),
                "admin as deputy": ("FLOW-API-DELEGATION-REFUSED", "delegation_admin_self"),
                "admin for undesignated": (
                    "FLOW-API-DELEGATION-REFUSED", "delegation_beyond_own_rights"
                ),
                "not admin for others": ("FLOW-ACCESS-NO-ROLE", ""),
            }  # fmt: skip
            ok = await delegate(r, "flow-reviewer", sub="yvo", to="P-x")
            assert ok.status_code == 201, ok.text  # noqa: PLR2004
            second = await delegate(r, "flow-reviewer", sub="yvo", to="P-z")
            assert second.json()["detail"] == "delegation_exists"  # exactly one deputy
            by_admin = await delegate(r, "flow-admin", sub="adm2", to="P-x", delegator="P-dana")
            assert by_admin.status_code == 201, by_admin.text  # noqa: PLR2004
            mine = await r.http.get(
                PREFIX + "/access/delegations", headers=auth("flow-user", sub="x")
            )
            assert {d["delegator"] for d in mine.json()["delegations"]} == {"P-yvo", "P-dana"}
            # A stranger cannot end it; the deputy can.
            did = ok.json()["id"]
            stranger = await post(r, f"/access/delegations/{did}/end", None, "flow-user", sub="q")
            assert stranger.json()["code"] == "FLOW-API-NOT-FOUND"
            ended = await post(r, f"/access/delegations/{did}/end", None, "flow-user", sub="x")
            assert ended.json()["ended"] is True

    run(body())


def _person_token(sub: str) -> str:
    return token(
        sub=sub,
        exp=int(time.time()) + 300,
        person_id=f"P-{sub}",
        realm_access={"roles": ["flow-user"]},
    )


def test_hand_over_of_a_waiting_caller_run(dsn: str) -> None:  # noqa: F811
    """G4-14: the holder, their deputy or flow-admin hands a run in
    needs_reauth to another person, who continues with their own token."""

    async def body() -> None:
        files = {"dev-files": ConnectionBinding("dev-files", "files@1", "provider-files")}
        async with api_rig(dsn, Environment("dev", connections=files), shipped=("files",)) as r:
            await reset_broker(dsn)
            await r.apply(CALLER_API)
            started = await post(r, "/runs", {"workflow": "hello-caller"}, "flow-user", sub="u-1")
            run_id = started.json()["run_id"]
            await r.env.layer.claim("w1", 1)
            await r.env.layer.token_expired(run_id, keep_lease=False)
            colleague = ("flow-user", "flow-author")
            path = f"/runs/{run_id}/hand-over"
            stranger = await post(r, path, {"to": "P-u-9", "reason": "x"}, *colleague, sub="u-9")
            assert stranger.json()["code"] == "FLOW-ACCESS-NO-ROLE"
            to_self = await post(r, path, {"to": "P-u-1", "reason": "x"}, "flow-user", sub="u-1")
            assert to_self.json()["detail"] == "handover_invalid"
            handed = await post(
                r, path, {"to": "P-u-3", "reason": "holiday"}, "flow-user", sub="u-1"
            )
            assert handed.json() == {"run_id": run_id, "holder": "P-u-3"}, handed.text
            # The starter no longer continues it, neither at flow-api nor at flow-control.
            starter = await post(r, f"/runs/{run_id}/reauth", None, "flow-user", sub="u-1")
            assert starter.json()["code"] == "FLOW-IDENTITY-SUBJECT-REFUSED"
            try:
                await r.api.control.send(
                    "reauth",
                    {"run_id": run_id, "person": "P-u-1", "subject_token": _person_token("u-1")},
                    "b" * 64,
                )
            except ApiError as exc:
                assert exc.code == "FLOW-IDENTITY-SUBJECT-REFUSED"
            else:  # pragma: no cover - must not happen
                raise AssertionError("flow-control accepted the former holder")
            # flow-admin of the folder hands it on; a deputy of the holder takes it over.
            admin = await post(
                r, path, {"to": "P-u-4", "reason": "absent"}, "flow-admin", sub="adm2"
            )
            assert admin.json()["holder"] == "P-u-4", admin.text
            await r.api.access.bind(SubjectKind.PERSON, "P-u-4", "/", FolderRole.RUNNER, "dev", "t")
            made = await post(
                r, "/access/delegations",
                {"delegate": "P-u-5", "folder": "/", "until": SOON, "reason": "leave"},
                "flow-user", sub="u-4",
            )  # fmt: skip
            assert made.status_code == 201, made.text  # noqa: PLR2004
            other = await post(r, path, {"to": "P-u-6", "reason": "x"}, *colleague, sub="u-5")
            assert other.json()["code"] == "FLOW-ACCESS-NO-ROLE"  # a deputy takes it themselves
            taken = await post(r, path, {"to": "P-u-5", "reason": "leave"}, *colleague, sub="u-5")
            assert taken.json()["holder"] == "P-u-5", taken.text
            row = await r.env.pool.fetchrow(
                "SELECT deputy_for, handed_by FROM flow_access.run_handovers"
                " WHERE run_id = $1 ORDER BY id DESC LIMIT 1",
                run_id,
            )
            assert (row["deputy_for"], row["handed_by"]) == ("P-u-4", "P-u-5")
            # The new holder continues with their own sign-in and rights.
            again = await post(r, f"/runs/{run_id}/reauth", None, *colleague, sub="u-5")
            assert again.status_code == 200, again.text  # noqa: PLR2004
            late = await post(r, path, {"to": "P-u-1", "reason": "x"}, *colleague, sub="u-5")
            assert late.json()["detail"] == "not_waiting"
            chain = await r.env.pool.fetchval(
                "SELECT count(*) FROM flow_gov.chain"
                " WHERE body::jsonb->>'action' = 'run.handed_over'"
            )
            assert chain == 3  # noqa: PLR2004

    run(body())
