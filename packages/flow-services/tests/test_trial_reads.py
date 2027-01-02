"""Reading steps of a test run on a worker, under the person (FLO-06, EF-01,
PLT-58-A7; ADR 0180).

flow-control queues each reading step of a test run as the job kind
``trial_read`` of the worker protocol: claim, lease, one attempt, an execution
grant bound to the test run and the step, and a report with the output or the
class of the error. The token of the step comes from the custody of the test
run (``StepAuth.for_trial``, ADR 0179). A writing block is never queued, a
worker refuses such a claim, and a provider refuses a write under a grant of
a test run. Each exchange is one ``papaia.audit/1`` row without content.

The test drives flow-api's walk, flow-control's commands and worker protocol,
a remote worker and a stand-in target that records every call, in one
process and without a database.
"""

from __future__ import annotations

import asyncio
import dataclasses
import datetime as dt
import json
import logging
import time
import types
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from papaia_kit.audit import validate_event
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.types import ASGIApp, Receive, Scope, Send
from test_exchange import sync
from test_trial_sign_in import ANNA, BEN, NONCE, REDIRECT, VERIFIER, Redeemer, Source

from papaia_flow_contract.context import ContextAssertions, ContextVerifier
from papaia_flow_contract.registry import Target
from papaia_flow_contract.spec import run_context_valid
from papaia_flow_contract.tls import Peer
from papaia_flow_engine.interface import Claim, StepPlan
from papaia_flow_interpreter.evaluator import Evaluator
from papaia_flow_release.environment import Environment
from papaia_flow_sdk.app import provider_app
from papaia_flow_services import platform_audit, trial
from papaia_flow_services.api import FlowApi
from papaia_flow_services.control_api import WorkerProtocol
from papaia_flow_services.declared_accounts import DeclaredAccounts
from papaia_flow_services.exchange import StepAuth
from papaia_flow_services.problems import ApiError
from papaia_flow_services.tokens import LeaseProofs
from papaia_flow_services.trial_reads import KIND, PURPOSE, VERSION, TrialReadError, TrialReads
from papaia_flow_services.trial_sign_in import TrialCustody
from papaia_flow_services.worker import ControlClient, ProviderCaller, RemoteWorker

ENDPOINT = "https://paperless.provider.flow.internal"
AUDIENCE = "mcp-paperless"
CONTEXT_KEY = ec.generate_private_key(ec.SECP256R1())
ASSERTIONS = ContextAssertions(CONTEXT_KEY, "ctx-1", "urn:flow:test", "dev")


def _action(name: str, effect: str) -> dict[str, Any]:
    return {
        "name": name,
        "version": 1,
        "title": {"en": name},
        "effect": effect,
        "retry": "safe",
        "input_schema": {"type": "object"},
        "output_schema": {"type": "object"},
        "errors": ["retryable"],
    }


MANIFEST: dict[str, Any] = {
    "apiVersion": "provider.flow.papaia/v1alpha",
    "kind": "Provider",
    "metadata": {
        "name": "paperless",
        "vendor": "fidonis",
        "version": "1.0.0",
        "license": "MIT",
        "contract": "v1alpha",
    },
    "spec": {
        "endpoint": {"base_path": "/v1"},
        "actions": [_action("search", "read"), _action("store", "write"), _action("fail", "read")],
    },
}

# RA1 in short: read the application as the person, approve it, file it in
# K1 (the waiting part runs as the declared account, ADR 0092).
RA1 = """\
apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata: {name: application, folder: demo}
spec:
  data_class: internal
  run_as: {mode: caller, identity: svc-flow-ra1}
  triggers:
    - {id: start, type: manual@1}
  steps:
    - id: lookup
      type: paperless/search@1
      timeout: 30s
      input: {query: "${trigger.data.number}"}
    - id: decide
      type: block@1
      as: service
      steps:
        - id: check
          type: approval@1
          title: "Application ${trigger.data.number}"
          assignees: {groups: [accounting]}
          outcomes: [approve, reject]
        - id: file
          type: paperless/store@1
          input: {title: "${steps.lookup.output.title}", folder: K1}
"""
# A reading step under the declared account (FLO-27-A5): whole run, and the
# service block of a ``caller`` run.
SERVICE = """\
apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata: {name: nightly, folder: demo}
spec:
  data_class: internal
  run_as: {mode: service, identity: svc-flow-ra1}
  triggers:
    - {id: start, type: manual@1}
  steps:
    - id: lookup
      type: paperless/search@1
      timeout: 30s
      input: {query: "${trigger.data.number}"}
"""
SERVICE_BLOCK = """\
apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata: {name: handover, folder: demo}
spec:
  data_class: internal
  run_as: {mode: caller, identity: svc-flow-ra1}
  triggers:
    - {id: start, type: manual@1}
  steps:
    - {id: hello, type: set@1, values: {n: 1}}
    - id: later
      type: block@1
      as: service
      steps:
        - id: lookup
          type: paperless/search@1
          timeout: 30s
          input: {query: "${trigger.data.number}"}
"""
ACCOUNT = "svc-flow-ra1"
# Step 3 reads and fails at the target (FLO-06-A2).
BROKEN = """\
apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata: {name: broken, folder: demo}
spec:
  data_class: internal
  run_as: {mode: caller}
  triggers:
    - {id: start, type: manual@1}
  steps:
    - id: first
      type: paperless/search@1
      timeout: 30s
      input: {query: a}
    - id: second
      type: paperless/search@1
      timeout: 30s
      input: {query: b}
    - id: third
      type: paperless/fail@1
      timeout: 30s
      input: {query: c}
    - id: fourth
      type: paperless/store@1
      timeout: 30s
      input: {title: x}
    - {id: done, type: end@1, outcome: succeeded}
"""


@dataclass
class StandIn:
    """The stand-in target: records every call and the identity it came with."""

    calls: list[dict[str, Any]] = field(default_factory=list)
    documents: list[dict[str, Any]] = field(default_factory=list)

    def app(self) -> Any:
        async def search(data: Any, call: dict[str, Any]) -> Any:
            self.calls.append({"action": "search", "input": data, **self._who(call)})
            return {"title": f"Application {data['query']}", "pages": 2}

        async def store(data: Any, call: dict[str, Any]) -> Any:
            self.calls.append({"action": "store", "input": data, **self._who(call)})
            self.documents.append(data)
            return {"stored": True}

        async def fail(data: Any, call: dict[str, Any]) -> Any:
            from papaia_flow_sdk.app import ActionFailure  # noqa: PLC0415 - the SDK's error

            self.calls.append({"action": "fail", "input": data, **self._who(call)})
            raise ActionFailure("permanent", "the document of Anna is locked")

        verifier = ContextVerifier("urn:flow:test", AUDIENCE, {"ctx-1": CONTEXT_KEY.public_key()})
        return provider_app(
            MANIFEST,
            actions={"search": search, "store": store, "fail": fail},
            context=verifier,
        )

    @staticmethod
    def _who(call: dict[str, Any]) -> dict[str, Any]:
        context = call.get("context") or {}
        return {
            "sub": context.get("sub"),
            "aud": context.get("aud"),
            "mode": context.get("ty_mode"),
            "execution": call.get("execution_id"),
        }


class Registry:
    async def target(self, provider: str) -> Target:
        if provider != "paperless":
            raise LookupError(provider)
        return Target(
            provider="paperless",
            endpoint=ENDPOINT,
            reach="direct",
            trust="platform",
            state="accepted",
            effects=(("search", "read"), ("store", "write"), ("fail", "read")),
        )


@dataclass
class Audit:
    rows: list[dict[str, Any]] = field(default_factory=list)

    async def __call__(self, **row: Any) -> None:
        self.rows.append(row)


class _WorkerPeer:
    """The worker certificate the TLS layer would show."""

    def __init__(self, app: ASGIApp, worker: str = "w1") -> None:
        self.app = app
        self.worker = worker

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        scope.setdefault("state", {})["peer"] = Peer("worker", self.worker, "default", 1, 4e9)
        await self.app(scope, receive, send)


def _reads(clock: Callable[[], float] = time.time) -> tuple[TrialReads, TrialCustody, Audit]:
    custody = TrialCustody(Redeemer(clock), clock=clock)  # type: ignore[arg-type]
    auth = StepAuth(
        resources={"paperless": AUDIENCE},
        exchange=Source(),
        assertions=ASSERTIONS,
        vault=None,
        trials=custody,
        declared=DeclaredAccounts(frozenset({ACCOUNT})),
    )
    audit = Audit()
    return TrialReads(auth, Registry(), audit=audit, clock=clock), custody, audit


async def _open(custody: TrialCustody, subject: str = ANNA) -> str:
    trial_id, _ = await custody.open(
        code="c", verifier=VERIFIER, redirect_uri=REDIRECT, nonce=NONCE, subject=subject
    )
    return trial_id


class _TrialsOnly(WorkerProtocol):
    """flow-control without runs: no step and no compensation is due."""

    async def claim(self, request: Request) -> Response:
        self._peer(request)
        return JSONResponse({"claims": []})

    async def compensation_claim(self, request: Request) -> Response:
        self._peer(request)
        return JSONResponse({"compensation": None})


def _protocol(reads: TrialReads) -> WorkerProtocol:
    return _TrialsOnly(
        # A test run touches no run: no execution layer, no state, no subflows.
        None,  # type: ignore[arg-type]
        None,  # type: ignore[arg-type]
        Registry(),  # type: ignore[arg-type]
        None,  # type: ignore[arg-type]
        LeaseProofs(b"k" * 32),
        reads.auth,
        callback_base="https://control.flow.internal",
        trial_reads=reads,
    )


@asynccontextmanager
async def _stack(
    reads: TrialReads, target: StandIn, worker: str = "w1"
) -> AsyncIterator[tuple[RemoteWorker, httpx.AsyncClient]]:
    control_http = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=_WorkerPeer(_protocol(reads).app(), worker)),
        base_url="https://control.flow.internal",
    )
    provider_http = httpx.AsyncClient(transport=httpx.ASGITransport(app=target.app()))
    control = ControlClient(control_http)
    remote = RemoteWorker(control, ProviderCaller(control, provider_http), poll_s=0.01)
    try:
        yield remote, control_http
    finally:
        await control_http.aclose()
        await provider_http.aclose()


def _args(trial_id: str, **extra: Any) -> dict[str, Any]:
    return {
        "trial": trial_id,
        "subject": ANNA,
        "workflow": "application",
        "digest": "sha256:" + "a" * 64,
        "step": "lookup",
        "type": "paperless/search@1",
        "config": {"input": {"query": "R-7"}},
        "provider": "paperless",
        "capability": None,
        "connection": None,
        "data_class": "internal",
        "identity_kind": "person",
        "identity": ANNA,
        "timeout_s": 120.0,
        "service_accounts": [],
        **extra,
    }


async def _until_done(reads: TrialReads, read: str, subject: str = ANNA) -> dict[str, Any]:
    for _ in range(200):
        answer = await reads.handlers()["trial_read_wait"](
            {"read": read, "subject": subject, "wait": 0.05}
        )
        if answer["state"] != "pending":
            return dict(answer)
    raise AssertionError("the read never ended")


# -- the job kind of the worker protocol --------------------------------------------------


@sync
async def test_a_reading_step_is_claimed_called_under_the_person_and_reported() -> None:
    reads, custody, audit = _reads()
    target = StandIn()
    trial_id = await _open(custody)
    queued = await reads.handlers()["trial_read"](_args(trial_id))
    async with _stack(reads, target) as (remote, _):
        assert await remote.round() == 1
        await remote.idle()
    answer = await _until_done(reads, queued["read"])
    assert answer == {
        "state": "succeeded",
        "output": {"title": "Application R-7", "pages": 2},
    }
    (call,) = target.calls
    # The person's subject and the step's audience reach the target (FLO-06-A1).
    assert (call["action"], call["sub"], call["aud"]) == ("search", ANNA, AUDIENCE)
    assert call["mode"] == "test"
    assert call["execution"].startswith("trial:")
    assert target.documents == []


@sync
async def test_the_claim_names_the_job_kind_its_version_and_a_grant_without_a_run() -> None:
    reads, custody, _ = _reads()
    trial_id = await _open(custody)
    await reads.handlers()["trial_read"](_args(trial_id))
    job = await reads.claim("worker/default/w1")
    assert job is not None
    assert (job["kind"], job["version"], job["effect"]) == (KIND, VERSION, "read")
    assert "run_id" not in job["call"]
    assert job["call"]["execution"].startswith("trial:") and job["call"]["execution"].endswith(
        ":lookup"
    )
    # One job, one claim: nothing else is handed out.
    assert await reads.claim("worker/default/w2") is None


@sync
async def test_a_lease_that_expires_before_the_mark_hands_the_read_out_again() -> None:
    clock = _Clock()
    reads, custody, _ = _reads(clock)
    trial_id = await _open(custody)
    await reads.handlers()["trial_read"](_args(trial_id))
    first = await reads.claim("worker/default/w1")
    assert first is not None
    clock.now += 31  # beyond the lease of 30 s, no mark: no attempt was made
    second = await reads.claim("worker/default/w2")
    assert second is not None and second["id"] == first["id"]
    with pytest.raises(TrialReadError) as lost:
        await reads.mark("worker/default/w1", first["proof"])
    assert lost.value.reason == "lease_lost"


@sync
async def test_one_attempt_a_lease_lost_after_the_mark_ends_the_read() -> None:
    clock = _Clock()
    reads, custody, _ = _reads(clock)
    trial_id = await _open(custody)
    queued = await reads.handlers()["trial_read"](_args(trial_id))
    job = await reads.claim("worker/default/w1")
    assert job is not None
    await reads.mark("worker/default/w1", job["proof"])
    assert await reads.heartbeat("worker/default/w1", job["proof"]) == "continue"
    clock.now += 31
    assert await reads.claim("worker/default/w2") is None  # never a second attempt
    with pytest.raises(TrialReadError) as late:
        await reads.report("worker/default/w1", job["proof"], "ok", {"title": "late"})
    assert late.value.reason == "lease_lost"
    answer = await reads.handlers()["trial_read_wait"](
        {"read": queued["read"], "subject": ANNA, "wait": 0}
    )
    assert answer == {"state": "failed", "class": "lease_lost", "code": "FLOW-TRIAL-READ-FAILED"}


@sync
async def test_a_read_that_does_not_end_in_time_is_a_timeout() -> None:
    clock = _Clock()
    reads, custody, _ = _reads(clock)
    trial_id = await _open(custody)
    queued = await reads.handlers()["trial_read"](_args(trial_id, timeout_s=5.0))
    assert queued["wait_s"] == 5.0
    clock.now += 6
    answer = await reads.handlers()["trial_read_wait"](
        {"read": queued["read"], "subject": ANNA, "wait": 0}
    )
    assert answer == {"state": "failed", "class": "timeout", "code": "FLOW-TRIAL-READ-TIMEOUT"}
    assert await reads.claim("worker/default/w1") is None


@sync
async def test_the_wait_is_bound_to_the_rest_of_the_tokens_life() -> None:
    clock = _Clock()
    reads, custody, _ = _reads(clock)
    trial_id = await _open(custody)  # the token lives 240 s
    clock.now += 230
    queued = await reads.handlers()["trial_read"](_args(trial_id, timeout_s=300.0))
    assert queued["wait_s"] == 10.0


@sync
async def test_a_writing_block_is_never_queued() -> None:
    reads, custody, _ = _reads()
    trial_id = await _open(custody)
    for step_type in ("paperless/store@1", "paperless/unknown@1"):
        with pytest.raises(ApiError) as refused:
            await reads.handlers()["trial_read"](_args(trial_id, type=step_type))
        assert refused.value.code == "FLOW-TRIAL-WRITE-REFUSED"
    assert await reads.claim("worker/default/w1") is None


@sync
async def test_a_worker_refuses_a_trial_read_claim_for_a_writing_block() -> None:
    reads, custody, _ = _reads()
    target = StandIn()
    trial_id = await _open(custody)
    queued = await reads.handlers()["trial_read"](_args(trial_id))
    async with _stack(reads, target) as (remote, _):
        job = await reads.claim("worker/default/w1")
        assert job is not None
        # A claim whose block writes (a changed catalogue, a forged job): the
        # worker sends nothing and reports the refusal.
        await remote.run_trial_read({**job, "effect": "write"})
    assert target.calls == []
    answer = await _until_done(reads, queued["read"])
    assert answer["state"] == "failed" and answer["class"] == "trial_write"


@sync
async def test_the_provider_refuses_a_write_under_the_grant_of_a_test_run() -> None:
    target = StandIn()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=target.app()), base_url=ENDPOINT
    ) as http:
        deadline = (dt.datetime.now(dt.UTC) + dt.timedelta(seconds=30)).isoformat()
        body = {
            "execution_id": "trial:r1:file",
            "idempotency_key": "trial:r1:file",
            "deadline": deadline,
            "input": {"title": "x"},
        }
        bearer = "header.body.sig"
        context = ASSERTIONS.issue(
            audience=AUDIENCE,
            subject=ANNA,
            workflow="application",
            digest="d",
            scope="tool:paperless/store:write",
            bearer=bearer,
        )
        answer = await http.post(
            "/v1/actions/store",
            json=body,
            headers={
                "Idempotency-Key": "trial:r1:file",
                "Authorization": f"Bearer {bearer}",
                "X-Papaia-Studio-Context": context,
            },
        )
        assert answer.status_code == 403
        assert answer.json()["error"]["class"] == "forbidden"
        # The context of a test run alone is enough, whatever the execution id says.
        test_context = ASSERTIONS.issue(
            audience=AUDIENCE,
            subject=ANNA,
            workflow="application",
            digest="d",
            scope="tool:paperless/store:write",
            bearer=bearer,
            mode="test",
        )
        answer = await http.post(
            "/v1/actions/store",
            json={**body, "execution_id": "7:file:1", "idempotency_key": "7:file:1"},
            headers={
                "Idempotency-Key": "7:file:1",
                "Authorization": f"Bearer {bearer}",
                "X-Papaia-Studio-Context": test_context,
            },
        )
        assert answer.status_code == 403
    assert target.documents == []


@sync
async def test_a_trial_grant_opens_no_run_step_and_a_run_proof_no_trial_read() -> None:
    reads, custody, _ = _reads()
    target = StandIn()
    trial_id = await _open(custody)
    await reads.handlers()["trial_read"](_args(trial_id))
    async with _stack(reads, target) as (_, http):
        job = (await http.post("/worker/v1/trials/claim", json={})).json()["trial_read"]
        # The grant of the test run is no lease proof of a run step.
        for path in ("mark", "heartbeat", "report"):
            refused = await http.post(
                f"/worker/v1/{path}", json={"proof": job["proof"], "outcome": "ok"}
            )
            assert (refused.status_code, refused.json()["reason"]) == (403, "invalid_proof")
        # A lease proof of a run step is no grant of a test run.
        now = dt.datetime.now(dt.UTC)
        step = LeaseProofs(b"k" * 32).step(
            Claim(7, 0, "lookup", 1, 1, "at_most_once", "worker/default/w1", now, now,
                  plan=StepPlan("lookup"))
        )  # fmt: skip
        for path in ("mark", "heartbeat", "report"):
            refused = await http.post(
                f"/worker/v1/trials/{path}", json={"proof": step, "outcome": "ok"}
            )
            assert (refused.status_code, refused.json()["reason"]) == (403, "invalid_grant")
        # Another worker cannot use the grant either.
    async with _stack(reads, target, worker="w2") as (_, other):
        refused = await other.post("/worker/v1/trials/mark", json={"proof": job["proof"]})
        assert (refused.status_code, refused.json()["reason"]) == (403, "invalid_grant")
    assert target.calls == []


@sync
async def test_a_read_of_another_person_or_after_the_end_of_the_test_run_is_refused() -> None:
    reads, custody, _ = _reads()
    trial_id = await _open(custody)
    with pytest.raises(ApiError) as other:
        await reads.handlers()["trial_read"](_args(trial_id, subject=BEN, identity=BEN))
    assert other.value.code == "FLOW-TRIAL-READ-REFUSED"
    queued = await reads.handlers()["trial_read"](_args(trial_id))
    with pytest.raises(ApiError):
        await reads.handlers()["trial_read_wait"]({"read": queued["read"], "subject": BEN})
    custody.end(trial_id, subject=ANNA)
    with pytest.raises(ApiError) as ended:
        await reads.handlers()["trial_read"](_args(trial_id))
    assert ended.value.code == "FLOW-TRIAL-READ-REFUSED"


@sync
async def test_a_service_step_without_the_right_of_use_is_refused_and_never_exchanged() -> None:
    reads, custody, audit = _reads()
    target = StandIn()
    trial_id = await _open(custody)
    service = {"identity_kind": "service", "identity": ACCOUNT}
    for usable in ([], ["svc-flow-other"]):
        with pytest.raises(ApiError) as refused:
            await reads.handlers()["trial_read"](
                _args(trial_id, **service, service_accounts=usable)
            )
        assert (refused.value.code, refused.value.detail) == ("FLOW-TRIAL-READ-REFUSED", "identity")
    async with _stack(reads, target) as (remote, _):
        assert await remote.round() == 0
    assert isinstance(reads.auth.exchange, Source)
    assert reads.auth.exchange.calls == []
    assert target.calls == [] and audit.rows == []


@sync
async def test_a_service_step_with_the_right_of_use_is_read_as_the_declared_account() -> None:
    reads, custody, _ = _reads()
    target = StandIn()
    trial_id = await _open(custody)
    queued = await reads.handlers()["trial_read"](
        _args(trial_id, identity_kind="service", identity=ACCOUNT, service_accounts=[ACCOUNT])
    )
    async with _stack(reads, target) as (remote, _):
        assert await remote.round() == 1
        await remote.idle()
    assert (await _until_done(reads, queued["read"]))["state"] == "succeeded"
    assert isinstance(reads.auth.exchange, Source)
    assert reads.auth.exchange.calls == [("service", ACCOUNT, AUDIENCE)]
    (call,) = target.calls
    assert (call["sub"], call["mode"]) == ("sa-" + ACCOUNT, "test")


@sync
async def test_an_output_is_taken_only_after_the_mark_a_refusal_also_before() -> None:
    reads, custody, _ = _reads()
    trial_id = await _open(custody)
    queued = await reads.handlers()["trial_read"](_args(trial_id))
    job = await reads.claim("worker/default/w1")
    assert job is not None
    with pytest.raises(TrialReadError) as unmarked:
        await reads.report("worker/default/w1", job["proof"], "ok", {"title": "never called"})
    assert (unmarked.value.status, unmarked.value.reason) == (409, "not_marked")
    pending = await reads.handlers()["trial_read_wait"](
        {"read": queued["read"], "subject": ANNA, "wait": 0}
    )
    assert pending == {"state": "pending"}
    # A refusal without a call needs no mark.
    await reads.report("worker/default/w1", job["proof"], "permanent", {"class": "trial_write"})
    answer = await _until_done(reads, queued["read"])
    assert answer["state"] == "failed" and answer["class"] == "trial_write"


@pytest.mark.parametrize(
    "extra",
    [
        {"unknown": 1},
        {"trial": "short"},
        {"step": ""},
        {"timeout_s": 0},
        {"timeout_s": 10_000},
        {"identity_kind": "robot"},
        {"config": "not an object"},
        {"provider": "Bad Provider"},
        {"service_accounts": ACCOUNT},
        {"service_accounts": ["Bad Account"]},
        {"service_accounts": [ACCOUNT] * 300},
    ],
)
def test_the_command_checks_its_arguments_at_the_boundary(extra: dict[str, Any]) -> None:
    reads, custody, _ = _reads()

    async def body() -> None:
        trial_id = await _open(custody)
        with pytest.raises(ApiError) as refused:
            await reads.handlers()["trial_read"](_args(trial_id, **extra))
        assert refused.value.code == "FLOW-API-INVALID-REQUEST"

    asyncio.run(body())


# -- audit: one row per exchange, no content ----------------------------------------------


@sync
async def test_each_exchange_is_one_audit_row_without_content(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    reads, custody, audit = _reads()
    target = StandIn()
    trial_id = await _open(custody)
    with platform_audit.request(correlation_id="0a1b2c3d-0000-4000-8000-000000000001", azp=None):
        first = await reads.handlers()["trial_read"](_args(trial_id))
        second = await reads.handlers()["trial_read"](_args(trial_id, step="again"))
    async with _stack(reads, target) as (remote, _):
        for _ in range(2):  # one read of a test run per round
            await remote.round()
            await remote.idle()
    await _until_done(reads, first["read"])
    await _until_done(reads, second["read"])
    assert len(audit.rows) == 2
    for row in audit.rows:
        assert row["subject"] == ANNA
        assert row["audience"] == AUDIENCE
        assert row["purpose"] == PURPOSE == "flow.trial"
        assert row["result"] == "allowed"
        assert row["correlation_id"] == "0a1b2c3d-0000-4000-8000-000000000001"
    held = custody.token(trial_id, subject=ANNA)
    seen = json.dumps(audit.rows) + caplog.text
    assert held not in seen and "Application R-7" not in seen and "R-7" not in seen


def test_the_exchange_row_is_a_papaia_audit_row_for_the_personal_area() -> None:
    with platform_audit.request(correlation_id="0a1b2c3d-0000-4000-8000-000000000002", azp=None):
        row = platform_audit.trial_exchange(
            subject=ANNA,
            audience=AUDIENCE,
            workflow="application",
            step="lookup",
            result="allowed",
            writer="flow/control",
        )
    assert row["format"] == "papaia.audit/1"
    assert row["event"] == "delegation_redeemed"
    assert (row["sub"], row["identity_kind"], row["aud"]) == (ANNA, "person", AUDIENCE)
    assert row["catalog_id"] == "flow.trial"
    assert row["correlation_id"] == "0a1b2c3d-0000-4000-8000-000000000002"
    assert "detail" not in row
    validate_event(row | {"source_seq": 1})
    denied = platform_audit.trial_exchange(
        subject=ANNA,
        audience=AUDIENCE,
        workflow="application",
        step="lookup",
        result="denied",
        error_code="FLOW-TRIAL-READ-REFUSED",
        writer="flow/control",
    )
    assert denied["result"] == "denied" and denied["error_code"] == "FLOW-TRIAL-READ-REFUSED"
    validate_event(denied | {"source_seq": 1})


@sync
async def test_a_refused_exchange_is_a_denied_row_and_the_step_reaches_nothing() -> None:
    reads, custody, audit = _reads()
    target = StandIn()
    trial_id = await _open(custody)
    assert isinstance(reads.auth.exchange, Source)
    reads.auth.exchange.as_other = BEN  # the IdP hands out a token of someone else
    queued = await reads.handlers()["trial_read"](_args(trial_id))
    async with _stack(reads, target) as (remote, _):
        await remote.round()
        await remote.idle()
    answer = await _until_done(reads, queued["read"])
    assert answer == {"state": "failed", "class": "token", "code": "FLOW-TRIAL-READ-REFUSED"}
    assert target.calls == []
    (row,) = audit.rows
    assert row["result"] == "denied" and row["error_code"] == "FLOW-TRIAL-READ-REFUSED"


# -- the test run of the API with live reads ----------------------------------------------


class _Clock:
    def __init__(self) -> None:
        self.now = 1_800_000_000.0

    def __call__(self) -> float:
        return self.now


class Control:
    """flow-control as flow-api reaches it: the commands of the test run."""

    def __init__(self, reads: TrialReads) -> None:
        self.reads = reads
        self.sent: list[tuple[str, dict[str, Any]]] = []

    async def send(self, name: str, args: dict[str, Any], command_id: str) -> Any:
        self.sent.append((name, args))
        if name == "record_test_run":
            return {"recorded": True}
        return await self.reads.handlers()[name](args)


class Guard:
    def __init__(self, principal: Any) -> None:
        self.principal = principal

    def require(self, *_args: Any) -> None:
        return None

    def decide(self, *_args: Any) -> Any:
        return SimpleNamespace(allowed=True, obligations=frozenset())


@asynccontextmanager
async def _api(reads: TrialReads, target: StandIn) -> AsyncIterator[Any]:
    evaluator = Evaluator()

    async def manifest(provider: str) -> dict[str, Any]:
        if provider != "paperless":
            raise LookupError(provider)
        return MANIFEST

    async def history(_name: str) -> list[dict[str, Any]]:
        return []

    api = SimpleNamespace(
        interpreter=SimpleNamespace(evaluator=evaluator),
        control=Control(reads),
        _manifest=manifest,
        _actor=lambda call: call.principal.person_id,
        _wf=lambda folder, workflow="": (folder, workflow),
        environment=Environment("dev"),
        deployments=SimpleNamespace(history=history),
        declared_accounts=DeclaredAccounts(frozenset({ACCOUNT})),
    )
    # FLO-27-A5 as the API checks it for a draft (declared, right of use).
    api._account_selectable = types.MethodType(FlowApi._account_selectable, api)
    api._usable_accounts = types.MethodType(FlowApi._usable_accounts, api)
    stop = asyncio.Event()
    async with _stack(reads, target) as (remote, _):
        running = asyncio.create_task(remote.run(stop, drain_s=1.0))
        try:
            yield api
        finally:
            stop.set()
            await running
            evaluator.close()


def _call(text: str, trial_id: str, *, accounts: frozenset[str] = frozenset(), **body: Any) -> Any:
    principal = SimpleNamespace(subject=ANNA, person_id=ANNA, service_accounts=accounts)
    return SimpleNamespace(
        body={"definition": text, "input": {"number": "R-7"}, "trial": trial_id, **body},
        principal=principal,
        guard=Guard(principal),
        command="0" * 64,
        params={},
    )


@sync
async def test_a_test_run_reads_under_the_person_and_only_simulates_the_write() -> None:
    reads, custody, audit = _reads()
    target = StandIn()
    trial_id = await _open(custody)
    async with _api(reads, target) as api:
        status, result = await trial.test_run_definition(api, _call(RA1, trial_id))
    assert status == 200
    assert result["mode"] == "test" and result["outcome"] == "succeeded"
    steps = {s["step"].rsplit("/", 1)[-1]: s for s in result["steps"]}
    # The reading step shows the real input and output, read as Anna (FLO-06-A1).
    assert steps["lookup"]["state"] == "succeeded"
    assert steps["lookup"]["read"] is True
    assert steps["lookup"]["input"] == {"query": "R-7"}
    assert steps["lookup"]["output"] == {"title": "Application R-7", "pages": 2}
    # The writing step was never sent: it shows what it would send.
    assert steps["file"]["state"] == "would_send"
    assert steps["file"]["input"] == {"title": "Application R-7", "folder": "K1"}
    assert [(c["action"], c["sub"], c["aud"]) for c in target.calls] == [("search", ANNA, AUDIENCE)]
    # No document was created in K1.
    assert target.documents == []
    assert len(audit.rows) == 1


@sync
async def test_a_failing_step_3_is_red_in_plain_words_and_the_rest_not_reached() -> None:
    reads, custody, _ = _reads()
    target = StandIn()
    trial_id = await _open(custody)
    async with _api(reads, target) as api:
        _, result = await trial.test_run_definition(api, _call(BROKEN, trial_id))
    assert result["outcome"] == "failed"
    assert [(s["step"], s["state"]) for s in result["steps"]] == [
        ("first", "succeeded"),
        ("second", "succeeded"),
        ("third", "failed"),
    ]
    third = result["steps"][2]
    # Plain code and class; the message of the target never reaches the page.
    assert third["problem"] == {"code": "FLOW-TRIAL-READ-FAILED", "class": "permanent"}
    assert third["output"] is None
    assert "locked" not in json.dumps(result)
    assert result["not_reached"] == ["fourth", "done"]
    assert [c["action"] for c in target.calls] == ["search", "search", "fail"]


@sync
async def test_the_test_run_is_marked_and_counts_for_no_version() -> None:
    reads, custody, _ = _reads()
    target = StandIn()
    trial_id = await _open(custody)
    async with _api(reads, target) as api:
        _, result = await trial.test_run_definition(api, _call(RA1, trial_id))
        sent = [name for name, _ in api.control.sent]
        recorded = [args for name, args in api.control.sent if name == "record_test_run"]
    assert result["mode"] == "test"
    # Only the commands of a test run: no start, no run, no deployment.
    assert set(sent) == {"trial_read", "trial_read_wait", "record_test_run"}
    (entry,) = recorded
    assert entry["workflow"] == "application"
    assert entry["reads"] == 1 and entry["outcome"] == "succeeded"


@sync
async def test_without_a_trial_the_test_run_reads_samples_and_calls_nobody() -> None:
    reads, custody, _ = _reads()
    target = StandIn()
    async with _api(reads, target) as api:
        call = _call(RA1, "", samples={"lookup": {"output": {"title": "Sample"}}})
        del call.body["trial"]
        _, result = await trial.test_run_definition(api, call)
    assert result["steps"][0]["output"] == {"title": "Sample"}
    assert "read" not in result["steps"][0]
    assert target.calls == []


@pytest.mark.parametrize("text", [SERVICE, SERVICE_BLOCK])
@sync
async def test_a_person_without_the_right_of_use_reads_no_service_step(text: str) -> None:
    reads, custody, audit = _reads()
    target = StandIn()
    trial_id = await _open(custody)
    async with _api(reads, target) as api:
        _, result = await trial.test_run_definition(api, _call(text, trial_id))
        sent = [name for name, _ in api.control.sent]
    # The step is red in plain words: the person may not use the account.
    assert result["outcome"] == "failed"
    failed = result["steps"][-1]
    assert failed["step"].rsplit("/", 1)[-1] == "lookup"
    assert failed["problem"] == {"code": "FLOW-TRIAL-READ-REFUSED", "class": "identity"}
    # No read was queued, no token exchanged, the target never called.
    assert "trial_read" not in sent
    assert isinstance(reads.auth.exchange, Source)
    assert reads.auth.exchange.calls == []
    assert target.calls == [] and audit.rows == []


@pytest.mark.parametrize("text", [SERVICE, SERVICE_BLOCK])
@sync
async def test_a_person_with_the_right_of_use_reads_the_service_step_as_the_account(
    text: str,
) -> None:
    reads, custody, _ = _reads()
    target = StandIn()
    trial_id = await _open(custody)
    async with _api(reads, target) as api:
        _, result = await trial.test_run_definition(
            api, _call(text, trial_id, accounts=frozenset({ACCOUNT}))
        )
        queued = [args for name, args in api.control.sent if name == "trial_read"]
    assert result["outcome"] == "succeeded"
    (args,) = queued
    assert (args["identity_kind"], args["identity"]) == ("service", ACCOUNT)
    assert args["service_accounts"] == [ACCOUNT]
    assert [(c["action"], c["sub"]) for c in target.calls] == [("search", "sa-" + ACCOUNT)]


def test_the_trial_field_is_checked_at_the_boundary() -> None:
    with pytest.raises(ApiError):
        trial.request({"trial": "x"}, extra=frozenset({"trial"}))
    with pytest.raises(ApiError):
        trial.request({"trial": 7}, extra=frozenset({"trial"}))
    assert trial.request({"trial": "a" * 43}, extra=frozenset({"trial"}))["trial"] == "a" * 43
    # The browser never names a trial: the console's own fields exclude it.
    assert "trial" not in trial.FIELDS


@sync
async def test_a_reading_rest_action_of_a_catalog_link_gets_its_address() -> None:
    """ADR 0227: the job of a test run carries the address of the entry and
    the class of the draft as a run step's call does; nothing else changes."""
    reads, custody, _ = _reads()
    asked: list[tuple[str, str]] = []

    async def handover(provider: str, capability: str) -> dict[str, Any]:
        asked.append((provider, capability))
        return {"server": "paperless", "run_fields": ["data_class"]}

    reads.link_handover = handover
    reads.link_address = {"paperless": "https://paperless-api:8443"}.get
    trial_id = await _open(custody)
    await reads.handlers()["trial_read"](_args(trial_id))
    job = await reads.claim("worker/default/w1")
    assert job is not None
    assert asked == [("paperless", "search")]
    assert job["address"] == "https://paperless-api:8443"
    assert job["call"]["config"]["input"]["data_class"] == "internal"
    assert (job["kind"], job["effect"]) == (KIND, "read")


@sync
async def test_a_reading_step_of_a_test_run_never_names_the_account_of_the_gate() -> None:
    """ADR 0239: a reading step of a test run as a service account asks the
    registry without the account, so a REST action of an entry that offers
    service identities only stays refused with the right of use alone."""
    reads, custody, _ = _reads()
    asked: list[dict[str, Any]] = []

    async def refusal(*args: Any, **kwargs: Any) -> str:
        asked.append(kwargs)
        return "link_person"

    reads.link_refusal = refusal
    trial_id = await _open(custody)
    with pytest.raises(ApiError) as refused:
        await reads.handlers()["trial_read"](
            _args(trial_id, identity_kind="service", identity=ACCOUNT, service_accounts=[ACCOUNT])
        )
    assert (refused.value.code, refused.value.detail) == ("FLOW-TRIAL-READ-REFUSED", "link_person")
    assert asked and all("identity" not in kwargs for kwargs in asked)
    assert isinstance(reads.auth.exchange, Source)
    assert reads.auth.exchange.calls == []


@sync
async def test_a_read_the_link_refuses_at_the_claim_gets_no_token() -> None:
    """ADR 0239: the registry is asked again at the claim; what it allowed
    when the read was queued does not give a token if it refuses now."""
    reads, custody, _ = _reads()
    answers = iter(["", "link_person"])

    async def refusal(*args: Any, **kwargs: Any) -> str:
        return next(answers)

    reads.link_refusal = refusal
    trial_id = await _open(custody)
    queued = await reads.handlers()["trial_read"](
        _args(trial_id, identity_kind="service", identity=ACCOUNT, service_accounts=[ACCOUNT])
    )
    assert await reads.claim("worker/default/w1") is None
    assert isinstance(reads.auth.exchange, Source)
    assert reads.auth.exchange.calls == []
    done = await _until_done(reads, queued["read"])
    assert done["state"] == "failed"


# -- the context of the run for a provider that declares it (ADR 0230) ----------------------


@pytest.mark.parametrize("declares", [True, False])
@sync
async def test_a_declaring_provider_sees_that_a_call_belongs_to_a_test_run(
    declares: bool, caplog: pytest.LogCaptureFixture
) -> None:
    manifest = json.loads(json.dumps(MANIFEST))
    if declares:
        manifest["spec"]["run_context"] = True

    class Declared(Registry):
        async def target(self, provider: str) -> Target:
            return dataclasses.replace(await super().target(provider), approved_manifest=manifest)

    reads, custody, _ = _reads()
    reads.registry = Declared()
    trial_id = await _open(custody)
    await reads.handlers()["trial_read"](_args(trial_id))
    await reads.handlers()["trial_read"](
        _args(
            trial_id,
            identity_kind="service",
            identity=ACCOUNT,
            service_accounts=[ACCOUNT],
        )
    )
    with caplog.at_level(logging.DEBUG):
        jobs = [await reads.claim("worker/default/w1") for _ in range(2)]
    blocks = [job.get("run_context") for job in jobs if job is not None]
    if not declares:
        assert blocks == [None, None]
        return
    # No run record, no chain and no event: only what is there is stated.
    common = {"workflow": "application", "version": "sha256:" + "a" * 64, "test": True}
    assert blocks == [
        {**common, "identity": {"kind": "person", "subject": ANNA}},
        {**common, "identity": {"kind": "service", "subject": ACCOUNT}},
    ]
    assert all(run_context_valid(block) for block in blocks)
    assert ANNA not in caplog.text
