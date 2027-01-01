"""Reading steps of a test run on a worker, under the person (FL-05, FLO-06,
EF-01, PLT-58-A7; ADR 0180).

A test run has no run record, so a reading step of it is no claimed run step.
It is the job kind :data:`KIND` of the worker protocol, version
:data:`VERSION` (``/worker/v1/trials/...``):

* flow-api sends ``trial_read`` (an unstored command) for one reading step of
  a test run whose token flow-control holds (ADR 0179). flow-control checks
  the person, the target and the declared effect: a block whose catalogue
  effect is not ``read`` is never queued (:data:`WRITE_REFUSED`). A step of a
  service account is queued only when the account is among the caller's
  rights of use that flow-api sends (``service_accounts``, FLO-27-A5), as
  for a release. The job holds names, the rendered configuration and a
  deadline, never a token;
* a worker claims it (``trials/claim``): flow-control exchanges the held
  token for exactly the audience of the step (``StepAuth.for_trial``), signs
  the context assertion with ``ty_mode: test`` and hands both out with a
  grant bound to the test run, the step and the worker. The grant is no lease
  proof of a run step and opens none, nor does a lease proof open a test run's
  read. A worker refuses a claim whose effect is not ``read``;
* one attempt: ``trials/mark`` before the call, ``trials/heartbeat`` keeps the
  lease, ``trials/report`` gives the output or the class of the error. An
  output is taken only for a marked read (``not_marked``); a refusal without
  a call (``trial_write``) needs no mark. A lease
  that ends before the mark hands the read out again; after the mark the read
  ends with ``lease_lost``. The execution id is ``trial:<read>:<step>``; the
  provider answers only a reading action under it (:mod:`papaia_flow_sdk.app`);
* flow-api waits with ``trial_read_wait`` (long poll, at most
  :data:`WAIT_MAX_S` per call) until the step's timeout, at most the rest of
  the token's life. An output above :data:`OUTPUT_MAX_BYTES` is no output.

Each exchange is one ``papaia.audit/1`` row (:func:`platform_audit.
trial_exchange`: person, module, purpose ``flow.trial``, audience, time,
correlation id of the start; no content). Reads live in flow-control's memory
only, like the token: a restart ends the test run.

A model step (``llm@1``) of a test run is the same job kind (ADR 0222): it
writes, sends and deletes nothing outside the model gateway, so the author
sees the real answer of the model. flow-control checks the route of the
model for the data class of the draft (FA-06) before it queues the step and
again at the claim, caps the answer at :data:`MODEL_MAX_TOKENS` and hands
out no token: the worker calls the gateway with Flow's own key, as in a run.
``llm.tools@1`` stays refused, because its tools may write.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import hashlib
import hmac
import json
import logging
import re
import secrets
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol

from papaia_flow_contract.context import TRIAL_EXECUTION_PREFIX
from papaia_flow_contract.registry import Registry, Target
from papaia_flow_definition.mcp import effective_type, mcp_refused
from papaia_flow_engine.interface import LEASE_S, SYNC_STEP_MAX_S
from papaia_flow_engine.run_identity import is_service_account
from papaia_flow_services import governance, platform_audit, run_context
from papaia_flow_services.exchange import StepAuth
from papaia_flow_services.problems import ApiError
from papaia_flow_services.trial_sign_in import TRIAL_ID

__all__ = [
    "KIND",
    "MODEL_MAX_TOKENS",
    "OUTPUT_MAX_BYTES",
    "PURPOSE",
    "READ_FAILED",
    "READ_REFUSED",
    "READ_TIMEOUT",
    "VERSION",
    "WRITE_REFUSED",
    "TrialReadError",
    "TrialReads",
    "exchange_audit",
]

log = logging.getLogger("papaia.flow.trial")

KIND = "trial_read"
VERSION = 1
PURPOSE = platform_audit.TRIAL_PURPOSE
# Plain codes of a reading step that did not give its output (FLO-06-A2).
READ_FAILED = "FLOW-TRIAL-READ-FAILED"
READ_TIMEOUT = "FLOW-TRIAL-READ-TIMEOUT"
READ_REFUSED = "FLOW-TRIAL-READ-REFUSED"
# A writing, sending or deleting block in a test run: never executed.
WRITE_REFUSED = "FLOW-TRIAL-WRITE-REFUSED"
TARGET_FORBIDDEN = "FLOW-TARGET-FORBIDDEN"
# A model step of a test run (ADR 0222): the base type, the pseudo provider
# and audience it is queued and audited under, and the answer cap.
MODEL_TYPE = "llm"
MODEL_TOOLS_TYPE = "llm.tools"
MODEL_PROVIDER = "llm"
MODEL_AUDIENCE = "model-gateway"
MODEL_MAX_TOKENS = 2000
# The plain codes of a model step that a worker reports (language_model).
_MODEL_CODE = re.compile(r"FLOW-MODEL-[A-Z-]{1,40}|FLOW-OUTPUT-INVALID")
OUTPUT_MAX_BYTES = 256 * 1024
CONFIG_MAX_BYTES = 256 * 1024
WAIT_MAX_S = 25.0
# Open reads of all test runs; a finished one is kept for its last wait.
QUEUE_MAX = 256
KEEP_S = 60.0
REQUEST_FIELDS = frozenset(
    {
        "trial",
        "subject",
        "workflow",
        "digest",
        "step",
        "type",
        "config",
        "provider",
        "capability",
        "connection",
        "data_class",
        "identity_kind",
        "identity",
        "timeout_s",
        "service_accounts",
    }
)
# The caller's rights of use of service accounts a request names at most.
ACCOUNTS_MAX = 256
WAIT_FIELDS = frozenset({"read", "subject", "wait"})
_SUBJECT = re.compile(r"[A-Za-z0-9._@:-]{1,255}")
_WORKFLOW = re.compile(r"[a-z][a-z0-9-]{0,62}")
_DIGEST = re.compile(r"[A-Za-z0-9:._-]{1,128}")
_STEP = re.compile(r"[A-Za-z0-9_\[\]/.-]{1,300}")
_TYPE = re.compile(r"[A-Za-z0-9_./-]{1,200}@[0-9]{1,4}")
_PROVIDER = re.compile(r"[a-z][a-z0-9_-]{0,62}")
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
_DATA_CLASS = re.compile(r"[a-z][a-z_]{0,31}")
_READ_ID = re.compile(r"[A-Za-z0-9_-]{16,64}")
_CLASS = re.compile(r"[a-z][a-z_]{0,39}")
_KINDS = ("person", "service")
# Refusals at the claim that come from the exchange of the token.
_EXCHANGE_REFUSALS = frozenset({"token", "token_unavailable", "reauth", "identity_revoked"})


class TrialReadError(Exception):
    """A worker request of the job kind refused: ``status`` and ``reason``."""

    def __init__(self, status: int, reason: str) -> None:
        super().__init__(reason)
        self.status = status
        self.reason = reason


# Writes the one row of an exchange (``subject``, ``audience``, ``workflow``,
# ``step``, ``purpose``, ``result``, ``error_code``, ``correlation_id``).
ExchangeAudit = Callable[..., Awaitable[Any]]


class ModelRoutes(Protocol):
    """What flow-control knows of the model routes in force (LlmControl)."""

    def refusal(self, model: str, data_class: str) -> str: ...

    def output_mode(self, model: str) -> str: ...


class LinkRefusal(Protocol):
    async def __call__(  # noqa: PLR0913 - the facts of one step
        self,
        provider: str | None,
        capability: str | None,
        data_class: str,
        mode: str,
        *,
        resource: bool = True,
    ) -> str: ...


@dataclass(eq=False)
class _Read:
    id: str
    trial: str = field(repr=False)
    subject: str
    workflow: str
    digest: str
    step: str
    type: str
    action: str
    provider: str
    config: Any = field(repr=False)
    connection: str | None
    identity: tuple[str, str]
    deadline: float
    correlation: str | None
    data_class: str = "internal"
    model: str | None = None
    worker: str | None = None
    grant: bytes = field(default=b"", repr=False)
    spent: set[bytes] = field(default_factory=set, repr=False)
    lease_until: float = 0.0
    marked: bool = False
    result: dict[str, Any] | None = field(default=None, repr=False)
    ended: float = 0.0
    done: asyncio.Event = field(default_factory=asyncio.Event, repr=False)

    @property
    def execution(self) -> str:
        return f"{TRIAL_EXECUTION_PREFIX}{self.id}:{self.step}"[:128]


def exchange_audit(pool: Any) -> ExchangeAudit:
    """The audit of the exchanges of test runs in flow-control: one entry of
    the governance chain (``workflow.test_run_exchange``, ``mode: test``) and,
    in the stack, the one ``papaia.audit/1`` row of
    :func:`platform_audit.trial_exchange` with the correlation id of the
    start. Neither holds a token, an input or an output."""

    async def record(  # noqa: PLR0913 - the facts of one exchange
        *,
        subject: str,
        audience: str,
        workflow: str,
        step: str,
        purpose: str,
        result: str,
        error_code: str | None,
        correlation_id: str | None,
    ) -> None:
        await governance.append(
            pool,
            "workflow.test_run_exchange",
            object_kind="workflow",
            object_id=workflow,
            actor=subject,
            detail={"mode": "test", "purpose": purpose, "audience": audience, "result": result},
            forward=False,
        )
        active = platform_audit.forwarder()
        if active is None:
            return
        with platform_audit.request(correlation_id=correlation_id):
            row = platform_audit.trial_exchange(
                subject=subject,
                audience=audience,
                workflow=workflow,
                step=step,
                result=result,
                error_code=error_code,
                writer=active.writer,
            )
        await platform_audit.record_step_call(pool, row)

    return record


def _invalid(what: str) -> ApiError:
    return ApiError("FLOW-API-INVALID-REQUEST", f"{what} of the reading step of a test run")


def _text(args: Mapping[str, Any], name: str, pattern: re.Pattern[str]) -> str:
    value = args.get(name)
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise _invalid(name)
    return value


def _optional(args: Mapping[str, Any], name: str, pattern: re.Pattern[str]) -> str | None:
    return None if args.get(name) is None else _text(args, name, pattern)


def _accounts(args: Mapping[str, Any]) -> list[str]:
    """The caller's rights of use of service accounts (FLO-27-A5)."""
    accounts = args.get("service_accounts")
    if (
        not isinstance(accounts, list)
        or len(accounts) > ACCOUNTS_MAX
        or not all(is_service_account(a) for a in accounts)
    ):
        raise _invalid("service_accounts")
    return accounts


def _timeout(args: Mapping[str, Any]) -> float:
    timeout = args.get("timeout_s")
    if (
        isinstance(timeout, bool)
        or not isinstance(timeout, int | float)
        or not 0 < timeout <= SYNC_STEP_MAX_S
    ):
        raise _invalid("timeout_s")
    return float(timeout)


def _size(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False, default=str).encode())


def _iso(at: float) -> str:
    return dt.datetime.fromtimestamp(at, dt.UTC).isoformat()


def _digest(secret: str) -> bytes:
    return hashlib.sha256(secret.encode()).digest()


def _failed(cls: str, code: str) -> dict[str, Any]:
    return {"state": "failed", "class": cls, "code": code}


class TrialReads:
    """The reads of running test runs in flow-control's memory; bounded."""

    def __init__(  # noqa: PLR0913 - the parts flow-control wires
        self,
        auth: StepAuth,
        registry: Registry | Any,
        *,
        audit: ExchangeAudit | None = None,
        link_refusal: LinkRefusal | None = None,
        connection_config: Callable[[str], Awaitable[dict[str, Any]]] | None = None,
        models: ModelRoutes | None = None,
        clock: Callable[[], float] = time.time,
        lease_s: float = LEASE_S,
    ) -> None:
        self.auth = auth
        self.registry = registry
        self.audit = audit
        self.link_refusal = link_refusal
        self.connection_config = connection_config
        # None: no model routes are known, a model step of a test run is refused.
        self.models = models
        self.clock = clock
        self.lease_s = lease_s
        # A reading REST action of a catalog link (ADR 0227): what goes with
        # its call and the address of its entry, wired like a run step's.
        self.link_handover: Callable[[str, str], Awaitable[dict[str, Any]]] | None = None
        self.link_address: Callable[[str], str | None] | None = None
        self._reads: OrderedDict[str, _Read] = OrderedDict()

    def __repr__(self) -> str:
        return f"TrialReads(open={len(self._reads)})"

    def handlers(self) -> dict[str, Callable[[dict[str, Any]], Awaitable[Any]]]:
        return {"trial_read": self.enqueue, "trial_read_wait": self.wait}

    # -- the side of flow-api ---------------------------------------------------------

    async def _target(self, provider: str, action: str) -> Target:
        try:
            target: Target = await self.registry.target(provider)
        except LookupError as exc:
            raise ApiError(READ_FAILED, "provider_unavailable") from exc
        if not target.usable or target.trust_pending:
            raise ApiError(READ_FAILED, "provider_unavailable")
        if target.effect(action) != "read":
            # Writing, sending, deleting or undeclared (SE-70): never queued.
            raise ApiError(WRITE_REFUSED, "writes")
        if target.reach == "back_channel" or action in target.async_actions or not target.endpoint:
            raise ApiError(READ_FAILED, "not_testable")
        return target

    async def enqueue(self, args: dict[str, Any]) -> dict[str, Any]:  # noqa: C901 - one check per field
        """``trial_read``: queue one reading step of a test run."""
        if set(args) != REQUEST_FIELDS:
            raise _invalid("fields")
        trial = _text(args, "trial", TRIAL_ID)
        subject = _text(args, "subject", _SUBJECT)
        workflow = _text(args, "workflow", _WORKFLOW)
        digest = _text(args, "digest", _DIGEST)
        step = _text(args, "step", _STEP)
        step_type = _text(args, "type", _TYPE)
        provider = _text(args, "provider", _PROVIDER)
        _optional(args, "capability", _NAME)
        connection = _optional(args, "connection", _NAME)
        data_class = _text(args, "data_class", _DATA_CLASS)
        kind = args.get("identity_kind")
        if kind not in _KINDS:
            raise _invalid("identity_kind")
        identity = _text(args, "identity", _SUBJECT)
        config = args.get("config")
        if not isinstance(config, dict) or _size(config) > CONFIG_MAX_BYTES:
            raise _invalid("config")
        accounts = _accounts(args)
        timeout = _timeout(args)
        custody = self.auth.trials
        holder = custody.holder(trial) if custody is not None else None
        until = custody.until(trial) if custody is not None else None
        if holder is None or until is None:
            raise ApiError(READ_REFUSED, "reauth")
        if not hmac.compare_digest(holder, subject) or (kind == "person" and identity != subject):
            # Only the person of the test run reads, and only as themselves.
            raise ApiError(READ_REFUSED, "identity")
        if kind == "service" and identity not in accounts:
            # FLO-27-A5: a service account only with the caller's right of use.
            raise ApiError(READ_REFUSED, "identity")
        if mcp_refused(step_type, config):
            raise ApiError(READ_REFUSED, "unapproved")
        if step_type.split("@", 1)[0] == MODEL_TYPE:
            model = self._model_admitted(config, data_class)
            return self._queue(
                _Read(
                    id=secrets.token_urlsafe(16),
                    trial=trial,
                    subject=subject,
                    workflow=workflow,
                    digest=digest,
                    step=step,
                    type=step_type,
                    action="complete",
                    provider=MODEL_PROVIDER,
                    config=config,
                    connection=None,
                    identity=(str(kind), identity),
                    deadline=min(self.clock() + timeout, until),
                    correlation=platform_audit.current_correlation(),
                    data_class=data_class,
                    model=model,
                )
            )
        if step_type.split("@", 1)[0] == MODEL_TOOLS_TYPE:
            # Its tools may write: never queued, named apart from a writing block.
            raise ApiError(WRITE_REFUSED, "model_tools")
        called = effective_type(step_type, config).split("@", 1)[0]
        if "/" not in called or called.split("/", 1)[0] != provider:
            raise ApiError(WRITE_REFUSED, "writes")
        action = called.split("/", 1)[1]
        await self._target(provider, action)
        if self.link_refusal is not None:
            refused = await self.link_refusal(
                provider,
                action,
                data_class,
                "caller" if kind == "person" else "service",
                resource=provider in self.auth.resources,
            )
            if refused:
                raise ApiError(READ_REFUSED, refused if _CLASS.fullmatch(refused) else "link")
        return self._queue(
            _Read(
                id=secrets.token_urlsafe(16),
                trial=trial,
                subject=subject,
                workflow=workflow,
                digest=digest,
                step=step,
                type=step_type,
                action=action,
                provider=provider,
                config=config,
                connection=connection,
                identity=(str(kind), identity),
                deadline=min(self.clock() + timeout, until),
                correlation=platform_audit.current_correlation(),
                data_class=data_class,
            )
        )

    def _queue(self, read: _Read) -> dict[str, Any]:
        self._sweep()
        if len(self._reads) >= QUEUE_MAX:
            raise ApiError("FLOW-API-CONCURRENCY-LIMIT", "too many reads of test runs")
        self._reads[read.id] = read
        log.info("test run read queued (%d open)", len(self._reads))
        wait = max(0.0, read.deadline - self.clock())
        return {"read": read.id, "deadline": _iso(read.deadline), "wait_s": round(wait, 3)}

    def _model_admitted(self, config: Mapping[str, Any], data_class: str) -> str:
        """The model of a model step of a test run, when a route in force
        allows it for the data class of the draft (FA-06, ADR 0222)."""
        model = config.get("model")
        if not isinstance(model, str) or not _NAME.fullmatch(model):
            raise _invalid("model")
        if self.models is None:
            raise ApiError(READ_REFUSED, "model_routes_unknown")
        reason = self.models.refusal(model, data_class)
        if reason:
            raise ApiError(READ_REFUSED, reason if _CLASS.fullmatch(reason) else "model_route")
        return model

    async def wait(self, args: dict[str, Any]) -> dict[str, Any]:
        """``trial_read_wait``: the end of a read, or ``pending`` after the wait."""
        if not {"read", "subject"} <= set(args) <= WAIT_FIELDS:
            raise _invalid("fields")
        rid = _text(args, "read", _READ_ID)
        subject = _text(args, "subject", _SUBJECT)
        asked = args.get("wait", WAIT_MAX_S)
        if isinstance(asked, bool) or not isinstance(asked, int | float) or asked < 0:
            raise _invalid("wait")
        self._sweep()
        read = self._reads.get(rid)
        if read is None or not hmac.compare_digest(read.subject, subject):
            raise ApiError("FLOW-API-NOT-FOUND", "no such read")
        if read.result is None:
            left = max(0.0, read.deadline - self.clock())
            with_limit = min(float(asked), WAIT_MAX_S, left)
            if with_limit > 0:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(read.done.wait(), with_limit)
            self._sweep()
        if read.result is None:
            return {"state": "pending"}
        return dict(read.result)

    # -- the side of the worker ---------------------------------------------------------

    def _finish(self, read: _Read, result: dict[str, Any]) -> None:
        if read.result is not None:
            return
        read.result = result
        read.worker = None
        read.grant = b""
        read.config = None
        read.ended = self.clock()
        read.done.set()

    def _sweep(self) -> None:
        now = self.clock()
        for rid, read in list(self._reads.items()):
            if read.result is not None:
                if read.ended + KEEP_S <= now:
                    del self._reads[rid]
                continue
            if now >= read.deadline:
                self._finish(read, _failed("timeout", READ_TIMEOUT))
            elif read.worker is not None and read.lease_until <= now:
                if read.marked:
                    # One attempt: a read that may have reached the target is not sent again.
                    self._finish(read, _failed("lease_lost", READ_FAILED))
                else:
                    read.spent.add(read.grant)
                    read.worker, read.grant = None, b""

    async def _audit(self, read: _Read, audience: str, refused: str | None) -> None:
        if self.audit is None:
            return
        await self.audit(
            subject=read.subject,
            audience=audience,
            workflow=read.workflow,
            step=read.step,
            purpose=PURPOSE,
            result="denied" if refused else "allowed",
            error_code=READ_REFUSED if refused else None,
            correlation_id=read.correlation,
        )

    async def claim(self, worker: str) -> dict[str, Any] | None:
        """The next queued read with its token, context assertion and grant."""
        self._sweep()
        for read in list(self._reads.values()):
            if read.result is not None or read.worker is not None:
                continue
            if read.model is not None:
                job = await self._model_job(read, worker)
                if job is not None:
                    return job
                continue
            try:
                target = await self._target(read.provider, read.action)
            except ApiError as exc:
                self._finish(read, _failed(exc.detail, exc.code))
                continue
            if self.link_refusal is not None:
                # Asked again: what the link allows may have changed since the
                # read was queued, and a run token of a service account is
                # never handed to a test run (ADR 0239).
                refused = await self.link_refusal(
                    read.provider,
                    read.action,
                    read.data_class,
                    "caller" if read.identity[0] == "person" else "service",
                    resource=read.provider in self.auth.resources,
                )
                if refused:
                    self._finish(read, _failed(refused, READ_REFUSED))
                    continue
            now = self.clock()
            lease_until = min(now + self.lease_s, read.deadline)
            credentials = await self.auth.for_trial(
                read.trial,
                provider=read.provider,
                trust=target.trust,
                identity=read.identity,
                workflow=read.workflow,
                digest=read.digest,
                scope=f"tool:{read.provider}/{read.action}:read",
                until=lease_until,
            )
            audience = self.auth.resources.get(read.provider)
            if audience is not None and (
                credentials.token is not None or credentials.refused in _EXCHANGE_REFUSALS
            ):
                await self._audit(read, audience, credentials.refused)
            if credentials.refused:
                self._finish(read, _failed(credentials.refused, READ_REFUSED))
                continue
            return await self._hand_out(read, target, worker, lease_until, credentials)
        return None

    async def _hand_out(
        self, read: _Read, target: Target, worker: str, lease_until: float, credentials: Any
    ) -> dict[str, Any]:
        secret = secrets.token_urlsafe(32)
        read.worker, read.grant, read.lease_until = worker, _digest(secret), lease_until
        connection: dict[str, Any] | None = None
        if read.connection is not None:
            # Name and settings; no secret reference leaves for a test run.
            connection = {"name": read.connection}
            if self.connection_config is not None:
                connection["config"] = await self.connection_config(read.connection)
        log.info("test run read handed to %s", worker)
        handed = await self._rest_handover(read)
        config = handed.pop("config", read.config)
        return {
            **handed,
            "kind": KIND,
            "version": VERSION,
            "id": read.id,
            "proof": f"{read.id}.{secret}",
            "effect": "read",
            "deadline": _iso(read.deadline),
            "lease_until": _iso(lease_until),
            "call": {
                "step_id": read.step,
                "type": read.type,
                "config": config,
                "idempotency_key": read.execution,
                "execution": read.execution,
                "attempt": 1,
            },
            "target": {
                "provider": target.provider,
                "endpoint": target.endpoint,
                "reach": target.reach,
                "trust": target.trust,
                "async_actions": list(target.async_actions),
            },
            "connection": connection,
            "token": credentials.token,
            "context": credentials.context,
            # Only for a provider that declares it, marked as a test (ADR 0230).
            **(
                {"run_context": run_context.of_trial(read.workflow, read.digest, read.identity)}
                if target.run_context
                else {}
            ),
        }

    async def _rest_handover(self, read: _Read) -> dict[str, Any]:
        """The address of the entry and the class of the draft for a reading
        REST action of a catalog link, as a run step gets them (ADR 0227)."""
        if self.link_handover is None:
            return {}
        found = await self.link_handover(read.provider, read.action)
        if not found:
            return {}
        out: dict[str, Any] = {}
        if "data_class" in found.get("run_fields", ()):
            config = dict(read.config) if isinstance(read.config, dict) else {}
            given = config.get("input")
            config["input"] = {
                **(given if isinstance(given, dict) else {}),
                "data_class": read.data_class,
            }
            out["config"] = config
        address = self.link_address(read.provider) if self.link_address is not None else None
        if address:
            out["address"] = address
        return out

    async def _model_job(self, read: _Read, worker: str) -> dict[str, Any] | None:
        """A model step of a test run (ADR 0222): the route is checked again
        against the routes in force, the answer capped; no token leaves, the
        worker calls the gateway with Flow's own key as in a run."""
        assert read.model is not None  # noqa: S101 - only model reads come here
        reason = (
            "model_routes_unknown"
            if self.models is None
            else self.models.refusal(read.model, read.data_class)
        )
        await self._audit(read, MODEL_AUDIENCE, reason or None)
        if reason:
            self._finish(
                read, _failed(reason if _CLASS.fullmatch(reason) else "model_route", READ_REFUSED)
            )
            return None
        assert self.models is not None  # noqa: S101 - checked with the reason
        asked = read.config.get("max_tokens") if isinstance(read.config, dict) else None
        cap = (
            min(asked, MODEL_MAX_TOKENS)
            if isinstance(asked, int) and not isinstance(asked, bool) and asked > 0
            else MODEL_MAX_TOKENS
        )
        secret = secrets.token_urlsafe(32)
        now = self.clock()
        lease_until = min(now + self.lease_s, read.deadline)
        read.worker, read.grant, read.lease_until = worker, _digest(secret), lease_until
        log.info("test run model step handed to %s", worker)
        return {
            "kind": KIND,
            "version": VERSION,
            "id": read.id,
            "proof": f"{read.id}.{secret}",
            "effect": "read",
            "deadline": _iso(read.deadline),
            "lease_until": _iso(lease_until),
            "call": {
                "step_id": read.step,
                "type": read.type,
                "config": read.config,
                "data_class": read.data_class,
                "idempotency_key": read.execution,
                "execution": read.execution,
                "attempt": 1,
            },
            "llm": {"max_tokens": cap, "structured": self.models.output_mode(read.model)},
            "target": None,
            "connection": None,
            "token": None,
            "context": None,
        }

    def _granted(self, worker: str, proof: object) -> _Read:
        """The read the grant ``proof`` of ``worker`` opens, while its lease holds."""
        self._sweep()
        if not isinstance(proof, str):
            raise TrialReadError(403, "invalid_grant")
        rid, _, secret = proof.partition(".")
        read = self._reads.get(rid) if _READ_ID.fullmatch(rid) and secret else None
        if read is None:
            raise TrialReadError(403, "invalid_grant")
        digest = _digest(secret)
        if digest in read.spent:
            raise TrialReadError(409, "lease_lost")
        if read.result is not None and not read.grant:
            raise TrialReadError(409, "lease_lost")
        if not hmac.compare_digest(digest, read.grant) or read.worker != worker:
            raise TrialReadError(403, "invalid_grant")
        return read

    async def mark(self, worker: str, proof: object) -> None:
        """The one attempt, directly before the call."""
        read = self._granted(worker, proof)
        if read.marked:
            raise TrialReadError(409, "already_marked")
        read.marked = True

    async def heartbeat(self, worker: str, proof: object) -> str:
        read = self._granted(worker, proof)
        now = self.clock()
        read.lease_until = min(now + self.lease_s, read.deadline)
        return "abort" if now >= read.deadline else "continue"

    async def report(self, worker: str, proof: object, outcome: object, output: Any) -> None:
        """The output, or the class of the error; never kept in a log."""
        read = self._granted(worker, proof)
        if outcome == "ok":
            if not read.marked:
                # No output without the one attempt marked before the call.
                raise TrialReadError(409, "not_marked")
            if _size(output) > OUTPUT_MAX_BYTES:
                self._finish(read, _failed("too_large", READ_FAILED))
            else:
                self._finish(read, {"state": "succeeded", "output": output})
            return
        found = output.get("class") if isinstance(output, dict) else None
        cls = found if isinstance(found, str) and _CLASS.fullmatch(found) else None
        if cls is None:
            cls = outcome if isinstance(outcome, str) and _CLASS.fullmatch(outcome) else "failed"
        code = TARGET_FORBIDDEN if cls == "forbidden" else READ_FAILED
        named = output.get("code") if isinstance(output, dict) else None
        if read.model is not None and isinstance(named, str) and _MODEL_CODE.fullmatch(named):
            # The plain code of the model step, as a run would show it.
            code = named
        self._finish(read, _failed(cls, code))
