"""Provider side and Flow client of the SDK for the contract ``v1alpha`` (part 1.7).

Extracted from the toolkit of the shipped providers (AR-35). The Flow side
is in :mod:`papaia_flow_sdk.client`, the buffer in :mod:`papaia_flow_sdk.buffer`.

* :func:`provider_app` builds the provider side (``/v1``) from a manifest and
  handler functions. It keeps the rules every provider follows: same answer
  for the same idempotency key, deadlines, error classes, no secrets in
  answers.
* :class:`SecretRedeemer` redeems the one-time secret reference of a call at
  the Flow side (SE-93, P-41; ADR 0053); the values stay in memory for the
  one call.

Every refusal of a call the SDK answers itself (an unknown action, a broken
body, a refused context assertion, a test run that would write, draining, a
deadline, a secret reference it cannot redeem) and every ``auth`` or
``forbidden`` of a handler leaves one warning line on the logger
``flow.provider``: ``call refused: action=<name> class=<class>
reason=<code>``. It never carries a value, a token, a reference or input. A
refusal of the SDK names the same reason code as the ``message`` of its
answer, so Flow can show it next to the error class (FLOW-112).

The SDK depends only on the contract documents (AR-51).
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import httpx
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from papaia_flow_contract_core import limits, sealing, spec, tracing
from papaia_flow_contract_core.context import HEADER as CONTEXT_HEADER
from papaia_flow_contract_core.context import AssertionRefusedError, ContextVerifier, is_trial_call
from papaia_flow_sdk.telemetry import TELEMETRY, ProviderTelemetry

FLOW_PREFIX = "/provider/v1"


class ActionFailure(Exception):  # noqa: N818 - part of the toolkit's vocabulary
    """Raised by an action handler; ``error_class`` is one of AR-57.

    ``nothing_sent`` says that the handler stopped before the call went to its
    target. Such an answer is not kept for the idempotency key of the
    call: the next attempt with the same key runs the handler again."""

    def __init__(self, error_class: str, message: str = "", *, nothing_sent: bool = False) -> None:
        if error_class not in limits.ERROR_CLASSES:
            raise ValueError(f"unknown error class {error_class!r}")
        super().__init__(message or error_class)
        self.error_class = error_class
        self.message = message
        self.nothing_sent = nothing_sent


# -- provider side -------------------------------------------------------------

ActionHandler = Callable[[Any, dict[str, Any]], Awaitable[Any]]
PollHandler = Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]
CheckHandler = Callable[[dict[str, Any]], Awaitable[None]]


# Reason codes of a refused redemption (the ``message`` of the answer).
NO_REDEEMER = "secret_unredeemable"
# A provider that declares the context of the run got a call without a valid
# one (ADR 0230): as long as the declaration is not approved, Flow sends none.
RUN_CONTEXT_MISSING = "run_context_missing"
REDEMPTION_REFUSED = "redemption_refused"
REDEMPTION_UNAVAILABLE = "redemption_unavailable"
REDEMPTION_UNREACHABLE = "redemption_unreachable"
SEALED_ANSWER_INVALID = "sealed_answer_invalid"
# The reason of an ``auth`` or ``forbidden`` raised by a handler: its message
# is the provider's text and may hold data, so it is never logged.
HANDLER = "action"


class RedemptionError(Exception):
    """A secret reference that could not be redeemed; ``reason`` is a code."""

    def __init__(self, error_class: str, reason: str) -> None:
        super().__init__(reason)
        self.error_class = error_class
        self.reason = reason


@dataclass
class SecretRedeemer:
    """Redeems a secret reference at flow-ingress over the provider's mTLS
    channel (``http`` carries the provider certificate and signs bodies).

    The request is signed with the key of the provider certificate; the
    answer is sealed to an ephemeral key that never leaves this object."""

    http: httpx.AsyncClient
    provider: str
    certificate_key: sealing.CertificateKey

    async def __call__(self, reference: str) -> dict[str, str]:
        values, _ = await self._redeem(reference)
        return values

    async def connection(
        self, subscription: str, epoch: int, clock: Callable[[], float] = time.time
    ) -> dict[str, Any]:
        """Name, settings and secrets of the connection of a leased
        subscription (ADR 0089). A trigger provider asks at every connection
        setup and keeps the values only for that setup (SE-93, P-09)."""
        reference = sealing.lease_reference(subscription, epoch, clock())
        values, answer = await self._redeem(reference)
        connection = answer.get("connection")
        if not isinstance(connection, dict):
            raise RedemptionError("auth", SEALED_ANSWER_INVALID)
        config = connection.get("config")
        return {
            "name": str(connection.get("name", "")),
            "config": dict(config) if isinstance(config, dict) else {},
            "secrets": values,
        }

    async def _redeem(self, reference: str) -> tuple[dict[str, str], dict[str, Any]]:
        private, request = sealing.redemption_request(reference, self.certificate_key)
        try:
            r = await self.http.post(FLOW_PREFIX + "/secret-redemptions", json=request)
        except httpx.HTTPError as exc:
            raise RedemptionError("retryable", REDEMPTION_UNREACHABLE) from exc
        if r.status_code >= 500:  # noqa: PLR2004
            raise RedemptionError("retryable", REDEMPTION_UNAVAILABLE)
        if r.status_code != 200:  # noqa: PLR2004
            raise RedemptionError("auth", REDEMPTION_REFUSED)
        try:
            answer = r.json()
            values = sealing.open_sealed(answer.get("sealed"), private, reference, self.provider)
        except (ValueError, AttributeError) as exc:
            raise RedemptionError("auth", SEALED_ANSWER_INVALID) from exc
        return values, answer if isinstance(answer, dict) else {}


@dataclass
class _Execution:
    answer: dict[str, Any]
    key: str


def _secrets(connection: Any) -> list[str]:
    if not isinstance(connection, dict) or not isinstance(connection.get("secrets"), dict):
        return []
    return [str(v) for v in connection["secrets"].values() if str(v)]


def _scrub(answer: dict[str, Any], secret_values: list[str]) -> dict[str, Any]:
    """No secret of the connection in an answer (AR-60 core)."""
    if not secret_values:
        return answer
    text = json.dumps(answer)
    for value in secret_values:
        text = text.replace(json.dumps(value)[1:-1], "[redacted]")
    scrubbed: dict[str, Any] = json.loads(text)
    return scrubbed


async def _redeem_secrets(
    call: dict[str, Any], redeem: Callable[[str], Awaitable[dict[str, str]]] | None
) -> dict[str, Any] | None:
    """Replace the secret reference of the call's connection by the values,
    in memory; a failed answer when it cannot be redeemed."""
    connection = call.get("connection")
    if not isinstance(connection, dict) or not connection.get("secret_ref"):
        return None
    if redeem is None:
        # The provider was started without a way to flow-ingress (FLOW-112).
        return _failed("auth", NO_REDEEMER)
    try:
        values = await redeem(str(connection["secret_ref"]))
    except RedemptionError as exc:
        return _failed(exc.error_class, exc.reason)
    rest = {k: v for k, v in connection.items() if k != "secret_ref"}
    call["connection"] = {**rest, "secrets": values}
    return None


log = logging.getLogger("flow.provider")
_TOKEN = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]{0,63}$")


def _shown(name: str) -> str:
    """A name for a log line: an action of the manifest, never other text."""
    return name if _TOKEN.fullmatch(name) else "?"


def _refusal(kind: str, name: str, error_class: str, reason: str) -> None:
    """The one warning line of a refused call or poll (FLOW-112)."""
    log.warning(
        "%s refused: %s=%s class=%s reason=%s",
        "call" if kind == "action" else "poll",
        kind,
        _shown(name),
        error_class,
        _shown(reason),
    )


def _refused(
    name: str, error_class: str, reason: str, message: str = "", status: int = 200
) -> JSONResponse:
    """A refusal of the SDK: logged once, answered with its reason code (or
    the fixed ``message`` the contract tests know)."""
    _refusal("action", name, error_class, reason)
    return JSONResponse(_failed(error_class, message or reason), status_code=status)


def _failed(error_class: str, message: str = "") -> dict[str, Any]:
    error: dict[str, Any] = {"class": error_class}
    if message:
        error["message"] = message[:1024]
    return {"status": "failed", "error": error}


async def _traced(  # noqa: PLR0913 - the facts of one call
    tel: ProviderTelemetry,
    *,
    provider: str,
    name: str,
    traceparent: str | None,
    work: Awaitable[Any],
    remaining: float,
    own: bool,
) -> tuple[dict[str, Any], bool]:
    """Run one action within its deadline, as a span that continues the
    worker's ``traceparent``, and count its outcome (OP-29, ADR 0081). Neither
    the span nor the counter carries input or output. The span is exported only
    if the worker marked the trace as the run's ``own`` (ADR 0237). Returns the answer and
    whether it is kept for the idempotency key."""
    keep = True
    parent = tracing.TraceContext.parse(traceparent)
    attributes = {"flow.provider": provider, "flow.action": name}
    with tel.tracer.span(tracing.ACTION, parent, tracing.SERVER, attributes, export=own) as span:
        try:
            answer = {"status": "succeeded", "output": await asyncio.wait_for(work, remaining)}
        except ActionFailure as exc:
            answer = _failed(exc.error_class, exc.message)
            keep = not exc.nothing_sent
            if exc.error_class in ("auth", "forbidden"):
                _refusal("action", name, exc.error_class, HANDLER)
        except TimeoutError:
            answer = _failed("unknown_outcome", "deadline passed during the call")
        outcome = answer["error"]["class"] if "error" in answer else "succeeded"
        known = outcome if outcome in tracing.ERROR_CLASSES else tracing.OTHER
        span.end(tracing.outcome_of(outcome), known)
    tel.action(name, outcome)
    return answer, keep


def _run_missing(call: dict[str, Any], *, wanted: bool) -> bool:
    """Whether a provider that declares the context of the run got a call
    without a valid one; a provider that does not declare it never sees one."""
    if wanted:
        return not spec.run_context_valid(call.get("run_context"))
    call.pop("run_context", None)
    return False


def _scopes(name: str, key: str, call: dict[str, Any]) -> tuple[str, ...]:
    """Where the answer for ``key`` is kept and looked for. Without a run
    context the action and the key; with one (ADR 0230) the chain of the run,
    so that a run another person continues finds the answer of the first
    attempt, then the workflow with the identity. Another workflow that names
    the same key finds neither."""
    block = call.get("run_context")
    if not isinstance(block, dict):
        return (name + "\x00" + key,)
    workflow, identity = block["workflow"], block["identity"]
    asked: list[list[Any]] = [["identity", workflow, identity["kind"], identity["subject"]]]
    if "first_run" in block:
        asked.insert(0, ["chain", workflow, block["first_run"]])
    return tuple("\x00".join((name, key, json.dumps(who))) for who in asked)


def provider_app(  # noqa: PLR0915 - one closure per route
    manifest: dict[str, Any],
    *,
    actions: dict[str, ActionHandler] | None = None,
    polls: dict[str, PollHandler] | None = None,
    check: CheckHandler | None = None,
    health: Callable[[], Awaitable[str]] | None = None,
    redeem: Callable[[str], Awaitable[dict[str, str]]] | None = None,
    context: ContextVerifier | None = None,
    context_mode: str = "enforce",
    forward_bearer: bool = False,
    telemetry: ProviderTelemetry | None = None,
) -> Starlette:
    """Provider side of the contract from handler functions.

    An action handler receives ``(input, call)`` and returns the output or
    raises :class:`ActionFailure`. It must itself make its effect idempotent
    for the idempotency key in ``call`` when it is ``idempotent`` across
    process restarts; within a process the app answers a repeated key from
    its memory without calling the handler again. The one answer it does not
    keep is an :class:`ActionFailure` with ``nothing_sent``: every attempt of
    a step brings the same key (ADR 0157), and this one did nothing yet.

    A call whose connection carries a ``secret_ref`` is redeemed with
    ``redeem`` before the handler runs; the handler finds the values in
    ``call["connection"]["secrets"]``. They are never written anywhere and
    never part of an answer.

    ``context`` verifies the context assertion of Flow (SE-06, ADR 0056)
    against the bearer token of the call. ``context_mode`` is ``enforce``
    unless set otherwise: a refused check answers ``auth`` with the code of
    the check. ``log`` only logs a failed check and ``off`` skips it; both
    must be chosen explicitly. A provider without ``context`` is no OIDC
    resource and never receives a run token (ADR 0056). The handler finds
    the verified claims in ``call["context"]``.

    A call of a test run of Flow (its execution id or its context assertion
    says so, ADR 0180) is answered only for an action the manifest declares
    as ``read``; any other is refused with ``forbidden`` before a handler runs.

    A manifest with ``run_context: true`` (ADR 0230) gets the context of the
    run with every call; a call without a valid one is refused with ``auth``
    and ``run_context_missing`` before a handler runs. The handler reads it with
    :func:`papaia_flow_sdk.runs.run_context`. The answers kept for a
    repeated idempotency key are then kept per workflow, for the chain of the
    run and for the identity. A
    provider that does not declare it never sees one.

    ``forward_bearer`` hands the bearer token of the call to the handler as
    ``call["bearer"]``, for a provider that acts at its target system with the
    run's identity (the MCP bridge, ADR 0075). Like a secret it is redacted
    from every answer.
    """
    if context_mode not in ("off", "log", "enforce"):
        raise ValueError(f"unknown context mode {context_mode!r}")
    errors = spec.manifest_errors(manifest)
    if errors:
        raise ValueError("invalid manifest: " + "; ".join(errors[:5]))
    actions = actions or {}
    polls = polls or {}
    declared = {a["name"] for a in manifest["spec"].get("actions", [])}
    reading = {a["name"] for a in manifest["spec"].get("actions", []) if a.get("effect") == "read"}
    if set(actions) != declared:
        raise ValueError(f"handlers {sorted(actions)} differ from the manifest {sorted(declared)}")
    wants_run = spec.declares_run_context(manifest)
    executions: dict[str, _Execution] = {}
    by_key: dict[str, str] = {}
    draining = False

    async def get_manifest(request: Request) -> Response:
        return JSONResponse(manifest)

    async def get_health(request: Request) -> Response:
        status = await health() if health else "ok"
        code = 200 if status != "unavailable" else 503
        return JSONResponse(
            {"status": status, "capability_hash": spec.manifest_digest(manifest)},
            status_code=code,
        )

    async def check_connection(request: Request) -> Response:
        body = await request.json()
        connection = body.get("connection", {}) if isinstance(body, dict) else {}
        try:
            if check is not None:
                await check(connection)
            answer: dict[str, Any] = {"status": "succeeded"}
        except ActionFailure as exc:
            answer = _failed(exc.error_class, exc.message)
        return JSONResponse(_scrub(answer, _secrets(connection)))

    async def call_action(request: Request) -> Response:  # noqa: PLR0911, PLR0912 - one answer per case
        name = request.path_params["name"]
        if name not in actions:
            return _refused(name, "not_found", "unknown_action", f"no action {name}", 404)
        key = request.headers.get("idempotency-key", "")
        try:
            call = await request.json()
        except json.JSONDecodeError:
            return _refused(name, "invalid_input", "body_not_json", "body is not JSON", 400)
        if not isinstance(call, dict) or not key or call.get("idempotency_key") != key:
            return _refused(
                name,
                "invalid_input",
                "idempotency_key",
                "idempotency key missing or different",
                400,
            )
        if context is not None and context_mode != "off":
            auth = request.headers.get("authorization", "")
            bearer = auth[7:] if auth.startswith("Bearer ") else ""
            try:
                call["context"] = context.verify(request.headers.get(CONTEXT_HEADER), bearer)
            except AssertionRefusedError as exc:
                if context_mode == "enforce":
                    return _refused(name, "auth", exc.code, status=401)
                log.warning("context assertion refused: %s", exc.code)
        if name not in reading and is_trial_call(
            str(call.get("execution_id", "")), call.get("context")
        ):
            # A test run never writes, sends or deletes (FLO-06-A1, ADR 0180).
            return _refused(name, "forbidden", "test_run", "test run", 403)
        if _run_missing(call, wanted=wants_run):
            return _refused(name, "auth", RUN_CONTEXT_MISSING)
        scopes = _scopes(name, key, call)
        for scoped in scopes:
            if scoped in by_key:
                return JSONResponse(executions[by_key[scoped]].answer)
        if draining:
            return _refused(name, "retryable", "draining", status=503)
        execution_id = str(call.get("execution_id", ""))
        refused = await _redeem_secrets(call, redeem)
        if refused is not None:
            # Not remembered under the key: a new attempt brings a new reference.
            error = refused["error"]
            return _refused(name, error["class"], error["message"])
        secret_values = _secrets(call.get("connection"))
        keep = True
        if forward_bearer:
            auth = request.headers.get("authorization", "")
            bearer = auth[7:] if auth.startswith("Bearer ") else ""
            call["bearer"] = bearer
            if bearer:
                secret_values.append(bearer)
        try:
            deadline = dt.datetime.fromisoformat(str(call["deadline"]))
            if deadline.tzinfo is None:
                raise ValueError("deadline needs an offset")
        except (KeyError, ValueError):
            _refusal("action", name, "invalid_input", "deadline_invalid")
            answer = _failed("invalid_input", "deadline missing or invalid")
        else:
            remaining = (deadline - dt.datetime.now(dt.UTC)).total_seconds()
            if remaining <= 0:
                # Nothing was done: the call may be repeated with a new deadline.
                _refusal("action", name, "retryable", "deadline_passed")
                answer = _failed("retryable", "deadline passed before the start")
            else:
                answer, keep = await _traced(
                    telemetry or TELEMETRY,
                    provider=str(manifest["metadata"]["name"]),
                    name=name,
                    traceparent=request.headers.get(tracing.HEADER),
                    work=actions[name](call.get("input"), call),
                    remaining=remaining,
                    own=request.headers.get(tracing.OWN_HEADER) == tracing.OWN,
                )
        answer = _scrub({**answer, "execution_id": execution_id}, secret_values)
        executions[execution_id] = _Execution(answer, scoped)
        if keep:
            by_key.update(dict.fromkeys(scopes, execution_id))
        return JSONResponse(answer)

    async def get_execution(request: Request) -> Response:
        found = executions.get(request.path_params["id"])
        if found is None:
            return JSONResponse(_failed("not_found"), status_code=404)
        return JSONResponse(found.answer)

    async def cancel_execution(request: Request) -> Response:
        # Synchronous actions are finished when answered; cancel reports the state.
        return await get_execution(request)

    async def poll(request: Request) -> Response:
        name = request.path_params["name"]
        if name not in polls:
            return JSONResponse({"reason": "unknown_trigger"}, status_code=404)
        body = await request.json()
        if not isinstance(body, dict):
            return JSONResponse({"reason": "invalid_request"}, status_code=400)
        limit = int(body.get("limit", limits.PAGE_MAX_EVENTS))
        if not 1 <= limit <= limits.PAGE_MAX_EVENTS:
            return JSONResponse({"reason": "invalid_limit"}, status_code=400)
        # A poll of a trigger with a connection brings a one-time reference
        # bound to its subscription and epoch (ADR 0089).
        refused = await _redeem_secrets(body, redeem)
        if refused is not None:
            _refusal("trigger", name, refused["error"]["class"], refused["error"]["message"])
            return JSONResponse({"reason": refused["error"]["class"]}, status_code=503)
        secret_values = _secrets(body.get("connection"))
        try:
            page = await polls[name]({**body, "limit": limit})
        except ActionFailure as exc:
            failed = {"reason": exc.error_class, "message": exc.message[:1024]}
            status = 400 if exc.error_class == "invalid_input" else 503  # noqa: PLR2004
            return JSONResponse(_scrub(failed, secret_values), status)
        return JSONResponse(_scrub(page, secret_values))

    async def drain(request: Request) -> Response:
        nonlocal draining
        draining = True
        return Response(status_code=202)

    return Starlette(
        routes=[
            Route("/v1/manifest", get_manifest, methods=["GET"]),
            Route("/v1/health", get_health, methods=["GET"]),
            Route("/v1/connections:check", check_connection, methods=["POST"]),
            Route("/v1/actions/{name}", call_action, methods=["POST"]),
            Route("/v1/executions/{id}", get_execution, methods=["GET"]),
            Route("/v1/executions/{id}:cancel", cancel_execution, methods=["POST"]),
            Route("/v1/triggers/{name}:poll", poll, methods=["POST"]),
            Route("/v1/drain", drain, methods=["POST"]),
        ]
    )
