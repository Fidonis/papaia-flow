"""Commands of ``flow-api`` to ``flow-control`` (SE-39 a/e, AR-28; ADR 0044).

``flow-api`` authorises every request itself and reads from the database with
its own role; everything that changes the state of runs, subscriptions or
providers, and every activation, is a command to the leader of
``flow-control``, which writes it with its epoch.

* :class:`LocalControl` executes a command (in ``flow-control``, and in the
  tests of the API in one process).
* :func:`command_app` serves the commands on the command listener of
  ``flow-control``: mTLS with a service client certificate of the Flow CA,
  only ``service/api``.
* :class:`RemoteControl` is the side of ``flow-api``. An unreachable leader is
  ``FLOW-API-CONTROL-UNAVAILABLE`` (503); reads are not affected.

Every command carries the id that ``flow-api`` derives from caller,
idempotency key and request. ``flow-control`` stores the answer under that id
for 24 h: a repeated command, because the answer of the first was lost on the
way back, gets the stored answer instead of a second effect.
"""

from __future__ import annotations

import asyncio
import dataclasses
import datetime as dt
import functools
import hashlib
import json
import logging
import re
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol

import asyncpg
import httpx
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route
from starlette.types import ASGIApp

from papaia_flow_contract.admin import Catalog, ErasedError, NotFoundError
from papaia_flow_contract.publisher import Publisher, SignatureRefusedError
from papaia_flow_contract.registry import Binding, DecisionError, MaintenanceError
from papaia_flow_contract.registry import Registry as ProviderRegistry
from papaia_flow_contract.tls import Peer, RequirePeer, Revocations
from papaia_flow_definition.compliance import Codetermination
from papaia_flow_definition.strict_yaml import load
from papaia_flow_engine import switches
from papaia_flow_engine.interface import (
    ConcurrencyLimitError,
    FencedError,
    InvalidTransitionError,
    ResumeRefusedError,
    ReviewDecision,
    RunNotFoundError,
    RunStart,
)
from papaia_flow_engine.pg import PgExecutionLayer
from papaia_flow_engine.run_identity import (
    MISSING,
    OWNER_DELEGATION_MISSING,
    OWNER_ONLY,
    SERVICE_ACCOUNT_PREFIX,
    RunIdentity,
    RunIdentityError,
)
from papaia_flow_interpreter.calendar import Calendar
from papaia_flow_interpreter.planner import DefinitionNotRunnableError, Interpreter
from papaia_flow_release.approval import EXPRESS_LEVELS, promotion_slots
from papaia_flow_release.bundle import BundleError
from papaia_flow_release.environment import Environment
from papaia_flow_release.lock import pinned_env
from papaia_flow_release.rules import RulesError
from papaia_flow_release.versioning import VersionError, clean_label, clean_note
from papaia_flow_services import (
    approval_rules,
    blocklog,
    channels,
    declared_secrets,
    governance,
    links,
    links_api,
    me_delegations,
    me_settings,
    platform_audit,
    platform_halt,
    recovery,
    responsibility,
    run_ratings,
    schedule_calendar,
    service_accounts,
    subject_rights,
    trace_debug,
    trace_modes,
    trace_notice,
    webhook_answers,
    workflow_events,
    workflow_requests,
    workflow_settings,
    workflows,
)
from papaia_flow_services import evidence as evidence_lifecycle
from papaia_flow_services import limits as run_limits
from papaia_flow_services.access_store import AccessStore
from papaia_flow_services.api_store import IDEMPOTENCY_KEEP_S, Deployments, load_deployment
from papaia_flow_services.approvals import DEFAULT_ZONE, ApprovalError, Approvals
from papaia_flow_services.broker import SubjectRefusedError, SubjectVault, start_caller
from papaia_flow_services.bundles import (
    Exporter,
    NotCheckedError,
    PersonsError,
    PublisherError,
    Publishers,
)
from papaia_flow_services.connections import ConnectionChangeError, ConnectionSpec, ConnectionStore
from papaia_flow_services.four_eyes import SELF_APPROVAL_FLAG, Setting
from papaia_flow_services.llm_control import EvaluationError, LlmControl
from papaia_flow_services.notifications import Notifications, NotifyError
from papaia_flow_services.problems import STATUS, ApiError
from papaia_flow_services.protected_hosts import ProtectedHostsFile
from papaia_flow_services.recertification import Recertification
from papaia_flow_services.releases import (
    Prepared,
    ReleaseError,
    Releases,
    blocked_capabilities,
    prepare,
)
from papaia_flow_services.responsibility import Deputies
from papaia_flow_services.run_delegation import (
    DelegationError,
    Renewer,
    Revocation,
    RunDelegations,
)
from papaia_flow_services.secret_refs import RedemptionRefusedError, SecretReferences
from papaia_flow_services.secret_store import BuiltinSecrets, SecretError
from papaia_flow_services.security_profile import KRITIS, STANDARD
from papaia_flow_services.state_store import LookupError_, StateStore
from papaia_flow_services.trace_debug import TraceDebug
from papaia_flow_services.trial_reads import READ_REFUSED as TRIAL_READ_REFUSED
from papaia_flow_services.trial_reads import TrialReads
from papaia_flow_services.trial_sign_in import FAILED as TRIAL_FAILED
from papaia_flow_services.trial_sign_in import TrialCommands, TrialCustody
from papaia_flow_services.versions import Versions

log = logging.getLogger(__name__)

PREFIX = "/control/v1/commands"
API_SERVICE = "api"
# Secret redemptions relayed by flow-ingress (ADR 0053).
REDEMPTION_PATH = "/control/v1/secret-redemptions"
INGRESS_SERVICE = "ingress"
REDEMPTION_MAX_BYTES = 16 * 1024
COMMAND_ID = re.compile(r"^[0-9a-f]{64}$")
# Reading commands whose answer is never stored: the export of an access
# request carries run payloads (ADR 0087).
# The export of a bundle is built anew each time: the same deployment gives
# the same bytes without a stored answer (ADR 0114).
# What a person reads about themselves is built anew too (ADR 0124).
# The code of a test run's sign-in is redeemed once; neither its answer nor
# the end of the test run is kept (ADR 0179).
UNSTORED = frozenset(
    {
        "subject_export",
        "subject_overview",
        "export_bundle",
        "redeem_trial_code",
        "end_trial",
        # A read of a test run carries the person's data (ADR 0180).
        "trial_read",
        "trial_read_wait",
        *me_settings.UNSTORED,
        *me_delegations.UNSTORED,
        *run_ratings.UNSTORED,
    }
)
TIMEOUT_S = 30.0


# Commands whose effect belongs to the governance chain (SE-60): action,
# object kind and the object named by the arguments. Activations are chained
# in the transaction that stores the deployment (api_store.Deployments.add).
GOVERNED: dict[str, tuple[str, str, Callable[[dict[str, Any]], object]]] = {
    "register_provider": (
        "provider.registered",
        "provider",
        lambda a: a["manifest"]["metadata"]["name"],
    ),
    "decide_provider": (
        "provider.decided",
        "provider",
        lambda a: f"{a['name']}={a['decision']}",
    ),
    # A maintenance change (SE-96 a): one administrator and the publisher's
    # signature; the chain names the image (ADR 0100).
    "maintain_provider": (
        "provider.maintained",
        "provider",
        lambda a: f"{a['manifest']['metadata']['name']}@{a['image_digest']}",
    ),
    "set_secret": ("secret.set", "connection", lambda a: f"{a['connection']}/{a['name']}"),
    "delete_secret": (
        "secret.deleted",
        "connection",
        lambda a: f"{a['connection']}/{a['name']}",
    ),
    "kill_switch": ("kill_switch.set", "scope", lambda a: f"{a['scope']}={bool(a['on'])}"),
    "reset_position": ("subscription.position_reset", "subscription", lambda a: a["subscription"]),
    "replay": ("event.replayed", "event", lambda a: a["sequence"]),
    # Lookup tables steer runs without a release (ADR 0076).
    # Votes leave evidence in the same transaction (SE-57); the chain
    # records the request and its outcome.
    "decide_approval": ("approval.decided", "approval_task", lambda a: a["task"]),
    "set_calendar": ("calendar.set", "folder", lambda a: a["folder"]),
    # A signal steers waiting runs (FA-35, ADR 0095); the correlation can name
    # a person and stays out of the chain.
    "signal": ("run.signalled", "workflow", lambda a: f"{a['workflow']}/{a['signal']}"),
    # Data-subject requests (ADR 0087): the chain names the kind and the
    # request, never the person.
    "subject_request": (
        "subject_request.received",
        "subject_request",
        lambda a: a["request"]["kind"],
    ),
    "subject_export": ("subject_request.exported", "subject_request", lambda a: a["request"]),
    "subject_overview": ("subject_request.viewed", "subject_request", lambda a: a["request"]),
    # The request is chained by LlmControl.request with the evaluation id,
    # a judging request by LlmControl.judge.
    # A definition leaves the installation as a signed bundle (ADR 0114).
    "export_bundle": ("workflow.exported", "workflow", lambda a: a["workflow"]),
    # The trust store of publisher keys decides what is imported as trusted.
    "propose_publisher": ("publisher.proposed", "publisher", lambda a: a["name"]),
    "decide_publisher": (
        "publisher.decided",
        "publisher",
        lambda a: f"{a['key_id']}={a['decision']}",
    ),
    "propose_lookup": ("lookup.proposed", "lookup", lambda a: f"{a['folder']}/{a['name']}"),
    "decide_lookup": (
        "lookup.decided",
        "lookup",
        lambda a: f"{a['folder']}/{a['name']}@{a['version']}={a['decision']}",
    ),
    # Links of add-ons (ADR 0115).
    **links.GOVERNED,
    # The deputy of a workflow (GV-18, ADR 0167); the chain names the workflow only.
    "set_deputy": ("workflow.deputy_set", "workflow", lambda a: a["workflow"]),
}


# Free text of a command that the chain names by its SHA-256 only: the text
# belongs to the data of the run and is erased with it, the immutable chain
# keeps proof that it was given (FLO-09-A1).
DIGESTED: dict[str, tuple[str, ...]] = {"decide_approval": ("comment",)}


def _digests(name: str, args: Mapping[str, Any]) -> dict[str, str]:
    out = {}
    for key in DIGESTED.get(name, ()):
        value = args.get(key)
        if isinstance(value, str) and value.strip():
            digest = hashlib.sha256(value.strip().encode("utf-8")).hexdigest()
            out[f"{key}_sha256"] = "sha256:" + digest
    return out


# Commands whose handler writes the one row of the action itself (the
# operator action of the execution layer, FLO-52-A1); the chain entry of the
# command then gives none.
ROW_BY_HANDLER = frozenset({"kill_switch"})
# Answers of flow-api that mean the caller may not, as opposed to an error.
_DENIED_STATUS = frozenset({401, 403, 404})


class ControlPort(Protocol):
    async def send(self, name: str, args: dict[str, Any], command_id: str) -> Any: ...


# The code of the audit row when a governed command fails with an error that
# is no answer of the API (database, network, a bug): the row is written all
# the same (PLT-19, FLO-52-A1), without the text of the exception.
INTERNAL_ERROR = "FLOW-API-INTERNAL"


def _error(code: str, detail: str = "", **extra: Any) -> ApiError:
    return ApiError(code, detail, **extra)


GOVERNED.update(workflow_settings.GOVERNED)
GOVERNED.update(trace_modes.GOVERNED)
GOVERNED.update(trace_debug.GOVERNED)
GOVERNED.update(me_settings.GOVERNED)
GOVERNED.update(run_limits.GOVERNED)


@dataclass
class LocalControl:
    """Executes the commands with the leader's execution layer."""

    pool: asyncpg.Pool
    layer: PgExecutionLayer
    interpreter: Interpreter
    catalog: Catalog
    providers: ProviderRegistry
    deployments: Deployments
    environment: Environment = field(default_factory=lambda: Environment("dev"))
    holidays: frozenset[dt.date] = frozenset()
    # Purpose categories of the installation (ADR 0073).
    codetermination: Codetermination = field(default_factory=Codetermination)
    # Built-in secret store (ADR 0051); None: secrets are not configured.
    secrets: BuiltinSecrets | None = None
    # Custody of subject tokens (ADR 0055); None: no 'caller' run starts.
    vault: SubjectVault | None = None
    # Delegations flow.run (FL-15, ADR 0137): when set, a person run needs
    # an active delegation of its person and keeps no start token.
    delegations: RunDelegations | None = None
    # The IdP side of the delegations (RFC 7009 when a person revokes one).
    delegation_renewer: Renewer | None = None
    # The retention settings the summary of the personal area names (ADR 0124).
    me_periods: me_settings.Periods = field(default_factory=me_settings.Periods)
    # Keyed pseudonyms of SE-61 and the evidence retention (ADR 0067), for
    # data-subject requests (ADR 0087); None: requests are refused.
    pseudonyms: governance.Pseudonyms | None = None
    evidence_retention: evidence_lifecycle.Retention = field(
        default_factory=evidence_lifecycle.Retention
    )
    # A test-set run of the llm stand-in counts for the gate (dev stack only,
    # FLOW_LLM_ACCEPT_STANDIN; ADR 0083).
    llm_accept_standin: bool = False
    # Under ``kritis`` a new version needs a change note (ADR 0114).
    security_profile: str = STANDARD
    # The key the installation signs its bundles with (ADR 0114); None: no export.
    export_key: Ed25519PrivateKey | None = None
    # The notification outbox of the process (ADR 0113); None: an own one.
    outbox: Notifications | None = None
    # The protected hosts of the platform (ADR 0131); None: nothing is listed.
    protected: ProtectedHostsFile | None = None
    # Halt of the whole platform (FL-40, ADR 0134); None outside a platform.
    halt: platform_halt.HaltWatch | None = None
    # Tokens of test runs from the silent sign-in at flow-engine (ADR 0179);
    # the same custody as the per-step tokens of the worker protocol. None:
    # no test run gets a token.
    trials: TrialCustody | None = None
    # Reading steps of test runs on a worker (ADR 0180); the same queue as
    # the worker protocol's. None: a test run reads nothing live.
    trial_reads: TrialReads | None = None
    # The modes of the traces flow-control follows (ADR 0240); None: without
    # an OTLP endpoint.
    traced: trace_modes.TraceModes | None = None
    # Requests and releases of debug (ADR 0241); flow-control shares its own.
    trace_debug: TraceDebug = field(init=False)
    # The ratings of results (ADR 0245); None: without a receiver of them.
    ratings: run_ratings.RunRatings | None = None
    # Who was told of debug before they entered something (ADR 0246).
    notices: trace_notice.Notices = field(init=False)
    notifications: Notifications = field(init=False)
    _locks: dict[str, asyncio.Lock] = field(default_factory=dict)
    access: AccessStore = field(init=False)
    releases: Releases = field(init=False)
    connections: ConnectionStore = field(init=False)
    state: StateStore = field(init=False)
    approvals: Approvals = field(init=False)
    llm: LlmControl = field(init=False)
    # Quotas of run starts (ADR 0117).
    quotas: run_limits.Quotas = field(init=False)
    # Links of add-ons (ADR 0115).
    links: links.Links = field(init=False)
    # Time zone of the default operating calendar (FA-37, ADR 0077).
    timezone: str = DEFAULT_ZONE
    base_environment: Environment = field(init=False)

    def __post_init__(self) -> None:
        self.access = AccessStore(self.pool)
        self.llm = LlmControl(
            self.pool, self.environment.model_routes, accept_standin=self.llm_accept_standin
        )
        # Four eyes are always on under kritis; flow-control adds the
        # setting of the platform catalog (E-18, ADR 0151).
        self.releases = Releases(
            self.pool,
            self.access,
            self.holidays,
            llm=self.llm,
            four_eyes=Setting(kritis=self.security_profile == KRITIS),
        )
        self.connections = ConnectionStore(
            self.pool, protected=None if self.protected is None else self.protected.current
        )
        self.state = StateStore(self.pool)
        self.notifications = self.outbox or Notifications(
            self.pool,
            calendar=Calendar.default(self.timezone, self.holidays),
            environment=self.environment.name,
        )
        # A held run tells its responsible person in the transaction of the hold (FL-41).
        self.layer.on_hold = self.notifications.held
        self.approvals = Approvals(
            self.pool,
            self.layer,
            self.environment.name,
            Calendar.default(self.timezone, self.holidays),
            notifications=self.notifications,
            # Run approvals follow the setting too (ADR 0205).
            four_eyes=self.four_eyes_on,
        )
        self.base_environment = self.environment
        self.quotas = run_limits.Quotas(self.pool)
        if self.interpreter.settings is None:
            # Runs are pinned to the settings in force (ADR 0117).
            workflow_settings.pin_runs(self.interpreter, self.pool)
        self.links = links.Links(self.pool, self.providers, self.secrets)
        self.trace_debug = TraceDebug(self.pool, self._against_one)
        self.notices = trace_notice.Notices(self.pool, self.deployments)
        self.approvals.told_for = self.notices.told_for

    def _against_one(self) -> str:
        # Asked each time: flow-control wires the setting of the releases later.
        return self.releases.four_eyes.against_one()

    async def _settled(self) -> None:
        if self.traced is not None:
            await self.traced.settled()

    def four_eyes_on(self) -> bool:
        """The four-eyes setting flow-control follows for every approval
        (E-18, ADR 0205): the one of the releases, which flow-control wires
        to the platform catalog; always on under kritis."""
        return self.releases.four_eyes.on()

    def handlers(self) -> dict[str, Callable[[dict[str, Any]], Awaitable[Any]]]:
        return {
            "start": self.start,
            "reauth": self.reauth,
            "cancel": self.cancel,
            "review": self.review,
            "continue_held": self.continue_held,
            "activate": self.activate,
            "submit_release": self.submit_release,
            "set_deputy": self.set_deputy,
            "decide_release": self.decide_release,
            "evaluate_release": self.evaluate_release,
            "judge_version": self.judge_version,
            "promote": self.promote,
            "rollback": self.rollback,
            "retire": self.retire,
            "record_test_run": self.record_test_run,
            "register_provider": self.register_provider,
            "decide_provider": self.decide_provider,
            "maintain_provider": self.maintain_provider,
            "create_connection": self.create_connection,
            "decide_connection": self.decide_connection,
            "decide_approval": self.decide_approval,
            "set_calendar": self.set_calendar,
            "set_approval_rules": self.set_approval_rules,
            "propose_lookup": self.propose_lookup,
            "decide_lookup": self.decide_lookup,
            "list_secrets": self.list_secrets,
            "set_secret": self.set_secret,
            "delete_secret": self.delete_secret,
            "reset_position": self.reset_position,
            "replay": self.replay,
            "kill_switch": self.kill_switch,
            "subject_request": self.subject_request,
            "subject_export": self.subject_export,
            "subject_overview": self.subject_overview,
            "signal": self.signal,
            "export_bundle": self.export_bundle,
            "propose_publisher": self.propose_publisher,
            "decide_publisher": self.decide_publisher,
            "notification_read": self.notification_read,
            "notification_preferences": self.notification_preferences,
            "notification_redeliver": self.notification_redeliver,
            **workflow_settings.commands(
                self.pool,
                self.deployments,
                lambda: self.environment.connections,
                self.four_eyes_on,
            ),
            **trace_modes.commands(self.pool, lambda: self.traced),
            **trace_debug.commands(
                self.trace_debug,
                self._refuse_stopped,
                self._settled,
                lambda number: trace_notice.tell(self.trace_debug, self.notifications, number),
            ),
            **run_ratings.commands(lambda: self.ratings),
            **run_limits.commands(self.quotas),
            **channels.commands(
                self.pool,
                lambda: self.environment.connections,
                strict=self.security_profile == KRITIS,
                four_eyes=self.four_eyes_on,
            ),
            "resume": self.resume,
            "bulk_runs": self.bulk_runs,
            **links_api.commands(self.links, self.layer.release_unapproved),
            **me_settings.commands(self._subjects, self.pool, self.me_periods),
            **me_delegations.commands(lambda: self.delegations, self._revocation),
            **workflow_requests.commands(self.pool),
            **self._trial_commands(),
        }

    def _trial_commands(self) -> dict[str, Callable[[dict[str, Any]], Awaitable[Any]]]:
        """``redeem_trial_code`` and ``end_trial`` (ADR 0179), ``trial_read``
        and ``trial_read_wait`` (ADR 0180)."""

        async def unavailable(_args: dict[str, Any]) -> Any:
            raise _error(TRIAL_FAILED, "unavailable")

        async def no_reads(_args: dict[str, Any]) -> Any:
            raise _error(TRIAL_READ_REFUSED, "unavailable")

        out: dict[str, Callable[[dict[str, Any]], Awaitable[Any]]] = {
            "redeem_trial_code": unavailable,
            "end_trial": unavailable,
            "trial_read": no_reads,
            "trial_read_wait": no_reads,
        }
        if self.trials is not None:
            record = functools.partial(governance.append, self.pool)
            out.update(TrialCommands(self.trials, record).handlers())
        if self.trial_reads is not None:
            out.update(self.trial_reads.handlers())
        return out

    async def send(self, name: str, args: dict[str, Any], command_id: str) -> Any:
        handler = self.handlers().get(name)
        if handler is None:
            raise _error("FLOW-API-INVALID-REQUEST", f"unknown command {name}")
        if not COMMAND_ID.match(command_id):
            raise _error("FLOW-API-INVALID-REQUEST", "command id must be 64 hex digits")
        # Approved connections are part of the environment (ADR 0052).
        self.environment = await self.connections.environment(self.base_environment)
        if name in UNSTORED:
            return await self._governed(name, args, command_id, handler)
        lock = self._locks.setdefault(command_id, asyncio.Lock())
        try:
            async with lock:
                stored = await self.pool.fetchrow(
                    "SELECT name, answer FROM flow_api.commands WHERE id = $1", command_id
                )
                if stored is not None:
                    if stored["name"] != name:
                        raise _error("FLOW-API-IDEMPOTENCY-KEY-REUSED", command_id)
                    return stored["answer"]
                answer = await self._governed(name, args, command_id, handler)
                await self.pool.execute(
                    "WITH gone AS (DELETE FROM flow_api.commands WHERE created_at <"
                    " clock_timestamp() - make_interval(secs => $4))"
                    " INSERT INTO flow_api.commands (id, name, answer) VALUES ($1, $2, $3)"
                    " ON CONFLICT (id) DO NOTHING",
                    command_id,
                    name,
                    answer,
                    float(IDEMPOTENCY_KEEP_S),
                )
                return answer
        finally:
            if not lock.locked():
                self._locks.pop(command_id, None)

    async def _governed(
        self,
        name: str,
        args: dict[str, Any],
        command_id: str,
        handler: Callable[[dict[str, Any]], Awaitable[Any]],
    ) -> Any:
        """SE-60 for changes that are not written in one transaction with
        their entry: the request is chained before the effect, the outcome
        after it, so no change can happen without an entry. Only the outcome
        gives the row for the audit of the platform: one row per action
        (FLO-52-A1), ``denied`` or ``error`` with the code when it failed,
        also when the failure is no answer of the API (``INTERNAL_ERROR``)."""
        governed = GOVERNED.get(name)
        if governed is None:
            return await self._execute(handler, args)
        action, kind, object_of = governed
        try:
            object_id = str(object_of(args))
        except (KeyError, TypeError, AttributeError):
            object_id = "?"
        actor = str(args.get("actor") or "service/api")
        entry: dict[str, Any] = {"object_kind": kind, "object_id": object_id, "actor": actor}
        command = command_id[:16]
        # The way a decision came, e.g. "Studio / <App>" (FLO-37-A4).
        way = {"via": str(args["via"])[:120]} if args.get("via") else {}
        way |= _digests(name, args)
        await governance.append(
            self.pool,
            action,
            **entry,
            detail={"phase": "requested", "command": command} | way,
            forward=False,
        )
        try:
            answer = await self._execute(handler, args)
        except ApiError as exc:
            await governance.append(
                self.pool,
                action,
                **entry,
                detail={"phase": "failed", "command": command, "code": exc.code} | way,
                result="denied" if exc.status in _DENIED_STATUS else "error",
                error_code=exc.code,
            )
            exc.audited = True
            raise
        except Exception:
            await governance.append(
                self.pool,
                action,
                **entry,
                detail={"phase": "failed", "command": command, "code": INTERNAL_ERROR} | way,
                result="error",
                error_code=INTERNAL_ERROR,
            )
            raise
        # A decision by the person who asked for it, made while four eyes are
        # off, is flagged in the entry and so in the platform row (ADR 0205).
        flagged = isinstance(answer, Mapping) and answer.get(SELF_APPROVAL_FLAG) is True
        await governance.append(
            self.pool,
            action,
            **entry,
            detail={"phase": "done", "command": command}
            | way
            | ({SELF_APPROVAL_FLAG: True} if flagged else {}),
            forward=name not in ROW_BY_HANDLER,
        )
        return answer

    @staticmethod
    async def _execute(
        handler: Callable[[dict[str, Any]], Awaitable[Any]], args: dict[str, Any]
    ) -> Any:
        try:
            return await handler(args)
        except (KeyError, TypeError) as exc:
            raise _error("FLOW-API-INVALID-REQUEST", f"bad command arguments: {exc}") from exc
        except (RunNotFoundError, NotFoundError) as exc:
            raise _error("FLOW-API-NOT-FOUND", str(exc)) from exc
        except ErasedError as exc:
            raise _error("FLOW-API-CONFLICT", str(exc)) from exc
        except InvalidTransitionError as exc:
            raise _error("FLOW-API-CONFLICT", str(exc)) from exc
        except ConcurrencyLimitError as exc:
            raise _error("FLOW-API-CONCURRENCY-LIMIT", str(exc)) from exc
        except FencedError as exc:
            # The process lost the leadership while executing (AR-28).
            raise _error("FLOW-API-CONTROL-UNAVAILABLE", str(exc)) from exc
        except ReleaseError as exc:
            raise _error(exc.code, exc.detail) from exc

    # -- runs -----------------------------------------------------------------------

    async def _ensure_loaded(self, digest: str) -> None:
        """A run starts only from an active deployment (AR-05)."""
        dep = await self.deployments.by_digest(digest, active=True)
        if dep is None:
            raise _error("FLOW-API-NOT-ACTIVE", f"no active deployment with digest {digest}")
        if digest not in self.interpreter.workflows:
            load_deployment(self.interpreter, dep, digest)

    async def _start(self, start: RunStart) -> int:
        await self._ensure_loaded(start.deployment_digest)
        if start.correlation_id is None:
            # The run keeps the correlation id of the request that starts it
            # (PLT-19, ADR 0132); it came over the command channel.
            start = dataclasses.replace(start, correlation_id=platform_audit.current_correlation())
        return await self.layer.start(start)

    async def _refuse_stopped(self) -> None:
        """FLO-55-A1: while the platform is halted or the global kill switch
        is on, a start by a person or another module is refused with a clear
        answer. The file is asked first, so the refusal does not wait for
        the round that mirrors it."""
        if platform_halt.active(self.halt):
            raise _error("FLOW-EMERGENCY-STOP", platform_halt.SCOPE)
        stopped = switches.installation_switch(await self.layer.kill_switches())
        if stopped is not None:
            raise _error("FLOW-EMERGENCY-STOP", stopped)

    def _vault(self) -> SubjectVault:
        if self.vault is None:
            raise _error("FLOW-IDENTITY-SUBJECT-REFUSED", "no_custody")
        return self.vault

    async def start(self, args: dict[str, Any]) -> dict[str, Any]:
        try:
            start = RunStart(**args["start"])
        except RunIdentityError as exc:
            raise _error(exc.code, exc.reason) from exc
        except (TypeError, ValueError) as exc:
            raise _error("FLOW-API-INVALID-REQUEST", str(exc)) from exc
        # Only what flow-control finds out itself counts (ADR 0246).
        start = dataclasses.replace(
            start, told_at=await self.notices.told_at(start.deployment_digest, _shown(args))
        )
        if start.identity is None:
            # No run without a named identity (FL-14, D-06), checked here
            # as well as in the execution layer.
            raise _error(MISSING, "no run identity")
        await self._refuse_stopped()
        if start.run_mode == "caller":
            # The person's token opens the section (SE-39 b, ADR 0055); it is
            # not part of the stored answer and of no log.
            token = str(args.get("subject_token") or "")
            if start.identity.trigger == "webhook" and self.delegations is None:
                # A webhook's token is checked and never kept (ADR 0169): the
                # steps need the person's delegation, there is no custody.
                raise _error("FLOW-DELEGATION-REQUIRED", "delegation_required")
            try:
                if self.delegations is not None:
                    run_id = await self._start_delegated(
                        token, start.started_by, lambda: self._within_quota(start)
                    )
                else:
                    run_id = await start_caller(
                        self._vault(), token, start.started_by, lambda: self._within_quota(start)
                    )
            except SubjectRefusedError as exc:
                raise _error("FLOW-IDENTITY-SUBJECT-REFUSED", exc.reason) from exc
        elif start.run_mode == "owner":
            # A run as the owner (ADR 0214), started by the owner: it takes
            # no session, only the owner's active delegation.
            if start.identity.subject != start.started_by:
                raise _error(OWNER_ONLY, "only the owner starts a run as the owner")
            await self._use_delegation(start.started_by)
            run_id = await self._within_quota(start)
        else:
            run_id = await self._within_quota(start)
        return {"run_id": run_id, "state": (await self.layer.run(run_id)).state}

    async def _start_delegated(
        self, token: str, person: str, begin: Callable[[], Awaitable[int]]
    ) -> int:
        """A person run under the delegation (FL-15): the start token proves
        the person and names the session; without an active delegation no
        run starts (409 ``delegation_required``)."""
        assert self.delegations is not None  # noqa: S101 - checked by the caller
        principal = await self._vault().check(token, person)
        try:
            await self._use_delegation(person)
            run_id = await begin()
            if principal.sid:
                await self.delegations.bind_session(run_id, person, principal.sid)
        except DelegationError as exc:
            raise _error("FLOW-API-INVALID-REQUEST", exc.reason) from exc
        return run_id

    async def _use_delegation(self, person: str) -> None:
        """A start the person makes needs the active delegation and is a use of
        it (addendum to ADR 0137). Not for what starts without the person: a
        schedule or an event of an owner keeps no forgotten delegation alive."""
        if self.delegations is None:
            found = None
        elif self.delegation_renewer is None:
            found = await self.delegations.active(person)
        else:
            found = await self.delegations.started(person, renewer=self.delegation_renewer)
        if found is None:
            raise _error("FLOW-DELEGATION-REQUIRED", "delegation_required")

    async def _within_quota(self, start: RunStart) -> int:
        """A start by a person or a service identity counts against the
        quotas of its workflow and folders (ADR 0117)."""
        return await self.quotas.started(start, lambda: self._start(start))

    async def start_run(self, start: RunStart) -> int:
        """Start a run of an active deployment (for the bulk operation). It
        counts against the quotas like any start by a person; the run a
        repeated command started before is found by its key and needs no
        room."""
        if start.start_key is not None:
            for found in await self.layer.runs(workflow=start.workflow, key=start.start_key):
                return int(found.run_id)
        await self._refuse_stopped()
        return await self._within_quota(start)

    async def resume_run(
        self, view: Any, started_by: str, traceparent: str | None = None
    ) -> Callable[[], Awaitable[int]]:
        """The start of the run that continues ``view`` at its failed step.
        A new run counts against the quotas of run starts (ADR 0117); the
        run an earlier call started is returned without a count."""
        await self._refuse_stopped()
        await self._ensure_loaded(view.deployment_digest)

        async def begin() -> int:
            return await self.layer.resume(
                view.run_id, started_by=started_by, traceparent=traceparent
            )

        async def start() -> int:
            if await self.layer.runs(retry_of=view.run_id, limit=1):
                return await begin()
            return await self.quotas.started(recovery.retry_start(view, started_by), begin)

        return start

    async def resume(self, args: dict[str, Any]) -> dict[str, Any]:
        """Continue a finished run at its failed step (AR-30, ADR 0116): a
        new run of the same deployment, which must still be active (AR-05).
        A ``caller`` run needs the token of the person, as a start does."""
        run_id = int(args["run_id"])
        view = await self.layer.run(run_id)
        recovery.check_retry(view)
        started_by = str(args.get("started_by") or "")
        start = await self.resume_run(view, started_by, args.get("traceparent"))
        try:
            if view.run_mode == "caller":
                token = str(args.get("subject_token") or "")
                if self.delegations is not None:
                    new = await self._start_delegated(token, started_by, start)
                else:
                    new = await start_caller(self._vault(), token, started_by, start)
            else:
                new = await start()
        except ResumeRefusedError as exc:
            raise recovery.refusal(exc) from exc
        except SubjectRefusedError as exc:
            raise _error("FLOW-IDENTITY-SUBJECT-REFUSED", exc.reason) from exc
        return {"run_id": new, "retry_of": run_id, "state": (await self.layer.run(new)).state}

    async def bulk_runs(self, args: dict[str, Any]) -> dict[str, Any]:
        """Cancel or retry the runs flow-api found and authorised (ADR 0116)."""
        return await recovery.bulk(self, args)

    async def reauth(self, args: dict[str, Any]) -> dict[str, Any]:
        """The holder of a ``caller`` run continues it with a fresh token (SE-08)."""
        run_id = int(args["run_id"])
        vault = self._vault()
        view = await self.layer.run(run_id)
        if view.run_mode != "caller" or view.state != "needs_reauth":
            raise _error("FLOW-API-CONFLICT", f"run is {view.state}")
        person = str(args.get("person") or "")
        # The holder: who started it, or who received it by hand-over (G4-14).
        if person != await self.access.run_holder(run_id, view.started_by):
            raise _error("FLOW-IDENTITY-SUBJECT-REFUSED", "other_person")
        if self.delegations is not None:
            return await self._reauth_delegated(run_id, person, args)
        try:
            async with vault.lock:
                until = await vault.deposit(run_id, str(args.get("subject_token") or ""), person)
                await self.layer.reauthenticated(run_id)
        except SubjectRefusedError as exc:
            raise _error("FLOW-IDENTITY-SUBJECT-REFUSED", exc.reason) from exc
        return {
            "run_id": run_id,
            "state": (await self.layer.run(run_id)).state,
            "section_until": until.isoformat(),
        }

    async def _reauth_delegated(
        self, run_id: int, person: str, args: dict[str, Any]
    ) -> dict[str, Any]:
        """After a new sign-in or a new grant the run continues where it
        stopped (FLO-29-A3): the new session replaces the ended one; a run of
        a revoked person stays halted."""
        assert self.delegations is not None  # noqa: S101 - checked by the caller
        try:
            principal = await self._vault().check(str(args.get("subject_token") or ""), person)
            if await self.layer.identity_revoked(run_id):
                raise _error("FLOW-PERSON-INACTIVE", "identity_revoked")
            if await self.delegations.active(person) is None:
                raise _error("FLOW-DELEGATION-REQUIRED", "delegation_required")
            if principal.sid:
                await self.delegations.bind_session(run_id, person, principal.sid)
            await self.layer.reauthenticated(run_id)
        except SubjectRefusedError as exc:
            raise _error("FLOW-IDENTITY-SUBJECT-REFUSED", exc.reason) from exc
        except DelegationError as exc:
            raise _error("FLOW-API-INVALID-REQUEST", exc.reason) from exc
        except InvalidTransitionError as exc:
            raise _error("FLOW-API-CONFLICT", str(exc)) from exc
        return {"run_id": run_id, "state": (await self.layer.run(run_id)).state}

    async def signal(self, args: dict[str, Any]) -> dict[str, Any]:
        """Wake the runs of one workflow that wait for this signal and
        correlation (FA-35, ADR 0095); runs of other workflows never."""
        woken = await self.layer.deliver_signal(
            str(args["signal"]),
            str(args["correlation"]),
            args.get("payload"),
            workflow=str(args["workflow"]),
            run_id=args.get("run_id"),
            person=args.get("person"),
        )
        answer = {"workflow": args["workflow"], "signal": args["signal"], "woken": woken}
        if args.get("run_id") is None:
            return answer
        if not woken:
            # The run left its wait since flow-api looked. An error is not
            # kept, so the same command may come again (ADR 0238).
            raise _error("FLOW-SIGNAL-NOT-WAITING-YET", result="not_waiting_yet")
        return answer | {"result": "delivered"}

    async def cancel(self, args: dict[str, Any]) -> dict[str, Any]:
        run_id = int(args["run_id"])
        await self.layer.cancel(run_id, actor=args["actor"], reason=args.get("reason"))
        return {"run_id": run_id, "state": (await self.layer.run(run_id)).state}

    async def review(self, args: dict[str, Any]) -> dict[str, Any]:
        run_id = int(args["run_id"])
        try:
            decision = ReviewDecision(str(args["decision"]))
        except ValueError as exc:
            raise _error("FLOW-API-INVALID-REQUEST", "unknown decision") from exc
        await self.layer.resolve_review(
            run_id, decision, actor=args["actor"], reason=args.get("reason")
        )
        return {"run_id": run_id, "state": (await self.layer.run(run_id)).state}

    async def continue_held(self, args: dict[str, Any]) -> dict[str, Any]:
        """A person continues a held run (FL-41); the layer checks the state."""
        run_id = int(args["run_id"])
        await self.layer.continue_held(run_id, str(args["actor"]), str(args["reason"]))
        return {"run_id": run_id, "state": (await self.layer.run(run_id)).state}

    async def replay(self, args: dict[str, Any]) -> dict[str, Any]:
        seq = int(args["sequence"])
        await self._refuse_stopped()

        async def identify(subscription: str, digest: str) -> RunIdentity:
            # A replay starts only from an active deployment (AR-05); its
            # run acts as the account the trigger declares (FL-14).
            await self._ensure_loaded(digest)
            return await self.interpreter.subscription_identity(subscription, digest)

        try:
            start = await self.catalog.replay_start(seq, actor=args["actor"], identify=identify)
        except RunIdentityError as exc:
            raise _error(exc.code, exc.reason) from exc
        if start.run_mode == "owner" and (
            self.delegations is None or await self.delegations.active(start.started_by) is None
        ):
            # As every start of a run as the owner (ADR 0214).
            raise _error(OWNER_DELEGATION_MISSING, "the owner holds no delegation")
        run_id = await self._start(start)
        await self.catalog.record_replay(seq, run_id)
        return {"run_id": run_id, "replay_of": seq}

    async def kill_switch(self, args: dict[str, Any]) -> dict[str, Any]:
        scope = str(args["scope"])
        if scope == "global" or scope.startswith(("provider:", "capability:")):
            await self._installation_switch(scope, bool(args["on"]), str(args["actor"]))
        elif not scope.startswith(("folder:", "workflow:")):
            raise _error("FLOW-API-INVALID-REQUEST", "scope must be a folder or a workflow")
        try:
            paused = await self.layer.set_kill_switch(
                scope, bool(args["on"]), reason=args.get("reason"), actor=args["actor"]
            )
        except ValueError as exc:
            raise _error("FLOW-API-INVALID-REQUEST", str(exc)) from exc
        return {"scope": scope, "on": bool(args["on"]), "paused": paused}

    async def _installation_switch(self, scope: str, on: bool, actor: str) -> None:
        """SE-27: the actor holds an active break-glass activation (checked
        here again, not only in flow-api); the global switch of a restore hold
        is released only by ``flow-restore release`` (ADR 0047)."""
        active = await self.pool.fetchval(
            "SELECT 1 FROM flow_access.breakglass WHERE person = $1 AND ended_at IS NULL"
            " AND until > clock_timestamp()",
            actor,
        )
        if not active:
            raise _error("FLOW-ACCESS-BREAKGLASS-INACTIVE")
        if scope == "global" and not on and await blocklog.held(self.pool):
            raise _error("FLOW-API-CONFLICT", "restore hold")

    # -- deployments ----------------------------------------------------------------

    async def _registry(self) -> Any:
        manifests = [
            (await self.catalog.provider(p["name"]))["manifest"]
            for p in await self.catalog.providers()
        ]
        return await links.enrich(self.pool, workflows.registry_of(manifests))

    async def _prepare(self, args: dict[str, Any]) -> Prepared:
        # T-21: an overdue recertification locks changes and activations in
        # its folder and below until it is confirmed or revoked.
        folder = workflows.metadata(str(args["definition"]))["folder"]
        if await Recertification(self.pool).blocked(folder):
            raise _error("FLOW-ACCESS-RECERT-OVERDUE", folder)
        return await prepare(
            str(args["definition"]),
            registry=await self._registry(),
            environment=self.environment,
            deployments=self.deployments,
            access=self.access,
            submitter=str(args.get("person") or ""),
            use_rights=frozenset(str(c) for c in args.get("use_rights", [])),
            codetermination=self.codetermination,
            planner=self.interpreter,
        )

    @staticmethod
    def _selectable(args: dict[str, Any]) -> None:
        """FLO-27-A5, checked again in flow-control: the proposing person
        names only an account of their rights of use (ADR 0152)."""
        try:
            service_accounts.selectable(
                service_accounts.declared_account(load(str(args["definition"])).data),
                (str(a) for a in args.get("service_accounts", [])),
            )
        except service_accounts.ServiceAccountError as exc:
            raise _error(exc.code) from exc

    async def submit_release(self, args: dict[str, Any]) -> dict[str, Any]:
        """Submit a release for approval (SE-11 to SE-14, SE-56). flow-control
        derives level, slots and authors itself; it takes none of them from
        the caller."""
        prepared = await self._prepare(args)
        self._selectable(args)
        # The release check names a stored secret the contract does not
        # declare; it would never reach a provider (FLOW-112).
        held = await self._undeclared_held(
            (prepared.planned.get("lock") or {}).get("connections", {})
        )
        if held:
            raise _error(declared_secrets.NOT_DECLARED, "; ".join(held))
        release = prepared.release
        alone = prepared.change == "cosmetic" or prepared.alone
        if alone and not prepared.second_person:
            raise _error(
                "FLOW-RELEASE-NOT-NEEDED",
                f"{prepared.change} change of level {prepared.assessment.level}: apply directly",
            )
        if args.get("express"):
            # SE-56 d: up to level H; never for K.
            if prepared.assessment.level not in EXPRESS_LEVELS:
                raise _error("FLOW-RELEASE-EXPRESS-NOT-ALLOWED", prepared.assessment.level)
            if service_accounts.SLOT in release["slots"]:
                # FLO-27-A4: the assigner of the account decides first (ADR 0152).
                raise _error("FLOW-RELEASE-EXPRESS-NOT-ALLOWED", service_accounts.SLOT)
            release["express"] = True
        if args.get("service") and prepared.assessment.level != "G":
            # SE-12 a: no signed commits to name the authors; unsigned CI
            # submissions are inadmissible from level T on.
            raise _error("FLOW-RELEASE-UNSIGNED-SUBMISSION")
        if workflows.run_mode(str(release["definition"])) == "owner":
            # Submitting is the consent to run under the own account (ADR
            # 0214): a person with an active delegation, never a service.
            owner = str(release.get("submitter") or "")
            if args.get("service") or owner.startswith(SERVICE_ACCOUNT_PREFIX) or not owner:
                raise _error("FLOW-RELEASE-UNSIGNED-SUBMISSION", "a person submits an owner run")
            if self.delegations is None or await self.delegations.active(owner) is None:
                raise _error("FLOW-DELEGATION-REQUIRED", "delegation_required")
        release["change_note"] = self._note(args)
        await self._named_deputy(release, args, via="submission")
        restored_from = str(args.get("restored_from") or "")
        if not restored_from:
            return await self._tell_deciders(
                await self.releases.submit(release, actor=str(args["actor"]))
            )
        release["restored_from"] = restored_from

        async def reserve(con: asyncpg.Connection, release_id: int) -> dict[str, str]:
            # FLO-07-A3 (ADR 0170): the new number with the release, checked
            # against the content of the version it names.
            version = await Versions.reserve(
                con,
                workflow=release["workflow"],
                definition=release["definition"],
                definition_digest=release["definition_digest"],
                capabilities=release["capabilities"],
                restored_from=restored_from,
                release_id=release_id,
                change_note=release["change_note"],
            )
            return {"version": version, "restored_from": restored_from}

        return await self._tell_deciders(
            await self.releases.submit(release, actor=str(args["actor"]), also=reserve)
        )

    async def _tell_deciders(self, release: dict[str, Any]) -> dict[str, Any]:
        """Tell who can decide the submitted version (issue 189). The
        submission stands whether or not anybody is reached: a failure is
        logged, and the task list shows the release in any case."""
        try:
            persons, groups, never = await self.releases.deciders(int(release["id"]))
            if persons or groups:
                async with self.pool.acquire() as con, con.transaction():
                    await self.notifications.release_submitted(
                        con,
                        release=int(release["id"]),
                        workflow=str(release["workflow"]),
                        folder=str(release["folder"]),
                        submitter=str(release.get("submitter") or ""),
                        persons=persons,
                        groups=groups,
                        exclude=never,
                    )
        except (NotifyError, asyncpg.PostgresError) as exc:
            log.warning("release %s: deciders not told (%s)", release["id"], type(exc).__name__)
        return release

    async def _named_deputy(self, release: dict[str, Any], args: dict[str, Any], via: str) -> None:
        """The deputy named with a submission or a promotion (GV-18): a
        change of its own in the chain."""
        deputy = str(args.get("deputy") or "")
        if not deputy:
            return
        await self.set_deputy(
            {"workflow": release["workflow"], "deputy": deputy, "actor": args["actor"]}
        )
        await governance.append(
            self.pool,
            "workflow.deputy_set",
            object_kind="workflow",
            object_id=release["workflow"],
            actor=str(args["actor"]),
            detail={"phase": "done", "via": via},
        )

    async def set_deputy(self, args: dict[str, Any]) -> dict[str, Any]:
        """The deputy of a workflow (GV-18, ADR 0167); flow-api checked the
        person, flow-control checks the shape again."""
        deputy = responsibility.valid_person(args["deputy"])
        if not deputy:
            raise _error("FLOW-API-INVALID-REQUEST", "deputy must be a person id")
        return await Deputies(self.pool).set(
            str(args["workflow"]), deputy, actor=str(args["actor"])
        )

    @staticmethod
    def _note(args: dict[str, Any]) -> str:
        try:
            clean_label(args.get("label"))
            return clean_note(args.get("change_note"))
        except VersionError as exc:
            raise _error("FLOW-API-INVALID-REQUEST", str(exc)) from exc

    async def decide_release(self, args: dict[str, Any]) -> dict[str, Any]:
        out = await self.releases.decide(
            int(args["release"]),
            slot=str(args["slot"]),
            person=str(args.get("person") or ""),
            decision=str(args["decision"]),
            actor=str(args["actor"]),
            deputy=str(args.get("deputy") or ""),
            reason=str(args.get("reason") or ""),
            check_owner=args.get("check_owner") is True,
            reviewer=args.get("reviewer") is True,
            groups=[str(g) for g in args.get("groups") or []],
        )
        if out["blocked_at"] and out["state"] == "active":
            # The data owner rejected an express release after activation.
            await self.layer.set_kill_switch(
                f"workflow:{out['workflow']}",
                True,
                reason="express release rejected by the data owner",
                actor=str(args["actor"]),
            )
        return out

    async def evaluate_release(self, args: dict[str, Any]) -> dict[str, Any]:
        """Queue the test-set run of a submitted release (ADR 0083)."""
        release = await self.releases.get(int(args["release"]))
        if release is None:
            raise _error("FLOW-API-NOT-FOUND")
        if release["environment"] != self.environment.name:
            raise _error("FLOW-API-CONFLICT", "release of another environment")
        if release["state"] != "submitted":
            raise _error("FLOW-API-CONFLICT", f"release is {release['state']}")
        row = await self.pool.fetchrow(
            "SELECT definition, lock FROM flow_api.releases WHERE id = $1", release["id"]
        )
        try:
            return await self.llm.request(
                {**release, "definition": row["definition"], "lock": row["lock"]},
                actor=str(args["actor"]),
            )
        except EvaluationError as exc:
            raise _error(exc.code, exc.detail) from exc

    async def judge_version(self, args: dict[str, Any]) -> dict[str, Any]:
        """Queue the judged checks of a version's evaluation cases without a
        verdict (ADR 0191); flow-api replayed them. ``judging`` is None when
        every check has its verdict."""
        items = args.get("items")
        if not isinstance(items, list) or not all(
            isinstance(i, dict) and {"key", "model", "criterion", "value"} <= set(i) for i in items
        ):
            raise _error("FLOW-API-INVALID-REQUEST", "items")
        row = await self.pool.fetchrow(
            "SELECT deployment_digest, definition FROM flow_api.deployments WHERE workflow = $1"
            " AND definition_digest = $2 AND deployment_digest IS NOT NULL"
            " ORDER BY id DESC LIMIT 1",
            args["workflow"],
            args["definition_digest"],
        )
        if row is None:
            raise _error("FLOW-API-NOT-FOUND")
        # The class the routes are judged by is that of the stored version.
        spec = load(str(row["definition"])).data.get("spec") or {}
        try:
            judging = await self.llm.judge(
                environment=self.environment.name,
                workflow=str(args["workflow"]),
                deployment_digest=str(row["deployment_digest"]),
                data_class=str(spec.get("data_class", "")),
                items=items,
                actor=str(args["actor"]),
            )
        except EvaluationError as exc:
            raise _error(exc.code, exc.detail) from exc
        return {"judging": judging}

    async def promote(self, args: dict[str, Any]) -> dict[str, Any]:
        """Promotion into this installation (AR-37): the definition of another
        environment becomes a submission here. flow-control plans it in its own
        environment (a new lock file), classifies it itself and checks that
        the definition is the one the bundle names. Level G and cosmetic
        changes still need a confirmation (slot ``confirm``)."""
        source = dict(args["from"])
        if source.get("environment") == self.environment.name:
            raise _error("FLOW-PROMOTION-SAME-ENVIRONMENT", self.environment.name)
        if not args.get("person") or args.get("service"):
            raise _error("FLOW-RELEASE-PERSON-REQUIRED")
        prepared = await self._prepare(args)
        if prepared.planned["definition_digest"] != source.get("definition_digest"):
            raise _error("FLOW-PROMOTION-DIGEST-MISMATCH")
        release = prepared.release
        # Authors named by the source only add to the persons who may not
        # approve; they never remove one (SE-12).
        release["authors"] = sorted(
            set(release["authors"]) | {str(a) for a in args.get("authors", []) if a}
        )
        slots = list(promotion_slots(release["slots"], prepared.assessment.level, prepared.change))
        if service_accounts.SLOT in release["slots"] and service_accounts.SLOT not in slots:
            # The account is assigned again in each environment (ADR 0152).
            slots.append(service_accounts.SLOT)
        release["slots"] = slots
        release["promoted_from"] = {
            "environment": str(source["environment"]),
            "definition_digest": str(source["definition_digest"]),
            "deployment_digest": str(source.get("deployment_digest") or ""),
        }
        await self._named_deputy(release, args, via="promotion")
        return await self._tell_deciders(
            await self.releases.submit(release, actor=str(args["actor"]))
        )

    async def rollback(self, args: dict[str, Any]) -> dict[str, Any]:
        """Rollback (AR-38): activate the release that was active with an
        earlier deployment digest, after a check against the current policy:
        nothing it uses may be blocked, and planned today it must give the
        same deployment digest (else its approval does not cover it and a new
        submission is needed)."""
        workflow, digest = str(args["workflow"]), str(args["deployment_digest"])
        release = await self.releases.earlier(workflow, self.environment.name, digest)
        if release is None:
            raise _error("FLOW-API-NOT-FOUND")
        if release["state"] == "active":
            raise _error("FLOW-API-CONFLICT", "this deployment is active")
        if await Recertification(self.pool).blocked(str(release["folder"])):
            raise _error("FLOW-ACCESS-RECERT-OVERDUE", str(release["folder"]))  # T-21
        blocked = await blocked_capabilities(
            self.pool, release["capabilities"], await self.layer.kill_switches()
        )
        if blocked:
            raise _error("FLOW-ROLLBACK-BLOCKED", ", ".join(blocked), blocked=blocked)
        text = str(release["definition"])
        planned = workflows.plan(text, await self._registry(), self.environment)
        if not planned["ok"] or planned["deployment_digest"] != digest:
            raise _error("FLOW-ROLLBACK-POLICY-CHANGED", issues=planned["issues"])
        # The release rolled back to keeps the owner who submitted it (ADR 0214).
        run_owner = await self._run_owner(text, str(release["workflow"]), release, "")
        try:
            self.interpreter.load(
                text,
                digest=planned["deployment_digest"],
                env=pinned_env(planned["lock"]),
                subflows=(planned["lock"] or {}).get("subflows") or {},
                owner=run_owner,
            )
        except DefinitionNotRunnableError as exc:
            raise _error("FLOW-API-NOT-RUNNABLE", str(exc)) from exc
        meta = workflows.metadata(text)
        actor = str(args["actor"])

        async def move_release(con: asyncpg.Connection) -> None:
            await self.releases.reactivate(con, release, actor=actor)

        dep = await self.deployments.add(
            workflow=meta["name"],
            folder=meta["folder"],
            state="active",
            definition=text,
            definition_digest=planned["definition_digest"],
            deployment_digest=planned["deployment_digest"],
            lock=planned["lock"],
            capabilities=planned["capabilities"],
            actor=actor,
            also=move_release,
            run_owner=run_owner,
        )
        dep["subscriptions"] = await self._bind_triggers(meta, text, planned)
        dep["release"] = release["id"]
        dep["risk_level"] = release["risk_level"]
        dep.pop("definition", None)
        return dep

    async def record_test_run(self, args: dict[str, Any]) -> dict[str, Any]:
        """The governance entry of a test run (FL-05, FLO-06-A3): it names the
        workflow, the outcome and the number of steps with ``mode: test``,
        never a value. A test run is no run and changes nothing else."""
        workflow = str(args.get("workflow") or "")
        outcome = str(args.get("outcome") or "")
        if not workflow or outcome not in {"succeeded", "failed", "stopped"}:
            raise _error("FLOW-API-INVALID-REQUEST", "workflow and outcome of the test run")
        counts = {k: args.get(k) or 0 for k in ("steps", "reads")}
        if any(isinstance(v, bool) or not isinstance(v, int) or v < 0 for v in counts.values()):
            raise _error("FLOW-API-INVALID-REQUEST", "counts of the test run")
        # ``reads``: steps read live under the person (ADR 0180).
        await governance.append(
            self.pool,
            "workflow.test_run",
            object_kind="workflow",
            object_id=workflow,
            actor=str(args["actor"]),
            detail={"mode": "test", "outcome": outcome, **counts},
        )
        return {"recorded": True}

    async def retire(self, args: dict[str, Any]) -> dict[str, Any]:
        """Retire a workflow: no deployment active, every subscription
        deactivated, so no trigger starts a run; running runs finish (the kill
        switch stops them). Activating or rolling back brings it back."""
        workflow, reason = str(args["workflow"]), str(args["reason"]).strip()
        if not reason:
            raise _error("FLOW-API-INVALID-REQUEST", "a retirement needs a reason")
        dep = await self.deployments.retire(workflow, reason=reason, actor=str(args["actor"]))
        if dep is None:
            raise _error("FLOW-API-NOT-FOUND", f"no active deployment of {workflow}")
        dep["subscriptions"] = {
            "active": [],
            "deactivated": await self.providers.sync_workflow(workflow, []),
        }
        return dep

    async def activate(self, args: dict[str, Any]) -> dict[str, Any]:
        """Plan again, check the release, load, store as active and bind the
        triggers. flow-control computes digests, lock file, risk level and
        change class itself; it does not take them from the caller.

        ``path`` is how flow-api authorised the activation: ``approved`` (a
        release with every slot approved for exactly this deployment digest),
        ``self`` (level G, self approval by the person) or ``adopt`` (a
        change outside the behaviour digest, SE-56 a)."""
        text = str(args["definition"])
        prepared = await self._prepare(args)
        planned = prepared.planned
        meta = workflows.metadata(text)
        path = str(args.get("path", "approved"))
        person = str(args.get("person") or "")
        release: dict[str, Any] | None
        slot = ""
        if path == "approved":
            release = await self.releases.approved(
                meta["name"], self.environment.name, planned["deployment_digest"]
            )
        elif prepared.second_person:
            # A draft of unknown origin: no path of one person alone.
            release = None
        elif path == "self" and person and prepared.alone:
            self._selectable(args)
            release, slot = prepared.release, "self"
        elif path == "adopt" and person and prepared.change == "cosmetic":
            self._selectable(args)
            release, slot = prepared.release, "adopt"
        else:
            release = None
        if release is None:
            raise _error(
                "FLOW-RELEASE-APPROVAL-REQUIRED",
                f"level {prepared.assessment.level}, slots {prepared.release['slots']}",
            )
        run_owner = await self._run_owner(text, meta["name"], release, slot)
        try:
            self.interpreter.load(
                text,
                digest=planned["deployment_digest"],
                env=pinned_env(planned["lock"]),
                subflows=(planned["lock"] or {}).get("subflows") or {},
                owner=run_owner,
            )
        except DefinitionNotRunnableError as exc:
            raise _error("FLOW-API-NOT-RUNNABLE", str(exc)) from exc
        chosen = release
        actor = str(args["actor"])
        # The note of this activation, else the one the release was submitted with.
        note = self._note(args) or str(release.get("change_note") or "")
        fresh = await Versions(self.pool).known(meta["name"], planned["definition_digest"]) is None
        if fresh and not note and self.security_profile == KRITIS:
            raise _error("FLOW-VERSION-CHANGE-NOTE-REQUIRED", meta["name"])
        if slot:
            chosen["change_note"] = note

        async def move_release(con: asyncpg.Connection) -> None:
            chosen["id"] = await self.releases.activate(
                con, chosen, actor=actor, slot=slot, person=person
            )

        dep = await self.deployments.add(
            workflow=meta["name"],
            folder=meta["folder"],
            state="active",
            definition=text,
            definition_digest=planned["definition_digest"],
            deployment_digest=planned["deployment_digest"],
            lock=planned["lock"],
            capabilities=planned["capabilities"],
            actor=actor,
            also=move_release,
            change_note=note,
            label=str(args.get("label") or ""),
            run_owner=run_owner,
        )
        dep["subscriptions"] = await self._bind_triggers(meta, text, planned)
        dep["release"] = chosen["id"]
        dep["risk_level"] = prepared.assessment.level
        dep.pop("definition", None)
        return dep

    async def _run_owner(self, text: str, workflow: str, release: dict[str, Any], slot: str) -> str:
        """The person a workflow in mode 'owner' runs as (ADR 0214): the
        submitter of the release, who consented with the submission; a
        cosmetic change keeps the owner of the active deployment. The owner
        needs an active delegation; any other mode has no owner."""
        if workflows.run_mode(text) != "owner":
            return ""
        owner = ""
        if slot == "adopt":
            active = await self.deployments.active(workflow)
            owner = str((active or {}).get("run_owner") or "")
        owner = owner or str(release.get("submitter") or "")
        if not owner or owner.startswith(SERVICE_ACCOUNT_PREFIX):
            raise _error("FLOW-RELEASE-APPROVAL-REQUIRED", "no person submitted the release")
        if self.delegations is None or await self.delegations.active(owner) is None:
            raise _error("FLOW-DELEGATION-REQUIRED", "delegation_required")
        return owner

    async def _bind_triggers(
        self, meta: dict[str, str], text: str, planned: dict[str, Any]
    ) -> dict[str, list[str]]:
        """One subscription per trigger id, moved along on every activation.
        A schedule gets the operating calendar of the folder (ADR 0077); a
        configuration its provider would refuse stops the activation."""
        calendar = (await self.approvals.load_calendars()).for_folder(meta["folder"])
        bindings = []
        for trig in workflows.provider_triggers(text):
            config = schedule_calendar.with_calendar(
                trig["provider"], webhook_answers.binding_config(trig), calendar
            )
            refused = schedule_calendar.refusal(trig["provider"], config)
            if refused is not None:
                raise _error("FLOW-API-NOT-RUNNABLE", f"trigger {trig['id']}: {refused}")
            bindings.append(
                Binding(
                    id=f"{meta['name']}.{trig['id']}",
                    provider=trig["provider"],
                    trigger=trig["trigger"],
                    trigger_version=trig["version"],
                    workflow=meta["name"],
                    folder=meta["folder"],
                    deployment_digest=planned["deployment_digest"],
                    config=config,
                    source=workflow_events.trigger_source(meta["name"], trig),
                    connection=trig.get("connection"),
                )
            )
        try:
            retired = await self.providers.sync_workflow(meta["name"], bindings)
        except ValueError as exc:
            raise _error("FLOW-API-NOT-RUNNABLE", str(exc)) from exc
        return {"active": [b.id for b in bindings], "deactivated": retired}

    # -- providers and subscriptions ------------------------------------------------

    async def register_provider(self, args: dict[str, Any]) -> dict[str, Any]:
        manifest = args["manifest"]
        try:
            publisher = args.get("publisher")
            digest = await self.providers.register(
                manifest,
                endpoint=args.get("endpoint"),
                trust=str(args.get("trust", "operator")),
                signing_keys=tuple(str(k) for k in args.get("signing_keys", [])),
                # Registered over the API: proposed until a reviewer decides (ADR 0050).
                state="proposed",
                registered_by=str(args.get("actor", "")),
                publisher=None if publisher is None else Publisher.parse(publisher),
                image_digest=args.get("image_digest"),
            )
        except ValueError as exc:
            raise _error("FLOW-API-INVALID-REQUEST", str(exc)) from exc
        # A proposal that withdraws a change (the approved manifest again)
        # frees runs halted by it at their next claim (ADR 0066).
        await self.layer.release_unapproved()
        return {
            "name": manifest["metadata"]["name"],
            "manifest_digest": digest,
            "state": "proposed",
        }

    async def decide_provider(self, args: dict[str, Any]) -> dict[str, Any]:
        try:
            state, own = await self.providers.decision(
                str(args["name"]),
                approve=args["decision"] == "approve",
                actor=str(args.get("actor", "")),
                reason=str(args.get("reason", "")),
                four_eyes=self.four_eyes_on(),
            )
        except LookupError as exc:
            raise _error("FLOW-API-NOT-FOUND", str(args["name"])) from exc
        except DecisionError as exc:
            code = {
                "not_proposed": "FLOW-PROVIDER-NOT-PROPOSED",
                "same_person": "FLOW-PROVIDER-SAME-PERSON",
            }[exc.reason]
            raise _error(code, str(args["name"])) from exc
        # Runs halted before a capability of this provider are checked again
        # at their next claim (T-40, ADR 0066).
        await self.layer.release_unapproved()
        return {"name": args["name"], "state": state, SELF_APPROVAL_FLAG: own}

    async def maintain_provider(self, args: dict[str, Any]) -> dict[str, Any]:
        """SE-96 a, T-70: a new image of an accepted provider (ADR 0100)."""
        manifest = args["manifest"]
        signature = args.get("signature") or {}
        try:
            state, digest = await self.providers.maintain(
                manifest,
                image_digest=str(args["image_digest"]),
                payload=str(signature.get("payload", "")),
                signature=str(signature.get("signature", "")),
                actor=str(args.get("actor", "")),
            )
        except LookupError as exc:
            raise _error("FLOW-API-NOT-FOUND", str(manifest["metadata"]["name"])) from exc
        except SignatureRefusedError as exc:
            raise _error("FLOW-PROVIDER-SIGNATURE-REFUSED", exc.reason) from exc
        except MaintenanceError as exc:
            raise _error("FLOW-PROVIDER-NOT-MAINTAINABLE", exc.reason) from exc
        except ValueError as exc:
            raise _error("FLOW-API-INVALID-REQUEST", str(exc)) from exc
        # A capability change halts the steps it touches until a second
        # person decides; a maintenance change halts nothing (T-40, F6 a).
        await self.layer.release_unapproved()
        return {
            "name": manifest["metadata"]["name"],
            "manifest_digest": digest,
            "image_digest": args["image_digest"],
            "state": state,
            "change": "maintenance" if state == "accepted" else "capability",
        }

    # -- connections and secrets (ADR 0051, ADR 0052) ----------------------------------

    async def create_connection(self, args: dict[str, Any]) -> dict[str, Any]:
        try:
            spec = ConnectionSpec.parse(args["spec"])
        except ConnectionChangeError as exc:
            raise _error(exc.code, exc.detail) from exc
        await self._proposal_secrets(spec, args["spec"])
        try:
            return await self.connections.create(spec, actor=str(args["actor"]))
        except ConnectionChangeError as exc:
            raise _error(exc.code, exc.detail) from exc

    async def _proposal_secrets(self, spec: ConnectionSpec, body: dict[str, Any]) -> None:
        """FLOW-112: a proposal never carries a secret; it is set after the
        approval through ``/secrets``. A field ``secret``/``secrets`` or a link
        to the registry (ADR 0108) for a contract that declares no secret is
        refused with the code of the declaration, never echoing a value."""
        declaration = await declared_secrets.of_provider(self.providers, spec.provider)
        named = [k for k in ("secret", "secrets") if k in body]
        linked = "registry" in spec.config
        if (named or linked) and declaration is not None and not declaration:
            what = ", ".join(named) if named else "config.registry"
            raise _error(
                declared_secrets.NOT_DECLARED,
                f"{spec.name}: {what} (contract {spec.contract} declares no secret)",
            )
        if named:
            raise _error(
                "FLOW-API-INVALID-REQUEST",
                "a proposal carries no secret; set it through /connections/<name>/secrets",
            )

    async def _declaration(self, connection: str) -> tuple[str, frozenset[str] | None]:
        """Provider and declared secrets of a connection of the store, else of
        the installation's environment; a provider nobody knows declares none."""
        provider = await self.connections.provider_of(connection)
        if provider is None:
            binding = self.environment.connections.get(connection)
            provider = binding.provider_name() if binding is not None else ""
        if not provider:
            return "", frozenset()
        return provider, await declared_secrets.of_provider(self.providers, provider)

    async def _undeclared_held(self, connections: Iterable[str]) -> list[str]:
        """``<connection>: <name>`` of every stored secret a connection holds
        that its contract does not declare (a secret set before FLOW-112)."""
        if self.secrets is None:
            return []
        found = []
        for connection in sorted(set(connections)):
            names = [str(n["name"]) for n in await self.secrets.names(connection)]
            if not names:
                continue
            _, declaration = await self._declaration(connection)
            found += [
                f"{connection}: {n}" for n in names if declared_secrets.undeclared(n, declaration)
            ]
        return found

    async def decide_approval(self, args: dict[str, Any]) -> dict[str, Any]:
        try:
            return await self.approvals.decide(
                int(args["task"]),
                outcome=str(args["outcome"]),
                parameter_hash_seen=str(args["parameter_hash"]),
                person=str(args.get("person") or ""),
                groups=[str(g) for g in args.get("groups") or []],
                roles=[str(r) for r in args.get("roles") or []],
                deputy=str(args.get("deputy") or ""),
                form=args.get("form"),
                comment=args.get("comment"),
                shown=_shown(args),
            )
        except ApprovalError as exc:
            raise _error(exc.code, exc.detail, **exc.extra) from exc

    async def set_calendar(self, args: dict[str, Any]) -> dict[str, Any]:
        try:
            result = await self.approvals.set_calendar(
                str(args["folder"]), args["calendar"], actor=str(args["actor"])
            )
        except ApprovalError as exc:
            raise _error(exc.code, exc.detail) from exc
        # Running schedules follow the new working days and holidays (ADR 0077).
        await schedule_calendar.refresh(self.providers.pool, self.approvals.calendars)
        return result

    async def set_approval_rules(self, args: dict[str, Any]) -> dict[str, Any]:
        """ADR 0218: put the approval rules of the installation in force. The
        chain entry is written with the row (``approval_rules.store``)."""
        try:
            async with self.pool.acquire() as con, con.transaction():
                rules = await approval_rules.store(
                    con, args.get("document"), actor=str(args["actor"])
                )
        except RulesError as exc:
            raise _error("FLOW-API-INVALID-REQUEST", str(exc)) from exc
        return {"version": rules.version}

    async def propose_lookup(self, args: dict[str, Any]) -> dict[str, Any]:
        try:
            return await self.state.propose(
                str(args["folder"]), str(args["name"]), args["value"], actor=str(args["actor"])
            )
        except LookupError_ as exc:
            raise _error(exc.code, exc.detail) from exc

    async def decide_lookup(self, args: dict[str, Any]) -> dict[str, Any]:
        person = str(args.get("person") or "")
        if not person:
            raise _error("FLOW-RELEASE-PERSON-REQUIRED", "a decision needs a person")
        try:
            return await self.state.decide(
                str(args["folder"]),
                str(args["name"]),
                int(args["version"]),
                approve=args["decision"] == "approve",
                person=person,
                reason=str(args["reason"]),
                four_eyes=self.four_eyes_on(),
            )
        except LookupError_ as exc:
            raise _error(exc.code, exc.detail) from exc

    async def decide_connection(self, args: dict[str, Any]) -> dict[str, Any]:
        name, slot, person = str(args["name"]), str(args["slot"]), str(args.get("person") or "")
        folder = await self.connections.folder_of(name)
        if folder is None:
            raise _error("FLOW-API-NOT-FOUND", name)
        if slot == "admin":
            may = bool(args.get("admin"))
        else:
            may = await self.access.designated("data_owner", person, folder)
        try:
            return await self.connections.decide(
                name,
                int(args["version"]),
                slot=slot,
                person=person,
                approve=args["decision"] == "approve",
                reason=str(args["reason"]),
                may_decide=may,
                four_eyes=self.four_eyes_on(),
            )
        except LookupError as exc:
            raise _error("FLOW-API-NOT-FOUND", str(exc)) from exc
        except ConnectionChangeError as exc:
            raise _error(exc.code, exc.detail) from exc

    def _secret_store(self) -> BuiltinSecrets:
        if self.secrets is None:
            raise _error("FLOW-SECRETS-NOT-CONFIGURED")
        return self.secrets

    async def _known(self, connection: str) -> None:
        if await self.connections.folder_of(connection) is None:
            raise _error("FLOW-API-NOT-FOUND", connection)

    async def list_secrets(self, args: dict[str, Any]) -> dict[str, Any]:
        await self._known(str(args["connection"]))
        names = await self._secret_store().names(str(args["connection"]))
        return {"connection": args["connection"], "secrets": names}

    async def set_secret(self, args: dict[str, Any]) -> dict[str, Any]:
        await self._known(str(args["connection"]))
        if await self.connections.linked(str(args["connection"])):
            # One source (FLO-33-A3, ADR 0158): the registry holds the values.
            raise _error("FLOW-CONNECTION-REGISTRY-LINKED", str(args["connection"]))
        # Only a secret the contract declares: no provider could redeem
        # another, and every run would fail with "auth" (FLOW-112).
        provider, declaration = await self._declaration(str(args["connection"]))
        if declared_secrets.undeclared(str(args["name"]), declaration):
            raise _error(
                declared_secrets.NOT_DECLARED,
                f"{args['connection']}: {args['name']} (provider {provider or '?'} declares"
                f" {', '.join(sorted(declaration or ())) or 'no secret'})",
            )
        try:
            return await self._secret_store().put(
                str(args["connection"]),
                str(args["name"]),
                str(args["value"]),
                actor=str(args["actor"]),
            )
        except SecretError as exc:
            raise _error("FLOW-API-INVALID-REQUEST", str(exc)) from exc

    async def delete_secret(self, args: dict[str, Any]) -> dict[str, Any]:
        await self._known(str(args["connection"]))
        if not await self._secret_store().delete(str(args["connection"]), str(args["name"])):
            raise _error("FLOW-API-NOT-FOUND", str(args["name"]))
        return {"connection": args["connection"], "name": args["name"], "deleted": True}

    # -- notifications (ADR 0113) ----------------------------------------------------

    async def notification_read(self, args: dict[str, Any]) -> dict[str, Any]:
        notification = int(args["notification"])
        if not await self.notifications.mark_read(str(args["person"]), notification):
            # The notification of another person is not confirmed to exist.
            raise _error("FLOW-API-NOT-FOUND")
        return {"id": notification, "read": True}

    async def notification_preferences(self, args: dict[str, Any]) -> dict[str, Any]:
        try:
            return await self.notifications.set_preferences(
                str(args["person"]), args["preferences"], args.get("if_match")
            )
        except NotifyError as exc:
            raise _error(exc.code, exc.detail) from exc

    async def notification_redeliver(self, args: dict[str, Any]) -> dict[str, Any]:
        try:
            return await self.notifications.redeliver(
                int(args["delivery"]), actor=str(args["actor"])
            )
        except NotifyError as exc:
            raise _error(exc.code, exc.detail) from exc

    def _revocation(self) -> Revocation | None:
        """A person revokes their delegation: it ends and their runs halt (FL-17)."""
        if self.delegations is None:
            return None
        return Revocation(self.delegations, self.layer.revoke_identity, self.delegation_renewer)

    def _subjects(self) -> subject_rights.SubjectRights:
        if self.pseudonyms is None:
            raise _error("FLOW-SUBJECT-NOT-CONFIGURED")
        return subject_rights.SubjectRights(
            self.pool,
            self.layer,
            self.pseudonyms,
            self.evidence_retention,
            self.me_periods.runs,
        )

    async def subject_request(self, args: dict[str, Any]) -> dict[str, Any]:
        try:
            return await self._subjects().handle(args["request"], actor=str(args["actor"]))
        except subject_rights.SubjectRequestError as exc:
            raise _error(exc.code, exc.detail, **exc.extra) from exc

    async def subject_export(self, args: dict[str, Any]) -> dict[str, Any]:
        try:
            return await self._subjects().export(
                int(args["request"]), before=args.get("before"), limit=int(args["limit"])
            )
        except subject_rights.SubjectRequestError as exc:
            raise _error(exc.code, exc.detail) from exc

    async def subject_overview(self, args: dict[str, Any]) -> dict[str, Any]:
        try:
            return await self._subjects().overview(int(args["request"]), args.get("before"))
        except subject_rights.SubjectRequestError as exc:
            raise _error(exc.code, exc.detail) from exc

    # -- bundles (ADR 0114) ---------------------------------------------------------

    async def export_bundle(self, args: dict[str, Any]) -> dict[str, Any]:
        """The signed bundle of a workflow. flow-api decided who may have it;
        flow-control reads its own deployments and signs.

        ``persons`` says what happens to person identifiers an author wrote
        into a definition: absent, the export is refused and names the
        places; ``acknowledged``, the caller takes them along and the chain
        records it; ``kept``, the bundle does not leave (a clone)."""
        if self.export_key is None:
            raise _error("FLOW-BUNDLE-NO-KEY")
        exporter = Exporter(self.pool, self.deployments, self.environment.name, self.export_key)
        version = args.get("version")
        checked = args.get("checked")
        persons = args.get("persons")
        try:
            out = await exporter.export(
                str(args["workflow"]),
                None if version is None else str(version),
                None if checked is None else frozenset(str(name) for name in checked),
                include_persons=persons in {"acknowledged", "kept"},
            )
        except NotCheckedError as exc:
            # What the bundle carries changed after flow-api's check.
            raise _error("FLOW-API-CONFLICT") from exc
        except VersionError as exc:
            raise _error("FLOW-API-INVALID-REQUEST", str(exc)) from exc
        except BundleError as exc:
            raise _error("FLOW-BUNDLE-INVALID", str(exc)) from exc
        except PersonsError as exc:
            raise _error("FLOW-BUNDLE-PERSONS", str(exc), places=exc.places) from exc
        if out is None:
            raise _error("FLOW-API-NOT-FOUND")
        if out["persons"] and persons == "acknowledged":
            await governance.append(
                self.pool,
                "bundle.persons_included",
                object_kind="workflow",
                object_id=str(args["workflow"]),
                actor=str(args.get("actor") or "service/api"),
                detail={"places": out["persons"], "bundle": out["bundle_digest"]},
            )
        return out

    async def propose_publisher(self, args: dict[str, Any]) -> dict[str, Any]:
        try:
            return await Publishers(self.pool).propose(
                name=str(args["name"]), key=str(args["public_key"]), actor=str(args["actor"])
            )
        except ValueError as exc:
            raise _error("FLOW-API-INVALID-REQUEST", str(exc)) from exc
        except PublisherError as exc:
            raise _error("FLOW-API-CONFLICT", "this key is proposed or accepted") from exc

    async def decide_publisher(self, args: dict[str, Any]) -> dict[str, Any]:
        try:
            return await Publishers(self.pool).decide(
                str(args["key_id"]),
                approve=args["decision"] == "approve",
                actor=str(args.get("actor", "")),
                reason=str(args.get("reason", "")),
                four_eyes=self.four_eyes_on(),
            )
        except LookupError as exc:
            raise _error("FLOW-API-NOT-FOUND") from exc
        except PublisherError as exc:
            code = {
                "not_proposed": "FLOW-PUBLISHER-NOT-PROPOSED",
                "same_person": "FLOW-PUBLISHER-SAME-PERSON",
            }[exc.reason]
            raise _error(code) from exc

    async def reset_position(self, args: dict[str, Any]) -> dict[str, Any]:
        try:
            return await self.catalog.reset_position(
                str(args["subscription"]), args.get("position"), actor=args["actor"]
            )
        except ValueError as exc:
            raise _error("FLOW-API-INVALID-REQUEST", str(exc)) from exc


def _shown(args: dict[str, Any]) -> list[int]:
    """The notices of debug the page named with an input (ADR 0246)."""
    return [int(number) for number in args.get("notices") or []]


def start_args(start: RunStart) -> dict[str, Any]:
    return {"start": dataclasses.asdict(start)}


# -- command listener of flow-control -------------------------------------------------


def redemption_endpoint(
    redemptions: SecretReferences,
) -> Callable[[Request], Awaitable[Response]]:
    """Secret redemptions relayed by flow-ingress (ADR 0053): only the service
    client certificate ``service/ingress``. The body carries the provider
    certificate and the signed request; flow-control checks both itself."""

    async def endpoint(request: Request) -> Response:
        peer = request.scope.get("state", {}).get("peer")
        if not isinstance(peer, Peer) or peer.kind != "service" or peer.id != INGRESS_SERVICE:
            return JSONResponse({"reason": "wrong_identity"}, status_code=403)
        raw = await request.body()
        if len(raw) > REDEMPTION_MAX_BYTES:
            return JSONResponse({"reason": "invalid_request"}, status_code=400)
        try:
            body = json.loads(raw or b"{}")
        except json.JSONDecodeError:
            return JSONResponse({"reason": "invalid_request"}, status_code=400)
        if not isinstance(body, dict) or not isinstance(body.get("certificate"), str):
            return JSONResponse({"reason": "invalid_request"}, status_code=400)
        try:
            answer = await redemptions.redeem_answer(body["certificate"], body.get("request"))
        except RedemptionRefusedError as exc:
            return JSONResponse({"reason": exc.reason}, status_code=403)
        return JSONResponse(answer, headers={"cache-control": "no-store"})

    return endpoint


def command_app(
    control: LocalControl,
    revocations: Revocations,
    redemptions: SecretReferences | None = None,
) -> ASGIApp:
    """Commands over mTLS: only the service client certificate ``service/api``;
    secret redemptions only from ``service/ingress``."""

    async def endpoint(request: Request) -> Response:
        peer = request.scope.get("state", {}).get("peer")
        if not isinstance(peer, Peer) or peer.kind != "service" or peer.id != API_SERVICE:
            return JSONResponse({"reason": "wrong_identity"}, status_code=403)
        try:
            args = json.loads(await request.body() or b"{}")
            if not isinstance(args, dict):
                raise _error("FLOW-API-INVALID-REQUEST", "arguments must be an object")
            # The rows written for the command carry the correlation id and
            # the authorized party of the request at flow-api (ADR 0132).
            with platform_audit.request(**platform_audit.from_channel(request.headers)):
                answer = await control.send(
                    request.path_params["name"], args, request.headers.get("command-id", "")
                )
        except json.JSONDecodeError:
            return _error_response(_error("FLOW-API-INVALID-REQUEST", "body is not JSON"))
        except ApiError as exc:
            return _error_response(exc)
        return JSONResponse({"answer": answer})

    routes = [Route(PREFIX + "/{name}", endpoint, methods=["POST"])]
    if redemptions is not None:
        routes.insert(0, Route(REDEMPTION_PATH, redemption_endpoint(redemptions), methods=["POST"]))
    # ADR 0115: the receiver in flow-ingress asks for the signing secrets of a link.
    secrets_of = links_api.secrets_endpoint(control.links)
    routes.insert(0, Route(links_api.LINK_SECRETS_PATH, secrets_of, methods=["POST"]))
    app = Starlette(routes=routes)
    return RequirePeer(app, "service", revocations)


AUDITED_HEADER = "X-Flow-Audited"


def _error_response(exc: ApiError) -> JSONResponse:
    return JSONResponse(
        {"code": exc.code, "detail": exc.detail, "extra": exc.extra},
        status_code=exc.status,
        headers={AUDITED_HEADER: "1"} if exc.audited else None,
    )


# -- side of flow-api -----------------------------------------------------------------


@dataclass
class RemoteControl:
    """Sends commands to the leader of flow-control over mTLS."""

    http: httpx.AsyncClient
    base_url: str

    async def send(self, name: str, args: dict[str, Any], command_id: str) -> Any:
        try:
            resp = await self.http.post(
                f"{self.base_url}{PREFIX}/{name}",
                json=args,
                headers={"Command-Id": command_id, **platform_audit.channel_headers()},
                timeout=TIMEOUT_S,
            )
        except httpx.HTTPError as exc:
            raise _error("FLOW-API-CONTROL-UNAVAILABLE", type(exc).__name__) from exc
        try:
            body = resp.json()
        except ValueError:
            body = {}
        if resp.status_code == 200:  # noqa: PLR2004
            return body["answer"]
        code = body.get("code") if isinstance(body, dict) else None
        if isinstance(code, str) and code in STATUS:
            refused = _error(code, str(body.get("detail", "")), **(body.get("extra") or {}))
            refused.audited = resp.headers.get(AUDITED_HEADER) == "1"
            raise refused
        raise _error("FLOW-API-CONTROL-UNAVAILABLE", f"control answered {resp.status_code}")
