"""The deputy period is a customer setting (PAPAIA_DEPUTY_MAX_DAYS, ADR 0126).

Needs ``FLOW_TEST_DSN`` (``make test-db``).
"""

from __future__ import annotations

import datetime as dt
import uuid
from typing import Any

from api_support import ApiRig, api_rig, auth
from engine_support import dsn, run  # noqa: F401 - fixture

from papaia_flow_access.delegation import max_days_from
from papaia_flow_access.model import FolderRole, SubjectKind
from papaia_flow_services.api import PREFIX


def _in(days: float) -> str:
    return (dt.datetime.now(dt.UTC) + dt.timedelta(days=days)).isoformat()


async def _name(r: ApiRig, days: float, sub: str = "yvo") -> Any:
    body = {"delegate": "P-x", "folder": "/", "until": _in(days), "reason": "parental leave"}
    return await r.http.post(
        PREFIX + "/access/delegations",
        json=body,
        headers=auth("flow-reviewer", sub=sub, key=str(uuid.uuid4())),
    )


def test_three_years_when_configured_and_the_refusal_names_the_limit(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            env = r.api.environment.name
            await r.api.access.bind(SubjectKind.PERSON, "P-yvo", "/", FolderRole.REVIEWER, env, "t")
            r.api.access.deputy_max_days = max_days_from({"PAPAIA_DEPUTY_MAX_DAYS": "1095"})
            too_long = await _name(r, 1096)
            assert too_long.status_code == 409, too_long.text  # noqa: PLR2004
            problem = too_long.json()
            assert (problem["detail"], problem["max_days"]) == ("delegation_too_long", 1095)
            made = await _name(r, 1095 - 0.01)
            assert made.status_code == 201, made.text  # noqa: PLR2004
            did = int(made.json()["id"])
            # Lowering the setting never shortens what was recorded under the longer one.
            r.api.access.deputy_max_days = 90
            kept = await r.api.access.delegation(did)
            assert kept is not None
            end = kept["until"]
            assert isinstance(end, dt.datetime)
            assert end - dt.datetime.now(dt.UTC) > dt.timedelta(days=1000)
            mine = await r.http.get(
                PREFIX + "/access/delegations", headers=auth("flow-user", sub="x")
            )
            assert [d["id"] for d in mine.json()["delegations"]] == [did]

    run(body())


def test_default_refuses_more_than_90_days(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            env = r.api.environment.name
            await r.api.access.bind(SubjectKind.PERSON, "P-yvo", "/", FolderRole.REVIEWER, env, "t")
            refused = await _name(r, 91)
            assert refused.json()["max_days"] == 90  # noqa: PLR2004
            assert (await _name(r, 89)).status_code == 201  # noqa: PLR2004

    run(body())
