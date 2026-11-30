"""One deputy record for the suite: 90 days, renewable (SE-28, P-14; ADR 0086).

Needs ``FLOW_TEST_DSN`` (``make test-db``).
"""

from __future__ import annotations

import datetime as dt
import uuid
from typing import Any

from api_support import ApiRig, api_rig, auth
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from engine_support import dsn, run  # noqa: F401 - fixture

from papaia_flow_access.model import FolderRole, SubjectKind
from papaia_flow_services import federation as fed
from papaia_flow_services import governance as gov
from papaia_flow_services.api import PREFIX

PSEUDONYMS = gov.Pseudonyms(b"k" * 32)
SIGNER = fed.Signer(fed.Source("flow", "inst-a"), Ed25519PrivateKey.generate(), PSEUDONYMS)


def _in(days: float) -> str:
    return (dt.datetime.now(dt.UTC) + dt.timedelta(days=days)).isoformat()


async def post(r: ApiRig, path: str, body: Any, *roles: str, sub: str) -> Any:
    return await r.http.post(
        PREFIX + path, json=body, headers=auth(*roles, sub=sub, key=str(uuid.uuid4()))
    )


async def _named(r: ApiRig, sub: str, to: str, *roles: str, **extra: str) -> int:
    body = {"delegate": to, "folder": "/", "until": _in(14), "reason": "holiday", **extra}
    made = await post(r, "/access/delegations", body, *roles, sub=sub)
    assert made.status_code == 201, made.text  # noqa: PLR2004
    return int(made.json()["id"])


def test_delegator_renews_and_the_old_record_ends(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            env = r.api.environment.name
            await r.api.access.bind(SubjectKind.PERSON, "P-yvo", "/", FolderRole.REVIEWER, env, "t")
            first = await _named(r, "yvo", "P-x", "flow-reviewer")
            until = _in(90)
            renewed = await post(
                r,
                f"/access/delegations/{first}/renew",
                {"until": until},
                "flow-reviewer",
                sub="yvo",
            )
            assert renewed.status_code == 201, renewed.text  # noqa: PLR2004
            second = renewed.json()["id"]
            assert renewed.json()["renews"] == first
            old = await r.api.access.delegation(first)
            new = await r.api.access.delegation(second)
            assert old is not None and new is not None
            assert old["ended_by"] == "P-yvo"
            assert (new["delegate"], new["folder"], new["renews"]) == ("P-x", "/", first)
            assert new["until"] == dt.datetime.fromisoformat(until)
            mine = await r.http.get(
                PREFIX + "/access/delegations", headers=auth("flow-user", sub="x")
            )
            assert [d["id"] for d in mine.json()["delegations"]] == [second]
            # The renewed record ends like any other.
            ended = await post(r, f"/access/delegations/{second}/end", None, "flow-user", sub="x")
            assert ended.json()["ended"] is True
            # Chain: named, renewed, ended; each carries the suite deputy record.
            entries, _ = await gov.load(r.env.pool)
            records = [
                d["event"]["deputy"] for d in map(SIGNER.entry, entries) if "deputy" in d["event"]
            ]
            assert [x["state"] for x in records] == ["named", "renewed", "ended"]
            assert {x["scope"] for x in records} == {f"flow:{env}:/"}
            assert records[1]["renews"] == f"flow:inst-a:deputy:{first}"
            assert records[2]["record"] == f"flow:inst-a:deputy:{second}"
            assert {x["deputy"] for x in records} == {PSEUDONYMS.of("P-x")}

    run(body())


def test_renewal_rules(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            env = r.api.environment.name
            await r.api.access.bind(SubjectKind.PERSON, "P-yvo", "/", FolderRole.REVIEWER, env, "t")
            did = await _named(r, "yvo", "P-x", "flow-reviewer")

            async def renew(sub: str, *roles: str, days: float = 30, of: int = did) -> Any:
                return await post(
                    r, f"/access/delegations/{of}/renew", {"until": _in(days)}, *roles, sub=sub
                )

            cases = {
                "too long": await renew("yvo", "flow-reviewer", days=91),
                "by the deputy": await renew("x", "flow-reviewer"),
                "by a stranger": await renew("q", "flow-reviewer"),
            }
            got = {k: (v.json()["code"], v.json().get("detail", "")) for k, v in cases.items()}
            assert got == {
                "too long": ("FLOW-API-DELEGATION-REFUSED", "delegation_too_long"),
                "by the deputy": ("FLOW-API-DELEGATION-REFUSED", "delegation_renewal_by_deputy"),
                "by a stranger": ("FLOW-API-NOT-FOUND", ""),
            }
            ok = await renew("yvo", "flow-reviewer")
            assert ok.status_code == 201, ok.text  # noqa: PLR2004
            # The replaced record is no longer active: a lapse is never bridged.
            again = await renew("yvo", "flow-reviewer")
            assert again.json()["detail"] == "delegation_not_active"
            missing = await renew("yvo", "flow-reviewer", of=999999)
            assert missing.json()["code"] == "FLOW-API-NOT-FOUND"
            # flow-admin renews the deputy of a designated person.
            await r.api.access.designate("data_owner", "P-dana", "/", actor="t")
            by_admin = await _named(r, "adm2", "P-z", "flow-admin", delegator="P-dana")
            renewed = await renew("adm2", "flow-admin", of=by_admin)
            assert renewed.status_code == 201, renewed.text  # noqa: PLR2004
            chain = await r.env.pool.fetch(
                "SELECT body::jsonb->'detail' AS d FROM flow_gov.chain"
                " WHERE body::jsonb->>'action' = 'delegation.renewed'"
            )
            assert [c["d"]["by_admin"] for c in chain] == [False, True]

    run(body())
