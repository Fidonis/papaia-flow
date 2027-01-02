"""``flow-control``: leader loops and the worker protocol (AR-28, OP-13, ADR 0036).

One process holds the leader lock (AR-28); only the leader writes, every
write carries its epoch. The loops:

* reaper and wake-up of the execution layer (AR-14, AR-16);
* lease assignment of trigger subscriptions and expiry of artifacts and
  deduplication keys (WP7);
* the consumer that starts runs for accepted events (AR-53);
* purge of delivery ids, back-channel jobs and callbacks (ADR 0035) and of
  idempotency keys of the API.

The REST API and the MCP surfaces run in the separate process ``flow-api``
(:mod:`papaia_flow_services.api_service`). With ``FLOW_COMMAND_PORT`` set, the
leader serves its commands over mTLS to the service client certificate
``service/api`` only (:mod:`papaia_flow_services.commands`, ADR 0044), and
provisions the database role of ``flow-api`` when ``FLOW_API_DB_PASSWORD``
names its password file.

Connection secrets leave flow-control only through one-time references
(ADR 0053): with the secret store configured, ``FLOW_PROVIDER_CA`` (issuer of
provider certificates) and ``FLOW_EGRESS_CONFIG`` (the providers behind
flow-egress), the command listener also accepts redemptions relayed by
``service/ingress``. With ``FLOW_EGRESS_TARGETS`` the hosts of approved
connections are published for flow-egress (T-06). ``FLOW_PROTECTED_HOSTS``
names the list of protected source systems of the platform (ADR 0131): a
connection to one of them is refused and never published.

The worker protocol is served over mTLS and accepts only worker
certificates (:mod:`papaia_flow_services.control_api`). A process that loses
the leader lock exits; the container is restarted and waits for the lock.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import functools
import json
import logging
import os
import sys
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import asyncpg
import httpx
import uvicorn
from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from papaia_flow_access.model import definition_folder
from papaia_flow_contract import tracing
from papaia_flow_contract.actions import PgActions
from papaia_flow_contract.admin import Catalog
from papaia_flow_contract.consumer import Admit, Consumer, Signal
from papaia_flow_contract.ingress import PgIngress
from papaia_flow_contract.migrate import migrate_contract
from papaia_flow_contract.registry import Registry
from papaia_flow_contract.roles import provision_ingress_role, provision_role
from papaia_flow_contract.tls import MTLSProtocol, Revocations, server_context
from papaia_flow_contract.tracing import ENV_ENDPOINT
from papaia_flow_engine import pool as engine_pool
from papaia_flow_engine.interface import ExecutionLayer, NotLeaderError
from papaia_flow_engine.leadership import Leadership
from papaia_flow_engine.migrate import migrate
from papaia_flow_engine.pg import PgExecutionLayer
from papaia_flow_engine.run_identity import RunIdentityError
from papaia_flow_interpreter.calendar import Calendar
from papaia_flow_interpreter.evaluator import Evaluator
from papaia_flow_interpreter.planner import Interpreter
from papaia_flow_release.approval import parse_holidays
from papaia_flow_release.environment import ConnectionBinding, Environment
from papaia_flow_sdk.serving import KEEP_ALIVE_SECONDS
from papaia_flow_services import (
    blocklog,
    bundles,
    capability_approval,
    connected_services,
    declared_accounts,
    erasure_journal,
    event_secrets,
    federation,
    file_paths,
    governance,
    link_install,
    links,
    me_settings,
    outage,
    platform_audit,
    platform_catalog,
    platform_halt,
    protected_hosts,
    reconcile_now,
    retention,
    run_artifacts,
    secret_files,
    security_profile,
    stack_restore,
    subject_rights,
    suite_pki,
    webhook_answers,
    wiring,
    workflow_events,
    workflows,
)
from papaia_flow_services import evidence as evidence_lifecycle
from papaia_flow_services import four_eyes as four_eyes_setting
from papaia_flow_services.access_store import AccessStore, migrate_access
from papaia_flow_services.api_store import (
    Deployments,
    Idempotency,
    api_grants,
    claim_installation,
    deployment_loader,
    load_deployment,
    migrate_api,
)
from papaia_flow_services.approvals import DEFAULT_ZONE, Approvals
from papaia_flow_services.batches import Batches
from papaia_flow_services.broker import SubjectVault, migrate_broker
from papaia_flow_services.commands import LocalControl, command_app
from papaia_flow_services.compliance_policy import codetermination_from
from papaia_flow_services.connection_use import ConnectionUse
from papaia_flow_services.connections import ConnectionStore, UseRights, publish_egress_targets
from papaia_flow_services.control_api import WorkerProtocol
from papaia_flow_services.directory import (
    SYNC_DEFAULT_S,
    Directory,
    DirectorySource,
    NobodyListedError,
    Person,
    ScimKeys,
    listing_failure,
    scim_app,
)
from papaia_flow_services.directory_report import DirectoryReport
from papaia_flow_services.discovery import resolve_endpoints
from papaia_flow_services.drafts import purge_draft_scratch
from papaia_flow_services.exchange import UnknownClientError
from papaia_flow_services.failure_handler import FailureHandlers, default_handler
from papaia_flow_services.failure_handler import bound as failure_bound
from papaia_flow_services.health import (
    ProcessServer,
    ProcessState,
    connect_probe,
    install_drain,
    probes_running,
)
from papaia_flow_services.limits import purge_buckets, quota_refusals
from papaia_flow_services.llm_control import LlmControl
from papaia_flow_services.notifications import Notifications
from papaia_flow_services.observability import Telemetry
from papaia_flow_services.ops_metrics import ControlMetrics
from papaia_flow_services.releases import (
    Releases,
    block_overdue,
    escalate_and_remind,
    escalation_days,
)
from papaia_flow_services.run_delegation import Revocation, RunDelegations, migrate_delegations
from papaia_flow_services.run_ratings import RunRatings, Sender
from papaia_flow_services.run_traces import RunTraces
from papaia_flow_services.secret_refs import SecretReferences
from papaia_flow_services.secret_store import ListedSecrets, migrate_secrets
from papaia_flow_services.siem import SiemExporter, sinks_from_env
from papaia_flow_services.state_store import StateStore
from papaia_flow_services.subflows import Subflows
from papaia_flow_services.tokens import LeaseProofs
from papaia_flow_services.trace_debug import TraceDebug, second_person_needed
from papaia_flow_services.trace_deletions import Deletions, tell_waiting
from papaia_flow_services.trace_known import Known
from papaia_flow_services.trace_modes import TraceModes
from papaia_flow_services.trace_sources import LinkCeiling, Sources
from papaia_flow_services.trial_reads import TrialReads, exchange_audit
from papaia_flow_services.watchdog import Watchdog, WatchdogMetrics
from papaia_flow_services.workflow_settings import pin_runs

log = logging.getLogger("papaia.flow.control")

TICK_S = 0.5  # GW-24: wake-up and assignment loop
PURGE_EVERY_S = 3600.0
FILES_EVERY_S = 60.0
# A run waiting for a withdrawn connection asks again after this (ADR 0158).
WITHDRAWN_RECHECK_S = 300.0
# With a platform catalog: a new entry is a proposal within 60 s of the end
# of the command that rendered it (PLT-46-A5, PLT-49-A1).
CATALOG_EVERY_S = 30.0


@dataclass
class ControlLoops:
    layer: ExecutionLayer
    registry: Registry
    actions: PgActions
    consumer: Consumer
    idempotency: Idempotency | None = None
    exporter: governance.Exporter | None = None
    siem: SiemExporter | None = None  # syslog over TLS, HTTPS (OP-73, ADR 0082)
    anchorer: governance.Anchorer | None = None
    # Signed outbox of the federated governance events (ADR 0085).
    outbox: federation.Outbox | None = None
    access_log: governance.AccessLog | None = None
    restore: blocklog.Restore | None = None
    releases: Releases | None = None
    # Approval evidence: pseudonymised after the retention duty, deleted after
    # GW-33 (ADR 0067); None: the evidence is left as it is.
    evidence: tuple[governance.Pseudonyms, evidence_lifecycle.Retention] | None = None
    # Run data: payload erased after GW-30/GW-31 within P-19, metadata
    # dropped after GW-32 (ADR 0088); None: run data is kept.
    run_purge: retention.RunPurge | None = None
    # Overlay and add-on files: drafts and proposals only (ADR 0068).
    files: file_paths.FilePaths | None = None
    files_every_s: float = FILES_EVERY_S
    # Subject tokens of ended sections are deleted every round (SE-39 b).
    vault: SubjectVault | None = None
    # Ends of subflow runs reach their parents every round (ADR 0064).
    subflows: Subflows | None = None
    batches: Batches | None = None
    # Failure handlers of workflows and the watchdog (ADR 0116).
    failures: FailureHandlers | None = None
    watchdog: Watchdog | None = None
    # Approval tasks, working-time due dates and escalation (ADR 0077).
    approvals: Approvals | None = None
    # Deliveries of notifications whose lease ran out (ADR 0113).
    notifications: Notifications | None = None
    # Webhook callers whose run ended without an answer get the fallback at
    # once; expired answers are purged hourly (ADR 0121).
    answers: webhook_answers.WebhookAnswers | None = None
    # Joiner, mover, leaver (SE-26, ADR 0061): lock effects every round,
    # reconciliation with the IdP at most every P-11.
    directory: Directory | None = None
    directory_reader: DirectorySource | None = None
    directory_report: DirectoryReport = field(default_factory=DirectoryReport)
    sync_every_s: float = SYNC_DEFAULT_S
    # Halt of the whole platform (FL-40, ADR 0134): mirrored into the kill
    # switch `platform` every round; None: Flow runs outside a platform.
    halt: platform_halt.HaltWatch | None = None
    # The four-eyes setting flow-control follows, recorded for flow-api when
    # it changes (E-18, ADR 0151); None: nothing is recorded.
    four_eyes: four_eyes_setting.Setting | None = None
    # Debug of the traces of workflows: what ended by itself is written down
    # every round, old reasons are forgotten hourly (ADR 0241).
    trace_debug: TraceDebug | None = None
    # Runs a restore halted whose person granted again (Ä-22, ADR 0160): the
    # grant releases them; this round catches a release that failed there.
    restore_release: Callable[[], Awaitable[int]] | None = None
    # Lines of revocations that wait for the erasure journal (ADR 0160).
    erasure_parked: Callable[[], Awaitable[int]] | None = None
    purge_every_s: float = PURGE_EVERY_S
    export_every_s: float = governance.EXPORT_INTERVAL_S
    anchor_every_s: float = governance.ANCHOR_INTERVAL_S
    _last_purge: float = field(default=0.0)
    _last_files: float = field(default=-1e18)
    _last_export: float = field(default=-1e18)
    _last_anchor: float = field(default=-1e18)
    _last_outbox: float = field(default=-1e18)
    _last_sync: float = field(default=-1e18)
    _failed_parts: int = field(default=0)
    _four_eyes_recorded: tuple[bool, bool] | None = field(default=None)

    async def _state(self, run_id: int) -> str:
        return (await self.layer.run(run_id)).state

    async def _part[T](self, name: str, work: Awaitable[T], default: T) -> T:
        """One part of the round. Its failure is logged and counted and
        gives ``default``: the parts after it run all the same."""
        try:
            return await work
        except NotLeaderError:
            raise
        except Exception as exc:  # noqa: BLE001 - one part never stops the others
            log.warning("control round: %s failed: %s", name, type(exc).__name__)
            self._failed_parts += 1
            return default

    async def _runs_of_runs(self, on_hold: bool) -> dict[str, int]:
        """Subflows, batches (no new chunk run on hold) and approval tasks."""
        part = self._part
        nothing: dict[str, int] = {}
        moved = {
            "subflows": 0
            if self.subflows is None
            else await part("subflows", self.subflows.deliver(), 0)
        }
        if self.batches is not None and not on_hold:
            advanced = await part("batches", self.batches.advance(), nothing)
            moved.update({f"batch_{k}": v for k, v in advanced.items()})
        if self.approvals is not None:
            synced = await part("approvals", self.approvals.sync(), nothing)
            moved.update({f"approval_{k}": v for k, v in synced.items()})
        if self.notifications is not None:
            swept = await part("notifications", self.notifications.sweep(), {"expired": 0})
            moved["deliveries_expired"] = swept["expired"]
        if self.failures is not None and not on_hold:
            moved["failure_handlers"] = await part("failure handlers", self.failures.round(), 0)
        if self.watchdog is not None:
            moved.update(await part("watchdog", self.watchdog.due(), nothing))
        if self.answers is not None:
            moved["answers_ended"] = await part("webhook answers", self.answers.settle(), 0)
        return moved

    async def _purge(self) -> dict[str, int]:
        """The hourly purges and lifecycles."""
        part = self._part
        artifacts, keys = await part("registry expiry", self.registry.expire(), (0, 0))
        moved = {"purged": artifacts + keys + await part("actions", self.actions.purge(), 0)}
        if self.idempotency is not None:
            moved["purged"] += await part("idempotency keys", self.idempotency.purge(), 0)
        if self.access_log is not None:
            moved["purged"] += await part("access log", self.access_log.expire(), 0)
        if self.releases is not None:
            moved["blocked_releases"] = await part(
                "overdue releases", block_overdue(self.releases, self.layer), 0
            )
            moved["escalated_slots"] = await part(
                "release escalation", escalate_and_remind(self.releases, self.notifications), 0
            )
        if self.evidence is not None:
            done, gone = await part(
                "evidence", evidence_lifecycle.sweep(self.actions.pool, *self.evidence), (0, 0)
            )
            moved["evidence_pseudonymised"], moved["evidence_deleted"] = done, gone
        if self.outbox is not None:
            moved["purged"] += await part("outbox", self.outbox.prune(), 0)
        if self.answers is not None:
            moved["purged"] += await part("webhook answers", self.answers.purge(), 0)
        if self.run_purge is not None:
            moved["runs_erased"], moved["runs_dropped"] = await part(
                "run retention", self.run_purge.sweep(), (0, 0)
            )
            moved["purged"] += await part(
                "subject requests", subject_rights.purge_requests(self.actions.pool), 0
            )
            # Buckets of the rate limit nobody charged for a day (ADR 0117).
            moved["purged"] += await part("rate buckets", purge_buckets(self.actions.pool), 0)
        if self.trace_debug is not None:
            moved["purged"] += await part("trace debug", self.trace_debug.forget(), 0)
        # Scratch copies of drafts left for 30 days or of inactive persons (ADR 0215).
        moved["purged"] += await part("draft scratch", purge_draft_scratch(self.actions.pool), 0)
        return moved

    async def tick(self) -> dict[str, int]:
        """One round of every loop; returns what each moved. A part that
        fails is counted in ``failed_parts`` and stops no other part; the
        hold after a restore is the exception, without it nothing runs."""
        # SE-66: on hold after a restore no trigger starts a run and no provider
        # gets a lease; the global kill switch blocks every step.
        on_hold = False
        if self.restore is not None:
            on_hold = await blocklog.held(self.restore.pool) and not (
                await self.restore.maybe_release()
            )
        part = self._part
        self._failed_parts = 0
        # First of all parts: runs pause before anything else moves them.
        halted = (
            0
            if self.halt is None
            else await part("platform halt", platform_halt.mirror(self.layer, self.halt), 0)
        )
        moved = {
            "platform_halt": halted,
            "reaped": await part("reap", self.layer.reap(), 0),
            "woken": await part("wake", self.layer.wake_due(), 0),
            "leases": 0 if on_hold else await part("leases", self._leases(), 0),
            "started": 0 if on_hold else await part("triggers", self.consumer.run_once(), 0),
            "purged": 0,
            "held": int(on_hold),
            "subjects_dropped": 0
            if self.vault is None
            else await part("subject tokens", self.vault.sweep(self._state), 0),
            # Runs waiting for a withdrawn connection ask again (ADR 0158).
            "withdrawn_rechecked": 0
            if on_hold
            else await part(
                "withdrawn connections", self.layer.release_withdrawn(WITHDRAWN_RECHECK_S), 0
            ),
        }
        moved.update(await self._runs_of_runs(on_hold))
        moved["host_actions"] = await part(
            "host actions", outage.apply_pending(self.actions.pool, self.layer), 0
        )
        now = time.monotonic()
        moved["locked"] = await part("directory", self._directory(now), 0)
        if self.files is not None and now - self._last_files >= self.files_every_s:
            self._last_files = now
            moved["files"] = sum((await part("files", self.files.scan(), {})).values())
        moved["four_eyes"] = await part("four eyes", self._four_eyes(), 0)
        if self.trace_debug is not None:
            moved["trace_debug"] = await part("trace debug", self.trace_debug.settle(), 0)
        if self.erasure_parked is not None:
            moved["erasure_parked"] = await part("erasure journal", self.erasure_parked(), 0)
        if self.restore_release is not None and not on_hold:
            moved["restore_released"] = await part("restore release", self.restore_release(), 0)
        if now - self._last_purge >= self.purge_every_s:
            self._last_purge = now
            moved.update(await self._purge())
        moved.update(
            await part(
                "governance export",
                self._governance(now, on_hold),
                {"exported": 0, "siem": 0, "blocked": 0, "anchored": 0},
            )
        )
        moved["failed_parts"] = self._failed_parts
        return moved

    async def _leases(self) -> int:
        return len(await self.registry.assign_leases())

    async def _governance(self, now: float, on_hold: bool) -> dict[str, int]:
        """Export, anchor and federation, in this order and as one part: the
        anchor follows the export, so the exported copy always reaches at
        least the newest anchor (OP-73, P-25)."""
        moved = {"exported": 0, "siem": 0, "blocked": 0, "anchored": 0}
        if now - self._last_export >= self.export_every_s:
            self._last_export = now
            if self.exporter is not None:
                moved["exported"] = await self.exporter.export()
            if self.siem is not None:
                moved["siem"] = sum((await self.siem.export()).values())
            if self.restore is not None and not on_hold:
                moved["blocked"] = await blocklog.copy_new(self.restore.pool, self.restore.log)
        # At most one anchor per interval; an unchanged head is tried again next
        # round, so the first entry after a quiet time is anchored without delay.
        if (
            self.anchorer is not None
            and now - self._last_anchor >= self.anchor_every_s
            and await self.anchorer.anchor() is not None
        ):
            self._last_anchor = now
            moved["anchored"] = 1
        # Federated events follow the anchor, so an anchor made in this round
        # goes out with the entries it covers (ADR 0085).
        moved.update(await self._federate(now))
        return moved

    async def _federate(self, now: float) -> dict[str, int]:
        if self.outbox is None or now - self._last_outbox < self.export_every_s:
            return {"outboxed": 0, "delivered": 0}
        self._last_outbox = now
        return {"outboxed": await self.outbox.fill(), "delivered": await self.outbox.deliver()}

    async def _four_eyes(self) -> int:
        """Record the four-eyes setting in force when it differs from what
        this process recorded last; 1 when it was written."""
        if self.four_eyes is None:
            return 0
        now = (self.four_eyes.on(), self.four_eyes.release_at_install)
        if now == self._four_eyes_recorded:
            return 0
        changed = await four_eyes_setting.record(
            self.actions.pool,
            on=now[0],
            release_at_install=now[1],
            switched_on=second_person_needed,
        )
        self._four_eyes_recorded = now
        return int(changed)

    async def _directory(self, now: float) -> int:
        if self.directory is None:
            return 0
        if self.directory_reader is not None and now - self._last_sync >= self.sync_every_s:
            self._last_sync = now
            try:
                listed = await self.directory_reader.listing()
            except Exception as exc:  # noqa: BLE001 - an incomplete listing locks nobody
                # Status and address asked, never a token (FLO-18).
                failure = listing_failure(exc, self.directory_reader)
                # Quiet only without an account and without a person: with
                # persons recorded a lock no longer arrives (P-11).
                if isinstance(exc, UnknownClientError) and not await self.directory.filled():
                    self.directory_report.no_account(failure)
                else:
                    self.directory_report.failing(failure)
            else:
                try:
                    await self.directory.reconcile(listed)
                except NobodyListedError as exc:
                    self.directory_report.failing(listing_failure(exc, self.directory_reader))
                else:
                    self.directory_report.filled()
        return await self.directory.apply_locks()

    async def run(self, stop: asyncio.Event, tick_s: float = TICK_S) -> None:
        while not stop.is_set():
            try:
                await self.tick()
            except NotLeaderError:
                raise
            except Exception as exc:  # noqa: BLE001 - the loop survives a failed round
                log.warning("control round failed: %s", type(exc).__name__)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), tick_s)


async def migrate_schemas(con: asyncpg.Connection) -> None:
    """Every schema of Flow in its order; flow-control at its start and the
    module actions of a restore before they touch the database."""
    await migrate(con)
    await migrate_contract(con)
    await migrate_api(con)
    await migrate_access(con)
    await governance.migrate_governance(con)
    await migrate_secrets(con)
    await migrate_broker(con)
    await migrate_delegations(con)


async def owner_ready(
    pool: asyncpg.Pool,
    delegations: RunDelegations | None,
    outbox: Notifications,
    owner: str,
    workflow: str,
) -> bool:
    """Whether a workflow in mode 'owner' may start a run as ``owner`` now
    (ADR 0214): the owner holds an active delegation (a lock of the person
    ends it, ADR 0137 decision 6). If not, the owner and the deputy get one
    notice per workflow and day, and no run starts."""
    if delegations is not None and await delegations.active(owner) is not None:
        return True
    async with pool.acquire() as con, con.transaction():
        folder = await con.fetchval(
            "SELECT folder FROM flow_api.deployments WHERE workflow = $1 AND state = 'active'",
            workflow,
        )
        await outbox.owner_notice(
            con,
            kind="owner_delegation_missing",
            owner=owner,
            workflow=workflow,
            folder=str(folder or ""),
            day=dt.datetime.now(dt.UTC).date().isoformat(),
        )
    return False


def files_part(  # noqa: PLR0913, PLR0917 - the parts a draft is planned with
    env: dict[str, str],
    pool: asyncpg.Pool,
    deployments: Deployments,
    registry: Registry,
    connection_store: ConnectionStore,
    environment: Environment,
    link_registry: links.Links | None = None,
) -> file_paths.FilePaths | None:
    """Overlay and add-on files (ADR 0068) and the platform catalog (ADR
    0136); None when neither a directory nor the catalog is set."""
    dirs = file_paths.directories(env)
    offers = platform_catalog.from_env(env)
    if not dirs and offers is None:
        return None
    catalog = Catalog(pool)

    async def planning_registry() -> Any:
        names = [p["name"] for p in await catalog.providers()]
        manifests = [(await catalog.provider(n))["manifest"] for n in names]
        return await links.enrich(pool, workflows.registry_of(manifests))

    async def planning_environment() -> Environment:
        return await connection_store.environment(environment)

    return file_paths.FilePaths(
        pool,
        deployments,
        registry,
        planning_registry,
        planning_environment,
        dirs,
        link_registry,
        offers,
    )


def _read(path: str) -> bytes:
    return Path(path).read_bytes()


async def register_shipped(registry: Registry, spec: str) -> list[str]:
    """``name=https://host:port,...``: register shipped providers with their endpoint.

    A stream provider (``schedule``) has no listener and is named without one.
    """
    from papaia_flow_services.provider_host import SHIPPED, STREAM  # noqa: PLC0415

    names = []
    for item in filter(None, (s.strip() for s in spec.split(","))):
        name, _, endpoint = item.partition("=")
        valid = (not endpoint) if name in STREAM else endpoint.startswith("https://")
        if name not in SHIPPED or not valid:
            raise ValueError(f"invalid shipped provider {item!r}")
        await registry.register(SHIPPED[name], endpoint=endpoint or None, trust="platform")
        names.append(name)
    return names


def load_environment(path: str | None) -> Environment:
    """The environment the API deploys into (connections, variables)."""
    if not path:
        return Environment("dev")
    return workflows.environment_from(json.loads(Path(path).read_text("utf-8")))


async def load_active(deployments: Deployments, interpreter: Interpreter) -> int:
    """Load every active deployment into the interpreter (at start)."""
    count = 0
    for dep in await deployments.all_active():
        load_deployment(interpreter, dep, dep["deployment_digest"])
        count += 1
    return count


def egress_enforced(env: dict[str, str]) -> frozenset[str]:
    """Providers behind flow-egress, from its configuration (SE-93); none
    without it. flow-doctor checks the networks behind this list."""
    if "FLOW_EGRESS_CONFIG" not in env:
        return frozenset()
    config = json.loads(_read(env["FLOW_EGRESS_CONFIG"]))
    return frozenset(str(p) for p in config.get("providers", {}))


def secret_references(  # noqa: PLR0913 - the parts a redemption checks
    env: dict[str, str],
    *,
    pool: asyncpg.Pool,
    secrets: ListedSecrets | None,
    connections: Any,
    registry: Registry,
    revocations: Revocations,
    access_log: governance.AccessLog,
    layer: ExecutionLayer,
) -> SecretReferences | None:
    """One-time references (ADR 0053) when secrets and the provider CA are configured."""
    if secrets is None or "FLOW_PROVIDER_CA" not in env:
        return None
    return SecretReferences(
        pool,
        secrets,
        x509.load_pem_x509_certificates(_read(env["FLOW_PROVIDER_CA"])),
        connections,
        registry,
        egress_enforced(env),
        revocations,
        access_log=access_log,
        runs=layer.run,
        config_of=ConnectionStore(pool).config_of,
    )


async def publish_egress_loop(
    store: ConnectionStore, path: Path, stop: asyncio.Event, every_s: float = 2.0
) -> None:  # pragma: no cover - process loop, publish_egress_targets is tested
    while not stop.is_set():
        try:
            if await publish_egress_targets(store, path):
                log.info("egress targets published")
        except (OSError, asyncpg.PostgresError) as exc:
            log.warning("egress targets not published: %s", type(exc).__name__)
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), every_s)


def trace_runs(
    telemetry: Telemetry,
    access: AccessStore,
    environment: str,
    layer: PgExecutionLayer,
    protocol: WorkerProtocol,
    *,
    debug: TraceDebug,
    link_ceiling: LinkCeiling | None = None,
) -> RunTraces | None:
    """The traces of the runs (ADR 0237), only with an OTLP endpoint: without
    one no run gets a trace of its own and everything is as before."""
    if telemetry.tracer.exporter is None:
        return None

    async def private(folder: str) -> bool:
        return await access.unshared(definition_folder(folder), environment)

    def routed(model: str) -> bool:
        return protocol.llm is not None and protocol.llm.routes.route(model) is not None

    modes = TraceModes(access.pool, debug, lambda: platform_halt.active(protocol.halt))
    sources = Sources(
        access.pool, protocol.interpreter, protocol.registry, protocol.connections, link_ceiling
    )
    traces = RunTraces(telemetry.tracer, layer, modes, private, routed, sources, Known(access.pool))
    telemetry.tracer.exporter.modes = modes.of
    protocol.traces = traces
    layer.own_traces = modes
    layer.on_finished = traces.finished
    return traces


def rate_runs(
    env: Mapping[str, str], pool: asyncpg.Pool, layer: PgExecutionLayer, modes: TraceModes
) -> RunRatings:
    """The ratings of results (ADR 0245); without a receiver none is taken."""
    ratings = RunRatings(pool, layer, modes)
    receiver = tracing.ratings_from_env(env)
    if receiver is not None:
        ratings.sender = Sender(*receiver, ratings.may_leave)
    return ratings


async def delete_traces(env: Mapping[str, str], pool: asyncpg.Pool) -> Deletions | None:
    """The traces of erased runs at the collector (ADR 0243); None without a
    receiver of deletions: what is open waits."""
    receiver = tracing.deletions_from_env(env)
    if receiver is None:
        await tell_waiting(pool)
        return None
    return Deletions(pool, *receiver)


async def serve(env: dict[str, str]) -> None:  # pragma: no cover - entry point
    """Probe listener (ADR 0110) for the whole life of the process: a
    standby waiting for the leader lock is ready while its database answers."""
    state = ProcessState(role="standby")

    async def probe_connect(dsn: str) -> asyncpg.Connection:
        return await engine_pool.connect(dsn, application_name="flow-control-probe")

    probes = {
        "database": connect_probe(env["FLOW_DSN"], probe_connect),
        # Not ready while lines of revocations wait for the journal (ADR 0160).
        "erasure_journal": erasure_journal.parked_probe,
    }
    async with probes_running(env, probes, state):
        await _serve(env, state)


async def _serve(env: dict[str, str], state: ProcessState) -> None:  # noqa: PLR0912, PLR0915  # pragma: no cover - entry point
    async with httpx.AsyncClient() as discovery_http:
        # Explicit token and JWKS addresses win (ADR 0109).
        env = await resolve_endpoints(env, discovery_http)
    dsn = env["FLOW_DSN"]
    stop = asyncio.Event()
    # Not ready first, then stop at once: nothing is routed to flow-control by
    # its readiness, and a quick release of the leader lock shortens the
    # take-over of the standby (ADR 0110).
    drain = install_drain(state, stop, 0.0)
    # New files of the suite PKI: stop and restart with them (ADR 0128).
    pki_watch = suite_pki.start_watch(env, drain)  # noqa: F841 - runs with the loop
    # In the stack audit rows go to the audit of the platform with the audit
    # client certificate the core issues for papaia-flow (ADR 0132). Its
    # absence does not stop the start: the rows wait in the outbox, and the
    # log names the missing files now, not only once a row is waiting.
    audit_ingest = (
        platform_audit.ingest_transport(env)
        if platform_audit.configure(env, "flow-control") is not None
        else None
    )
    if audit_ingest is not None:
        audit_ingest.check()
    # One installation serves one environment (AR-36, ADR 0049). Standalone
    # it knows whether a model gateway is entered, as flow-api does (FLO-24),
    # and what its identity provider cannot do (FLO-18-A3). With the
    # delegation key a person run may wait (FLO-20, addendum to ADR 0137).
    environment = wiring.with_evaluation_gate(
        env,
        wiring.with_model_tools(
            env,
            wiring.with_delegation(
                env,
                wiring.with_identity_limits(
                    env,
                    connected_services.environment_for(
                        load_environment(env.get("FLOW_ENVIRONMENT")),
                        env,
                        stack=platform_audit.stack_mode(env),
                    ),
                ),
            ),
        ),
    )
    # The erasure journal in the stack (RE-06, ADR 0160); None standalone.
    erasure_journal.configure(env)
    con = await engine_pool.connect_for_migration(dsn)
    try:
        await migrate_schemas(con)
        await claim_installation(con, environment.name)
        if "FLOW_API_DB_PASSWORD" in env:
            # flow-api reads with its own role (SE-39 e, ADR 0044).
            await provision_role(
                con,
                env.get("FLOW_API_DB_ROLE", "flow_api"),
                _read(env["FLOW_API_DB_PASSWORD"]).decode().strip(),
                api_grants,
            )
        if "FLOW_INGRESS_DB_PASSWORD" in env:
            # flow-ingress logs in with its own role (OP-07), never as owner.
            await provision_ingress_role(
                con,
                env.get("FLOW_INGRESS_DB_ROLE", "flow_ingress"),
                _read(env["FLOW_INGRESS_DB_PASSWORD"]).decode().strip(),
            )
            # Its receiver for events of add-ons reads the links (ADR 0115).
            for grant in links.ingress_grants(env.get("FLOW_INGRESS_DB_ROLE", "flow_ingress")):
                await con.execute(grant)
    finally:
        await con.close()
    leader = Leadership(dsn, env.get("FLOW_HOLDER", os.uname().nodename))
    epoch = None
    while epoch is None and not stop.is_set():
        epoch = await leader.try_acquire()
        if epoch is None:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), 2.0)
    if epoch is None:
        return
    log.info("leader with epoch %s", epoch)
    state.role = "leader"
    evaluator = Evaluator()
    holidays = parse_holidays(env.get("FLOW_HOLIDAYS", ""))
    # A person run that waits loads only where the delegation key is
    # configured (addendum to ADR 0137).
    interpreter = Interpreter(
        evaluator, env=environment.values, validation=workflows.checks(environment)
    )
    pool = await engine_pool.create_pool(dsn, min_size=2, max_size=10)
    interpreter.loader = deployment_loader(Deployments(pool), interpreter)
    # Runs are pinned to the settings in force (ADR 0117).
    pin_runs(interpreter, pool)
    layer = PgExecutionLayer(pool, epoch, planner=interpreter)
    # Operator actions (kill switch, cancel, erase) give an audit row of the
    # platform in the stack; standalone this writes nothing.
    platform_audit.attach(layer)
    # SE-60/61, P-25, OP-73: anchor key and pseudonym key are mandatory.
    anchor_key = serialization.load_pem_private_key(_read(env["FLOW_GOVERNANCE_KEY"]), None)
    assert isinstance(anchor_key, Ed25519PrivateKey)  # noqa: S101
    pseudonyms = governance.Pseudonyms(_read(env["FLOW_PSEUDONYM_KEY"]))
    # Bundles are signed with a key of their own when one is set, else with
    # the anchor key under the prefix of the bundle format (ADR 0114).
    export_key = anchor_key
    if env.get("FLOW_EXPORT_KEY"):
        loaded = serialization.load_pem_private_key(_read(env["FLOW_EXPORT_KEY"]), None)
        assert isinstance(loaded, Ed25519PrivateKey)  # noqa: S101
        export_key = loaded
    await bundles.register_key(pool, export_key)
    protected = protected_hosts.from_env(env)
    connection_store = ConnectionStore(pool, protected=protected.current)

    async def in_force() -> dict[str, ConnectionBinding]:
        return (await connection_store.environment(environment)).connections

    registry = Registry(pool)
    await register_shipped(registry, env.get("FLOW_SHIPPED_PROVIDERS", ""))
    await capability_approval.warn_of_halting(pool, registry)
    actions = PgActions(pool)
    revocations = Revocations(Path(env["FLOW_REVOCATIONS"]) if "FLOW_REVOCATIONS" in env else None)
    access_log = governance.AccessLog(pool, pseudonyms)
    secrets = wiring.secret_store(env, pool)
    refs = secret_references(
        env,
        pool=pool,
        secrets=wiring.registry_source(env, secrets, connection_store.registry_link),
        connections=in_force,
        registry=registry,
        revocations=revocations,
        access_log=access_log,
        layer=layer,
    )
    vault = wiring.subject_vault(env, pool, secrets)
    delegations = wiring.run_delegations(env, pool)
    if delegations is not None:
        # A new grant releases the person's runs a restore halted (Ä-22, ADR 0160).
        delegations.on_granted = layer.release_after_restore
    auth = wiring.step_auth(env, vault)
    auth.delegations = wiring.delegation_vault(delegations, auth, layer)
    # Only accounts of Flow's manifest get a token (PLT-15, ADR 0169).
    auth.declared = declared_accounts.from_env(env)
    # Tokens of test runs, in memory only; shared by commands and steps (ADR 0179).
    auth.trials = wiring.trial_custody(auth.exchange)
    accept_standin = env.get("FLOW_LLM_ACCEPT_STANDIN", "") == "1"
    llm = LlmControl(
        pool, environment.model_routes, accept_standin=accept_standin, environment=environment.name
    )
    # The routes are chained now and again at a claim after they changed.
    if await llm.chain_policy(actor="flow-control"):
        log.info("model routes changed: %s", environment.model_routes.preset)
    outbox = await wiring.notification_outbox(env, pool)
    # Quiet hours count the working time of the installation (ADR 0119).
    outbox.calendar = Calendar.default(env.get("FLOW_TIMEZONE", DEFAULT_ZONE), holidays)
    outbox.environment = environment.name
    # The preference of a person from the core (FL-25, ADR 0153).
    outbox.prefs = wiring.prefs_reader(env, wiring.notify_tokens(env, auth.exchange))
    # Halt of the whole platform (FL-40, ADR 0134); None outside a platform.
    halt = platform_halt.from_env(env)
    if halt is not None:
        found = halt.state()
        log.info("platform halt: watching, active=%s problem=%s", found.active, found.problem)
    protocol = WorkerProtocol(
        layer,
        interpreter,
        registry,
        actions,
        LeaseProofs(_read(env["FLOW_PROOF_KEY"])),
        auth,
        callback_base=env["FLOW_CALLBACK_BASE"],
        ingress=PgIngress(pool, _read(env["FLOW_ARTIFACT_KEY"])),
        access_log=access_log,
        connections=in_force,
        secret_refs=refs,
        connection_config=connection_store.config_of,
        vault=vault,
        subflows=Subflows(pool, layer, Deployments(pool), interpreter),
        state=StateStore(pool),
        batches=Batches(pool, layer, interpreter),
        llm=llm,
        notifications=outbox,
        notification_pools=wiring.notification_pools(env),
        halt=halt,
        run_holder=AccessStore(pool).run_holder,
    )

    async def account_locked(run_id: int, account: str) -> None:
        # The responsible persons of a locked account are told (FLO-28-A5).
        view = await layer.run(run_id)
        async with pool.acquire() as con, con.transaction():
            await outbox.account_locked(
                con,
                run_id=run_id,
                account=account,
                workflow=view.workflow,
                folder=view.folder,
                deployment_digest=view.deployment_digest,
            )

    protocol.account_locked = account_locked

    async def owner_reauth(run_id: int) -> None:
        # A run as the owner waits for a new delegation (ADR 0214).
        view = await layer.run(run_id)
        async with pool.acquire() as con, con.transaction():
            await outbox.owner_notice(
                con,
                kind="owner_reauth",
                owner=view.started_by,
                workflow=view.workflow,
                folder=view.folder,
                run_id=run_id,
            )

    protocol.owner_reauth = owner_reauth
    # Reading steps of test runs (ADR 0180): queued by commands, claimed by workers.
    trial_reads = TrialReads(
        auth,
        registry,
        audit=exchange_audit(pool),
        connection_config=connection_store.config_of,
        models=llm,
    )
    protocol.trial_reads = trial_reads
    if refs is not None:
        # A stored connection only while it is shared with the run (ADR 0158).
        rights = UseRights(pool)

        async def shared(connection: str, kind: str, subject: str) -> bool:
            return await rights.shared(connection, kind, subject, environment.name)

        protocol.connection_use = ConnectionUse(
            refs.secrets, connection_store.registry_link, shared
        )
        # The same rule where the credentials are released: references of
        # steps and leases and polls of triggers (ADR 0158).
        refs.use = protocol.connection_use
        refs.subscriber = subscription_identity(pool, interpreter)
    if protocol.ingress is not None:
        # Events of workflows go through the event path of Flow (ADR 0119).
        await workflow_events.install(registry)
        protocol.events = workflow_events.WorkflowEvents(pool, protocol.ingress)
    # Answers to webhook callers (ADR 0121); computed ones only when switched on.
    protocol.answers = webhook_answers.WebhookAnswers(
        pool, layer, computed=webhook_answers.computed_enabled(env)
    )
    # artifact.put and artifact.get, bound to the run (ADR 0125).
    protocol.artifacts = run_artifacts.RunArtifacts(pool, layer)
    cert, key = Path(env["FLOW_CONTROL_CERT"]), Path(env["FLOW_CONTROL_KEY"])
    config = uvicorn.Config(
        protocol.secured_app(revocations),
        host=env.get("FLOW_LISTEN_HOST", "0.0.0.0"),  # noqa: S104 - container network only
        port=int(env.get("FLOW_LISTEN_PORT", "8443")),
        http=MTLSProtocol,
        lifespan="off",
        log_level="warning",
        ssl_certfile=str(cert),
        ssl_context_factory=lambda _c, _d: server_context(cert, key, Path(env["FLOW_WORKER_CA"])),
        timeout_keep_alive=KEEP_ALIVE_SECONDS,
    )
    server = ProcessServer(config)
    idempotency = Idempotency(pool)
    servers = [server]
    deployments = Deployments(pool)
    # Links of add-ons (ADR 0115): one registry for commands, files and claims.
    secrets_file = env.get(event_secrets.FILE_VARIABLE, "")
    link_registry = links.Links(
        pool,
        registry,
        secrets,
        links.endpoints_from(env.get("FLOW_LINK_BRIDGES", "")),
        strict=security_profile.profile_of(env) == security_profile.KRITIS,
        install=link_install.policy_from(env),
        provisioned=event_secrets.SecretsFile(Path(secrets_file)) if secrets_file else dict,
    )
    await link_registry.adopt_endpoints()
    protocol.link_refusal = link_registry.refusal
    if auth.service_targets is not None:
        # Service accounts the catalog admits for a service-only entry (ADR 0239).
        link_registry.admits = auth.service_targets.admits
    # REST actions of catalog links (ADR 0227): the class of the run into the
    # body and the address of the entry from the platform catalog.
    protocol.link_handover = link_registry.handover
    addresses_from = platform_catalog.from_env(env)
    trial_reads.link_handover = link_registry.handover
    if addresses_from is not None:
        protocol.link_address = platform_catalog.LinkAddresses(addresses_from)
        trial_reads.link_address = protocol.link_address
    # A read of a test run is refused like a run step of the link (ADR 0115).
    trial_reads.link_refusal = link_registry.refusal
    log.info("loaded %s active deployments", await load_active(deployments, interpreter))
    grant_page = wiring.delegation_page(
        env, delegations, auth.delegations.renewer if auth.delegations else None
    )
    if grant_page is not None:
        # The grant page and its callback (FL-15, ADR 0139): TLS like every
        # listener; the ingress routes only its two paths here, because the
        # callback receives the offline token and only the holder of the
        # delegation key may see it (ISB-P13).
        servers.append(
            ProcessServer(
                uvicorn.Config(
                    grant_page.app(),
                    host=env.get("FLOW_LISTEN_HOST", "0.0.0.0"),  # noqa: S104 - see compose
                    port=int(env[wiring.DELEGATION_PORT_ENV]),
                    lifespan="off",
                    log_level="warning",
                    ssl_certfile=str(cert),
                    ssl_keyfile=str(key),
                    timeout_keep_alive=KEEP_ALIVE_SECONDS,
                )
            )
        )
    if "FLOW_COMMAND_PORT" in env:
        commands = LocalControl(
            pool,
            layer,
            interpreter,
            Catalog(pool),
            registry,
            deployments,
            environment,
            holidays,
            codetermination=codetermination_from(env),
            secrets=secrets,
            vault=vault,
            delegations=delegations,
            delegation_renewer=auth.delegations.renewer if auth.delegations else None,
            me_periods=me_settings.periods_from(env),
            timezone=env.get("FLOW_TIMEZONE", DEFAULT_ZONE),
            pseudonyms=pseudonyms,
            evidence_retention=evidence_lifecycle.retention_from(env),
            llm_accept_standin=accept_standin,
            security_profile=security_profile.profile_of(env),
            export_key=export_key,
            outbox=outbox,
            protected=protected,
            halt=halt,
            trials=auth.trials,
            trial_reads=trial_reads,
        )
        commands.links = link_registry
        servers.append(
            ProcessServer(
                uvicorn.Config(
                    command_app(commands, revocations, refs),
                    host=env.get("FLOW_LISTEN_HOST", "0.0.0.0"),  # noqa: S104 - see compose
                    port=int(env["FLOW_COMMAND_PORT"]),
                    http=MTLSProtocol,
                    lifespan="off",
                    log_level="warning",
                    ssl_certfile=str(cert),
                    ssl_context_factory=lambda _c, _d: server_context(
                        cert, key, Path(env["FLOW_SERVICE_CA"])
                    ),
                    timeout_keep_alive=KEEP_ALIVE_SECONDS,
                )
            )
        )
    loops = ControlLoops(
        layer,
        registry,
        actions,
        Consumer(
            pool,
            layer,
            admit=trigger_filter(interpreter),
            signal=trigger_signal(interpreter),
            identify=interpreter.subscription_identity,
            owner_ready=functools.partial(owner_ready, pool, delegations, outbox),
        ),
        idempotency,
        exporter=governance.Exporter(pool, Path(env["FLOW_SIEM_EXPORT"]), pseudonyms),
        siem=siem_exporter(env, pool, pseudonyms),
        anchorer=governance.Anchorer(pool, anchor_key),
        outbox=federation.outbox_from(env, pool, anchor_key, pseudonyms),
        access_log=protocol.access_log,
        restore=blocklog.Restore(
            pool,
            layer,
            AccessStore(pool),
            blocklog.BlockLog(Path(env["FLOW_BLOCK_LOG"])),
            collector=bool(env.get(ENV_ENDPOINT, "").strip()),
        ),
        releases=Releases(
            pool,
            AccessStore(pool),
            holidays,
            escalation_days(env.get("FLOW_RELEASE_ESCALATION_DAYS")),
        ),
        evidence=(pseudonyms, evidence_lifecycle.retention_from(env)),
        run_purge=retention.RunPurge(pool, layer, retention.retention_from(env)),
        vault=vault,
        subflows=protocol.subflows,
        batches=protocol.batches,
        failures=FailureHandlers(
            pool,
            layer,
            deployments,
            interpreter,
            default=default_handler(env.get("FLOW_FAILURE_HANDLER")),
            public_url=env.get("FLOW_PUBLIC_URL", ""),
            **failure_bound(env),
        ),
        watchdog=Watchdog.from_env(env, pool, layer),
        approvals=Approvals(
            pool,
            layer,
            environment.name,
            Calendar.default(env.get("FLOW_TIMEZONE", DEFAULT_ZONE), holidays),
            notifications=outbox,
        ),
        notifications=outbox,
        answers=protocol.answers,
        halt=halt,
    )
    loops.directory, loops.directory_reader, loops.sync_every_s = wiring.directory_parts(env, pool)
    loops.directory_report = DirectoryReport.from_env(env)
    if delegations is not None:
        loops.restore_release = functools.partial(stack_restore.release_granted, pool, layer)
    if erasure_journal.active():
        loops.erasure_parked = functools.partial(erasure_journal.flush_parked, pool)
    if loops.directory is not None:
        loops.directory.on_person = address_keeper(outbox)
        if delegations is not None:
            # A lock ends the person's delegation and halts their runs (FL-17).
            revocation = Revocation(
                delegations,
                layer.revoke_identity,
                auth.delegations.renewer if auth.delegations else None,
            )
            loops.directory.on_lock = revocation.person_inactive
    loops.files = files_part(
        env, pool, deployments, registry, connection_store, environment, link_registry
    )
    if loops.files is not None and loops.files.catalog is not None:
        loops.files_every_s = min(loops.files_every_s, CATALOG_EVERY_S)
        # Who releases a link follows the four-eyes setting of the platform (ADR 0141).
        link_registry.four_eyes = loops.files.catalog.four_eyes
    # Who reviews the own version follows it too (ADR 0151); under kritis
    # always on, without a platform catalog the default off.
    catalog = loops.files.catalog if loops.files is not None else None
    loops.four_eyes = four_eyes_setting.Setting(
        kritis=security_profile.profile_of(env) == security_profile.KRITIS,
        catalog=catalog.four_eyes if catalog is not None else None,
        release_at_install=link_registry.install.enabled,
        readable=(lambda: catalog.status.ok) if catalog is not None else None,
        look=catalog.reader.refresh if catalog is not None else None,
    )
    # A release of debug by one person follows it at every moment (ADR 0241).
    debug = loops.trace_debug = TraceDebug(pool, loops.four_eyes.against_one)
    # Run approvals follow it too (ADR 0205): who is asked, who counts.
    if loops.approvals is not None:
        loops.approvals.four_eyes = loops.four_eyes.on
    if "FLOW_COMMAND_PORT" in env:
        commands.releases.four_eyes = loops.four_eyes
        commands.trace_debug = debug
    if loops.directory is not None and loops.directory.source == "scim":
        # Internal SCIM endpoint (SE-26, T-63): TLS, bearer keys from a file.
        servers.append(
            ProcessServer(
                uvicorn.Config(
                    scim_app(loops.directory, ScimKeys(Path(env["FLOW_SCIM_KEYS"]))),
                    host=env.get("FLOW_LISTEN_HOST", "0.0.0.0"),  # noqa: S104 - see compose
                    port=int(env.get("FLOW_SCIM_PORT", "8446")),
                    lifespan="off",
                    log_level="warning",
                    ssl_certfile=str(cert),
                    ssl_keyfile=str(key),
                    timeout_keep_alive=KEEP_ALIVE_SECONDS,
                )
            )
        )
    assert loops.restore is not None  # noqa: S101
    if await loops.restore.start():
        log.warning("on hold after a restore; release with flow-restore release")
    serving = [asyncio.create_task(s.serve()) for s in servers]
    # OP-27: installation metrics from the database, served with the process
    # metrics at /metrics (ADR 0081).
    telemetry = Telemetry.from_env(env, "flow-control")
    ControlMetrics(pool, telemetry.registry, layer, loops.restore.log)
    if "FLOW_COMMAND_PORT" in env:
        # Starts refused by a quota, by code (ADR 0117).
        commands.quotas.on_refusal = quota_refusals(telemetry.registry)
    if loops.watchdog is not None:
        WatchdogMetrics(telemetry.registry, loops.watchdog)
    serving.append(asyncio.create_task(telemetry.run(stop)))
    rated: Sender | None = None
    traces = trace_runs(
        telemetry,
        AccessStore(pool),
        environment.name,
        layer,
        protocol,
        debug=debug,
        link_ceiling=link_registry.ceiling,
    )
    if traces is not None:
        serving.append(asyncio.create_task(traces.run(stop)))
        ratings = rate_runs(env, pool, layer, traces.modes)
        rated = ratings.sender
        if rated is not None:
            serving.append(asyncio.create_task(rated.run(stop)))
        if "FLOW_COMMAND_PORT" in env:
            commands.traced = traces.modes
            commands.ratings = ratings
    deletions = await delete_traces(env, pool)
    if deletions is not None:
        serving.append(asyncio.create_task(deletions.run(stop)))
    if audit_ingest is not None:
        # The one delivery loop of the audit outbox: in order, a row is
        # deleted only after the audit of the platform acknowledged it.
        serving.append(asyncio.create_task(platform_audit.delivery(pool, audit_ingest).run(stop)))
    if "FLOW_EGRESS_TARGETS" in env:
        serving.append(
            asyncio.create_task(
                publish_egress_loop(connection_store, Path(env["FLOW_EGRESS_TARGETS"]), stop)
            )
        )
    try:
        await loops.run(stop)
    finally:
        stop.set()  # also ends the egress publisher when the leadership is lost
        for s in servers:
            s.should_exit = True
        await asyncio.gather(*serving)
        if loops.siem is not None:
            await loops.siem.close()
        if outbox.prefs is not None:
            await outbox.prefs.aclose()
        await pool.close()
        await leader.release()
        evaluator.close()
        if rated is not None:
            # Last: a receiver that hangs holds up nobody who leads next.
            await rated.close()


def address_keeper(outbox: Notifications) -> Callable[[Person], Awaitable[None]]:
    """The directory tells the outbox the address it reports for a person;
    a change that says nothing about the address leaves it (ADR 0113)."""

    async def keep(person: Person) -> None:
        if person.mail is not None:
            await outbox.set_address(person.person_id, person.mail)

    return keep


def subscription_identity(
    pool: asyncpg.Pool, interpreter: Interpreter
) -> Callable[[str], Awaitable[tuple[str | None, str | None]]]:
    """``(identity_kind, subject)`` of the runs a subscription starts: the
    declared service account of its workflow (FL-14); none when the
    subscription or its deployment is gone or names no account."""

    async def identity(subscription: str) -> tuple[str | None, str | None]:
        digest = await pool.fetchval(
            "SELECT deployment_digest FROM flow_providers.subscriptions WHERE id = $1",
            subscription,
        )
        if digest is None:
            return None, None
        try:
            found = await interpreter.subscription_identity(subscription, str(digest))
        except RunIdentityError:
            return None, None
        return found.identity_kind, found.subject

    return identity


def trigger_filter(interpreter: Interpreter) -> Admit:
    """The filter ``when`` of the trigger behind a subscription (``<workflow>.<trigger
    id>``, set at deployment) for the consumer: an event it does not admit
    starts no run. A deployment that cannot be loaded admits nothing."""

    async def admit(subscription: str, digest: str, envelope: Any) -> bool:
        _, _, trigger_id = subscription.partition(".")
        try:
            workflow = await interpreter.workflow(digest)
        except KeyError:
            log.warning("deployment %s of subscription %s not loadable", digest, subscription)
            return False
        return interpreter.admits(workflow, trigger_id, envelope, dt.datetime.now(dt.UTC))

    return admit


def trigger_signal(interpreter: Interpreter) -> Signal:
    """The signal of a signalling trigger behind a subscription (FA-35,
    ADR 0095); None for a trigger that starts runs."""

    async def signal(
        subscription: str, digest: str, envelope: Any
    ) -> tuple[str, str | None] | tuple[str, str | None, bool] | None:
        _, _, trigger_id = subscription.partition(".")
        try:
            workflow = await interpreter.workflow(digest)
        except KeyError:
            return None  # the filter admitted nothing for it already
        route = interpreter.signal_of(workflow, trigger_id, envelope, dt.datetime.now(dt.UTC))
        if route is not None and interpreter.signal_or_start(workflow, trigger_id):
            return (*route, True)  # no waiting run: the event starts one (ADR 0116)
        return route

    return signal


def siem_exporter(
    env: dict[str, str], pool: asyncpg.Pool, pseudonyms: governance.Pseudonyms
) -> SiemExporter | None:
    """The sinks of ``FLOW_SIEM_TARGET``; none without it (ADR 0082)."""
    sinks = sinks_from_env(env)
    return SiemExporter(pool, sinks, pseudonyms) if sinks else None


COMMANDS = ("reconcile-directory",)


def command(argv: list[str], env: dict[str, str]) -> int | None:
    """A one-off command of flow-control in the environment of the service, or
    None to serve. ``reconcile-directory`` reconciles the directory once
    (:mod:`reconcile_now`, used by the smoke test of the standalone delivery)."""
    if not argv:
        return None
    if argv != ["reconcile-directory"]:
        raise SystemExit(f"flow-control: unknown command; known: {', '.join(COMMANDS)}")
    return reconcile_now.main(env)


def main() -> None:  # pragma: no cover - process entry point
    logging.basicConfig(level=logging.INFO, format='{"level":"%(levelname)s","msg":"%(message)s"}')
    secret_files.start("flow-control")
    security_profile.enforce(os.environ)
    tls = suite_pki.from_env(os.environ)
    if tls is not None:
        # verify-full towards the database with the CA of the suite PKI (ADR 0128).
        tls.require("ca.crt")
    code = command(sys.argv[1:], dict(os.environ))
    if code is not None:
        raise SystemExit(code)
    asyncio.run(serve(dict(os.environ)))
