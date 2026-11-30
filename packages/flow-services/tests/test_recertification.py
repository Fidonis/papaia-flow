"""Recertification (SE-29, P-16; ADR 0062).

T-21: an unconfirmed recertification locks changes and activations after the
grace period, until the right is confirmed or revoked.
"""

from __future__ import annotations

import datetime as dt
import functools
import json
import uuid
from typing import Any

from api_support import HELLO, ApiRig, api_rig, auth
from engine_support import dsn, run  # noqa: F401 - fixture

from papaia_flow_access.model import FolderRole, SubjectKind
from papaia_flow_services.api import PREFIX
from papaia_flow_services.recertification import GRACE, LONG, SHORT, Recertification, interval


def test_interval_follows_the_risk_level() -> None:
    assert interval(set()) == interval({"G", "T"}) == LONG
    assert interval({"T", "H"}) == interval({"K"}) == SHORT


async def age(r: ApiRig, binding: int, days: int) -> None:
    await r.env.pool.execute(
        "UPDATE flow_access.bindings SET created_at = clock_timestamp() - make_interval(days => $2)"
        " WHERE id = $1",
        binding,
        days,
    )


async def chain(r: ApiRig) -> list[dict[str, Any]]:
    rows = await r.env.pool.fetch("SELECT body FROM flow_gov.chain ORDER BY seq")
    return [json.loads(row["body"]) for row in rows]


def test_states_and_the_lock_after_the_grace(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            for folder in ("/demo", "/other"):
                await r.api.access.create_folder(folder, actor="t")
                await r.api.access.bind(
                    SubjectKind.PERSON, "P-own", folder, FolderRole.OWNER, "dev", "t"
                )
                await r.api.access.bind(
                    SubjectKind.PERSON, "P-own2", folder, FolderRole.OWNER, "dev", "t"
                )
            bid = await r.api.access.bind(
                SubjectKind.PERSON, "P-x", "/demo", FolderRole.VIEWER, "dev", "t"
            )
            now = dt.datetime.now(dt.UTC)
            recert = Recertification(r.env.pool, clock=lambda: now)
            (item,) = [i for i in await recert.items() if i.ref == bid and i.kind == "binding"]
            assert item.state == "ok" and item.due - item.base == LONG
            for offset, state in (
                (LONG - dt.timedelta(days=10), "due"),
                (LONG + dt.timedelta(days=1), "grace"),
                (LONG + GRACE + dt.timedelta(days=1), "overdue"),
            ):
                moment = now + offset
                later = Recertification(r.env.pool, clock=functools.partial(lambda m: m, moment))
                states = {(i.kind, i.ref): i.state for i in await later.items()}
                assert states[("binding", bid)] == state
            later = Recertification(r.env.pool, clock=lambda: now + LONG + GRACE + dt.timedelta(1))
            assert await later.blocked("demo")
            assert await later.blocked("/demo/sub")
            await r.api.access.bind(
                SubjectKind.PERSON, "P-y", "/other", FolderRole.VIEWER, "dev", "t"
            )
            assert not await Recertification(r.env.pool, clock=lambda: now).blocked("/other")

    run(body())


def test_overdue_recertification_locks_changes_until_confirmed(dsn: str) -> None:  # noqa: F811
    async def body() -> None:  # noqa: PLR0915
        async with api_rig(dsn) as r:
            await r.apply()
            await r.api.access.create_folder("/demo", actor="t")
            for owner in ("P-own", "P-own2"):
                await r.api.access.bind(
                    SubjectKind.PERSON, owner, "/demo", FolderRole.OWNER, "dev", "t"
                )
            bid = await r.api.access.bind(
                SubjectKind.PERSON, "P-x", "/demo", FolderRole.VIEWER, "dev", "t"
            )
            sid = await r.api.access.bind(
                SubjectKind.SERVICE, "svc-flow-x", "/demo", FolderRole.VIEWER, "dev", "t"
            )
            await age(r, bid, 365 + 31)
            await age(r, sid, 365 + 31)

            listed = await r.http.get(
                PREFIX + "/access/recertification",
                params={"state": "overdue"},
                headers=auth("flow-auditor"),
            )
            assert listed.status_code == 200, listed.text
            refs = {(i["kind"], i["ref"]) for i in listed.json()["items"]}
            assert refs == {("binding", bid), ("binding", sid)}

            # T-21: changes and activations in /demo are locked.
            changed = await r.http.post(
                PREFIX + "/workflows",
                json={"definition": HELLO.replace("hello", "hello2"), "state": "draft"},
                headers=auth("flow-admin", sub="adm", key=str(uuid.uuid4())),
            )
            assert changed.json()["code"] == "FLOW-ACCESS-RECERT-OVERDUE", changed.text
            submitted = await r.http.post(
                PREFIX + "/releases",
                json={"definition": HELLO},
                headers=auth("flow-admin", sub="adm", key=str(uuid.uuid4())),
            )
            assert submitted.status_code == 409
            assert submitted.json()["code"] == "FLOW-ACCESS-RECERT-OVERDUE"

            started = await r.http.post(
                PREFIX + "/access/recertification/campaigns",
                json={},
                headers=auth("flow-admin", sub="adm", key=str(uuid.uuid4())),
            )
            assert started.status_code == 201, started.text
            assert len(started.json()["items"]) == 2

            def confirm(kind: str, ref: int, sub: str, note: str = "") -> Any:
                return r.http.post(
                    PREFIX + f"/access/recertification/{kind}/{ref}/confirm",
                    json={"note": note},
                    headers=auth("flow-admin", sub=sub, key=str(uuid.uuid4())),
                )

            itself = await confirm("binding", bid, "x")  # P-x names themselves
            assert itself.json()["code"] == "FLOW-ACCESS-RECERT-REFUSED"
            assert itself.json()["detail"] == "self_certification"
            assert (await confirm("binding", bid, "adm")).status_code == 200
            no_owner = await confirm("binding", sid, "adm")
            assert no_owner.json()["detail"] == "source_owner_required"
            still = await r.http.post(
                PREFIX + "/releases",
                json={"definition": HELLO},
                headers=auth("flow-admin", sub="adm", key=str(uuid.uuid4())),
            )
            assert still.json()["code"] == "FLOW-ACCESS-RECERT-OVERDUE"
            assert (await confirm("binding", sid, "adm", "source owner: P-src")).status_code == 200

            # Confirmed: the lock is gone.
            assert not await Recertification(r.env.pool).blocked("/demo")
            again = await r.http.post(
                PREFIX + "/workflows",
                json={"definition": HELLO.replace("hello", "hello2"), "state": "draft"},
                headers=auth("flow-admin", sub="adm", key=str(uuid.uuid4())),
            )
            assert again.status_code == 201, again.text
            actions = [e["action"] for e in await chain(r)]
            assert actions.count("recertification.confirmed") == 2
            assert "recertification.started" in actions

            # A viewer may not confirm; the auditor reads only.
            viewer = await r.http.post(
                PREFIX + f"/access/recertification/binding/{bid}/confirm",
                json={"note": ""},
                headers=auth("flow-auditor", key=str(uuid.uuid4())),
            )
            assert viewer.status_code == 403

    run(body())
