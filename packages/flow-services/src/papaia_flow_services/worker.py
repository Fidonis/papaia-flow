"""Remote worker: executes steps, no database connection (OP-13, B-04; ADR 0036).

The worker claims steps from ``flow-control`` over mTLS with its worker
certificate, writes the attempt mark directly before the call (AR-13), keeps
the lease alive with heartbeats (GW-20) and reports the outcome. Provider
actions are called

* directly: ``POST <endpoint>/v1/actions/<action>`` over mTLS; the worker
  verifies that the server certificate is the one of the provider of the
  step (``<id>.provider.flow.internal``), the provider sees the worker
  certificate (T-67);
* or over the back channel (AR-61) when the registry says so: the job goes
  through ``flow-control`` and the worker waits for the answer.

Asynchronous actions get a one-time callback (P-29); the worker waits for it
until the deadline of the step. A refused connection counts as ``not_sent``
(spec change 6); a timeout or broken connection after sending as
``unknown_outcome``.

Reading steps of a test run (job kind ``trial_read``, ADR 0180) are claimed
with ``trials/claim`` and called the same way, directly and synchronously,
with one attempt. The worker refuses a claim whose block does not only read:
nothing is sent and the refusal is reported. A model step of a test run
(ADR 0222) is the same job kind; it goes to the local ``llm`` executor with
the answer cap and data class of the claim.

Planned stop (OP-20, B-07): on SIGTERM the worker stops claiming, lets the
running steps finish within the drain time and then exits. A step that does
not finish in time keeps its mark; the reaper decides by repeatability.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import datetime as dt
import logging
import os
import re
import signal
import ssl
import time
from collections.abc import Awaitable, Callable, Collection
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from papaia_flow_contract import link, tracing
from papaia_flow_contract.actions import execution_id
from papaia_flow_contract.context import HEADER as CONTEXT_HEADER
from papaia_flow_contract.metrics import LabelRefusedError, check_value
from papaia_flow_contract.pki import provider_dns
from papaia_flow_contract.tls import client_context
from papaia_flow_definition.mcp import effective_type, mcp_refused
from papaia_flow_definition.schema import MODEL_TYPES
from papaia_flow_engine.interface import HEARTBEAT_S, SYNC_STEP_MAX_S, WORKER_CONCURRENCY
from papaia_flow_engine.retry import Outcome
from papaia_flow_services import (
    connection_use,
    platform_halt,
    security_profile,
    trace_codes,
    wiring,
)
from papaia_flow_services.language_model import (
    REFUSAL_CODES,
    Complete,
    run_cases,
    standin_complete,
)
from papaia_flow_services.observability import Telemetry
from papaia_flow_services.trace_content import of_call
from papaia_flow_services.trace_preparation import ASK_S, Preparation
from papaia_flow_services.trial_reads import KIND as TRIAL_KIND
from papaia_flow_services.trial_reads import MODEL_TYPE as TRIAL_MODEL_TYPE
from papaia_flow_services.trial_reads import VERSION as TRIAL_VERSION

log = logging.getLogger("papaia.flow.worker")

JOB_WAIT_S = 25.0
_CLASSES = {o.value for o in Outcome} - {"ok", "not_sent"}
# The target refused the identity of the step (FLO-27-A3): the run ends in
# plain words and never tries another identity.
TARGET_FORBIDDEN = "FLOW-TARGET-FORBIDDEN"
# The shape of a reason code of a provider's refusal (SDK, FLOW-112).
REASON = re.compile(r"[a-z][a-z0-9_]{1,63}")
_HTTP_FORBIDDEN = 403
# The service every action of a provider is sent as (ADR 0237).
PROVIDERS = "flow-provider"


@dataclass(frozen=True)
class ActionRun:
    """An action a provider was called for: its time in Unix nanoseconds, the
    outcome of the span and ``error.type`` (ADR 0240). Nothing in it is a word
    of the provider."""

    start_ns: int
    end_ns: int
    outcome: str
    error_type: str


@dataclass(frozen=True)
class StepResult:
    outcome: Outcome
    output: Any = None
    retry_after: float | None = None
    # Only when a provider got the call.
    ran: ActionRun | None = None


LocalExecutor = Callable[[dict[str, Any]], Awaitable[StepResult]]


class ControlError(RuntimeError):
    def __init__(self, status: int, reason: str) -> None:
        super().__init__(f"{status} {reason}")
        self.status = status
        self.reason = reason


@dataclass
class ControlClient:
    """Worker protocol client (``/worker/v1``)."""

    http: httpx.AsyncClient

    async def post(self, path: str, body: dict[str, Any], limit_s: float = 10.0) -> Any:
        r = await self.http.post(f"/worker/v1/{path}", json=body, timeout=limit_s)
        if r.status_code == 204:  # noqa: PLR2004
            return None
        if r.status_code >= 400:  # noqa: PLR2004
            try:
                reason = str(r.json().get("reason", ""))
            except ValueError:
                reason = r.text[:100]
            raise ControlError(r.status_code, reason)
        return r.json()


def answer_result(answer: dict[str, Any] | None) -> StepResult:
    """Outcome of an ``ActionAnswer`` (AR-57)."""
    if not isinstance(answer, dict):
        return StepResult(Outcome.UNKNOWN_OUTCOME, {"class": "unknown_outcome"})
    status = answer.get("status")
    if status == "succeeded":
        return StepResult(Outcome.OK, answer.get("output"))
    if status == "failed":
        error = answer.get("error") or {}
        cls = str(error.get("class", "permanent"))
        outcome = Outcome(cls) if cls in _CLASSES else Outcome.PERMANENT
        output = {"class": cls, "message": error.get("message")}
        message = error.get("message")
        if isinstance(message, str) and REASON.fullmatch(message):
            # A refusal names its reason code as the message (FLOW-112); the
            # run page shows it next to the class. Free text is no reason.
            output["reason"] = message
        if cls == "forbidden":
            output["code"] = TARGET_FORBIDDEN
        return StepResult(outcome, output, error.get("retry_after_s"))
    return StepResult(Outcome.UNKNOWN_OUTCOME, {"class": "unknown_outcome", "status": status})


def called(result: StepResult, opened: int, said: str | None = None) -> StepResult:
    """``result`` of a call a provider got, open since ``opened``. ``said``: when
    the action ran, as the provider has it. Its error class counts only if
    the contract names it."""
    outcome, error = tracing.OK, ""
    if result.outcome is not Outcome.OK:
        output = result.output if isinstance(result.output, dict) else {}
        named = str(output.get("class"))
        error = named if named in tracing.ERROR_CLASSES else tracing.OTHER
        outcome = tracing.outcome_of(error)
    start, end = tracing.action_time(said, opened, max(opened, time.time_ns()))
    return dataclasses.replace(result, ran=ActionRun(start, end, outcome, error))


STANDIN_LLM_TEXT = "Stand-in summary: fixed text, no model was called."


def standin_executors(names: str, llm_text: str = STANDIN_LLM_TEXT) -> dict[str, LocalExecutor]:
    """Stand-ins for built-in types whose real providers arrive with M4.

    ``llm`` answers a fixed text and never calls a model; ``notify`` logs the
    recipients and the length of the text and delivers nothing. Selected by
    ``FLOW_WORKER_STANDINS`` (comma separated); used by R3 in the dev stack.
    """

    async def notify(call: dict[str, Any]) -> StepResult:
        config = call.get("config") or {}
        text = str(config.get("text", ""))
        log.info("notify stand-in: run %s step %s", call.get("run_id"), call.get("step_id"))
        return StepResult(
            Outcome.OK, {"delivered": False, "to": config.get("to"), "chars": len(text)}
        )

    known: dict[str, LocalExecutor] = {"llm": llm_executor(standin_complete(llm_text))}
    known["notify"] = notify
    chosen = [n.strip() for n in names.split(",") if n.strip()]
    unknown = sorted(set(chosen) - set(known))
    if unknown:
        raise ValueError(f"no stand-in for {', '.join(unknown)}")
    out = {n: known[n] for n in chosen}
    if "llm" in out:
        # The stand-in answers a round of llm.tools@1 with text alone (ADR 0192).
        out["llm.tools"] = out["llm"]
    return out


def llm_executor(complete: Complete) -> LocalExecutor:
    """``llm@1`` through ``complete`` (the gateway, or the stand-in) with
    the answer cap flow-control handed out with the step (ADR 0084)."""

    async def llm(call: dict[str, Any]) -> StepResult:
        config = call.get("config") or {}
        admitted = call.get("llm") or {}
        cap = admitted.get("max_tokens", config.get("max_tokens"))
        if "structured" in admitted:
            # How the alias takes an output schema, from the platform catalog (FL-32).
            config = {**config, "structured": admitted["structured"]}
        # The class of the run as flow-control handed it with the call, from
        # the deployed workflow; never from the step's input (ISB-T61).
        answer = await complete(
            config, int(cap) if isinstance(cap, int) else None, call.get("data_class")
        )
        return StepResult(answer.outcome, answer.output, answer.retry_after)

    return llm


def _action(step_type: str) -> tuple[str, str] | None:
    base = step_type.split("@", 1)[0]
    if "/" not in base:
        return None
    provider, action = base.split("/", 1)
    return provider, action


@dataclass
class ProviderCaller:
    """Calls provider actions directly or over the back channel."""

    control: ControlClient
    http: httpx.AsyncClient
    callback_wait_s: float = JOB_WAIT_S

    async def call(self, step: dict[str, Any], proof: str) -> StepResult:
        call = step["call"]
        target = step.get("target")
        if step.get("refused") == "token_unavailable":
            # The IdP could not issue the step token: nothing was sent (ADR 0056).
            return StepResult(Outcome.NOT_SENT, {"class": "not_sent"})
        if step.get("refused"):
            # Refused by flow-control at the claim (SE-16), e.g. ``connection``.
            error = {"class": str(step["refused"])}
            if error["class"] in link.REFUSAL_CODES:
                # A link of an add-on (ADR 0115): the typed error a try catches.
                error["code"] = link.REFUSAL_CODES[error["class"]]
            elif error["class"] in connection_use.CODES:
                # The connection registry did not answer (PLT-53-A3), or the
                # connection is not shared with the run (ADR 0158).
                error["code"] = connection_use.CODES[error["class"]]
            return StepResult(Outcome.PERMANENT, error)
        config = call.get("config") or {}
        # ADR 0075: an ``mcp@1`` step calls the tool as an action of the server.
        names = _action(effective_type(str(call["type"]), config))
        if target is None or names is None:
            return StepResult(Outcome.PERMANENT, {"class": "unknown_provider"})
        deadline = dt.datetime.fromisoformat(step["deadline"])
        execution = call.get("execution")
        body: dict[str, Any] = {
            # A test run's read has its own execution id (ADR 0180), a run step that of its attempt.
            "execution_id": str(execution)
            if isinstance(execution, str)
            else execution_id(int(call["run_id"]), str(call["step_id"]), int(call["attempt"])),
            "idempotency_key": call["idempotency_key"],
            "deadline": deadline.isoformat(),
            "input": config.get("input", {}) if isinstance(config, dict) else {},
        }
        connection = step.get("connection")
        if isinstance(connection, dict):
            # Name, settings (ADR 0089) and, if any, the one-time secret
            # reference; the worker never holds a secret value (SE-93, P-41).
            body["connection"] = {
                k: str(connection[k]) for k in ("name", "secret_ref") if connection.get(k)
            }
            if isinstance(connection.get("config"), dict):
                body["connection"]["config"] = connection["config"]
        # Named by flow-control, never by a step, its input or a connection:
        # the internal target of a delivery of an approved notification
        # channel (ADR 0120), the address of a catalog entry for a REST
        # action of its link (ADR 0227).
        body |= {k: step[k] for k in ("internal_target", "address") if isinstance(step.get(k), str)}
        if isinstance(step.get("run_context"), dict):
            # The context of the run, for a provider that declares it: stated
            # by flow-control beside the call, never read from it (ADR 0230).
            body["run_context"] = step["run_context"]
        callback_id = None
        if names[1] in target.get("async_actions", []):
            cb = await self.control.post("callbacks", {"proof": proof})
            callback_id = cb["id"]
            body["callback"] = {"url": cb["url"], "token": cb["token"]}
        if target["reach"] == "back_channel":
            result = await self._back_channel(names[1], body, proof, deadline)
        else:
            result = await self._direct(
                target,
                names[1],
                body,
                step.get("token"),
                deadline,
                context=step.get("context"),
                trace=step.get("traceparent"),
            )
        if (
            result.outcome is Outcome.OK
            and isinstance(result.output, dict)
            and result.output.get("status") == "accepted"
        ):
            answered = await self._wait_callback(callback_id, proof, deadline)
            return dataclasses.replace(answered, ran=result.ran)
        return result

    async def _direct(  # noqa: PLR0911 - one return per answer kind
        self,
        target: dict[str, Any],
        action: str,
        body: dict[str, Any],
        token: str | None,
        deadline: dt.datetime,
        *,
        context: str | None = None,
        trace: str | None = None,
    ) -> StepResult:
        endpoint = target.get("endpoint")
        if not endpoint:
            return StepResult(Outcome.PERMANENT, {"class": "no_endpoint"})
        headers = {"Idempotency-Key": body["idempotency_key"]}
        if token:
            headers["Authorization"] = "Bearer " + token
        if token and context:
            headers[CONTEXT_HEADER] = context  # SE-06, bound to the token
        if tracing.TraceContext.parse(trace) is not None:
            headers[tracing.HEADER] = str(trace)  # OP-29: the span of the step
        remaining = max(0.001, (deadline - dt.datetime.now(dt.UTC)).total_seconds())
        opened = time.time_ns()
        try:
            r = await self.http.post(
                f"{endpoint.rstrip('/')}/v1/actions/{action}",
                json=body,
                headers=headers,
                timeout=remaining,
                extensions={"sni_hostname": provider_dns(target["provider"])},
            )
        except httpx.ConnectError:
            return StepResult(Outcome.NOT_SENT, {"class": "not_sent"})
        except httpx.HTTPError as exc:
            broken = {"class": "unknown_outcome", "error": type(exc).__name__}
            return called(StepResult(Outcome.UNKNOWN_OUTCOME, broken), opened)
        return called(self._answered(r), opened, r.headers.get(tracing.ACTION_TIME))

    @staticmethod
    def _answered(r: httpx.Response) -> StepResult:
        if r.status_code == 202:  # noqa: PLR2004
            return StepResult(Outcome.OK, {"status": "accepted"})
        if r.status_code == 200:  # noqa: PLR2004
            return answer_result(r.json())
        if r.status_code >= 500:  # noqa: PLR2004
            return StepResult(
                Outcome.UNKNOWN_OUTCOME, {"class": "unknown_outcome", "http": r.status_code}
            )
        if r.status_code == _HTTP_FORBIDDEN:
            return StepResult(
                Outcome.FORBIDDEN, {"class": "forbidden", "http": 403, "code": TARGET_FORBIDDEN}
            )
        return StepResult(Outcome.PERMANENT, {"class": "permanent", "http": r.status_code})

    async def _back_channel(
        self, action: str, body: dict[str, Any], proof: str, deadline: dt.datetime
    ) -> StepResult:
        opened = time.time_ns()
        job = await self.control.post("jobs", {"proof": proof, "action": action, "call": body})
        while True:
            answer = await self.control.post(
                "jobs/wait",
                {"proof": proof, "id": job["id"], "wait": JOB_WAIT_S},
                limit_s=JOB_WAIT_S + 10,
            )
            state = answer["state"]
            if state is None:
                continue
            if state == "answered":
                inner = answer["answer"] or {}
                if inner.get("status") == "accepted":
                    return called(StepResult(Outcome.OK, {"status": "accepted"}), opened)
                return called(answer_result(inner), opened)
            if state == "provider_unavailable":
                return StepResult(Outcome.PERMANENT, {"class": "provider_unavailable"})
            if state == "reassign":
                return StepResult(Outcome.RETRYABLE, {"class": "retryable", "detail": "lease lost"})
            return StepResult(Outcome.UNKNOWN_OUTCOME, {"class": "unknown_outcome", "state": state})

    async def _wait_callback(
        self, callback_id: str | None, proof: str, deadline: dt.datetime
    ) -> StepResult:
        if callback_id is None:
            return StepResult(
                Outcome.UNKNOWN_OUTCOME,
                {"class": "unknown_outcome", "detail": "accepted without callback"},
            )
        while True:
            answer = await self.control.post(
                "callbacks/wait",
                {"proof": proof, "id": callback_id, "wait": self.callback_wait_s},
                limit_s=self.callback_wait_s + 10,
            )
            if answer["state"] == "answered":
                return answer_result(answer["answer"])
            if answer["state"] == "expired":
                return StepResult(
                    Outcome.UNKNOWN_OUTCOME, {"class": "unknown_outcome", "detail": "no callback"}
                )


@dataclass
class RemoteWorker:
    control: ControlClient
    caller: ProviderCaller
    slots: int = WORKER_CONCURRENCY
    poll_s: float = 1.0
    heartbeat_s: float = HEARTBEAT_S
    local: dict[str, LocalExecutor] = field(default_factory=dict)
    # Test-set runs of the release gate (ADR 0083): the same model call as
    # the llm steps; None: this worker takes no test-set run.
    evaluate: Complete | None = None
    # Step metrics and spans (OP-27, OP-29); without it the trace context is
    # still passed to the provider.
    telemetry: Telemetry | None = None
    # Deliveries of notifications (ADR 0113): this worker reaches the
    # providers of the channels and takes due deliveries from flow-control.
    notifications: bool = False
    # Halt of the whole platform (FL-40, ADR 0134): checked before each claim
    # round and each step; None: Flow runs outside a platform.
    halt: platform_halt.HaltWatch | None = None
    # Reading steps of test runs (ADR 0180); off when flow-control has none.
    trial_reads: bool = True
    _tasks: set[asyncio.Task[None]] = field(default_factory=set)
    _orphans: set[asyncio.Task[StepResult]] = field(default_factory=set)

    def __post_init__(self) -> None:
        # The contents of spans in debug, looked through beside the steps.
        self._contents = Preparation(self._send_later, self._known)
        if self.telemetry is None:
            self._tracer = tracing.Tracer("flow-worker")
            return
        self._tracer = self.telemetry.tracer
        if self._tracer.exporter is not None:
            self._tracer.exporter.modes = self._modes
        reg = self.telemetry.registry
        self._steps = reg.counter(
            "flow_steps_total", "Steps executed by this worker.", ["step_type", "outcome"]
        )
        self._seconds = reg.histogram(
            "flow_step_seconds", "Duration of a step on this worker.", labels=["outcome"]
        )

    def _observe(self, step_type: str, outcome: str, seconds: float) -> None:
        if self.telemetry is None:
            return
        try:
            label = check_value(step_type)
        except LabelRefusedError:
            label = "other"
        self._steps.inc(step_type=label, outcome=outcome)
        self._seconds.observe(seconds, outcome=outcome)

    async def _execute(self, step: dict[str, Any], proof: str) -> StepResult:
        call = step["call"]
        base = str(call["type"]).split("@", 1)[0]
        refused = step.get("refused")
        if base in self.local and refused:
            # Refused at the claim (FA-06 route, ADR 0084 budget): nothing is called.
            return StepResult(
                Outcome.PERMANENT, {"class": str(refused), "code": REFUSAL_CODES.get(str(refused))}
            )
        if base in self.local:
            return await self.local[base]({**call, "llm": step.get("llm")})
        if mcp_refused(str(call["type"]), call.get("config") or {}):
            # ADR 0072: flow-control halts such a step at the claim; the worker
            # checks again and sends nothing.
            return StepResult(Outcome.PERMANENT, {"class": "unapproved"})
        if "/" in base or base == "mcp":
            return await self.caller.call(step, proof)
        return StepResult(Outcome.PERMANENT, {"class": "unsupported_step_type", "type": base})

    async def _keep_alive(self, path: str, proof: str) -> str:
        """Heartbeats until the lease is lost or ``abort`` comes; returns why it ended."""
        while True:
            await asyncio.sleep(self.heartbeat_s)
            try:
                status = await self.control.post(path, {"proof": proof})
            except ControlError as exc:
                if exc.status == 409:  # noqa: PLR2004 - lease lost
                    return "lease_lost"
                continue
            except httpx.HTTPError:
                continue  # flow-control briefly away; the lease covers it
            if status["status"] == "abort":
                return "aborted"

    async def _guarded(self, path: str, proof: str, coro: Awaitable[StepResult]) -> StepResult:
        """Run the call while the heartbeat holds the lease.

        On ``abort`` (kill switch, deadline) or a lost lease the call is
        cancelled and not waited for: its outcome is unknown.
        """
        work: asyncio.Task[StepResult] = asyncio.ensure_future(coro)
        beat = asyncio.ensure_future(self._keep_alive(path, proof))
        try:
            await asyncio.wait({work, beat}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            if not work.done():
                work.cancel()
                self._orphans.add(work)
                work.add_done_callback(self._orphans.discard)
            beat.cancel()
        if not work.done() or work.cancelled():
            reason = beat.result() if beat.done() and not beat.cancelled() else "aborted"
            return StepResult(
                Outcome.UNKNOWN_OUTCOME, {"class": "unknown_outcome", "detail": reason}
            )
        exc = work.exception()
        if exc is not None:  # the call may have had an effect
            return StepResult(
                Outcome.UNKNOWN_OUTCOME, {"class": "unknown_outcome", "error": type(exc).__name__}
            )
        return work.result()

    async def _traced(
        self, path: str, step: dict[str, Any], proof: str, *, fresh: bool = True
    ) -> StepResult:
        """One attempt as the span ``flow.step`` below the run, and the call
        in it of a model (``chat``) or of a tool a model asked for
        (``execute_tool``) as a span below that (ADR 0237). The provider
        continues the innermost one. What the spans say of the definition
        comes from flow-control with the claim. ``fresh``: a step without a
        trace starts one for the provider."""
        parent = tracing.TraceContext.parse(step.get("traceparent"))
        given = step.get("trace")
        names = given if isinstance(given, dict) else {}
        call = step["call"]
        base = str(call["type"]).split("@", 1)[0]
        # Never from the configuration: it is rendered with data of the run.
        calls = "/" in base or base == "mcp"
        provider, action = names.get("provider"), names.get("action")
        attributes: dict[str, Any] = {
            "flow.workflow": names.get("workflow"),
            "flow.step_id": names.get("step_id"),
            "flow.step_type": None if "/" in base and not action else base,
            "flow.attempt": call.get("attempt"),
        }
        inner: tuple[str, dict[str, Any]] | None = None
        if calls:
            attributes |= {"flow.provider": provider, "flow.action": action}
            if "tool" in names:
                inner = (tracing.TOOL, {"gen_ai.tool.name": names["tool"]})
            else:
                # The step is the call of this one tool and says so itself.
                attributes |= {
                    "gen_ai.operation.name": tracing.TOOL,
                    "gen_ai.tool.name": f"{provider}/{action}" if action else None,
                }
        elif base in MODEL_TYPES and not step.get("refused"):
            # Refused at the claim: no model is called.
            inner = (tracing.CHAT, {"gen_ai.request.model": names.get("model")})

        # Only flow-control knows that the trace is the run's own; any other
        # one does not leave Flow, nor does a provider get it to send it on.
        own = isinstance(given, dict)
        passed = own or self._tracer.exporter is None
        if parent is None and not fresh:
            passed = False

        async def execute(context: tracing.TraceContext) -> StepResult:
            header = context.header if passed else None
            result = await self._guarded(
                path, proof, self._execute({**step, "traceparent": header}, proof)
            )
            if own and parent is not None and result.ran is not None:
                self._ran(context, result.ran, names, run)
            return result

        run = int(call.get("run_id") or 0)
        # In debug the span of the call itself waits for its content.
        debug = own and parent is not None and "content" in names
        waits = debug and inner is None and calls
        result: StepResult | None = None
        try:
            with self._tracer.span(
                tracing.STEP, parent, tracing.CLIENT, attributes, export=own and not waits, run=run
            ) as span:
                result = await self._inner(
                    span, inner, execute, names, step, own=own and parent is not None, debug=debug
                )
                self._end(span, result)
        finally:
            if waits:
                self._prepare(span, names, step, result)
        return result

    async def _inner(  # noqa: PLR0913 - the facts of one call
        self,
        span: tracing.Span,
        inner: tuple[str, dict[str, Any]] | None,
        execute: Callable[[tracing.TraceContext], Awaitable[StepResult]],
        names: dict[str, Any],
        step: dict[str, Any],
        *,
        own: bool,
        debug: bool,
    ) -> StepResult:
        """The call itself, with a span of its own below the step if ``inner``."""
        if inner is None:
            return await execute(span.context)
        name, more = inner
        more["gen_ai.operation.name"] = name
        result: StepResult | None = None
        try:
            with self._tracer.span(
                name,
                span.context,
                tracing.CLIENT,
                more,
                export=own and not debug,
                run=span.run,
            ) as called:
                result = await execute(called.context)
                self._end(called, result)
        finally:
            if debug:
                self._prepare(called, names, step, result)
        return result

    def _send_later(self, span: tracing.Span) -> None:
        self._tracer.add(span)

    def _prepare(
        self,
        span: tracing.Span,
        names: dict[str, Any],
        step: dict[str, Any],
        result: StepResult | None,
    ) -> None:
        """A span that has ended, in debug (ADR 0242): it is sent once what went
        into its call and came out of it was looked through. Never an error."""
        call = None
        if result is not None and not step.get("refused"):
            connection = step.get("connection") or {}
            try:
                call = of_call(
                    step["call"],
                    names.get("content"),
                    model=span.name == tracing.CHAT,
                    output=result.output,
                    succeeded=result.outcome is Outcome.OK,
                    settings=connection.get("config"),
                    given_with=(
                        connection.get("secret_ref"),
                        step.get("token"),
                        step.get("context"),
                    ),
                )
            except Exception as exc:  # noqa: BLE001 - a trace never stops a step
                log.warning("content of a span not recorded: %s", type(exc).__name__)
        if call is None:
            self._tracer.add(span)
        else:
            self._contents.add(span, call)

    def _ran(
        self, above: tracing.TraceContext, ran: ActionRun, names: dict[str, Any], run: int
    ) -> None:
        """The span of the action inside a provider. The worker sends it, in
        the name of the providers: only the worker can ask flow-control whether
        the run may leave one (ADR 0240)."""
        span = tracing.Span(
            tracing.ACTION,
            above.child(),
            above.span_id,
            tracing.SERVER,
            ran.start_ns,
            ran.end_ns,
            run=run,
        )
        for key in ("provider", "action"):
            if key in names:
                span.set(f"flow.{key}", names[key])
        span.end(ran.outcome, ran.error_type)
        self._tracer.add(span, PROVIDERS)

    async def _modes(self, runs: Collection[int]) -> dict[int, tracing.Mode]:
        """What the runs may leave at the collector now, from flow-control."""
        answer = await self.control.post(
            "trace-modes", {"runs": sorted(runs)}, limit_s=tracing.SEND_S
        )
        return {int(run): tracing.Mode(**mode) for run, mode in answer["modes"].items()}

    async def _known(self, run: int) -> dict[str, Any]:
        """The credentials the data of a run names, from flow-control."""
        answer = await self.control.post("trace-known", {"run": run}, limit_s=ASK_S)
        return answer if isinstance(answer, dict) else {}

    def _end(self, span: tracing.Span, result: StepResult) -> None:
        output = result.output if isinstance(result.output, dict) else {}
        halted = output.get("detail") == "aborted" and platform_halt.active(self.halt)
        span.end(*trace_codes.of_step(result.outcome.value, output, halted=halted))
        usage = output.get("usage")
        if span.name == tracing.CHAT and isinstance(usage, dict):
            span.set("gen_ai.usage.input_tokens", usage.get("prompt_tokens"))
            span.set("gen_ai.usage.output_tokens", usage.get("completion_tokens"))

    async def run_step(self, step: dict[str, Any]) -> None:
        proof = step["proof"]
        if platform_halt.active(self.halt):
            # Halted between claim and mark: no attempt, nothing is sent. The
            # run is paused by flow-control and continues after the halt.
            log.info("platform halt: step not started")
            return
        try:
            await self.control.post("mark", {"proof": proof})
        except ControlError as exc:
            log.info("mark refused: %s", exc.reason)  # paused or lease gone: no call
            return
        call = step["call"]
        step_type = str(call["type"]).split("@", 1)[0]
        started = time.monotonic()
        result = await self._traced("heartbeat", step, proof)
        self._observe(step_type, result.outcome.value, time.monotonic() - started)
        try:
            await self.control.post(
                "report",
                {
                    "proof": proof,
                    "outcome": result.outcome.value,
                    "output": result.output,
                    "retry_after": result.retry_after,
                },
            )
        except ControlError as exc:
            log.warning("report refused: %s", exc.reason)

    async def run_compensation(self, first: dict[str, Any]) -> None:
        proof = first["proof"]
        try:
            await self.control.post("compensations/mark", {"proof": proof})
        except ControlError as exc:
            log.info("compensation mark refused: %s", exc.reason)
            return
        step = first
        outputs: list[Any] = []
        ok = bool(step["ok"])
        while ok and step["call"] is not None:
            if (step.get("target") or {}).get("reach") == "back_channel":
                ok = False  # compensations go only directly in M1 (ADR 0036)
                break
            deadline = dt.datetime.now(dt.UTC) + dt.timedelta(seconds=SYNC_STEP_MAX_S)
            step = {**step, "deadline": deadline.isoformat()}
            result = await self._traced("compensations/heartbeat", step, proof, fresh=False)
            if result.outcome is not Outcome.OK:
                ok = False
                break
            outputs.append(result.output)
            step = await self.control.post(
                "compensations/next", {"proof": proof, "outputs": outputs}
            )
            ok = bool(step["ok"])
        try:
            await self.control.post("compensations/report", {"proof": proof, "ok": ok})
        except ControlError as exc:
            log.warning("compensation report refused: %s", exc.reason)

    async def run_evaluation(self, job: dict[str, Any]) -> None:
        """One test-set run (ADR 0083); a failed report leaves the run to
        another worker after its lease."""
        assert self.evaluate is not None  # noqa: S101 - claimed only with it
        results, standin = await run_cases(self.evaluate, list(job["cases"]))
        try:
            await self.control.post(
                "evaluations/report",
                {"id": job["id"], "token": job["token"], "results": results, "standin": standin},
            )
        except ControlError as exc:
            log.warning("evaluation report refused: %s", exc.reason)

    async def run_delivery(self, job: dict[str, Any]) -> None:
        """One delivery of a notification (ADR 0113): the provider action of
        its channel, called the way a step calls it. There is no heartbeat;
        a delivery whose report is lost ends with its lease as unknown."""
        step = {
            "call": job["call"],
            "target": job["target"],
            "connection": job["connection"],
            "deadline": job["deadline"],
            "token": job.get("token_bearer"),
            "context": job.get("context"),
        }
        if job.get("internal_target"):
            step["internal_target"] = job["internal_target"]
        try:
            result = await self.caller.call(step, "")
        except (ControlError, httpx.HTTPError) as exc:
            log.warning("delivery %s: %s", job["id"], type(exc).__name__)
            return
        output = result.output if isinstance(result.output, dict) else {}
        try:
            await self.control.post(
                "notifications/report",
                {
                    "id": job["id"],
                    "token": job["token"],
                    "outcome": result.outcome.value,
                    "error": output.get("class") if result.outcome is not Outcome.OK else None,
                },
            )
        except ControlError as exc:
            log.warning("delivery report refused: %s", exc.reason)

    async def run_trial_read(self, job: dict[str, Any]) -> None:
        """One reading step of a test run (ADR 0180): one attempt, the lease
        held by heartbeats. A claim of another kind or version, or of a block
        that does not only read, is refused before anything is sent."""
        proof = job.get("proof", "")
        if str(job["call"]["type"]).split("@", 1)[0] == TRIAL_MODEL_TYPE:
            await self.run_trial_model(job)
            return
        target = job.get("target") or {}
        action = _action(effective_type(str(job["call"]["type"]), job["call"].get("config") or {}))
        if (
            job.get("kind") != TRIAL_KIND
            or job.get("version") != TRIAL_VERSION
            or job.get("effect") != "read"
            or target.get("reach") != "direct"
            or action is None
            or action[1] in target.get("async_actions", [])
        ):
            log.warning("test run read refused: not a reading call")
            await self._trial_report(proof, StepResult(Outcome.PERMANENT, {"class": "trial_write"}))
            return
        if platform_halt.active(self.halt):
            return  # the lease ends, the deadline of the test run decides
        try:
            await self.control.post("trials/mark", {"proof": proof})
        except ControlError as exc:
            log.info("test run read mark refused: %s", exc.reason)
            return
        step = {**job, "refused": None}
        result = await self._guarded("trials/heartbeat", proof, self.caller.call(step, proof))
        await self._trial_report(proof, result)

    async def run_trial_model(self, job: dict[str, Any]) -> None:
        """One model step of a test run (ADR 0222): one attempt through the
        gateway with the answer cap and the data class flow-control handed
        out; nothing else is called. A worker without a model executor, or a
        claim that is not a reading one, reports a refusal without a call."""
        proof = job.get("proof", "")
        executor = self.local.get(TRIAL_MODEL_TYPE)
        if (
            job.get("kind") != TRIAL_KIND
            or job.get("version") != TRIAL_VERSION
            or job.get("effect") != "read"
            or executor is None
        ):
            log.warning("test run model step refused: no reading model call")
            await self._trial_report(proof, StepResult(Outcome.PERMANENT, {"class": "trial_write"}))
            return
        if platform_halt.active(self.halt):
            return  # the lease ends, the deadline of the test run decides
        try:
            await self.control.post("trials/mark", {"proof": proof})
        except ControlError as exc:
            log.info("test run model step mark refused: %s", exc.reason)
            return
        call = {**job["call"], "llm": job.get("llm")}
        result = await self._guarded("trials/heartbeat", proof, executor(call))
        await self._trial_report(proof, result)

    async def _trial_report(self, proof: str, result: StepResult) -> None:
        try:
            await self.control.post(
                "trials/report",
                {"proof": proof, "outcome": result.outcome.value, "output": result.output},
            )
        except ControlError as exc:
            log.warning("test run read report refused: %s", exc.reason)

    async def _trial_claim(self) -> int:
        try:
            answer = await self.control.post("trials/claim", {})
        except ControlError as exc:
            if exc.status != 404:  # noqa: PLR2004 - a flow-control without the job kind
                raise
            self.trial_reads = False
            return 0
        job = answer.get("trial_read") if isinstance(answer, dict) else None
        if not isinstance(job, dict):
            return 0
        self._spawn(self.run_trial_read(job))
        return 1

    def _spawn(self, coro: Awaitable[None]) -> None:
        task = asyncio.ensure_future(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def round(self) -> int:
        """One claim round; returns the number of started steps and compensations."""
        if platform_halt.active(self.halt):
            # No step, test-set run, delivery or compensation is taken (FL-40).
            return 0
        free = self.slots - len(self._tasks)
        started = 0
        if free > 0:
            claims = (await self.control.post("claim", {"slots": free}))["claims"]
            for step in claims:
                self._spawn(self.run_step(step))
            started += len(claims)
        if self.evaluate is not None and self.slots - len(self._tasks) > 0:
            job = (await self.control.post("evaluations/claim", {}))["evaluation"]
            if job is not None:
                self._spawn(self.run_evaluation(job))
                started += 1
        if self.notifications and self.slots - len(self._tasks) > 0:
            free = self.slots - len(self._tasks)
            for job in await self._deliveries(free):
                self._spawn(self.run_delivery(job))
                started += 1
        if self.trial_reads and self.slots - len(self._tasks) > 0:
            started += await self._trial_claim()
        if self.slots - len(self._tasks) > 0:
            comp = await self.control.post("compensations/claim", {})
            if comp.get("compensation", "absent") is not None and "proof" in comp:
                self._spawn(self.run_compensation(comp))
                started += 1
        return started

    async def _deliveries(self, free: int) -> list[dict[str, Any]]:
        """Due deliveries; a worker whose pool is not named for them
        (ADR 0113) stops asking and goes on with its steps."""
        try:
            claimed = await self.control.post("notifications/claim", {"slots": free})
        except ControlError as exc:
            if (exc.status, exc.reason) != (403, "pool_not_allowed"):
                raise
            log.warning("this pool delivers no notifications; not asking again")
            self.notifications = False
            return []
        deliveries: list[dict[str, Any]] = claimed["deliveries"]
        return deliveries

    async def idle(self) -> None:
        """Wait until every running step is reported."""
        while self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)

    async def run(self, stop: asyncio.Event, drain_s: float = SYNC_STEP_MAX_S) -> None:
        """Claim until ``stop``; then drain within ``drain_s`` (OP-20)."""
        while not stop.is_set():
            try:
                started = await self.round()
            except (ControlError, httpx.HTTPError) as exc:
                log.warning("claim round failed: %s", exc)
                started = 0
            if not started:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(stop.wait(), self.poll_s)
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self.idle(), drain_s)
        await self._contents.settle()
        for task in list(self._tasks):
            task.cancel()


def _ssl(env: dict[str, str], ca_key: str) -> ssl.SSLContext:
    return client_context(
        Path(env["FLOW_WORKER_CERT"]), Path(env["FLOW_WORKER_KEY"]), Path(env[ca_key])
    )


async def serve(env: dict[str, str]) -> None:  # pragma: no cover - process entry point
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    loop.add_signal_handler(signal.SIGTERM, stop.set)
    loop.add_signal_handler(signal.SIGINT, stop.set)
    async with (
        httpx.AsyncClient(
            base_url=env["FLOW_CONTROL_URL"], verify=_ssl(env, "FLOW_SERVICE_CA")
        ) as ctl,
        httpx.AsyncClient(verify=_ssl(env, "FLOW_PROVIDER_CA")) as providers,
        wiring.gateway_client(env) as gateway,
    ):
        control = ControlClient(ctl)
        local, evaluate = wiring.language_model(env, gateway)
        telemetry = Telemetry.from_env(env, "flow-worker")
        worker = RemoteWorker(
            control,
            ProviderCaller(control, providers),
            slots=int(env.get("FLOW_WORKER_SLOTS", str(WORKER_CONCURRENCY))),
            local=local,
            evaluate=evaluate,
            telemetry=telemetry,
            notifications=env.get("FLOW_WORKER_NOTIFICATIONS", "") == "1",
            halt=platform_halt.from_env(env),
        )
        async with telemetry.running():
            drain = float(env.get("FLOW_WORKER_DRAIN_S", str(SYNC_STEP_MAX_S)))
            await worker.run(stop, drain)


def main() -> None:  # pragma: no cover - process entry point
    logging.basicConfig(level=logging.INFO, format='{"level":"%(levelname)s","msg":"%(message)s"}')
    security_profile.enforce(os.environ)
    asyncio.run(serve(dict(os.environ)))
