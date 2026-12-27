"""A person run backed by the delegation flow.run may wait (FLO-20, D-06;
addendum to ADR 0137). No database; ``test_person_webhooks.py`` runs the
whole chain against PostgreSQL.

* The installation decides: the setting follows the configured delegation
  key (the key file at its holder, the forward to that holder at flow-api),
  never the definition or the request.
* Check, plan, lock and the loading of a deployment use the same setting.
* At run time every step after a wait redeems the delegation again; a
  missing, revoked or expired delegation ends the step with the code of the
  catalogue and never with a service account.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from typing import Any

import pytest
from test_oidc import token
from test_run_delegation import ANNA, _Exchange, _Runs

from papaia_flow_definition.compliance import Codetermination
from papaia_flow_definition.validator import ValidatorSettings
from papaia_flow_interpreter.evaluator import Evaluator
from papaia_flow_interpreter.planner import DefinitionNotRunnableError, Interpreter
from papaia_flow_release.capabilities import analyse
from papaia_flow_release.environment import Environment
from papaia_flow_services import run_delegation, wiring, workflows
from papaia_flow_services.exchange import StepAuth, _subject_of
from papaia_flow_services.run_delegation import (
    CLIENT_ID,
    DelegationError,
    DelegationVault,
    Sealer,
    associated_data,
)

# Webhook -> step -> approval by a second person -> completion (FLO-20-A1).
SMOKE = """\
apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata:
  name: smoke-approval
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
      assignees: {persons: [P-anna]}
      outcomes: [approved, rejected]
    - id: record
      type: set@1
      values: {decision: "${steps.approve.output.decision}"}
    - id: done
      type: end@1
      outcome: succeeded
"""
# A person run that does not wait: valid with and without the key.
SIMPLE = """\
apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata:
  name: smoke-simple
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
      timeout: 60s
"""
# Only the approval counts toward the section (300 s): value steps and the
# end take no time of their own, so the wait alone refuses the smoke run.
WAITING = {"FLOW-IDENTITY-CALLER-WAITING"}
DELEGATED = Environment("prod", delegated_person_runs=True)
PLAIN = Environment("prod")


def _codes(answer: dict[str, Any]) -> set[str]:
    return {str(i["code"]) for i in answer["issues"]}


# -- the installation decides (security condition: derived on the server) -----------------


def test_without_a_delegation_key_person_runs_keep_their_section() -> None:
    base = Environment("prod")
    assert base.delegated_person_runs is False
    assert wiring.with_delegation({}, base) is base
    blank = {run_delegation.KEY_ENV: "  ", wiring.DELEGATION_UPSTREAM_ENV: ""}
    assert wiring.with_delegation(blank, base) is base


@pytest.mark.parametrize(
    "env",
    [
        # flow-control holds the key (ADR 0137, decision 7).
        {run_delegation.KEY_ENV: "/var/lib/flow/delegation/delegation.key"},
        # flow-api passes the grant page to that holder (ADR 0172).
        {"FLOW_DELEGATION_UPSTREAM": "https://flow-control:8448"},
    ],
)
def test_the_configured_delegation_key_turns_it_on(env: dict[str, str]) -> None:
    on = wiring.with_delegation(env, Environment("prod", values={"a": 1}))
    assert on.delegated_person_runs is True
    assert (on.name, on.values) == ("prod", {"a": 1})


def test_the_setting_is_not_part_of_the_lock_file() -> None:
    plain = workflows.plan(SIMPLE, workflows.shipped_registry(), PLAIN)
    assert plain["ok"], plain["issues"]
    on = workflows.plan(SIMPLE, workflows.shipped_registry(), DELEGATED)
    assert on["deployment_digest"] == plain["deployment_digest"]
    assert on["lock"] == plain["lock"]


# -- check, plan and lock -------------------------------------------------------------------


def test_the_check_and_the_plan_refuse_the_waiting_person_run_without_the_key() -> None:
    registry = workflows.shipped_registry()
    assert _codes(workflows.validate(SMOKE, registry)) >= WAITING
    planned = workflows.plan(SMOKE, registry, PLAIN)
    assert not planned["ok"]
    assert _codes(planned) >= WAITING
    # Without the key the definition has no lock to compare either.
    assert workflows.diff(SIMPLE, SMOKE, registry, PLAIN)["deployment_digest"]["new"] == ""
    assert workflows.diff(SIMPLE, SMOKE, registry, DELEGATED)["deployment_digest"]["new"]


def test_with_the_key_the_plan_accepts_it_and_locks_it() -> None:
    planned = workflows.plan(SMOKE, workflows.shipped_registry(), DELEGATED)
    assert planned["ok"], planned["issues"]
    assert planned["lock"] is not None and planned["deployment_digest"]
    assert analyse(SMOKE, workflows.shipped_registry(), DELEGATED).issues == []
    assert analyse(SMOKE, workflows.shipped_registry(), PLAIN).issues


def test_the_environment_wins_over_settings_handed_in() -> None:
    """A caller of ``plan`` cannot turn the rule off: the value comes from
    the environment of the installation."""
    claimed = ValidatorSettings(delegated_person_runs=True, codetermination=Codetermination())
    planned = workflows.plan(SMOKE, workflows.shipped_registry(), PLAIN, claimed)
    assert _codes(planned) >= WAITING
    assert workflows.checks(PLAIN, claimed).delegated_person_runs is False
    kept = workflows.checks(DELEGATED, ValidatorSettings(release=True))
    assert (kept.delegated_person_runs, kept.release) == (True, True)


def test_a_deployment_loads_only_where_the_key_is_configured() -> None:
    evaluator = Evaluator()
    try:
        with pytest.raises(DefinitionNotRunnableError, match="FLOW-IDENTITY-CALLER-WAITING"):
            Interpreter(evaluator).load(SMOKE)
        loaded = Interpreter(
            evaluator, validation=ValidatorSettings(delegated_person_runs=True)
        ).load(SMOKE)
        assert loaded.data["spec"]["run_as"] == {"mode": "caller"}
    finally:
        evaluator.close()


# -- run time: renewed per step, also after the wait (ADR 0137, decision 3) -----------------


class _Store:
    """The delegation store as the vault sees it; ``state`` changes while the
    run waits for the approval."""

    def __init__(self) -> None:
        self.state: str | None = "active"
        self.redeemed: list[str] = []

    async def session_ended(self, run_id: int) -> bool:
        return False

    async def redeem(self, sub: str, *, renewer: Any, audience: str) -> str:
        if self.state == "missing":
            raise DelegationError("delegation_required", "no delegation flow.run")
        if self.state == "revoked":
            raise DelegationError("identity_revoked", "the delegation was revoked")
        if self.state == "expired":
            raise DelegationError("reauth", "the delegation expired")
        if self.state == "other_purpose":
            # Material sealed for other purposes does not open (ADR 0137, 1).
            row = uuid.uuid4()
            sealer = Sealer(b"k" * 32)
            sealed = sealer.seal("offline", associated_data(CLIENT_ID, sub, row, ("other",)))
            sealer.open(sealed, associated_data(CLIENT_ID, sub, row, ("flow.run",)))
        self.redeemed.append(audience)
        now = int(time.time())
        return token(azp="flow-engine", aud=None, sub=sub, iat=now + len(self.redeemed))


def _auth(store: _Store) -> tuple[StepAuth, _Exchange]:
    exchange = _Exchange()
    auth = StepAuth({"paperless": "paperless-mcp"}, exchange, _Context(), None)  # type: ignore[arg-type]
    auth.delegations = DelegationVault(store, renewer=object(), runs=_Runs())  # type: ignore[arg-type]
    return auth, exchange


class _Context:
    def issue(self, **kw: Any) -> str:
        return "context"


async def _person_step(auth: StepAuth) -> Any:
    return await auth.for_step(
        provider="paperless",
        trust="internal",
        run_as={"mode": "caller"},
        run_id=1,
        workflow="smoke-approval",
        digest="sha256:" + "a" * 64,
        scope="tool:paperless/read:read",
        until=time.time() + 60,
        identity=("person", ANNA),
    )


def test_the_step_after_the_approval_runs_with_a_renewed_token_of_the_same_person() -> None:
    store = _Store()
    auth, exchange = _auth(store)
    before = asyncio.run(_person_step(auth))
    # ... the run waits for the decision of a second person ...
    after = asyncio.run(_person_step(auth))
    assert before.refused is None and after.refused is None
    assert store.redeemed == ["paperless-mcp", "paperless-mcp"]
    assert len(set(exchange.subjects)) == 2  # noqa: PLR2004 - one redemption per step
    assert {_subject_of(str(before.token)), _subject_of(str(after.token))} == {ANNA}


@pytest.mark.parametrize(
    ("state", "refused"),
    [
        ("missing", "reauth"),
        ("revoked", "identity_revoked"),
        ("expired", "reauth"),
        ("other_purpose", "reauth"),
    ],
)
def test_after_the_wait_no_carrying_delegation_means_no_call_and_no_account(
    state: str, refused: str
) -> None:
    store = _Store()
    auth, exchange = _auth(store)
    assert asyncio.run(_person_step(auth)).refused is None
    store.state = state
    after = asyncio.run(_person_step(auth))
    # _Exchange.for_service fails the test if a service account were asked.
    assert (after.refused, after.token) == (refused, None)
    assert len(exchange.subjects) == 1


def test_the_switch_of_writing_model_tools() -> None:
    base = Environment("prod")
    assert wiring.with_model_tools({}, base) is base
    assert wiring.with_model_tools({"FLOW_MODEL_TOOLS_WRITE": "on"}, base) is base
    off = wiring.with_model_tools({"FLOW_MODEL_TOOLS_WRITE": "off"}, base)
    assert off.model_tools_write is False
    with pytest.raises(ValueError, match="FLOW_MODEL_TOOLS_WRITE"):
        wiring.with_model_tools({"FLOW_MODEL_TOOLS_WRITE": "maybe"}, base)
