"""A model step in a test run (FL-05, FLO-06, FA-06; ADR 0222).

``llm@1`` writes, sends and deletes nothing outside the model gateway, so a
test run calls the model and the author sees its answer. It is the job kind
``trial_read`` of the worker protocol: flow-control checks the route of the
model for the data class of the draft when it queues the step and again at
the claim, caps the answer and hands out no token; the worker calls its
local ``llm`` executor (the gateway in a deployment). ``llm.tools@1`` stays
refused, because its tools may write.

The test drives flow-control's commands and worker protocol and a remote
worker with a recording executor, in one process and without a database.
"""

from __future__ import annotations

import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest
from test_exchange import sync
from test_trial_reads import (
    ACCOUNT,
    ASSERTIONS,
    AUDIENCE,
    Audit,
    Registry,
    _open,
    _TrialsOnly,
    _until_done,
    _WorkerPeer,
)
from test_trial_sign_in import ANNA, Redeemer, Source

from papaia_flow_engine.retry import Outcome
from papaia_flow_services.control_api import WorkerProtocol
from papaia_flow_services.declared_accounts import DeclaredAccounts
from papaia_flow_services.exchange import StepAuth
from papaia_flow_services.problems import ApiError
from papaia_flow_services.tokens import LeaseProofs
from papaia_flow_services.trial_reads import (
    KIND,
    MODEL_MAX_TOKENS,
    READ_REFUSED,
    VERSION,
    WRITE_REFUSED,
    TrialReads,
)
from papaia_flow_services.trial_sign_in import TrialCustody
from papaia_flow_services.worker import ControlClient, ProviderCaller, RemoteWorker, StepResult

ROUTED = "papaia-chat"


@dataclass
class Routes:
    """The model routes in force: ``papaia-chat`` up to ``internal``."""

    refusals: list[tuple[str, str]] = field(default_factory=list)
    withdrawn: bool = False

    def refusal(self, model: str, data_class: str) -> str:
        self.refusals.append((model, data_class))
        if self.withdrawn:
            return "model_route_forbidden"
        if model != ROUTED:
            return "model_route_unknown"
        return "" if data_class in ("public", "internal") else "model_class"

    def output_mode(self, model: str) -> str:
        return "json_schema"


@dataclass
class Model:
    """The ``llm`` executor of a worker: records each call, answers ``answer``."""

    answer: StepResult = field(
        default_factory=lambda: StepResult(
            Outcome.OK, {"text": "Weil sie zur Sonne wächst.", "model": ROUTED}
        )
    )
    calls: list[dict[str, Any]] = field(default_factory=list)

    async def __call__(self, call: dict[str, Any]) -> StepResult:
        self.calls.append(call)
        return self.answer


def _reads(
    routes: Routes | None, clock: Callable[[], float] = time.time
) -> tuple[TrialReads, TrialCustody, Audit]:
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
    reads = TrialReads(auth, Registry(), audit=audit, models=routes, clock=clock)
    return reads, custody, audit


def _protocol(reads: TrialReads) -> WorkerProtocol:
    return _TrialsOnly(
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
async def _stack(reads: TrialReads, model: Model | None) -> AsyncIterator[RemoteWorker]:
    control_http = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=_WorkerPeer(_protocol(reads).app())),
        base_url="https://control.flow.internal",
    )
    # No provider is reachable: a model step never calls one.
    provider_http = httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(599)))
    control = ControlClient(control_http)
    remote = RemoteWorker(
        control,
        ProviderCaller(control, provider_http),
        poll_s=0.01,
        local={} if model is None else {"llm": model},
    )
    try:
        yield remote
    finally:
        await control_http.aclose()
        await provider_http.aclose()


def _args(trial_id: str, **extra: Any) -> dict[str, Any]:
    return {
        "trial": trial_id,
        "subject": ANNA,
        "workflow": "meintest",
        "digest": "sha256:" + "a" * 64,
        "step": "llm",
        "type": "llm@1",
        "config": {"model": ROUTED, "prompt": "Warum ist die Banane krumm?"},
        "provider": "llm",
        "capability": None,
        "connection": None,
        "data_class": "internal",
        "identity_kind": "person",
        "identity": ANNA,
        "timeout_s": 120.0,
        "service_accounts": [],
        **extra,
    }


@sync
async def test_a_model_step_calls_the_model_and_the_author_sees_its_answer() -> None:
    routes = Routes()
    reads, custody, audit = _reads(routes)
    model = Model()
    trial_id = await _open(custody)
    queued = await reads.handlers()["trial_read"](_args(trial_id))
    async with _stack(reads, model) as remote:
        assert await remote.round() == 1
        await remote.idle()
    answer = await _until_done(reads, queued["read"])
    assert answer == {
        "state": "succeeded",
        "output": {"text": "Weil sie zur Sonne wächst.", "model": ROUTED},
    }
    (call,) = model.calls
    # The class of the draft and the cap of flow-control go to the gateway.
    assert call["data_class"] == "internal"
    assert call["llm"] == {"max_tokens": MODEL_MAX_TOKENS, "structured": "json_schema"}
    assert call["config"]["prompt"] == "Warum ist die Banane krumm?"
    assert call["execution"].startswith("trial:")
    # The route is checked when the step is queued and again at the claim.
    assert routes.refusals == [(ROUTED, "internal"), (ROUTED, "internal")]
    (row,) = audit.rows
    assert (row["audience"], row["result"], row["subject"]) == ("model-gateway", "allowed", ANNA)


@sync
async def test_the_claim_of_a_model_step_hands_out_no_token_and_no_target() -> None:
    reads, custody, _ = _reads(Routes())
    trial_id = await _open(custody)
    await reads.handlers()["trial_read"](_args(trial_id))
    job = await reads.claim("worker/default/w1")
    assert job is not None
    assert (job["kind"], job["version"], job["effect"]) == (KIND, VERSION, "read")
    assert (job["token"], job["context"], job["target"], job["connection"]) == (
        None,
        None,
        None,
        None,
    )
    assert job["call"]["type"] == "llm@1"


@pytest.mark.parametrize(
    ("asked", "cap"), [(50, 50), (10**6, MODEL_MAX_TOKENS), (True, MODEL_MAX_TOKENS)]
)
@sync
async def test_the_answer_of_a_model_step_is_capped(asked: Any, cap: int) -> None:
    reads, custody, _ = _reads(Routes())
    trial_id = await _open(custody)
    config = {"model": ROUTED, "prompt": "p", "max_tokens": asked}
    await reads.handlers()["trial_read"](_args(trial_id, config=config))
    job = await reads.claim("worker/default/w1")
    assert job is not None
    assert job["llm"]["max_tokens"] == cap


@pytest.mark.parametrize(
    ("model", "data_class", "reason"),
    [
        ("papaia-other", "internal", "model_route_unknown"),
        (ROUTED, "confidential", "model_class"),
    ],
)
@sync
async def test_a_model_the_routes_do_not_allow_is_never_queued(
    model: str, data_class: str, reason: str
) -> None:
    reads, custody, _ = _reads(Routes())
    trial_id = await _open(custody)
    config = {"model": model, "prompt": "p"}
    with pytest.raises(ApiError) as caught:
        await reads.handlers()["trial_read"](_args(trial_id, config=config, data_class=data_class))
    assert (caught.value.code, caught.value.detail) == (READ_REFUSED, reason)


@sync
async def test_without_known_routes_a_model_step_is_refused() -> None:
    reads, custody, _ = _reads(None)
    trial_id = await _open(custody)
    with pytest.raises(ApiError) as caught:
        await reads.handlers()["trial_read"](_args(trial_id))
    assert (caught.value.code, caught.value.detail) == (READ_REFUSED, "model_routes_unknown")


@sync
async def test_a_model_with_tools_is_refused_as_it_may_write() -> None:
    reads, custody, _ = _reads(Routes())
    trial_id = await _open(custody)
    with pytest.raises(ApiError) as caught:
        await reads.handlers()["trial_read"](_args(trial_id, type="llm.tools@1"))
    assert (caught.value.code, caught.value.detail) == (WRITE_REFUSED, "model_tools")


@sync
async def test_a_route_withdrawn_before_the_claim_ends_the_step_without_a_call() -> None:
    routes = Routes()
    reads, custody, audit = _reads(routes)
    model = Model()
    trial_id = await _open(custody)
    queued = await reads.handlers()["trial_read"](_args(trial_id))
    routes.withdrawn = True
    async with _stack(reads, model) as remote:
        assert await remote.round() == 0
    answer = await _until_done(reads, queued["read"])
    assert answer == {"state": "failed", "class": "model_route_forbidden", "code": READ_REFUSED}
    assert model.calls == []
    assert audit.rows[-1]["result"] == "denied"


@sync
async def test_the_plain_code_of_a_failed_model_call_reaches_the_author() -> None:
    reads, custody, _ = _reads(Routes())
    model = Model(
        StepResult(
            Outcome.NOT_SENT,
            {"class": "not_sent", "code": "FLOW-MODEL-UNREACHABLE", "model": ROUTED},
        )
    )
    trial_id = await _open(custody)
    queued = await reads.handlers()["trial_read"](_args(trial_id))
    async with _stack(reads, model) as remote:
        await remote.round()
        await remote.idle()
    answer = await _until_done(reads, queued["read"])
    assert answer == {"state": "failed", "class": "not_sent", "code": "FLOW-MODEL-UNREACHABLE"}


@sync
async def test_a_worker_without_a_model_executor_reports_a_refusal_without_a_call() -> None:
    reads, custody, _ = _reads(Routes())
    trial_id = await _open(custody)
    queued = await reads.handlers()["trial_read"](_args(trial_id))
    async with _stack(reads, None) as remote:
        await remote.round()
        await remote.idle()
    answer = await _until_done(reads, queued["read"])
    assert answer["state"] == "failed"
    assert answer["class"] == "trial_write"
