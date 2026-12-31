"""A right counts in its environment only: ``flow access bind`` takes the one
the installation runs in, names it and warns about another one."""

from __future__ import annotations

import json

import pytest
from api_support import ALL, ApiRig, api_rig, auth
from engine_support import dsn, run  # noqa: F401 - fixture
from test_cli import aflow, bridge

from papaia_flow_access.model import FolderRole, SubjectKind
from papaia_flow_release.environment import Environment
from papaia_flow_services import cli_words

BIND = ("access", "bind", "person", "P-a", "/", "runner")


async def _environments(r: ApiRig) -> set[str]:
    return {
        str(row["environment"])
        for row in await r.env.pool.fetch(
            "SELECT environment FROM flow_access.bindings WHERE subject = 'P-a'"
        )
    }


@pytest.mark.parametrize("running", ["prod", "test", "dev"])
def test_a_right_is_given_for_the_environment_the_installation_runs_in(
    dsn: str,  # noqa: F811
    running: str,
) -> None:
    async def body() -> None:
        async with api_rig(dsn, Environment(running)) as r:
            admin = bridge(r, "flow-admin")
            _, given, err = await aflow(*BIND, http=admin)
            assert await _environments(r) == {running}
            assert (given["environment"], given["running_environment"]) == (running, running)
            assert "--environment" not in err
            text = cli_words.bound(given, "de")
            assert text.endswith(f"P-a ist runner in /, Umgebung {running}.\n")

    run(body())


def test_the_option_is_obeyed_and_another_environment_is_said(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn, Environment("prod")) as r:
            # The first administrator owns "/" in every environment (recovery.md).
            for kind, who in ((SubjectKind.PERSON, "P-adm2"), (SubjectKind.GROUP, ALL)):
                await r.api.access.bind(kind, who, "/", FolderRole.OWNER, "dev", "rig")
            admin = bridge(r, "flow-admin")
            status, given, err = await aflow(*BIND, "--environment", "dev", http=admin)
            assert status == 0
            assert await _environments(r) == {"dev"}
            assert (given["environment"], given["running_environment"]) == ("dev", "prod")
            assert "this installation runs in the environment prod" in err
            _, listed, err = await aflow("access", "bindings", http=admin)
            assert "P-a" not in {b["subject"] for b in listed["bindings"]}
            assert (listed["environment"], err) == ("prod", "")
            _, listed, err = await aflow("access", "bindings", "--environment", "dev", http=admin)
            assert "P-a" in {b["subject"] for b in listed["bindings"]}
            assert "have no effect here" in err
            _, _, err = await aflow(*BIND, "--environment", "prod", http=admin)
            assert "Warning" not in err

    run(body())


def test_an_empty_environment_is_refused_and_not_guessed(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn, Environment("prod")) as r:
            admin = bridge(r, "flow-admin", "flow-auditor")
            for command in (BIND, ("access", "bindings"), ("access", "simulate")):
                status, _, err = await aflow(*command, "--environment", "", http=admin)
                assert (status, "unknown environment" in err) == (1, True), command
            assert await _environments(r) == set()

    run(body())


def test_the_api_names_both_environments(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn, Environment("prod")) as r:
            answer = await r.http.post(
                "/api/v1/access/bindings",
                json={"kind": "group", "subject": "/g", "folder": "/", "role": "viewer"},
                headers=auth("flow-admin", sub="adm", key="k-1"),
            )
            given = answer.json()
            assert given.pop("id") > 0
            assert given == {
                "kind": "group",
                "subject": "/g",
                "folder": "/",
                "role": "viewer",
                "environment": "prod",
                "running_environment": "prod",
            }

    run(body())


def test_the_warning_cannot_be_forged_and_needs_both_names() -> None:
    assert cli_words.elsewhere({"environment": "dev"}, "de") == ""
    assert cli_words.elsewhere([json.dumps({})], "de") == ""
    forged = cli_words.elsewhere({"environment": "dev\nok", "running_environment": "prod"}, "de")
    assert "dev ok" in forged
