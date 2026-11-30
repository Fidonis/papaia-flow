"""Host command for an IdP outage (SE-27, ADR 0065): pause and lock only."""

from __future__ import annotations

import json
import uuid

import pytest
from api_support import api_rig, auth
from engine_support import dsn, run  # noqa: F401 - fixture

from papaia_flow_services import outage
from papaia_flow_services.api import PREFIX


def test_only_pause_and_lock_with_actor_and_reason(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            for kind, kw in (
                ("resume", {"actor": "ops", "reason": "x"}),
                ("export", {"actor": "ops", "reason": "x"}),
                ("pause", {"actor": "ops", "reason": " "}),
                ("lock", {"actor": "", "reason": "x", "person": "P-x"}),
            ):
                with pytest.raises(ValueError):
                    await outage.request(r.env.pool, kind, **kw)

    run(body())


def test_lock_acts_at_once_and_pause_stops_every_run(dsn: str) -> None:  # noqa: F811
    async def body() -> None:  # noqa: PLR0915
        async with api_rig(dsn) as r:
            await r.apply()
            run_id = await r.start()
            await r.env.layer.claim("w", 1)  # the run enters its timer wait
            assert (await r.http.get(PREFIX + "/workflows", headers=auth("flow-user"))).is_success
            await outage.request(
                r.env.pool, "lock", actor="ops", reason="IdP down, laptop lost", person="P-u-1"
            )
            refused = await r.http.get(PREFIX + "/workflows", headers=auth("flow-user"))
            assert refused.status_code == 401
            assert refused.json()["detail"] == "person_locked"
            await outage.request(r.env.pool, "pause", actor="ops", reason="IdP down")
            assert await outage.apply_pending(r.env.pool, r.env.layer) == 2
            assert await outage.apply_pending(r.env.pool, r.env.layer) == 0
            assert (await r.env.layer.run(run_id)).state == "paused"
            assert "global" in await r.env.layer.kill_switches()
            rows = await r.env.pool.fetch("SELECT body FROM flow_gov.chain ORDER BY seq")
            entries = [json.loads(row["body"]) for row in rows]
            actions = {e["action"]: e for e in entries if e["action"].startswith("outage.")}
            assert actions["outage.locked"]["actor"] == "host:ops"
            assert actions["outage.locked"]["object"] == "P-u-1"
            assert actions["outage.paused"]["object"] == "/"

            # flow-admin lifts the lock once the IdP is back; the host cannot.
            locks = await r.http.get(
                PREFIX + "/access/directory/host-locks", headers=auth("flow-admin", sub="adm")
            )
            (lock,) = locks.json()["locks"]
            lifted = await r.http.post(
                PREFIX + f"/access/directory/host-locks/{lock['id']}/lift",
                json={"reason": "IdP back, person checked"},
                headers=auth("flow-admin", sub="adm", key=str(uuid.uuid4())),
            )
            assert lifted.status_code == 200, lifted.text
            assert (await r.http.get(PREFIX + "/workflows", headers=auth("flow-user"))).is_success
            # The global switch is released with break-glass only (ADR 0060).
            off = await r.http.post(
                PREFIX + "/switches",
                json={"scope": "global", "on": False, "reason": "IdP back"},
                headers=auth("flow-admin", sub="adm", key=str(uuid.uuid4())),
            )
            assert off.status_code == 403, off.text

    run(body())
