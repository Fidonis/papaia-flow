"""A webhook called with a person's token runs as that person (FLO-28-A4;
FL-14; ADR 0169).

``POST /api/v1/webhooks/{name}`` starts a run of an active workflow with the
trigger ``webhook@1``. flow-api checks issuer, audience and expiry of the
token like every other call; a call without a valid token is 401 and starts
nothing; a token of a service account is refused (no fallback from a person
to an account); the token is never stored. The run needs the person's
delegation ``flow.run``.

The first part needs no database; the API part needs ``FLOW_TEST_DSN``.
"""

from __future__ import annotations

import time
import uuid
from typing import Any

from api_support import ApiRig, api_rig, approvals_of, auth
from engine_support import dsn, run  # noqa: F401 - fixture
from test_oidc import token
from test_run_delegation_db import SEALER as DELEGATION_SEALER
from test_run_delegation_db import _reset as reset_delegations

from papaia_flow_access.matrix import Action
from papaia_flow_release.environment import Environment
from papaia_flow_services.api import OPERATIONS, PREFIX
from papaia_flow_services.commands import LocalControl
from papaia_flow_services.run_delegation import Limits, RunDelegations

HOOKED = """\
apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata:
  name: hooked
  folder: demo
spec:
  data_class: internal
  run_as: {mode: caller}
  triggers:
    - id: call
      type: webhook@1
  steps:
    - id: done
      type: end@1
      outcome: succeeded
"""
# The same workflow without the webhook: the route is no second way to start it.
MANUAL = HOOKED.replace("name: hooked", "name: by-hand").replace("webhook@1", "manual@1")
URL = f"{PREFIX}/webhooks/hooked"


def test_the_route_is_a_write_with_a_closed_body_and_the_right_to_start() -> None:
    op = {o.name: o for o in OPERATIONS}["start_webhook"]
    assert (op.method, op.path, op.writes, op.status) == ("POST", "/webhooks/{name}", True, 201)
    assert op.action is Action.START_WORKFLOW
    assert op.body is not None and op.body.get("additionalProperties") is False
    assert set(op.body["properties"]) == {"input"}


async def _delegation(r: ApiRig, person: str = "P-u-1") -> None:
    """The delegation flow.run of ``person``, held by flow-control (ADR 0137)."""
    await reset_delegations(r.env.dsn)
    control = r.api.control
    assert isinstance(control, LocalControl)
    control.delegations = RunDelegations(r.env.pool, DELEGATION_SEALER, Limits())
    await control.delegations.grant(person, f"offline-material-of-{person}", auth_time=time.time())


async def _runs(r: ApiRig) -> int:
    """Runs of the two workflows, through the API's own list (the queue
    tables belong to the execution layer)."""
    listed = await r.http.get(f"{PREFIX}/runs", headers=auth("flow-admin", sub="adm"))
    assert listed.status_code == 200, listed.text  # noqa: PLR2004
    return len(listed.json()["runs"])


def _bearer(**claims: Any) -> dict[str, str]:
    body: dict[str, Any] = {
        "sub": "u-1",
        "person_id": "P-u-1",
        "realm_access": {"roles": ["flow-user"]},
        "kc_groups": ["/flow/all"],
    } | claims
    return {"Authorization": "Bearer " + token(**body), "Idempotency-Key": str(uuid.uuid4())}


def test_a_persons_token_starts_a_run_as_that_person(dsn: str) -> None:  # noqa: F811
    """FLO-28-A4 (a): the run acts as the person of the token, trigger webhook."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            await r.apply(HOOKED)
            await _delegation(r)
            answer = await r.http.post(
                URL,
                json={"input": {"order": 17}},
                headers=auth("flow-user", key=str(uuid.uuid4())),
            )
            assert answer.status_code == 201, answer.text  # noqa: PLR2004
            view = await r.env.layer.run(answer.json()["run_id"])
            assert view.identity is not None
            assert (view.identity["trigger"], view.identity["identity_kind"]) == (
                "webhook",
                "person",
            )
            assert view.identity["subject"] == view.started_by == "P-u-1"
            assert view.input["data"] == {"order": 17}
            # The token is checked and never stored: no sealed token, no
            # token in the stored answer of the command.
            sealed = await r.env.pool.fetchval("SELECT count(*) FROM flow_broker.subject_tokens")
            assert sealed == 0
            stored = await r.env.pool.fetch("SELECT answer::text AS a FROM flow_api.commands")
            assert all("eyJ" not in s["a"] for s in stored)

    run(body())


def test_without_the_persons_delegation_no_run_starts(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await r.apply(HOOKED)
            answer = await r.http.post(
                URL, json={}, headers=auth("flow-user", key=str(uuid.uuid4()))
            )
            assert answer.status_code == 409, answer.text  # noqa: PLR2004
            assert answer.json()["code"] == "FLOW-DELEGATION-REQUIRED"
            assert await _runs(r) == 0
            sealed = await r.env.pool.fetchval("SELECT count(*) FROM flow_broker.subject_tokens")
            assert sealed == 0

    run(body())


def test_without_a_valid_token_the_answer_is_401_and_no_run(dsn: str) -> None:  # noqa: F811
    """FLO-28-A4 (c), with the checks of audience, issuer and expiry."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            await r.apply(HOOKED)
            await _delegation(r)
            now = int(time.time())
            for headers in (
                {"Idempotency-Key": str(uuid.uuid4())},
                _bearer(aud=["papaia-studio"]),
                _bearer(iss="https://idp.example.invalid/realms/other"),
                _bearer(exp=now - 600, iat=now - 900),
            ):
                answer = await r.http.post(URL, json={}, headers=headers)
                assert answer.status_code == 401, answer.text  # noqa: PLR2004
            assert await _runs(r) == 0

    run(body())


def test_a_service_accounts_token_never_starts_a_person_run(dsn: str) -> None:  # noqa: F811
    """No fallback from a person to a service account."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            await r.apply(HOOKED)
            await _delegation(r)
            answer = await r.http.post(
                URL,
                json={},
                headers=auth("flow-user", sub="svc-flow-demo", person="", key=str(uuid.uuid4())),
            )
            assert answer.status_code == 403, answer.text  # noqa: PLR2004
            assert answer.json()["code"] == "FLOW-WEBHOOK-PERSON-ONLY"
            assert await _runs(r) == 0

    run(body())


def test_only_a_workflow_with_the_webhook_trigger_and_only_known_fields(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await r.apply(MANUAL)
            await r.apply(HOOKED)
            await _delegation(r)
            hidden = await r.http.post(
                f"{PREFIX}/webhooks/by-hand",
                json={},
                headers=auth("flow-user", key=str(uuid.uuid4())),
            )
            assert hidden.status_code == 404, hidden.text  # noqa: PLR2004
            unknown = await r.http.post(
                URL,
                json={"input": {}, "run_as": "svc-flow-demo"},
                headers=auth("flow-user", key=str(uuid.uuid4())),
            )
            assert unknown.status_code in {400, 422}, unknown.text
            # Who may not start the workflow gets no run either.
            refused = await r.http.post(
                URL,
                json={},
                headers=auth("flow-auditor", groups=(), key=str(uuid.uuid4())),
            )
            assert refused.status_code in {403, 404}, refused.text
            assert await _runs(r) == 0

    run(body())


# -- a person run that waits, with the delegation key (FLO-20-A1, addendum to ADR 0137) ----

SMOKE = """\
apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata:
  name: hooked
  folder: demo
spec:
  data_class: internal
  run_as: {mode: caller}
  triggers:
    - id: call
      type: webhook@1
  steps:
    - id: take
      type: set@1
      values: {order: "${trigger.data.order}"}
    - id: approve
      type: approval@1
      assignees: {persons: [P-anna, P-u-1]}
      outcomes: [approved, rejected]
    - id: record
      type: set@1
      values: {decision: "${steps.approve.output.decision}"}
    - id: done
      type: end@1
      outcome: succeeded
"""
DECIDE = "openid flow:approval.decide"
CONSOLE = "flow-console"


def test_without_the_delegation_key_the_waiting_person_run_is_not_released(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            answer = await r.http.post(
                f"{PREFIX}/releases",
                json={"definition": SMOKE},
                headers=auth("flow-admin", sub="adm", key=str(uuid.uuid4())),
            )
            assert answer.status_code == 422, answer.text  # noqa: PLR2004
            codes = {i["code"] for i in answer.json()["issues"]}
            assert "FLOW-IDENTITY-CALLER-WAITING" in codes

    run(body())


def test_with_the_key_the_person_waits_for_a_second_person_and_completes(dsn: str) -> None:  # noqa: F811
    """Webhook -> step -> approval by a second person -> completion, all as
    the person of the webhook; the starter never decides (FLO-30)."""

    async def body() -> None:
        async with api_rig(dsn, Environment("dev", delegated_person_runs=True)) as r:
            await r.apply(SMOKE)
            await _delegation(r)
            started = await r.http.post(
                URL,
                json={"input": {"order": 17}},
                headers=auth("flow-user", key=str(uuid.uuid4())),
            )
            assert started.status_code == 201, started.text  # noqa: PLR2004
            run_id = started.json()["run_id"]
            # The engine runs the set step and opens the approval; no step
            # goes to a worker.
            assert await r.env.layer.claim("w1", 5) == []
            assert (await r.env.layer.run(run_id)).state == "waiting"
            await approvals_of(r).sync()
            task = await r.env.pool.fetchrow(
                "SELECT id, parameter_hash FROM flow_api.approval_tasks"
            )
            decision = f"{PREFIX}/approvals/{task['id']}/decision"
            vote = {"outcome": "approved", "parameter_hash": task["parameter_hash"]}
            own = await r.http.post(
                decision,
                json=vote,
                headers=auth("flow-user", scope=DECIDE, azp=CONSOLE, key=str(uuid.uuid4())),
            )
            assert (own.status_code, own.json()["code"]) == (403, "FLOW-APPROVAL-SELF")
            second = await r.http.post(
                decision,
                json=vote,
                headers=auth(
                    "flow-user",
                    sub="anna",
                    person="P-anna",
                    groups=("/flow/all",),
                    scope=DECIDE,
                    azp=CONSOLE,
                    key=str(uuid.uuid4()),
                ),
            )
            assert second.json()["decided"] is True, second.text
            assert await r.env.layer.claim("w1", 5) == []
            view = await r.env.layer.run(run_id)
            assert view.state == "succeeded"
            # One identity from the start to the end: the person, no account.
            assert view.run_mode == "caller"
            assert view.identity is not None
            assert (view.identity["identity_kind"], view.identity["subject"]) == (
                "person",
                "P-u-1",
            )
            # The second person decided; the steps after it ran to the end.
            (approve,) = (s for s in view.steps if s.id == "approve")
            assert (approve.status, approve.output["decided_by"]) == ("succeeded", ["P-anna"])

    run(body())
