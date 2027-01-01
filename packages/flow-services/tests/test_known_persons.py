"""Rights and duties go to persons the directory knows, once it knows any: a
word typed instead of a choice is refused, in the API and the command."""

from __future__ import annotations

import uuid
from typing import Any

from api_support import ApiRig, api_rig, auth
from engine_support import dsn, run  # noqa: F401 - fixture
from test_api import _mail_connection
from test_cli import aflow, bridge
from test_notifications import person

from papaia_flow_services.api import PREFIX

UNKNOWN = (409, "FLOW-API-PERSON-UNKNOWN")
COUNTS = (
    "SELECT (SELECT count(*) FROM flow_access.bindings) + (SELECT count(*) FROM"
    " flow_access.designations) + (SELECT count(*) FROM flow_access.use_rights)"
    " + (SELECT count(*) FROM flow_access.service_account_rights)"
)


async def _post(r: ApiRig, path: str, body: dict[str, Any], sub: str = "adm") -> Any:
    return await r.http.post(
        PREFIX + path, json=body, headers=auth("flow-admin", sub=sub, key=str(uuid.uuid4()))
    )


def _requests(subject: str) -> list[tuple[str, dict[str, Any]]]:
    who = {"kind": "person", "subject": subject}
    return [
        ("/access/bindings", {**who, "folder": "/", "role": "owner"}),
        ("/access/designations", {"kind": "data_owner", "person": subject, "folder": "/"}),
        ("/access/designations", {"kind": "dpo", "person": subject, "folder": "/"}),
        ("/service-accounts/svc-flow-events/rights", {**who, "right": "use"}),
    ]


def test_a_word_that_is_no_person_gets_no_right_and_no_duty(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await person(r.env.pool, "P-ben", groups=("/flow/all",))
            await person(r.env.pool, "P-adm", groups=("/flow/all",))
            before = await r.env.pool.fetchval(COUNTS)
            for path, sent in _requests("Summer"):
                answer = await _post(r, path, sent)
                assert (answer.status_code, answer.json()["code"]) == UNKNOWN, path
            assert await r.env.pool.fetchval(COUNTS) == before
            for path, sent in _requests("P-ben"):
                assert (await _post(r, path, sent)).status_code == 201, path  # noqa: PLR2004
            bind = ("access", "bind", "person", "Summer", "/", "runner")
            status, _, err = await aflow(*bind, http=bridge(r, "flow-admin"))
            assert status != 0
            assert "FLOW-API-PERSON-UNKNOWN" in err

    run(body())


def test_an_empty_directory_keeps_nobody_from_being_named(dsn: str) -> None:  # noqa: F811
    """A new installation: the first administrator and the persons after them
    are named before anything filled the directory."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            for path, sent in _requests("P-first"):
                assert (await _post(r, path, sent)).status_code == 201, path  # noqa: PLR2004

    run(body())


def test_a_directory_that_is_behind_stops_neither_the_bootstrap_nor_the_own_id(
    dsn: str,  # noqa: F811
) -> None:
    async def body() -> None:
        async with api_rig(dsn) as r:
            await person(r.env.pool, "P-ben", groups=("/flow/all",))
            # The caller signed in, so the person exists.
            path, sent = _requests("P-adm")[1]
            assert (await _post(r, path, sent)).status_code == 201  # noqa: PLR2004
            await r.env.pool.execute("DELETE FROM flow_access.bindings")
            await r.api.access.bootstrap("P-new", actor="bootstrap")
            owners = await r.env.pool.fetch("SELECT DISTINCT subject FROM flow_access.bindings")
            assert [o["subject"] for o in owners] == ["P-new"]

    run(body())


def test_a_group_nobody_is_known_in_is_a_hint(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await person(r.env.pool, "P-ben", groups=("/flow/all", "/meter"))
            who = {"kind": "group", "folder": "/", "role": "viewer"}
            known = await _post(r, "/access/bindings", {**who, "subject": "/meter"})
            assert "nobody_known" not in known.json()
            typed = await _post(r, "/access/bindings", {**who, "subject": "/metre"})
            assert (typed.status_code, typed.json()["nobody_known"]) == (201, True)

    run(body())


def test_a_right_of_use_needs_a_known_person_too(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await person(r.env.pool, "P-ben")
            await _mail_connection(r)
            await r.env.pool.execute(
                "INSERT INTO flow_api.connections (name, version, contract, provider, effect,"
                " hosts, data_class, folder, scope, config, state, created_by)"
                " VALUES ('team-mail', 1, 'mail@1', 'mail', 'send', '{x}', 'internal', '/', '{}',"
                " '{}', 'approved', 'P-adm')"
            )
            path = "/connections/team-mail/use-rights"
            answer = await _post(r, path, {"kind": "person", "subject": "Summer"})
            assert (answer.status_code, answer.json()["code"]) == UNKNOWN
            for sent in (
                {"kind": "person", "subject": "P-ben"},
                {"kind": "service", "subject": "svc-flow-notify"},
            ):
                assert (await _post(r, path, sent)).status_code == 201  # noqa: PLR2004

    run(body())
