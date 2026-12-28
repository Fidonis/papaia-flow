"""The approval task of the smoke example reaches check account B with an
external issuer (way b, FLO-18-A2, FLO-20-A1, FLO-30-A1).

Found live against a throw-away realm set up as way b is (``flow-idp setup``
and the role mapping of the operator): the access token of a check account
carried no group claim, so ``/me/tasks`` of B, which reads the groups from the
token, stayed empty while the run waited for ``/flow-check``. A group
membership mapper without the full path gives ``flow-check``, which does not
name ``/flow-check`` either. Now:

* a check account whose signed token does not name ``/flow-check`` in the
  groups claim is refused at its tasks (list, count, task, decision) with
  ``FLOW-CHECK-GROUP-MISSING``, a plain text that names the claim, never
  answered with a silent empty list;
* with the group in the token, the run of the smoke example appears in B's
  tasks, B decides it and the run ends ``succeeded``; A, its author, may not
  decide it while four eyes are on (``FLOW-APPROVAL-SELF``; ADR 0205);
* a check account sees no task of another group its token names: the check
  group is its only assignee group.

Needs ``FLOW_TEST_DSN``.
"""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from api_support import ApiRig, api_rig, approvals_of
from engine_support import dsn, run  # noqa: F401 - fixture
from test_oidc import token
from test_person_webhooks import _delegation

from papaia_flow_release.environment import Environment
from papaia_flow_services.api import APPROVAL_SCOPE, PREFIX
from papaia_flow_services.check_identity import ACCOUNTS_ENV, CHECK_GROUP, accounts_of, owner_of
from papaia_flow_services.commands import LocalControl
from papaia_flow_services.four_eyes import Setting

SMOKE = Path(__file__).resolve().parent / "fixtures" / "smoke"
EXAMPLE = (SMOKE / "example.yaml").read_text()
DELEGATED = Environment("dev", delegated_person_runs=True)
ACCOUNTS = {ACCOUNTS_ENV: "ops-check-1,ops-check-2,ops-check-3"}
Account = tuple[str, str]  # user name, person id
A: Account = ("ops-check-1", "P-ops-1")
B: Account = ("ops-check-2", "P-ops-2")
C: Account = ("ops-check-3", "P-ops-3")
# The group claim as the realm gave it live: none, without the full path, as wanted.
NO_CLAIM: list[str] | None = None
SHORT = ["flow-check"]
FULL = [CHECK_GROUP]


def _claims(account: Account, groups: list[str] | None, decide: bool) -> dict[str, Any]:
    user, person = account
    claims: dict[str, Any] = {
        "sub": f"s-{person}",
        "preferred_username": user,
        "person_id": person,
        # The operator gives a check account no flow-* role.
        "realm_access": {"roles": []},
        "kc_groups": groups,
    }
    if decide:
        claims |= {"scope": f"openid {APPROVAL_SCOPE}", "azp": "flow-console"}
    return claims


def _as(
    account: Account, groups: list[str] | None = FULL, *, decide: bool = False
) -> dict[str, str]:
    return {
        "Authorization": "Bearer " + token(**_claims(account, groups, decide)),
        "Idempotency-Key": str(uuid.uuid4()),
    }


def way_b(r: ApiRig) -> None:
    """The three check accounts of an external issuer (FLOW_CHECK_ACCOUNTS)."""
    r.api.access.check_accounts = accounts_of(ACCOUNTS)
    r.api.access.check_owner = owner_of(ACCOUNTS)
    control = r.api.control
    assert isinstance(control, LocalControl)
    control.releases.four_eyes = Setting()  # stand-alone: four eyes off (E-18)


Issue = Callable[..., dict[str, str]]


async def active_example(
    r: ApiRig, issue: Issue = _as, a: Account = A, b: Account = B, c: Account = C
) -> None:
    """A submits the example, B takes the reviewer slot, C the data owner slot."""
    submitted = await r.http.post(
        PREFIX + "/releases", json={"definition": EXAMPLE}, headers=issue(a)
    )
    assert submitted.status_code == 201, submitted.text  # noqa: PLR2004
    path = f"{PREFIX}/releases/{submitted.json()['id']}/decision"
    for account, slot in ((b, "reviewer"), (c, "data_owner")):
        decided = await r.http.post(
            path, json={"slot": slot, "decision": "approve"}, headers=issue(account)
        )
        assert decided.status_code == 200, decided.text  # noqa: PLR2004
    activated = await r.http.post(
        f"{PREFIX}/releases/{submitted.json()['id']}/activate", json={}, headers=issue(a)
    )
    assert activated.status_code == 201, activated.text  # noqa: PLR2004


async def waiting_run(r: ApiRig, issue: Issue = _as, a: Account = A) -> int:
    """A's webhook starts a run of the example; it waits for the approval."""
    await _delegation(r, a[1])
    started = await r.http.post(
        PREFIX + "/webhooks/smoke-example", json={"input": {}}, headers=issue(a)
    )
    assert started.status_code == 201, started.text  # noqa: PLR2004
    run_id = int(started.json()["run_id"])
    assert await r.env.layer.claim("w1", 5) == []
    assert (await r.env.layer.run(run_id)).state == "waiting"
    await approvals_of(r).sync(now=dt.datetime.now(dt.UTC))
    return run_id


async def b_decides(
    r: ApiRig, run_id: int, issue: Issue = _as, a: Account = A, b: Account = B
) -> None:
    """B finds the task, A may not decide it, B approves, the run succeeds.
    The approval is decided with four eyes on; off, A could decide the own
    run (ADR 0205, ``test_approvals.py``)."""
    control = r.api.control
    assert isinstance(control, LocalControl)  # noqa: S101 - the rig builds it
    control.releases.four_eyes = Setting(catalog=lambda: True)
    listed = await r.http.get(PREFIX + "/me/tasks", headers=issue(b))
    assert listed.status_code == 200, listed.text  # noqa: PLR2004
    (item,) = [t for t in listed.json()["tasks"] if t["ref"].get("run_id") == run_id]
    task = item["ref"]["task"]
    shown = await r.http.get(f"{PREFIX}/approvals/{task}", headers=issue(b))
    assert shown.status_code == 200, shown.text  # noqa: PLR2004
    vote = {"outcome": "approved", "parameter_hash": shown.json()["parameter_hash"]}
    path = f"{PREFIX}/approvals/{task}/decision"
    # FLO-30-A1: A started the run and is in the group, yet may not decide.
    own = await r.http.post(path, json=vote, headers=issue(a, decide=True))
    assert own.status_code == 403, own.text  # noqa: PLR2004
    assert own.json()["code"] == "FLOW-APPROVAL-SELF"
    assert (await r.env.layer.run(run_id)).state == "waiting"
    decided = await r.http.post(path, json=vote, headers=issue(b, decide=True))
    assert decided.status_code == 200, decided.text  # noqa: PLR2004
    assert decided.json()["decided"] is True, decided.text
    # Opened again, the task says what was decided, when and by how many.
    again = (await r.http.get(f"{PREFIX}/approvals/{task}", headers=issue(b))).json()
    assert again["state"] == "decided"
    assert again["decision"] == "approved"
    assert again["decided_at"] is not None
    assert len(again["decided_by"]) == 1
    assert await r.env.layer.claim("w1", 5) == []
    view = await r.http.get(f"{PREFIX}/runs/{run_id}", headers=issue(a))
    assert view.status_code == 200, view.text  # noqa: PLR2004
    assert view.json()["state"] == "succeeded"


def test_a_check_account_whose_token_names_no_check_group_is_refused_in_plain_text(
    dsn: str,  # noqa: F811
) -> None:
    """The regression of way b: no silent empty task list. The tasks of a
    check account without the group in its token are refused with the code
    and a text that names the claim and the full group path."""

    async def body() -> None:
        async with api_rig(dsn, DELEGATED) as r:
            way_b(r)
            await active_example(r)
            run_id = await waiting_run(r)
            for groups in (NO_CLAIM, [], SHORT, ["/other/flow-check"]):
                listed = await r.http.get(
                    PREFIX + "/me/tasks", headers=_as(B, groups) | {"Accept-Language": "en"}
                )
                assert listed.status_code == 403, (groups, listed.text)  # noqa: PLR2004
                answer = listed.json()
                assert answer["code"] == "FLOW-CHECK-GROUP-MISSING", answer
                assert "/flow-check" in answer["title"] + answer["cause"], answer
                assert "full" in answer["next"], answer
                assert "tasks" not in answer
            # The same in German for the count and for the task itself.
            task = await r.env.pool.fetchval(
                "SELECT id FROM flow_api.approval_tasks WHERE run_id = $1", run_id
            )
            for path in ("/me/tasks/summary", f"/approvals/{task}"):
                refused = await r.http.get(
                    PREFIX + path, headers=_as(B, SHORT) | {"Accept-Language": "de"}
                )
                assert refused.status_code == 403, refused.text  # noqa: PLR2004
                assert refused.json()["code"] == "FLOW-CHECK-GROUP-MISSING"
                assert "Gruppe" in refused.json()["title"]
            vote = {"outcome": "approved", "parameter_hash": "sha256:" + "0" * 64}
            decided = await r.http.post(
                f"{PREFIX}/approvals/{task}/decision", json=vote, headers=_as(B, SHORT, decide=True)
            )
            assert decided.status_code == 403, decided.text  # noqa: PLR2004
            assert decided.json()["code"] == "FLOW-CHECK-GROUP-MISSING"
            # The run still waits: nothing was decided.
            assert (await r.env.layer.run(run_id)).state == "waiting"

    run(body())


def test_with_the_group_in_the_token_b_receives_and_decides_the_task_of_the_example(
    dsn: str,  # noqa: F811
) -> None:
    async def body() -> None:
        async with api_rig(dsn, DELEGATED) as r:
            way_b(r)
            await active_example(r)
            run_id = await waiting_run(r)
            await b_decides(r, run_id)

    run(body())


def test_a_check_account_has_the_check_group_as_its_only_assignee_group(
    dsn: str,  # noqa: F811
) -> None:
    """Another group the token names reaches no task: the account's tasks are
    those of /flow-check, and a task of another group stays unknown to it."""

    async def body() -> None:
        async with api_rig(dsn, DELEGATED) as r:
            way_b(r)
            await active_example(r)
            run_id = await waiting_run(r)
            await r.env.pool.execute(
                "UPDATE flow_api.approval_tasks SET groups = ARRAY['/sales'] WHERE run_id = $1",
                run_id,
            )
            both = [CHECK_GROUP, "/sales"]
            listed = await r.http.get(PREFIX + "/me/tasks", headers=_as(B, both))
            assert listed.status_code == 200, listed.text  # noqa: PLR2004
            assert not [t for t in listed.json()["tasks"] if t["ref"].get("run_id") == run_id]

    run(body())
