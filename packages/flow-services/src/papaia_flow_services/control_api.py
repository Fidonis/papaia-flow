"""Worker protocol of ``flow-control`` (OP-13, B-04, B-16; ADR 0036).

Workers have no database connection; they talk to ``flow-control`` over
mTLS with a worker certificate (``worker/<pool>/<id>``). The pool and the
worker name come from the certificate, never from the request: a worker of
one pool receives only steps of its pool, and the lease proof of a claim is
bound to the worker that holds it.

All calls are ``POST`` with JSON under ``/worker/v1``:

========================== ===================================================
``claim``                  ``{slots}`` -> ``{claims: [...]}`` (GW-19 limits)
``mark``                   attempt mark directly before the call (AR-13)
``heartbeat``              extends the lease; ``abort`` on kill switch/deadline
``report``                 ``{outcome, output, retry_after}``
``jobs``                   enqueue a back-channel job for the claim (AR-61)
``jobs/wait``              long poll for its answer
``callbacks``              one-time callback for an asynchronous action (P-29)
``callbacks/wait``         long poll for the callback
``compensations/claim``    lease the next compensation and its first call
``compensations/next``     next call after the outputs so far
``compensations/mark``     attempt mark of the compensation
``compensations/heartbeat`` extends its lease
``compensations/report``   ``{ok}``
``polls/claim``            pull jobs that are due (pool ``poller`` only)
``polls/deliver``          one page of a pull job, fenced by its epoch
``notifications/claim``    due deliveries of notifications (ADR 0113)
``notifications/report``   ``{id, token, outcome, error}`` of one delivery
``trials/claim``           the next reading step of a test run, job kind
                           ``trial_read`` version 1 (ADR 0180)
``trials/mark``            its one attempt, directly before the call
``trials/heartbeat``       extends its lease; ``abort`` at its deadline
``trials/report``          ``{proof, outcome, output}``
========================== ===================================================

A ``trial_read`` carries a grant of its own (``proof``), bound to the test
run, the step and the worker; it is no lease proof of a run step and opens
none, and a lease proof of a run step opens no ``trials/*`` call.

Pull polling runs in ``flow-poller`` with a worker certificate of pool
``poller`` (ADR 0038): that pool receives no steps, and other pools receive no
pull jobs. ``flow-control`` itself never joins a provider network.
"""

from __future__ import annotations

import contextlib
import dataclasses
import datetime as dt
import json
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route
from starlette.types import ASGIApp

from papaia_flow_contract.actions import Answer, PgActions, execution_id
from papaia_flow_contract.ingress import ContractError, PgIngress
from papaia_flow_contract.registry import PollJob, Registry, Target
from papaia_flow_contract.tls import Peer, RequirePeer, Revocations
from papaia_flow_definition.mcp import effective_type, mcp_refused
from papaia_flow_definition.schema import MODEL_TYPES
from papaia_flow_definition.sections import step_mode
from papaia_flow_engine.interface import (
    WORKER_CONCURRENCY,
    Claim,
    DeferredError,
    ExecutionLayer,
    FencedError,
    InvalidTransitionError,
    RunNotFoundError,
    StepPlan,
)
from papaia_flow_engine.retry import Outcome
from papaia_flow_interpreter.executors import Call, CompensationRenderer, Result, build_call
from papaia_flow_interpreter.planner import Interpreter, Workflow, base_type
from papaia_flow_release.environment import ConnectionBinding
from papaia_flow_services import governance, platform_audit, platform_halt, run_context
from papaia_flow_services.batches import Batches, is_batch_start
from papaia_flow_services.broker import SubjectVault
from papaia_flow_services.capability_approval import unapproved
from papaia_flow_services.connection_use import WITHDRAWN, ConnectionUseRule
from papaia_flow_services.exchange import StepAuth, StepCredentials
from papaia_flow_services.governance import AccessLog, AccessRecord, argument_hash, size_of
from papaia_flow_services.input_artifacts import hand_over
from papaia_flow_services.llm_control import EvaluationError, LlmControl
from papaia_flow_services.notifications import Notifications, is_notify
from papaia_flow_services.run_artifacts import RunArtifacts, is_artifact
from papaia_flow_services.run_traces import OwnStep, RunTraces
from papaia_flow_services.secret_refs import SecretReferences
from papaia_flow_services.state_store import StateStore, is_state
from papaia_flow_services.subflows import Subflows, is_start
from papaia_flow_services.tokens import LeaseProofs, ProofError
from papaia_flow_services.trial_reads import TrialReadError, TrialReads
from papaia_flow_services.webhook_answers import WebhookAnswers, is_answer
from papaia_flow_services.workflow_events import WorkflowEvents, is_emit

PREFIX = "/worker/v1"
POLL_POOL = "poller"
# A refused claim of deliveries is put on the chain once per worker and
# hour; a worker that keeps asking does not fill the chain.
REFUSAL_AUDIT_S = 3600.0
REFUSAL_AUDIT_MAX = 1024
INFLIGHT_MAX = 10_000
POLL_CLAIM_MAX = 10
BODY_MAX_BYTES = 4 * 1024 * 1024


class LinkRefusal(Protocol):
    """Why a step of a link gets no call, or "" (``links.Links.refusal``)."""

    async def __call__(  # noqa: PLR0913 - the facts of one step
        self,
        provider: str | None,
        capability: str | None,
        data_class: str,
        mode: str,
        *,
        resource: bool = True,
        identity: str = "",
    ) -> str: ...


class ProtocolError(Exception):
    def __init__(self, status: int, reason: str, detail: str = "") -> None:
        super().__init__(reason)
        self.status = status
        self.reason = reason
        self.detail = detail


log = logging.getLogger("flow.control")


async def delivery_refusal(rule: ConnectionUseRule | None, connection: str, identity: str) -> str:
    """Why a delivery may not use the credentials of ``connection``: it always
    acts as the service identity, so an account of the registry is never used
    for it and a stored secret needs a right of use of that service (ADR
    0158); "" when it may."""
    if rule is None:
        return ""
    return (await rule.verdict(connection, "service", identity)).reason


# Reason of a refused mark while the platform is halted (ADR 0134).
HALT_REASON = "platform_halt"


@dataclass
class WorkerProtocol:
    layer: ExecutionLayer
    interpreter: Interpreter
    registry: Registry
    actions: PgActions
    proofs: LeaseProofs
    # Per-step token and context assertion (ADR 0056); a provider that is no
    # OIDC resource of the installation gets neither.
    auth: StepAuth
    callback_base: str
    limits: dict[str, int] = field(default_factory=dict)
    worker_limit: int = WORKER_CONCURRENCY
    ingress: PgIngress | None = None
    access_log: AccessLog | None = None
    # Connections in force (ADR 0052); None: the step's connection is not checked.
    connections: Callable[[], Awaitable[dict[str, ConnectionBinding]]] | None = None
    # One-time secret references (SE-93, ADR 0053); None: no secret leaves flow-control.
    secret_refs: SecretReferences | None = None
    # Whether the connection of a step is still shared with the identity of
    # the run (FL-17, ADR 0158); None: not asked (tests of other parts).
    connection_use: ConnectionUseRule | None = None
    # Settings of an approved connection, handed to the provider with the
    # call or poll (ADR 0089); None: calls carry the name only.
    connection_config: Callable[[str], Awaitable[dict[str, Any]]] | None = None
    # Refusal of a step of an add-on link (ADR 0115): provider, capability,
    # data class of the run and mode of the step give the reason or "";
    # ``resource`` says whether a run token exists for the provider (ADR 0123).
    link_refusal: LinkRefusal | None = None
    # A REST action of a catalog link (ADR 0227): what goes with its call
    # (``links.Links.handover``) and the address of its entry as the
    # platform catalog names it now (``platform_catalog.LinkAddresses``).
    link_handover: Callable[[str | None, str | None], Awaitable[dict[str, Any]]] | None = None
    link_address: Callable[[str], str | None] | None = None
    # Custody of subject tokens (ADR 0055); None: no step of a 'caller' run
    # is handed out, the run goes to needs_reauth.
    vault: SubjectVault | None = None
    # Starts of subflow runs (ADR 0064), executed here and never handed out;
    # None: a subflow start is refused.
    subflows: Subflows | None = None
    # State between runs and lookup tables (ADR 0076), executed here like a
    # subflow start; None: a state step is refused.
    state: StateStore | None = None
    # Starts of batches (ADR 0078), executed here like a subflow start; None:
    # a batch is refused.
    batches: Batches | None = None
    # Language-model steps (ADR 0083, ADR 0084): route and budget at the
    # claim, usage at the report, test-set runs; None: llm steps are handed
    # out unchecked and no test-set run is served (tests of other parts).
    llm: LlmControl | None = None
    # Notifications to persons (ADR 0113): a notify step is recorded here like
    # a state step, and due deliveries are handed to workers; None: the step
    # goes to the worker (stand-in) and no delivery is served.
    notifications: Notifications | None = None
    # The worker pools that may claim and report deliveries. A delivery
    # carries the address of a person and a reference to the secret of the
    # channel's connection, so a pool separated for other work gets none.
    # Empty: no pool (``FLOW_NOTIFY_WORKER_POOLS``, wiring.notification_pools).
    notification_pools: frozenset[str] = frozenset()
    # When the refused claim of a worker was last put on the chain.
    _refused_claims: dict[str, float] = field(default_factory=dict)
    # Events of workflows (ADR 0119): an emit step is executed here.
    events: WorkflowEvents | None = None
    # Answers to webhook callers (ADR 0121): an answer step is executed here;
    # without them the step fails with answer_off and the caller gets the
    # fallback. It never goes to a worker.
    answers: WebhookAnswers | None = None
    # Artifacts bound to the run (ADR 0125): artifact.put and artifact.get are
    # executed here; None: they are refused, never handed to a worker.
    artifacts: RunArtifacts | None = None
    # Halt of the whole platform (FL-40, ADR 0134): while it is active no step,
    # delivery, test-set run, compensation or poll is handed out and no
    # attempt is marked. Checked on every such request, before the round of
    # flow-control has paused the runs. None: Flow runs outside a platform.
    halt: platform_halt.HaltWatch | None = None
    # Reading steps of test runs (FLO-06, ADR 0180); None: no worker gets one.
    trial_reads: TrialReads | None = None
    # Who may continue a run as the caller: the last receiver of a hand-over,
    # else the person given (SE-08, G4-14; ``AccessStore.run_holder``). None: no
    # context of such a run is stated (ADR 0230).
    run_holder: Callable[[int, str], Awaitable[str]] | None = None
    # Told when the IdP no longer accepts the service account of a run that
    # halted for it (FLO-28-A5, ADR 0169): ``(run_id, account)``.
    account_locked: Callable[[int, str], Awaitable[object]] | None = None
    # A run as the owner waits for a new delegation: the owner and the
    # deputy are told (ADR 0214).
    owner_reauth: Callable[[int], Awaitable[object]] | None = None
    # The traces of the runs (ADR 0237); None: no OTLP endpoint is set, and a
    # claim names nothing for a span.
    traces: RunTraces | None = None
    # Steps handed out, for the access log at the report: start, scope and the
    # hash of the arguments. Lost with a restart; such a row has no duration.
    _inflight: dict[tuple[int, str, int], tuple[float, str, str]] = field(default_factory=dict)
    # Steps refused at the claim, with the reason code for the access log.
    _denied: dict[tuple[int, str, int], str] = field(default_factory=dict)

    # -- helpers ------------------------------------------------------------------

    @staticmethod
    def _any_peer(request: Request) -> Peer:
        peer = request.scope.get("state", {}).get("peer")
        if not isinstance(peer, Peer) or peer.kind != "worker" or peer.pool is None:
            raise ProtocolError(403, "wrong_identity")
        return peer

    @classmethod
    def _peer(cls, request: Request) -> Peer:
        """A step worker: any pool except the poller pool."""
        peer = cls._any_peer(request)
        if peer.pool == POLL_POOL:
            raise ProtocolError(403, "wrong_identity")
        return peer

    @classmethod
    def _poll_peer(cls, request: Request) -> Peer:
        peer = cls._any_peer(request)
        if peer.pool != POLL_POOL:
            raise ProtocolError(403, "wrong_identity")
        return peer

    @staticmethod
    async def _body(request: Request) -> dict[str, Any]:
        raw = await request.body()
        if len(raw) > BODY_MAX_BYTES:
            raise ProtocolError(413, "body_too_large")
        try:
            body = json.loads(raw or b"{}")
        except json.JSONDecodeError as exc:
            raise ProtocolError(400, "invalid_json") from exc
        if not isinstance(body, dict):
            raise ProtocolError(400, "invalid_request")
        return body

    def _claim(self, request: Request, body: dict[str, Any]) -> Claim:
        try:
            return self.proofs.open_step(str(body["proof"]), self._peer(request).identity)
        except (KeyError, ProofError) as exc:
            raise ProtocolError(403, "invalid_proof") from exc

    async def _target(self, plan: StepPlan | None) -> Target | None:
        if plan is None or plan.provider is None:
            return None
        try:
            target = await self.registry.target(plan.provider)
        except LookupError:
            return None
        # A rejected or suspended provider gets no call (ADR 0050); a
        # pending change keeps the approved registration in force (ADR 0066).
        return target if target.usable else None

    async def _refused(self, plan: StepPlan | None, target: Target | None) -> str:
        """SE-16 rule 7 at the call (SE-58): the connection of the step must
        be in force and bound to the provider the step calls; else the step
        gets no target and fails with ``connection``."""
        if self.connections is None or plan is None or not plan.connection or target is None:
            return ""
        binding = (await self.connections()).get(plan.connection)
        if binding is None or binding.provider_name() != target.provider:
            return "connection"
        return ""

    async def _link_refused(self, plan: StepPlan, step_type: str, call: Call, workflow: Any) -> str:
        """ADR 0115: a step of a link that is suspended, above the data class
        of its action or under the wrong identity gets no call."""
        if self.link_refusal is None or "/" not in step_type:
            return ""
        mode = step_mode(workflow.data, plan.id)
        return await self.link_refusal(
            plan.provider,
            step_type.split("/", 1)[1].split("@", maxsplit=1)[0],
            call.data_class,
            mode["mode"],
            resource=plan.provider in self.auth.resources,
            identity=str(mode.get("identity") or ""),
        )

    async def _rest_handover(
        self, plan: StepPlan, step_type: str, call: Call, *, sent: bool = True
    ) -> tuple[Call, str | None]:
        """A REST action of a catalog link (ADR 0227): the class of the run
        written into the body where the action asks for it, over whatever
        the input holds, and the address of the entry, which the bridge
        calls unless the operator named one. Only the handed call carries
        both; the stored call stays as planned. Nothing for a step that is
        not ``sent`` (refused, or without a target)."""
        if not sent or self.link_handover is None or plan.provider is None or "/" not in step_type:
            return call, None
        capability = step_type.split("/", 1)[1].split("@", maxsplit=1)[0]
        found = await self.link_handover(plan.provider, capability)
        if not found:
            return call, None
        if "data_class" in found.get("run_fields", ()):
            config = dict(call.config) if isinstance(call.config, dict) else {}
            given = config.get("input")
            config["input"] = {
                **(given if isinstance(given, dict) else {}),
                "data_class": call.data_class,
            }
            call = dataclasses.replace(call, config=config)
        address = self.link_address(plan.provider) if self.link_address is not None else None
        return call, address

    async def _section(self, claim: Claim, workflow: Any) -> bool:
        """A step of a ``caller`` run: in the caller section only within the
        section; in the declared ``service`` section (ADR 0092) under the
        service identity. The first service step closes the caller section:
        the person's token is dropped, and no step runs as the person again."""
        assert claim.plan is not None  # noqa: S101 - planned runs carry their plan
        if step_mode(workflow.data, claim.plan.id)["mode"] == "caller":
            return await self._in_section(claim)
        if self.vault is not None:
            async with self.vault.lock:
                await self.vault.drop(claim.run_id)
        return True

    async def _llm_admit(
        self, claim: Claim, call: Call, view: Any, refused: str
    ) -> tuple[str, dict[str, Any] | None]:
        """FA-06, ADR 0084: an ``llm`` step only on a route allowed for the
        class of the run and within its budget; the answer cap goes along."""
        if (
            refused
            or self.llm is None
            or base_type(call.type) not in MODEL_TYPES
            or claim.plan is None
        ):
            return refused, None
        config = call.config if isinstance(call.config, dict) else {}
        reason, cap = await self.llm.admit(
            run_id=claim.run_id,
            workflow=view.workflow,
            environment=self.llm.environment,
            deployment_digest=view.deployment_digest,
            model=str(claim.plan.model or config.get("model", "")),
            data_class=call.data_class,
            max_tokens=config.get("max_tokens"),
        )
        if reason:
            return reason, None
        model = str(claim.plan.model or config.get("model", ""))
        return "", {"max_tokens": cap, "structured": self.llm.output_mode(model)}

    async def _halt_revoked(self, run_id: int, refused: str, view: Any) -> None:
        """The person or the delegation was revoked (FL-17), or the IdP no
        longer accepts the run's service account (FLO-28-A5): the run halts
        before the call and is never released again; unless a restore ended
        the delegation, then a new grant releases it (Ä-22, ADR 0160)."""
        with contextlib.suppress(InvalidTransitionError):
            await self.layer.hold_revoked(run_id, restore=refused == "restore_revoked")
        log.info("run %s halts: identity revoked", run_id)
        await self._tell_locked(run_id, view)

    async def _needs_reauth(self, run_id: int, view: Any) -> None:
        """The subject token no longer carries the run (SE-08): no step, no
        switch of identity; a run as the owner tells the owner (ADR 0214)."""
        with contextlib.suppress(InvalidTransitionError):
            await self.layer.token_expired(run_id, keep_lease=False)
        log.info("run %s needs re-authentication", run_id)
        if view.run_mode == "owner" and self.owner_reauth is not None:
            await self.owner_reauth(run_id)

    async def _tell_locked(self, run_id: int, view: Any) -> None:
        """A service run halted because its account is no longer accepted:
        the persons responsible for the account are told (FLO-28-A5). The
        notice has a transaction of its own after the halt and is recorded
        once per run (deduplication key)."""
        identity = view.identity if isinstance(view.identity, dict) else {}
        if identity.get("identity_kind") != "service" or self.account_locked is None:
            return
        await self.account_locked(run_id, str(identity.get("subject") or ""))

    async def _in_section(self, claim: Claim) -> bool:
        """A step of a ``caller`` run only within its section (P-05, SE-08):
        else the run goes to ``needs_reauth`` and the claim is withdrawn;
        there is no switch to ``service``."""
        if self.auth.delegations is not None:
            # The delegation is renewed per step (FL-15): no section bounds
            # the run; the credentials of the step decide.
            return True
        if self.vault is None:
            admitted = False
        else:
            async with self.vault.lock:
                admitted = await self.vault.admits(claim.run_id, claim.deadline)
        if not admitted:
            with contextlib.suppress(InvalidTransitionError):
                await self.layer.token_expired(claim.run_id, keep_lease=False)
            log.info("run %s needs re-authentication", claim.run_id)
        return admitted

    async def _credentials(  # noqa: PLR0913, PLR0917 - the facts of one call
        self,
        target: Target | None,
        run_id: int,
        lease_until: dt.datetime,
        call: Call,
        view: Any,
        *,
        service_entries: bool = False,
    ) -> StepCredentials:
        """The token and context of one call. ``service_entries`` True includes
        the entries that offer service identities only (ADR 0239): only the
        claim of a step passes it, after the link gate. A compensation does
        not pass that gate, so it never gets the token of a service account
        for one."""
        kind, subject, revoked = await self.layer.run_identity(run_id)
        if kind == "person" and revoked:
            # FL-17: checked for every step of a person run, also one whose
            # target asks for no subject token or that has no target.
            return StepCredentials(refused="identity_revoked")
        if target is None:
            return StepCredentials()
        step_type = effective_type(call.type, call.config)
        action = (step_type.split("/", 1)[1] if "/" in step_type else step_type).split("@")[0]
        scope = f"tool:{target.provider}/{action}:{target.effect(action)}"
        return await self.auth.for_step(
            provider=target.provider,
            trust=target.trust,
            run_as=dict(call.run_as),
            run_id=run_id,
            workflow=view.workflow,
            digest=view.deployment_digest,
            scope=scope,
            until=lease_until.timestamp(),
            identity=(kind, subject or "") if kind else None,
            service_entries=service_entries,
        )

    async def _refusal(  # noqa: PLR0913, PLR0917 - the facts of one claim
        self, claim: Claim, target: Target | None, step_type: str, call: Call, workflow: Any
    ) -> tuple[str | None, bool | None]:
        """Why the step gets no call ("" none) and whether its connection
        holds credentials (None: not asked). None as the reason: the
        connection is no longer shared with the identity of the run (FL-17,
        ADR 0158); the run waits before the step and nothing is sent."""
        plan = claim.plan
        assert plan is not None  # noqa: S101 - planned runs carry their plan
        refused = await self._refused(plan, target)
        refused = refused or await self._link_refused(plan, step_type, call, workflow)
        if refused or self.connection_use is None or not plan.connection or target is None:
            return refused, None
        kind, subject, _ = await self.layer.run_identity(claim.run_id)
        use = await self.connection_use.verdict(plan.connection, kind, subject)
        if use.reason == WITHDRAWN and not use.final:
            with contextlib.suppress(InvalidTransitionError):
                await self.layer.hold_withdrawn(claim.run_id)
            log.info("run %s halts before %s: connection withdrawn", claim.run_id, call.type)
            return None, use.secrets
        return use.reason, use.secrets

    async def _run_context(
        self, target: Target | None, call: Call, view: Any, refused: str = ""
    ) -> tuple[dict[str, Any] | None, str]:
        """The context of the run for a provider that declares it (ADR 0230),
        or the class of the refusal: a context that is not settled gives no
        call. ``(None, refused)`` for every other provider and for a step
        that is ``refused`` already."""
        if refused or target is None or not target.run_context:
            return None, refused
        try:
            block = await run_context.of_run(view, call.run_as, self.layer, self.registry)
        except run_context.UnsettledError as exc:
            return None, exc.reason
        subject = block["identity"]["subject"]
        if view.run_mode == "caller" and (
            self.run_holder is None or await self.run_holder(view.run_id, subject) != subject
        ):
            # Handed over (SE-08): another person continues the run than its
            # record names, so neither of the two would be right.
            return None, run_context.IDENTITY
        return block, ""

    async def _connection(
        self, claim: Claim, target: Target | None, refused: str, secrets: bool | None = None
    ) -> dict[str, Any] | None:
        """Name of the step's connection and, when it has secrets and the
        provider may receive them, a one-time reference (SE-93, P-41)."""
        plan = claim.plan
        if plan is None or not plan.connection or target is None or refused:
            return None
        out: dict[str, Any] = {"name": plan.connection}
        if self.connection_config is not None:
            out["config"] = await self.connection_config(plan.connection)
        if self.secret_refs is not None:
            reference = await self.secret_refs.issue(
                run_id=claim.run_id,
                step_id=claim.step_id,
                fence=claim.fence,
                connection=plan.connection,
                provider=target.provider,
                trust=target.trust,
                has_secrets=secrets,
            )
            if reference is not None:
                out["secret_ref"] = reference
        return out

    @staticmethod
    def _call_json(call: Call) -> dict[str, Any]:
        return {
            "run_id": call.run_id,
            "step_id": call.step_id,
            "type": call.type,
            "config": call.config,
            "idempotency_key": call.idempotency_key,
            "attempt": call.attempt,
            "data_class": call.data_class,
            "run_as": call.run_as,
            "compensation": call.compensation,
        }

    @staticmethod
    def _target_json(target: Target | None) -> dict[str, Any] | None:
        if target is None:
            return None
        return {
            "provider": target.provider,
            "endpoint": target.endpoint,
            "reach": target.reach,
            "trust": target.trust,
            "async_actions": list(target.async_actions),
        }

    async def _start_subflow(self, claim: Any, call: Call, workflow: Workflow) -> Result:
        await self.layer.mark(claim)
        if self.subflows is None:
            result = Result(Outcome.PERMANENT, {"class": "subflow_unavailable", "detail": None})
        else:
            try:
                result = await self.subflows.start(call, workflow)
            except Exception as exc:  # noqa: BLE001 - the child may have started
                log.warning("subflow start of run %s: %s", claim.run_id, type(exc).__name__)
                result = Result(Outcome.UNKNOWN_OUTCOME, {"class": "subflow_start_unknown"})
        await self.layer.report(claim, result.outcome, result.output, result.retry_after)
        return result

    async def _start_batch(self, claim: Any, call: Call, workflow: Workflow) -> Result:
        await self.layer.mark(claim)
        if self.batches is None:
            result = Result(Outcome.PERMANENT, {"class": "batch_unavailable", "detail": None})
        else:
            try:
                result = await self.batches.start(call, workflow)
            except Exception as exc:  # noqa: BLE001 - one transaction: written or nothing
                # Nothing was written, and a repeated start finds the batch.
                log.warning("batch start of run %s: %s", claim.run_id, type(exc).__name__)
                result = Result(Outcome.NOT_SENT, {"class": "batch_start_failed"})
        await self.layer.report(claim, result.outcome, result.output, result.retry_after)
        return result

    async def _state_step(self, claim: Any, call: Call, workflow: Workflow) -> Result:
        await self.layer.mark(claim)
        if self.state is None:
            result = Result(Outcome.PERMANENT, {"class": "state_unavailable", "detail": None})
        else:
            result = await self.state.execute(call, workflow)
        await self.layer.report(claim, result.outcome, result.output, result.retry_after)
        return result

    async def _notify_step(self, claim: Any, call: Call, workflow: Workflow, view: Any) -> Result:
        assert self.notifications is not None  # noqa: S101 - checked by the caller
        await self.layer.mark(claim)
        try:
            result = await self.notifications.execute(
                call,
                workflow,
                position=claim.idx,
                started_by=view.started_by,
                origin_run=view.origin_run,
            )
        except Exception as exc:  # noqa: BLE001 - one transaction: written or nothing
            log.warning("notification of run %s: %s", claim.run_id, type(exc).__name__)
            result = Result(Outcome.NOT_SENT, {"class": "notify_failed"})
        await self.layer.report(claim, result.outcome, result.output, result.retry_after)
        return result

    async def _emit_step(self, claim: Any, call: Call, workflow: Workflow) -> Result:
        assert self.events is not None  # noqa: S101 - checked by the caller
        await self.layer.mark(claim)
        try:
            result = await self.events.execute(call, workflow, position=claim.idx)
        except Exception as exc:  # noqa: BLE001 - a repeat finds what was accepted
            log.warning("event of run %s: %s", claim.run_id, type(exc).__name__)
            result = Result(Outcome.NOT_SENT, {"class": "emit_failed"})
        await self.layer.report(claim, result.outcome, result.output, result.retry_after)
        return result

    async def _answer_step(self, claim: Any, call: Call) -> Result:
        await self.layer.mark(claim)
        if self.answers is None:
            result = Result(Outcome.PERMANENT, {"class": "answer_off", "code": "FLOW-ANSWER-OFF"})
        else:
            try:
                result = await self.answers.execute(call)
            except Exception as exc:  # noqa: BLE001 - a repeat finds the kept answer
                log.warning("answer of run %s: %s", claim.run_id, type(exc).__name__)
                result = Result(Outcome.NOT_SENT, {"class": "answer_failed"})
        await self.layer.report(claim, result.outcome, result.output, result.retry_after)
        return result

    async def _artifact_step(self, claim: Any, call: Call, view: Any) -> Result:
        await self.layer.mark(claim)
        if self.artifacts is None:
            result = Result(Outcome.PERMANENT, {"class": "artifact_unavailable", "detail": None})
        else:
            try:
                result = await self.artifacts.execute(
                    call, origin_run=view.origin_run, trigger=view.input
                )
            except Exception as exc:  # noqa: BLE001 - one statement: written or nothing
                log.warning("artifact step of run %s: %s", claim.run_id, type(exc).__name__)
                result = Result(Outcome.NOT_SENT, {"class": "artifact_failed"})
        await self.layer.report(claim, result.outcome, result.output, result.retry_after)
        return result

    async def _executed_here(  # noqa: PLR0911 - one return per kind of step
        self, claim: Claim, call: Call, workflow: Workflow, view: Any
    ) -> Result | None:
        """Steps flow-control executes itself and never hands out, with their
        result; None: the step is one of a worker."""
        if is_start(call.type, claim.step_id):
            # flow-control starts the child itself (ADR 0064).
            return await self._start_subflow(claim, call, workflow)
        if is_batch_start(call.type, claim.step_id):
            # flow-control loads the rows and runs the chunks (ADR 0078).
            return await self._start_batch(claim, call, workflow)
        if is_state(call.type):
            # Workers have no database (B-04): flow-control reads and
            # writes the state itself (ADR 0076).
            return await self._state_step(claim, call, workflow)
        if self.notifications is not None and is_notify(call.type):
            # The message is recorded with its recipients; the outbox
            # delivers it (ADR 0113).
            return await self._notify_step(claim, call, workflow, view)
        if self.events is not None and is_emit(call.type):
            # One event per subscription into Flow's own event path (ADR 0119).
            return await self._emit_step(claim, call, workflow)
        if is_answer(call.type):
            # The answer waits in Flow's store for the receiver (ADR 0121).
            return await self._answer_step(claim, call)
        if is_artifact(call.type):
            # Artifacts live in Flow's store and are bound to the run (ADR 0125).
            return await self._artifact_step(claim, call, view)
        return None

    async def _done_here(self, claim: Claim, call: Call, workflow: Workflow, view: Any) -> bool:
        """:meth:`_executed_here`, with the span of the step."""
        started = time.time_ns()
        result = await self._executed_here(claim, call, workflow, view)
        if result is None:
            return False
        if self.traces is not None:
            ended = time.time_ns()
            self.traces.step(OwnStep(claim, workflow.data, view, call.type, result, started, ended))
        return True

    async def _trace(
        self,
        workflow: Workflow,
        view: Any,
        call: Call,
        *,
        target: Target | None,
        kind: str,
        plan: StepPlan | None = None,
        worker: str = "",
    ) -> dict[str, dict[str, Any]]:
        """What the spans of a step handed to a worker may say of the
        definition (ADR 0237). Its presence tells the worker that the trace of
        the claim is the run's own and may leave Flow."""
        run_id = call.run_id
        mode = None if self.traces is None else (await self.traces.modes.of([run_id])).get(run_id)
        if self.traces is None or mode is None:
            return {}
        named = await self.traces.handed(workflow.data, view, call, target=target, kind=kind)
        content = {} if plan is None else await self.traces.content(call, plan, mode, worker)
        return {"trace": {**named, **content}}

    @staticmethod
    def _answer(answer: Answer | None) -> dict[str, Any]:
        if answer is None:
            return {"state": None}
        return {"state": answer.state, "answer": answer.answer}

    # -- steps ----------------------------------------------------------------------

    async def _handed_out(self, claim: Claim, call: Call, target: Target | None) -> None:
        """Bookkeeping of a step handed to a worker: the provider that alone may
        bind uploads to the execution (ADR 0080), and the start of the access
        log entry (SE-61)."""
        if target is not None:
            await self.actions.grant_execution(
                target.provider,
                execution_id(claim.run_id, claim.step_id, claim.attempt),
                claim.deadline,
            )
        if self.access_log is not None:
            if len(self._inflight) > INFLIGHT_MAX:
                self._inflight.clear()
            self._inflight[(claim.run_id, claim.step_id, claim.fence)] = (
                time.monotonic(),
                call.type,
                argument_hash(call.config),
            )

    def _halted(self) -> bool:
        return platform_halt.active(self.halt)

    def _refuse_halted(self) -> None:
        if self._halted():
            raise ProtocolError(409, HALT_REASON)

    async def claim(self, request: Request) -> Response:
        peer = self._peer(request)
        body = await self._body(request)
        if self._halted():
            return JSONResponse({"claims": []})
        slots = max(0, min(int(body.get("slots", 1)), self.worker_limit))
        claims = await self.layer.claim(
            peer.identity,
            slots,
            pool=peer.pool or "default",
            limits=self.limits or None,
            worker_limit=self.worker_limit,
        )
        out = []
        for claim in claims:
            assert claim.plan is not None  # noqa: S101 - planned runs carry their plan
            view = await self.layer.run(claim.run_id)
            workflow = await self.interpreter.workflow(view.deployment_digest)
            if view.run_mode == "caller" and not await self._section(claim, workflow):
                continue
            call = build_call(
                workflow, claim.run_id, claim.plan, claim.idempotency_key, claim.attempt
            )
            target = await self._target(claim.plan)
            step_type = effective_type(call.type, call.config)
            if mcp_refused(call.type, call.config) or (
                target is not None
                and unapproved(target, step_type, workflow.capabilities.get(step_type))
            ):
                # SE-11, T-40: the step halts before the call; nothing is sent.
                # ADR 0072: so does an MCP target outside the step's ``allow``.
                with contextlib.suppress(InvalidTransitionError):
                    await self.layer.hold_unapproved(claim.run_id)
                log.info("run %s halts before %s: unapproved", claim.run_id, call.type)
                continue
            trace = (
                await self._trace(
                    workflow,
                    view,
                    call,
                    target=target,
                    kind=step_type,
                    plan=claim.plan,
                    worker=peer.identity,
                )
                if claim.own_trace
                else {}
            )
            refused, secrets = await self._refusal(claim, target, step_type, call, workflow)
            if refused is None:
                continue  # halted before the step: the connection is withdrawn
            refused, llm_call = await self._llm_admit(claim, call, view, refused)
            credentials = StepCredentials()
            if not refused:
                credentials = await self._credentials(
                    target, claim.run_id, claim.lease_until, call, view, service_entries=True
                )
                if credentials.refused in {"identity_revoked", "restore_revoked"}:
                    await self._halt_revoked(claim.run_id, credentials.refused, view)
                    continue
                if credentials.refused == "reauth":
                    # The subject token no longer carries the run (SE-08): no
                    # step, no switch of identity.
                    await self._needs_reauth(claim.run_id, view)
                    continue
                refused = credentials.refused or ""
            if not refused and await self._done_here(claim, call, workflow, view):
                continue
            context, refused = await self._run_context(target, call, view, refused)
            handed = call
            if not refused and target is not None and self.ingress is not None:
                # ADR 0096: artifacts of the run named in the input get a fetch
                # token for this execution; the stored call stays without it.
                config, refused = await hand_over(
                    self.ingress.pool,
                    self.ingress,
                    run_id=claim.run_id,
                    execution=execution_id(claim.run_id, claim.step_id, claim.attempt),
                    trigger=view.input,
                    config=call.config,
                )
                handed = dataclasses.replace(call, config=config)
            handed, address = await self._rest_handover(
                claim.plan, step_type, handed, sent=not refused and target is not None
            )
            if refused:
                target = None
                if len(self._denied) > INFLIGHT_MAX:
                    self._denied.clear()
                self._denied[(claim.run_id, claim.step_id, claim.fence)] = refused
            await self._handed_out(claim, call, target)
            out.append(
                {
                    "connection": await self._connection(claim, target, refused, secrets),
                    "proof": self.proofs.step(claim),
                    "run_id": claim.run_id,
                    "step_id": claim.step_id,
                    "fence": claim.fence,
                    "attempt": claim.attempt,
                    "repeatability": claim.repeatability,
                    "deadline": claim.deadline.isoformat(),
                    "lease_until": claim.lease_until.isoformat(),
                    "call": self._call_json(handed),
                    "target": self._target_json(target),
                    "refused": refused or None,
                    "llm": llm_call,
                    "traceparent": claim.own_trace if trace else claim.traceparent,
                    "token": credentials.token,
                    "context": credentials.context,
                    # Named by flow-control from the platform catalog, never
                    # by the step or its input (ADR 0227).
                    **({"address": address} if address else {}),
                    # Only for a provider that declares it (ADR 0230).
                    **({"run_context": context} if context else {}),
                    **trace,
                }
            )
        return JSONResponse({"claims": out})

    async def mark(self, request: Request) -> Response:
        claim = self._claim(request, await self._body(request))
        # A step claimed before the halt does not start after it: no mark, no call.
        self._refuse_halted()
        await self.layer.mark(claim)
        return Response(status_code=204)

    async def heartbeat(self, request: Request) -> Response:
        claim = self._claim(request, await self._body(request))
        status = await self.layer.heartbeat(claim)
        return JSONResponse({"status": status.value})

    async def report(self, request: Request) -> Response:
        body = await self._body(request)
        claim = self._claim(request, body)
        try:
            outcome = Outcome(str(body["outcome"]))
        except (KeyError, ValueError) as exc:
            raise ProtocolError(400, "invalid_outcome") from exc
        retry_after = body.get("retry_after")
        await self.layer.report(
            claim,
            outcome,
            body.get("output"),
            float(retry_after) if retry_after is not None else None,
        )
        refused = self._denied.pop((claim.run_id, claim.step_id, claim.fence), "")
        await self._log_access(claim, outcome.value, body.get("output"), refused)
        await self._audit_call(claim, outcome.value, refused)
        if (
            self.llm is not None
            and claim.plan is not None
            and base_type(claim.plan.type or "") in MODEL_TYPES
        ):
            view = await self.layer.run(claim.run_id)
            await self.llm.record(
                run_id=claim.run_id,
                workflow=view.workflow,
                environment=self.llm.environment,
                step=claim.step_id,
                output=body.get("output"),
            )
        return Response(status_code=204)

    # -- test-set runs (ADR 0083) ---------------------------------------------------

    async def evaluation_claim(self, request: Request) -> Response:
        peer = self._peer(request)
        await self._body(request)
        if self.llm is None or self._halted():
            return JSONResponse({"evaluation": None})
        return JSONResponse({"evaluation": await self.llm.claim(peer.identity)})

    async def evaluation_report(self, request: Request) -> Response:
        peer = self._peer(request)
        body = await self._body(request)
        results = body.get("results")
        if self.llm is None or not isinstance(results, list):
            raise ProtocolError(400, "invalid_request")
        try:
            out = await self.llm.report(
                peer.identity,
                int(body.get("id", 0)),
                str(body.get("token", "")),
                [r for r in results if isinstance(r, dict)],
                standin=bool(body.get("standin")),
            )
        except EvaluationError as exc:
            raise ProtocolError(409, "evaluation_refused", exc.detail) from exc
        return JSONResponse({"state": out["state"]})

    # -- reading steps of test runs (ADR 0180) ---------------------------------------

    async def _trial(
        self, request: Request, act: Callable[[TrialReads, str, dict[str, Any]], Awaitable[Any]]
    ) -> Any:
        peer = self._peer(request)
        body = await self._body(request)
        if self.trial_reads is None:
            raise ProtocolError(409, "trial_reads_disabled")
        try:
            return await act(self.trial_reads, peer.identity, body)
        except TrialReadError as exc:
            raise ProtocolError(exc.status, exc.reason) from exc

    async def trial_claim(self, request: Request) -> Response:
        peer = self._peer(request)
        await self._body(request)
        if self.trial_reads is None or self._halted():
            return JSONResponse({"trial_read": None})
        return JSONResponse({"trial_read": await self.trial_reads.claim(peer.identity)})

    async def trial_mark(self, request: Request) -> Response:
        # A read claimed before the halt does not start after it.
        self._refuse_halted()
        await self._trial(request, lambda reads, who, body: reads.mark(who, body.get("proof")))
        return Response(status_code=204)

    async def trial_heartbeat(self, request: Request) -> Response:
        status = await self._trial(
            request, lambda reads, who, body: reads.heartbeat(who, body.get("proof"))
        )
        return JSONResponse({"status": status})

    async def trial_report(self, request: Request) -> Response:
        await self._trial(
            request,
            lambda reads, who, body: reads.report(
                who, body.get("proof"), body.get("outcome"), body.get("output")
            ),
        )
        return Response(status_code=204)

    # -- deliveries of notifications (ADR 0113) --------------------------------------

    async def _delivery_refused(self, connection: str, target: Target, identity: str) -> str:
        """The connection of a delivery must be in force, bound to its
        provider (SE-58) and shared with the service identity (ADR 0158). A
        message goes as that identity and not as the run, so there is no
        context of a run for a provider that declares it (ADR 0230)."""
        if target.run_context:
            return run_context.UNSETTLED
        if self.connections is not None:
            binding = (await self.connections()).get(connection)
            if binding is None or binding.provider_name() != target.provider:
                return "connection"
        return await delivery_refusal(self.connection_use, connection, identity)

    async def _delivery_call(
        self, job: dict[str, Any], outbox: Notifications
    ) -> dict[str, Any] | str:
        """The provider call of one delivery, guarded like the call of a
        step: usable provider, connection in force and bound to it, settings,
        a one-time secret reference and the service token. A reason instead
        when the call may not go out."""
        try:
            target = await self.registry.target(job["provider"])
        except LookupError:
            return "provider_unavailable"
        if not target.usable or target.reach == "back_channel" or not target.endpoint:
            return "provider_unavailable"
        try:
            view = await self.layer.run(job["run_id"])
        except RunNotFoundError:
            return "run_gone"
        workflow = await self.interpreter.workflow(view.deployment_digest)
        run_as = workflow.spec.get("run_as") or {}
        identity = outbox.identity or str(run_as.get("identity") or "")
        refused = await self._delivery_refused(job["connection"], target, identity)
        if refused:
            return refused
        step_id = str(job["execution"])
        until = dt.datetime.now(dt.UTC) + dt.timedelta(seconds=outbox.lease_s / 2)
        # Always the service identity: a message is never sent as a person.
        credentials = await self.auth.for_step(
            provider=target.provider,
            trust=target.trust,
            run_as={"mode": "service", "identity": identity},
            run_id=job["run_id"],
            workflow=view.workflow,
            digest=view.deployment_digest,
            scope=f"tool:{target.provider}/{job['action']}:{target.effect(job['action'])}",
            until=until.timestamp(),
        )
        if credentials.refused:
            return "token"
        connection: dict[str, Any] = {"name": job["connection"]}
        if self.connection_config is not None:
            connection["config"] = await self.connection_config(job["connection"])
        if self.secret_refs is not None:
            reference = await self.secret_refs.issue(
                run_id=job["run_id"],
                step_id=step_id,
                fence=job["attempt"],
                connection=job["connection"],
                provider=target.provider,
                trust=target.trust,
            )
            if reference is not None:
                connection["secret_ref"] = reference
        await self.actions.grant_execution(
            target.provider, execution_id(job["run_id"], step_id, job["attempt"]), until
        )
        handed: dict[str, Any] = {}
        if job.get("internal_target"):
            # Only a delivery of an approved channel carries it; no claim of
            # a step does (ADR 0120).
            handed["internal_target"] = str(job["internal_target"])
        return {
            **handed,
            "id": job["id"],
            "token": job["token"],
            "deadline": until.isoformat(),
            "call": {
                "run_id": job["run_id"],
                "step_id": step_id,
                "type": f"{target.provider}/{job['action']}@1",
                "config": {"input": job["input"]},
                "idempotency_key": f"{step_id}/{job['attempt']}",
                "attempt": job["attempt"],
            },
            "target": self._target_json(target),
            "connection": connection,
            "token_bearer": credentials.token,
            "context": credentials.context,
        }

    async def _delivery_peer(self, request: Request) -> Peer:
        """A worker of a pool that delivers notifications. A refusal is on
        the governance chain, once per worker and hour."""
        peer = self._peer(request)
        if peer.pool in self.notification_pools:
            return peer
        now = time.monotonic()
        last = self._refused_claims.get(peer.identity)
        if self.notifications is not None and (last is None or now - last >= REFUSAL_AUDIT_S):
            if len(self._refused_claims) >= REFUSAL_AUDIT_MAX:
                self._refused_claims.clear()
            self._refused_claims[peer.identity] = now
            await governance.append(
                self.notifications.pool,
                "notification.claim_refused",
                object_kind="worker",
                object_id=peer.identity[:128],
                actor=peer.identity[:128],
                detail={"pool": peer.pool},
            )
        log.warning("worker %s may not deliver notifications", peer.identity)
        raise ProtocolError(403, "pool_not_allowed")

    async def notification_claim(self, request: Request) -> Response:
        peer = await self._delivery_peer(request)
        body = await self._body(request)
        if self.notifications is None or self._halted():
            return JSONResponse({"deliveries": []})
        out = []
        try:
            slots = int(body.get("slots", 1))
        except (TypeError, ValueError) as exc:
            raise ProtocolError(400, "invalid_request") from exc
        for job in await self.notifications.claim(peer.identity, slots):
            handed = await self._delivery_call(job, self.notifications)
            if isinstance(handed, str):
                # Nothing was sent; an operator sends it again after the repair.
                await self.notifications.report(job["id"], job["token"], "permanent", handed)
                continue
            out.append(handed)
        return JSONResponse({"deliveries": out})

    async def notification_report(self, request: Request) -> Response:
        await self._delivery_peer(request)
        body = await self._body(request)
        if self.notifications is None:
            raise ProtocolError(409, "notifications_disabled")
        try:
            delivery, token = int(body["id"]), str(body["token"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ProtocolError(400, "invalid_request") from exc
        taken = await self.notifications.report(
            delivery, token, str(body.get("outcome", "")), str(body.get("error") or "")
        )
        if not taken:
            raise ProtocolError(409, "lease_lost")
        return Response(status_code=204)

    async def _log_access(self, claim: Claim, outcome: str, output: Any, denied: str) -> None:
        """SE-61: one row per reported attempt, without the output itself;
        ``denied`` is the reason code of a step refused at the claim."""
        if self.access_log is None:
            return
        started, scope, args_hash = self._inflight.pop(
            (claim.run_id, claim.step_id, claim.fence), (None, "", argument_hash(None))
        )
        view = await self.layer.run(claim.run_id)
        await self.access_log.record(
            AccessRecord(
                person_id=view.started_by,
                workflow=view.workflow,
                digest=view.deployment_digest,
                run_id=claim.run_id,
                step_id=claim.step_id,
                attempt=claim.attempt,
                run_mode=view.run_mode,
                scope=scope or "unknown",
                decision="deny" if denied else "allow",
                reason_code=denied,
                argument_hash=args_hash,
                outcome=outcome,
                size_bytes=size_of(output),
                duration_ms=None if started is None else int((time.monotonic() - started) * 1000),
            )
        )

    async def _audit_call(self, claim: Claim, outcome: str, refused: str = "") -> None:
        """PLT-19-A1, FLO-52-A1: in the stack a call that writes, sends or
        deletes at its target gives one row as the caller, with the
        correlation id of the run: target, capability, effect and result,
        never arguments or output. A call that only reads gives none, nor
        does a call refused at the claim (``refused``): it never reached the
        target, and the access log keeps its reason (SE-61)."""
        active = platform_audit.forwarder()
        if active is None or claim.plan is None or refused:
            return
        target = await self._target(claim.plan)
        if target is None:
            return
        step_type = effective_type(claim.plan.type or "", claim.plan.config or {})
        action = (step_type.split("/", 1)[1] if "/" in step_type else step_type).split("@")[0]
        view = await self.layer.run(claim.run_id)
        kind, subject = platform_audit.caller_identity(view.identity, view.started_by)
        row = platform_audit.step_call(
            provider=target.provider,
            action=action,
            effect=target.effect(action),
            outcome=outcome,
            run_id=claim.run_id,
            step_id=claim.step_id,
            identity_kind=kind,
            subject=subject,
            writer=active.writer,
            correlation_id=view.correlation_id,
        )
        await platform_audit.record_step_call(self.actions.pool, row)

    # -- back channel and callbacks ----------------------------------------------

    async def job(self, request: Request) -> Response:
        body = await self._body(request)
        claim = self._claim(request, body)
        target = await self._target(claim.plan)
        if target is None or target.reach != "back_channel":
            raise ProtocolError(409, "not_back_channel")
        call = body.get("call")
        if not isinstance(call, dict) or not isinstance(body.get("action"), str):
            raise ProtocolError(400, "invalid_request")
        if target.trust == "external" and "connection" in call:
            # F3 / AR-61: no connection secrets over the back channel to external.
            raise ProtocolError(403, "no_secrets_to_external")
        job_id = await self.actions.enqueue(
            target.provider,
            body["action"],
            call,
            run_id=claim.run_id,
            fence=claim.fence,
            repeatability=claim.repeatability,
            deadline=claim.deadline,
        )
        return JSONResponse({"id": job_id})

    async def job_wait(self, request: Request) -> Response:
        body = await self._body(request)
        claim = self._claim(request, body)
        job_id = str(body.get("id", ""))
        if await self.actions.job_owner(job_id) != (claim.run_id, claim.fence):
            raise ProtocolError(403, "foreign_job")
        answer = await self.actions.wait_job(job_id, float(body.get("wait", 0)))
        return JSONResponse(self._answer(answer))

    async def callback(self, request: Request) -> Response:
        claim = self._claim(request, await self._body(request))
        target = await self._target(claim.plan)
        if target is None:
            raise ProtocolError(409, "no_provider")
        callback_id, token = await self.actions.open_callback(
            target.provider, run_id=claim.run_id, fence=claim.fence, deadline=claim.deadline
        )
        url = f"{self.callback_base.rstrip('/')}/provider/v1/callbacks/{callback_id}"
        return JSONResponse({"id": callback_id, "url": url, "token": token})

    async def callback_wait(self, request: Request) -> Response:
        body = await self._body(request)
        claim = self._claim(request, body)
        callback_id = str(body.get("id", ""))
        if await self.actions.callback_owner(callback_id) != (claim.run_id, claim.fence):
            raise ProtocolError(403, "foreign_callback")
        answer = await self.actions.wait_callback(callback_id, float(body.get("wait", 0)))
        return JSONResponse(self._answer(answer))

    # -- compensations -------------------------------------------------------------

    async def _compensation_trace(
        self, call: Call, plan: StepPlan | None, target: Target | None, kind: str
    ) -> dict[str, Any]:
        """The run's own trace and the names for the span of a compensation."""
        run_id = call.run_id
        try:
            view = await self.layer.run(run_id)
            workflow = await self.interpreter.workflow(view.deployment_digest)
        except Exception as exc:  # noqa: BLE001 - a compensation does not fail for its trace
            log.warning("trace of run %s not read: %s", run_id, type(exc).__name__)
            return {}
        if view.own_trace is None:
            return {}
        trace = await self._trace(workflow, view, call, target=target, kind=kind, plan=plan)
        return {"traceparent": view.own_trace, **trace} if trace else {}

    async def trace_modes(self, request: Request) -> Response:
        """What runs may leave at the collector, asked by a worker right before
        it sends their spans (ADR 0240). A run that is missing leaves nothing."""
        self._peer(request)
        runs = (await self._body(request)).get("runs")
        if not isinstance(runs, list) or not all(isinstance(r, int) for r in runs):
            raise ProtocolError(400, "invalid_runs")
        modes = {} if self.traces is None else await self.traces.modes.of(runs)
        return JSONResponse({"modes": {str(run): mode.wire() for run, mode in modes.items()}})

    async def trace_known(self, request: Request) -> Response:
        """The credentials the data of a run names, asked by the worker that looks
        through a call of it in debug (ADR 0242). Without an answer it shows nothing."""
        peer = self._peer(request)
        run = (await self._body(request)).get("run")
        if not isinstance(run, int):
            raise ProtocolError(400, "invalid_runs")
        found = None if self.traces is None else await self.traces.credentials(run, peer.identity)
        return JSONResponse(found or {})

    async def _compensation_step(self, proof: str, claim: Any, outputs: list[Any]) -> Response:
        renderer = CompensationRenderer(self.layer, self.interpreter)
        nxt = await renderer.next(claim, outputs)
        target = await self._target(nxt.plan)
        trace: dict[str, Any] = {}
        if nxt.call is not None:
            config = nxt.call.config if isinstance(nxt.call.config, dict) else {}
            if mcp_refused(nxt.call.type, config):
                # ADR 0072: a target outside ``allow`` gets no token and no call.
                target = None
            if self.traces is not None:
                trace = await self._compensation_trace(
                    nxt.call, nxt.plan, target, effective_type(nxt.call.type, config)
                )
        credentials = StepCredentials()
        context: dict[str, Any] | None = None
        if nxt.call is not None and target is not None:
            view = await self.layer.run(claim.run_id)
            credentials = await self._credentials(
                target, claim.run_id, claim.lease_until, nxt.call, view
            )
            context, refused = await self._run_context(
                target, nxt.call, view, credentials.refused or ""
            )
            if refused:
                # No token, no call: the compensation fails closed (ADR 0056);
                # the same without a settled context of the run (ADR 0230).
                target = None
        return JSONResponse(
            {
                "proof": proof,
                "run_id": claim.run_id,
                "path": claim.path,
                "attempt": claim.attempt,
                "ok": nxt.ok,
                "call": self._call_json(nxt.call) if nxt.call else None,
                "target": self._target_json(target),
                "token": credentials.token,
                "context": credentials.context,
                **({"run_context": context} if context else {}),
                **trace,
            }
        )

    def _compensation(self, request: Request, body: dict[str, Any]) -> Any:
        try:
            return self.proofs.open_compensation(str(body["proof"]), self._peer(request).identity)
        except (KeyError, ProofError) as exc:
            raise ProtocolError(403, "invalid_proof") from exc

    async def compensation_claim(self, request: Request) -> Response:
        peer = self._peer(request)
        if self._halted():
            return JSONResponse({"compensation": None})
        claim = await self.layer.claim_compensation(peer.identity, peer.pool or "default")
        if claim is None:
            return JSONResponse({"compensation": None})
        return await self._compensation_step(self.proofs.compensation(claim), claim, [])

    async def compensation_next(self, request: Request) -> Response:
        body = await self._body(request)
        claim = self._compensation(request, body)
        outputs = body.get("outputs", [])
        if not isinstance(outputs, list):
            raise ProtocolError(400, "invalid_request")
        return await self._compensation_step(str(body["proof"]), claim, outputs)

    async def compensation_mark(self, request: Request) -> Response:
        claim = self._compensation(request, await self._body(request))
        self._refuse_halted()
        await self.layer.mark_compensation(claim)
        return Response(status_code=204)

    async def compensation_heartbeat(self, request: Request) -> Response:
        claim = self._compensation(request, await self._body(request))
        status = await self.layer.heartbeat_compensation(claim)
        return JSONResponse({"status": status.value})

    async def compensation_report(self, request: Request) -> Response:
        body = await self._body(request)
        claim = self._compensation(request, body)
        await self.layer.report_compensation(claim, bool(body.get("ok")))
        return Response(status_code=204)

    # -- pull polling (ADR 0038) ---------------------------------------------------

    async def poll_claim(self, request: Request) -> Response:
        self._poll_peer(request)
        body = await self._body(request)
        if self._halted():
            return JSONResponse({"jobs": []})
        limit = max(1, min(int(body.get("limit", POLL_CLAIM_MAX)), POLL_CLAIM_MAX))
        jobs = await self.registry.claim_poll(limit=limit)
        out = []
        for j in jobs:
            job: dict[str, Any] = {
                "subscription": j.subscription,
                "provider": j.provider,
                "endpoint": j.endpoint,
                "trigger": j.trigger,
                "config": j.config,
                "source": j.source,
                "position": j.position,
                "epoch": j.epoch,
            }
            if j.connection:
                job["connection"] = await self._poll_connection(j)
            out.append(job)
        return JSONResponse({"jobs": out})

    async def _poll_connection(self, job: PollJob) -> dict[str, Any]:
        """Name, settings and a one-time secret reference bound to this poll
        (ADR 0089); the poller passes them on and never sees a value."""
        name = str((job.connection or {})["name"])
        out: dict[str, Any] = {"name": name}
        if self.connection_config is not None:
            out["config"] = await self.connection_config(name)
        if self.secret_refs is not None:
            try:
                target = await self.registry.target(job.provider)
            except LookupError:
                return out
            reference = await self.secret_refs.issue_for_poll(
                subscription=job.subscription,
                epoch=job.epoch,
                connection=name,
                provider=job.provider,
                trust=target.trust,
            )
            if reference is not None:
                out["secret_ref"] = reference
        return out

    async def poll_deliver(self, request: Request) -> Response:
        self._poll_peer(request)
        if self.ingress is None:
            raise ProtocolError(503, "polling_disabled")
        body = await self._body(request)
        events = body.get("events")
        position = body.get("position")
        if not isinstance(events, list) or (position is not None and not isinstance(position, str)):
            raise ProtocolError(400, "invalid_request")
        try:
            subscription, epoch = str(body["subscription"]), int(body["epoch"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ProtocolError(400, "invalid_request") from exc
        try:
            result = await self.ingress.deliver(None, subscription, epoch, events, position)
        except ContractError as exc:
            raise ProtocolError(exc.status, exc.reason) from exc
        return JSONResponse(
            {
                "results": [
                    {"id": r.id, "status": r.status, "reason": r.reason, "sequence": r.sequence}
                    for r in result.results
                ],
                "position_stored": result.position_stored,
            }
        )

    # -- application ---------------------------------------------------------------

    def app(self) -> Starlette:
        async def on_error(request: Request, exc: Exception) -> Response:
            if isinstance(exc, ProtocolError):
                return JSONResponse(
                    {"reason": exc.reason, "detail": exc.detail}, status_code=exc.status
                )
            if isinstance(exc, DeferredError):
                return JSONResponse({"reason": "deferred", "detail": str(exc)}, status_code=409)
            if isinstance(exc, FencedError):
                return JSONResponse({"reason": "fenced", "detail": str(exc)}, status_code=409)
            if isinstance(exc, InvalidTransitionError):
                return JSONResponse({"reason": "invalid", "detail": str(exc)}, status_code=409)
            raise exc  # pragma: no cover - registered only for the classes above

        routes = {
            "claim": self.claim,
            "mark": self.mark,
            "heartbeat": self.heartbeat,
            "report": self.report,
            "jobs": self.job,
            "jobs/wait": self.job_wait,
            "callbacks": self.callback,
            "callbacks/wait": self.callback_wait,
            "compensations/claim": self.compensation_claim,
            "compensations/next": self.compensation_next,
            "compensations/mark": self.compensation_mark,
            "compensations/heartbeat": self.compensation_heartbeat,
            "compensations/report": self.compensation_report,
            "polls/claim": self.poll_claim,
            "polls/deliver": self.poll_deliver,
            "evaluations/claim": self.evaluation_claim,
            "evaluations/report": self.evaluation_report,
            "notifications/claim": self.notification_claim,
            "notifications/report": self.notification_report,
            "trace-modes": self.trace_modes,
            "trace-known": self.trace_known,
            "trials/claim": self.trial_claim,
            "trials/mark": self.trial_mark,
            "trials/heartbeat": self.trial_heartbeat,
            "trials/report": self.trial_report,
        }
        return Starlette(
            routes=[Route(f"{PREFIX}/{p}", h, methods=["POST"]) for p, h in routes.items()],
            exception_handlers={
                ProtocolError: on_error,
                DeferredError: on_error,
                FencedError: on_error,
                InvalidTransitionError: on_error,
            },
        )

    def secured_app(self, revocations: Revocations) -> ASGIApp:
        """Only worker certificates of the Flow CA (B-16, T-67)."""
        return RequirePeer(self.app(), "worker", revocations)
