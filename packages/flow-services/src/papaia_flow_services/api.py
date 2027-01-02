"""REST API of Flow for M1 (FA-19, FA-12, FA-14; ADR 0039).

Resources under ``/api/v1``: ``workflows``, ``runs``, ``providers``,
``subscriptions``, ``events``. The table :data:`OPERATIONS` is the single
source of the routes and of the OpenAPI description, so the description
contains every route by construction (``GET /api/v1/openapi.json``).

* Every request except the description carries a bearer token of the
  identity provider (:mod:`papaia_flow_services.oidc`). M1 checks the
  ``flow-*`` realm roles per operation; folders and four-eyes rules are M2.
* Every writing operation needs an ``Idempotency-Key``. The first request
  with a key has the effect and its answer is stored for 24 h; a repetition
  with the same method, path and body gets the stored answer and the header
  ``Idempotency-Replayed: true``; the same key with another request is
  rejected (``FLOW-API-IDEMPOTENCY-KEY-REUSED``). Failed requests leave no
  key behind.
* Errors are problem details with a code from the catalogue (FA-30) in the
  language of ``Accept-Language``.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import enum
import functools
import hashlib
import json
import logging
import re
import secrets
import uuid
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from papaia_flow_access.codes import code
from papaia_flow_access.matrix import Action, capable
from papaia_flow_access.model import (
    CHECK_FOLDER,
    ENVIRONMENTS,
    FolderError,
    FolderRole,
    RealmRole,
    SubjectKind,
    Target,
    definition_folder,
    in_check_folder,
    within,
)
from papaia_flow_access.model import Principal as AccessPrincipal
from papaia_flow_access.simulate import what_may
from papaia_flow_contract import tracing
from papaia_flow_contract.admin import Catalog, NotFoundError
from papaia_flow_contract.answer import SafeApp
from papaia_flow_contract_core.key_set import KeysUnavailableError
from papaia_flow_definition import conversation, templates
from papaia_flow_definition import settings as setting_rules
from papaia_flow_definition.compare import step_changes
from papaia_flow_definition.compliance import Codetermination
from papaia_flow_definition.errors import DefinitionError
from papaia_flow_definition.schema import DATA_CLASSES, ID_PATTERN, NOTE_MAX_LENGTH
from papaia_flow_definition.strict_yaml import load
from papaia_flow_definition.validator import PERSON_WEBHOOK, ValidatorSettings, validate_text
from papaia_flow_engine import switches
from papaia_flow_engine.interface import (
    InvalidTransitionError,
    ReviewDecision,
    RunNotFoundError,
    RunStart,
    RunSummary,
)
from papaia_flow_engine.pg import PgExecutionLayer
from papaia_flow_engine.run_identity import RunIdentityError, is_service_account
from papaia_flow_interpreter.planner import Interpreter
from papaia_flow_release.approval import CONFIRM, REVIEWER, Decision, refusal, self_review
from papaia_flow_release.environment import Environment
from papaia_flow_release.evaluation import evaluation_key
from papaia_flow_release.rules import ENTRY_SLOT, RulesError, entry_of
from papaia_flow_release.rules import parse as approval_rule_parse
from papaia_flow_release.rules import rows as approval_rule_rows
from papaia_flow_release.versioning import VersionError
from papaia_flow_services import (
    admin_api,
    answer_sources,
    approval_rules,
    assignee_check,
    audit_view,
    authoring,
    bundle_api,
    channels,
    connected_services,
    directory,
    drafts,
    figures,
    find,
    folders_api,
    forms,
    four_eyes,
    governance,
    inventory_api,
    library,
    library_api,
    links_api,
    me_delegations,
    me_settings,
    names,
    person_settings,
    platform_audit,
    platform_halt,
    records,
    recovery,
    redaction,
    references_api,
    relay_routes,
    responsibility_api,
    review_view,
    run_ratings,
    run_view,
    start_api,
    state_store,
    subject_rights,
    submission_preview,
    trace_debug,
    trace_modes,
    trace_notice,
    trial,
    workflow_events,
    workflow_requests,
    workflow_settings,
    workflows,
)
from papaia_flow_services import evidence as evidence_lifecycle
from papaia_flow_services import limits as api_limits
from papaia_flow_services.access_store import AccessStore, AccessStoreError
from papaia_flow_services.api_store import Deployments, Idempotency, Stored, load_deployment
from papaia_flow_services.approvals import (
    COMMENT_MAX,
    ApprovalError,
    Approvals,
    assigned_as,
    comment_of,
    escalated_for,
    named_exactly,
)
from papaia_flow_services.batches import Batches, is_chunk_run
from papaia_flow_services.bundles import Origins
from papaia_flow_services.check_identity import CHECK_GROUP
from papaia_flow_services.commands import ControlPort, start_args
from papaia_flow_services.connections import (
    ConnectionChangeError,
    ConnectionSpec,
    ConnectionStore,
    UseRights,
)
from papaia_flow_services.dead_letters import DeadLettersApi
from papaia_flow_services.decision_clients import DEFAULT as DECISION_CLIENTS
from papaia_flow_services.declared_accounts import DeclaredAccounts
from papaia_flow_services.directory import standing
from papaia_flow_services.emergency import (
    SUPPORT_DEFAULT_CLASS,
    Emergency,
    EmergencyError,
    class_allowed,
)
from papaia_flow_services.guard import (
    Guard,
    error_shape,
    payload_view,
    run_target,
    shape,
    workflow_target,
)
from papaia_flow_services.health import Probe, ProcessState, health_routes
from papaia_flow_services.llm_control import LlmControl
from papaia_flow_services.notifications_api import NotificationApi
from papaia_flow_services.oidc import (
    OidcVerifier,
    Principal,
    TokenError,
    keys_unavailable,
)
from papaia_flow_services.problems import ApiError, language, problem
from papaia_flow_services.recertification import RecertError, Recertification
from papaia_flow_services.releases import (
    REASON_MAX,
    Prepared,
    ReleaseError,
    Releases,
    access_folder,
    authors_of,
    prepare,
    review_needs,
)
from papaia_flow_services.responsibility import Ceilings
from papaia_flow_services.service_accounts import (
    SLOT as SERVICE_ACCOUNT_SLOT,
)
from papaia_flow_services.service_accounts import (
    ServiceAccountError,
    ServiceAccountRights,
    declared_account,
    selectable,
)
from papaia_flow_services.tasks import FORMAT as TASK_FORMAT
from papaia_flow_services.tasks import (
    TaskItem,
    approval_item,
    open_slots,
    ordered,
    release_item,
    run_item,
    studio_app_of,
)
from papaia_flow_services.tasks import summary as task_summary
from papaia_flow_services.versions import Versions, note_and_label, run_key

log = logging.getLogger(__name__)
PREFIX = "/api/v1"
VERSION = "0.3.0"
BODY_MAX_BYTES = 1024 * 1024 + 64 * 1024
LIST_DEFAULT = 50
RETRYABLE_STATES = ("failed", "cancelled", "timed_out")
TASK_SCAN = 200  # runs per state looked at for the task list
TASK_COUNT_MAX_AGE_S = 20  # FL-23: 20 s cache + 30 s polling stay within 60 s

# Realm roles that see the tools of the MCP surfaces; the decision itself is
# the access model (papaia_flow_access, ADR 0042).
AUTHORS = frozenset({"flow-author", "flow-deployer", "flow-admin"})
DEPLOYERS = frozenset({"flow-deployer", "flow-admin"})
RUNNERS = frozenset({"flow-user", "flow-operator", "flow-admin"})
OPERATORS = frozenset({"flow-operator", "flow-admin"})
ADMINS = frozenset({"flow-admin"})


@dataclass(frozen=True)
class Op:
    method: str
    path: str
    name: str
    resource: str
    summary: str
    action: Action | None = None
    writes: bool = False
    query: tuple[str, ...] = ()
    body: dict[str, Any] | None = None
    status: int = 200
    # Body fields that never enter the idempotency fingerprint (SE-22).
    secret: tuple[str, ...] = ()
    # The answer carries run payloads and is not kept by caches (ADR 0087).
    no_store: bool = False
    # Seconds a private cache may keep the answer (FL-23: the task count).
    max_age: int = 0


def _obj(required: list[str], **props: Any) -> dict[str, Any]:
    return {"type": "object", "required": required, "properties": props}


def _comment(body: Mapping[str, Any]) -> str | None:
    """The comment of a decision, checked as flow-control checks it again:
    trimmed text of at most COMMENT_MAX characters without control
    characters other than line break and tab, or None. Optional for every
    outcome (FLO-09-A1; Studio apps send none, FL-24)."""
    try:
        return comment_of(body.get("comment"))
    except ApprovalError as exc:
        raise ApiError(exc.code, exc.detail) from exc


_TEXT = {"type": "string"}
# The comment of a decision (FLO-09-A1): optional for every outcome.
_COMMENT = {
    "type": "string",
    "maxLength": COMMENT_MAX,
    "description": "why; optional",
}
DECISION_FIELDS = frozenset({"outcome", "parameter_hash", "form", "comment", "on_behalf_of"})
APPROVAL_SCOPE = "flow:approval.decide"  # SE-48 (b)
# The only operations a token with APPROVAL_SCOPE may call: the console asks
# for the scope for one decision (ADR 0147), so the token decides and does
# nothing else; every other operation refuses it before any store is asked.
DECISION_OPS = frozenset({"decide_approval", "decide_task", "submit_task_form"})
# The relay route of each decision (FL-22): its callers decide besides the
# decision clients of the bundle; /approvals/{task}/decision is no relay route.
DECISION_RELAY_ROUTES = {
    "decide_task": ("POST", "/tasks/{task}/decision"),
    "submit_task_form": ("POST", "/tasks/{task}/form"),
}
LOOKUP_NAME = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_RUN_ID = re.compile(r"[0-9]{1,18}")  # fits bigint
BUNDLE_KIND = "FlowBundle"  # export of a deployment for a promotion (AR-37)
_DEF = _obj(["definition"], definition={"type": "string", "description": "YAML definition"})
# One line said about a new version, and a movable name for it (ADR 0114).
_NOTE = {"type": "string", "maxLength": 200, "description": "one line about the change"}
_LABEL = {"type": "string", "pattern": "^[a-z][a-z0-9_-]{0,31}$"}

# Operations a deputy may perform for the delegator with ``on_behalf_of`` (SE-28).
DELEGABLE_OPS = frozenset({"decide_release", "decide_approval"})

OPERATIONS: tuple[Op, ...] = (
    Op(
        "GET",
        "/me/tasks",
        "my_tasks",
        "tasks",
        "What waits for the caller, as shared task items (decide in Flow)",
    ),
    Op(
        "GET",
        "/me/tasks/summary",
        "my_tasks_summary",
        "tasks",
        "Open and overdue tasks of the caller and a revision of the list (FL-23)",
        max_age=TASK_COUNT_MAX_AGE_S,
    ),
    # Built-in forms (FL-09): form triggers the caller may fill in.
    Op(
        "GET",
        "/forms",
        "list_forms",
        "workflows",
        "Forms of active workflows the caller may fill in, with their fields",
        action=Action.START_WORKFLOW,
    ),
    Op(
        "POST",
        "/forms/{name}/submissions",
        "submit_form",
        "runs",
        "Fill in the form of a workflow: the fields are checked (422 per field), then a"
        " run starts with the caller as the person who started it",
        action=Action.START_WORKFLOW,
        writes=True,
        body={**_obj(["input"], input={"type": "object"}), "additionalProperties": False},
        status=201,
    ),
    # Notifications to persons (ADR 0113).
    Op(
        "GET",
        "/me/notifications",
        "my_notifications",
        "tasks",
        "The caller's own notifications, newest first",
        query=("unread", "limit", "tasks", "before"),
        no_store=True,
    ),
    Op(
        "GET",
        "/me/notifications/summary",
        "my_notifications_summary",
        "tasks",
        "How many own notifications are unread, without those of tasks",
        no_store=True,
    ),
    Op(
        "GET",
        "/me/notifications/{notification}",
        "my_notification",
        "tasks",
        "One of the caller's own notifications",
        no_store=True,
    ),
    Op(
        "POST",
        "/me/notifications/{notification}/read",
        "read_notification",
        "tasks",
        "Mark an own notification as read",
        writes=True,
        body=_obj([]),
    ),
    Op(
        "GET",
        "/me/notification-preferences",
        "get_notification_preferences",
        "tasks",
        "Channels, mute for information and language of the caller's notifications",
    ),
    Op(
        "PUT",
        "/me/notification-preferences",
        "set_notification_preferences",
        "tasks",
        "Replace the caller's preferences; calls for action are never muted",
        body=_obj(
            [],
            channels={"type": "array", "items": _TEXT},
            mute_info={"type": "boolean"},
            locale={"enum": ["de", "en"]},
        ),
    ),
    Op(
        "GET",
        "/notifications",
        "list_notification_deliveries",
        "tasks",
        "Deliveries of notifications by state (default failed), without their text",
        action=Action.RETRY_RUN,
        query=("state", "limit"),
    ),
    Op(
        "POST",
        "/notifications/{delivery}/redeliver",
        "redeliver_notification",
        "tasks",
        "Send a failed or held delivery again",
        action=Action.RETRY_RUN,
        writes=True,
        body=_obj([]),
    ),
    Op(
        "GET",
        "/approvals/{task}",
        "get_approval",
        "tasks",
        "An approval task of a run with the parameters to decide on (assignees only)",
        action=Action.VIEW_WORKFLOW,
    ),
    Op(
        "POST",
        "/approvals/{task}/decision",
        "decide_approval",
        "tasks",
        "Decide an approval task; needs the scope flow:approval.decide and the hash of the"
        " parameters shown (SE-48)",
        action=Action.VIEW_WORKFLOW,
        writes=True,
        body=_obj(
            ["outcome", "parameter_hash"],
            outcome=_TEXT,
            parameter_hash=_TEXT,
            form={"type": "object"},
            comment=_COMMENT,
            on_behalf_of={"type": "string", "description": "person you stand in for (SE-28)"},
        ),
    ),
    # The tasks of a person for the apps of other modules (FL-22, FL-24),
    # reached through flow-module-relay; the same checks as above.
    Op(
        "GET",
        "/tasks/{task}",
        "get_task",
        "tasks",
        "An approval or form task with what an app shows to decide or fill in (assignees only)",
        action=Action.VIEW_WORKFLOW,
    ),
    Op(
        "POST",
        "/tasks/{task}/decision",
        "decide_task",
        "tasks",
        "Decide an approval task from the app of a module that may decide (FL-16, FL-24),"
        " or with the scope flow:approval.decide",
        action=Action.VIEW_WORKFLOW,
        writes=True,
        body={
            **_obj(
                ["outcome", "parameter_hash"],
                outcome=_TEXT,
                parameter_hash=_TEXT,
                form={"type": "object"},
                comment=_COMMENT,
            ),
            "additionalProperties": False,
        },
    ),
    Op(
        "POST",
        "/tasks/{task}/form",
        "submit_task_form",
        "tasks",
        "Fill in the form of a form step from the app of a module that may decide (FL-24)",
        action=Action.VIEW_WORKFLOW,
        writes=True,
        body={
            **_obj(["form", "parameter_hash"], form={"type": "object"}, parameter_hash=_TEXT),
            "additionalProperties": False,
        },
    ),
    Op(
        "GET",
        "/calendars",
        "get_calendar",
        "tasks",
        "Operating calendar of a folder: its own and the one in effect (FA-37)",
        action=Action.VIEW_WORKFLOW,
        query=("folder",),
    ),
    Op(
        "GET",
        "/approval-rules",
        "get_approval_rules",
        "releases",
        "Approval rules of the installation: per level the choices and the mode in force"
        " (flow-admin, auditors; ADR 0218)",
        # flow-admin or an auditor; checked by the handler.
        action=None,
    ),
    Op(
        "POST",
        "/approval-rules",
        "set_approval_rules",
        "releases",
        "Put approval rules in force (flow-admin); an empty document returns to the default",
        # flow-admin; checked by the handler.
        action=None,
        writes=True,
        body=_obj(["document"], document={"type": "object"}),
    ),
    Op(
        "POST",
        "/calendars",
        "set_calendar",
        "tasks",
        "Set the operating calendar of a folder (time zone, working hours, holidays)",
        action=Action.MANAGE_BINDINGS,
        writes=True,
        body=_obj(["folder", "calendar"], folder=_TEXT, calendar={"type": "object"}),
    ),
    Op(
        "GET",
        "/exports/records-of-processing",
        "records_of_processing",
        "compliance",
        "Records of processing (Art. 30 GDPR) of the active releases, in Studio's columns",
    ),
    Op(
        "POST",
        "/data-subjects/requests",
        "create_subject_request",
        "compliance",
        "File a data-subject request: access (Art. 15), erasure of runs (Art. 17),"
        " restriction (Art. 18); data protection officer only (DS-09)",
        writes=True,
        body=_obj(
            ["kind", "reference"],
            kind={"enum": ["access", "erasure", "restriction", "lift_restriction"]},
            reference={"type": "string", "description": "case reference of the request"},
            person_id=_TEXT,
            identifiers={"type": "array", "items": _TEXT, "maxItems": 20},
            run_ids={"type": "array", "items": {"type": "integer"}, "maxItems": 500},
            state_entries={
                "type": "array",
                "items": _obj(["workflow", "key"], workflow=_TEXT, key=_TEXT),
                "maxItems": 100,
            },
            skip_active={
                "type": "boolean",
                "description": "erasure: leave out runs that have not ended and name them",
            },
        ),
        status=201,
    ),
    Op(
        "GET",
        "/data-subjects/requests",
        "list_subject_requests",
        "compliance",
        "Data-subject requests, newest first (data protection officer)",
    ),
    Op(
        "GET",
        "/data-subjects/requests/{request}/overview",
        "subject_request_overview",
        "compliance",
        "What Flow holds on the person of an access request, by count and run id, and what"
        " an erasure leaves; no payload",
        query=("before",),
        no_store=True,
    ),
    Op(
        "GET",
        "/data-subjects/requests/{request}/export",
        "export_subject_request",
        "compliance",
        "Everything Flow holds on the person of an access request (Art. 15); built on"
        " every call, never stored",
        query=("before", "limit"),
        no_store=True,
    ),
    Op(
        "GET",
        "/works-council/feed",
        "works_council_feed",
        "compliance",
        "Releases the works council is informed of or decides (ADR 0073)",
    ),
    Op(
        "GET",
        "/workflows",
        "list_workflows",
        "workflows",
        "Newest deployment of each workflow; with startable=true&channel=conversation the "
        "released workflows the caller may start from a conversation (FL-26), with "
        "startable=true&channel=studio those the caller may start from Studio (FL-22)",
        action=Action.VIEW_WORKFLOW,
        query=("startable", "channel"),
    ),
    Op(
        "GET",
        "/find/workflows",
        "find_workflows",
        "workflows",
        "Workflows that fit a purpose, in the find contract shared with Studio (KM-11)",
        action=Action.VIEW_WORKFLOW,
        query=("purpose", "limit"),
    ),
    Op(
        "GET",
        "/exposed/workflows",
        "exposed_workflows",
        "workflows",
        "Workflows with an mcp trigger the caller may start, with input schema, example "
        "phrases and deployment digest (FA-11)",
        action=Action.START_WORKFLOW,
    ),
    Op(
        "GET",
        "/workflows/{name}",
        "get_workflow",
        "workflows",
        "Active deployment and history",
        action=Action.VIEW_WORKFLOW,
    ),
    Op(
        "POST",
        "/workflows",
        "apply_workflow",
        "workflows",
        "Apply a definition as active deployment or store it as draft",
        action=Action.EDIT_DRAFT,
        writes=True,
        body=_obj(
            ["definition"],
            definition=_TEXT,
            state={"enum": ["active", "draft"], "default": "active"},
            change_note=_NOTE,
            label=_LABEL,
        ),
        status=201,
    ),
    Op(
        "POST",
        "/workflows/validate",
        "validate_workflow",
        "workflows",
        "Validate a definition (same codes and positions as the CLI)",
        action=Action.EDIT_DRAFT,
        body=_DEF,
    ),
    Op(
        "POST",
        "/workflows/plan",
        "plan_workflow",
        "workflows",
        "Lock file, capabilities and difference to the active deployment",
        action=Action.EDIT_DRAFT,
        body=_DEF,
    ),
    Op(
        "POST",
        "/workflows/assignees",
        "check_assignees",
        "workflows",
        "Who decides the approvals, compared with the roles, groups and persons of the"
        " installation (FLO-05, FLO-30)",
        action=Action.EDIT_DRAFT,
        body=_DEF,
    ),
    Op(
        "POST",
        "/workflows/diff",
        "diff_workflows",
        "workflows",
        "Difference of two definitions incl. capabilities and lock file",
        action=Action.EDIT_DRAFT,
        body=_obj(["old", "new"], old=_TEXT, new=_TEXT),
    ),
    Op(
        "GET",
        "/templates",
        "list_templates",
        "workflows",
        "Templates of the reference cases R1 to R8, A1 to A12 and X1 (FA-03, FA-29)",
        action=Action.EDIT_DRAFT,
    ),
    Op(
        "GET",
        "/templates/{template}",
        "get_template",
        "workflows",
        "Definition and regression file of one template (ADR 0093)",
        action=Action.EDIT_DRAFT,
    ),
    Op(
        "GET",
        "/runs",
        "list_runs",
        "runs",
        "Runs, newest first",
        action=Action.VIEW_RUN_METADATA,
        query=("workflow", "state", "before", "limit", *recovery.SEARCH),
    ),
    Op(
        "POST",
        "/runs/bulk",
        "bulk_runs",
        "runs",
        "Cancel or retry the runs a filter finds, up to a required ceiling (ADR 0116)",
        # Decided per run as for the single call; checked by the handler.
        action=None,
        writes=True,
        body=_obj(
            ["action", "filter", "max", "reason"],
            action={"enum": list(recovery.BULK_ACTIONS)},
            filter={
                "type": "object",
                "minProperties": 1,
                "properties": {name: _TEXT for name in recovery.BULK_FILTERS},
                "additionalProperties": False,
            },
            max={"type": "integer", "minimum": 1, "maximum": recovery.BULK_MAX},
            dry_run={"type": "boolean"},
            reason=_TEXT,
        ),
    ),
    Op(
        "POST",
        "/runs",
        "start_run",
        "runs",
        "Start a run of the active deployment; channel conversation starts it from a "
        "conversation with the assistant (FL-26)",
        action=Action.START_WORKFLOW,
        writes=True,
        body={
            **_obj(
                ["workflow"],
                workflow=_TEXT,
                input={"type": "object"},
                channel={"enum": [conversation.CHANNEL]},
                origin={
                    "enum": list(conversation.ORIGINS),
                    "description": "with channel conversation: where the conversation took"
                    " place; the reply goes back there (ADR 0193)",
                },
            ),
            "additionalProperties": False,
        },
        status=201,
    ),
    Op(
        "POST",
        "/webhooks/{name}",
        "start_webhook",
        "runs",
        "Start a run of an active workflow with the trigger webhook@1 as the person of the"
        " token (FLO-28-A4 a); a service account's token starts nothing",
        action=Action.START_WORKFLOW,
        writes=True,
        body={
            "type": "object",
            "properties": {"input": {"type": "object"}},
            "additionalProperties": False,
        },
        status=201,
    ),
    Op(
        "GET",
        "/workflows/{name}/input-schema",
        "workflow_input_schema",
        "workflows",
        "Input schema of an active workflow the caller may start; a start from another"
        " module is checked against it (FL-22, FL-24)",
        action=Action.START_WORKFLOW,
    ),
    Op(
        "POST",
        "/workflows/{name}/signals",
        "signal_workflow",
        "runs",
        "Wake the runs of the workflow that wait for this signal and correlation (FA-35)",
        action=Action.START_WORKFLOW,
        writes=True,
        body=_obj(
            ["signal", "correlation"],
            signal={"type": "string", "pattern": "^[A-Za-z0-9._-]{1,64}$"},
            correlation={"type": "string", "minLength": 1, "maxLength": 512},
            payload={"type": "object"},
            # Only this run of the caller, or the run that continues it (ADR 0238).
            run_id={"type": "integer", "minimum": 1, "maximum": 2**63 - 1},
        ),
    ),
    Op(
        "GET",
        "/runs/{run_id}",
        "get_run",
        "runs",
        "One run with its steps",
        action=Action.VIEW_RUN_METADATA,
    ),
    Op(
        "GET",
        "/runs/{run_id}/details",
        "get_run_details",
        "runs",
        "Technical details of a run (ids, attempts, timings, error codes, no payload);"
        " flow-admin only (FLO-08-A2)",
        action=Action.VIEW_RUN_METADATA,
    ),
    Op(
        "GET",
        "/runs/{run_id}/batch-errors",
        "list_batch_errors",
        "runs",
        "Error list of a batch step of a run, by row (FA-33)",
        action=Action.VIEW_RUN_METADATA,
        query=("step", "after", "limit"),
    ),
    Op(
        "POST",
        "/runs/{run_id}/cancel",
        "cancel_run",
        "runs",
        "Cancel a run",
        action=Action.CANCEL_RUN,
        writes=True,
        body=_obj(["reason"], reason=_TEXT),
    ),
    Op(
        "POST",
        "/runs/{run_id}/reauth",
        "reauth_run",
        "runs",
        "Continue a run in needs_reauth with the token of its person (SE-08)",
        action=Action.START_WORKFLOW,
        writes=True,
    ),
    Op(
        "POST",
        "/runs/{run_id}/hand-over",
        "hand_over_run",
        "runs",
        "Hand a 'caller' run in needs_reauth over to another person (SE-08, G4-14)",
        # The holder of the run, their deputy or flow-admin; checked by the handler.
        action=None,
        writes=True,
        body=_obj(["to", "reason"], to=_TEXT, reason=_TEXT),
    ),
    Op(
        "POST",
        "/runs/{run_id}/retry",
        "retry_run",
        "runs",
        "Start a new run with the input and deployment of a finished run,"
        " from the start or from its failed step (AR-30)",
        action=Action.RETRY_RUN,
        writes=True,
        body=_obj([], **{"from": {"enum": [recovery.FROM_START, recovery.FROM_FAILED_STEP]}}),
        status=201,
    ),
    Op(
        "POST",
        "/runs/{run_id}/review",
        "review_run",
        "runs",
        "Decide a run in needs_review (AR-48)",
        action=Action.RESOLVE_REVIEW,
        writes=True,
        body=_obj(
            ["decision", "reason"],
            decision={"enum": [d.value for d in ReviewDecision]},
            reason=_TEXT,
        ),
    ),
    Op(
        "POST",
        "/runs/{run_id}/continue",
        "continue_run",
        "runs",
        "Continue a run held after the retries of its step (FL-41)",
        # The right to start the run again (own run, or an operator for a service run).
        action=Action.RETRY_RUN,
        writes=True,
        body=_obj(["reason"], reason=_TEXT),
    ),
    Op(
        "GET",
        "/runs/{run_id}/logs",
        "run_logs",
        "runs",
        "State journal and operator audit",
        action=Action.VIEW_RUN_METADATA,
    ),
    Op(
        "GET",
        "/lookups",
        "list_lookups",
        "lookups",
        "Lookup tables of a folder and their versions (read only for runs)",
        action=Action.VIEW_WORKFLOW,
        query=("folder",),
    ),
    Op(
        "POST",
        "/lookups",
        "propose_lookup",
        "lookups",
        "Propose a new version of a lookup table; it takes effect once approved",
        action=Action.EDIT_DRAFT,
        writes=True,
        body=_obj(
            ["folder", "name", "value"],
            folder=_TEXT,
            name={"type": "string", "pattern": "^[a-z][a-z0-9_]{0,63}$"},
            value={"description": "JSON value, at most 64 KiB"},
        ),
        status=201,
    ),
    Op(
        "POST",
        "/lookups/{name}/versions/{version}/decision",
        "decide_lookup",
        "lookups",
        "Approve or reject a proposed version of a lookup table (never the proposer)",
        action=Action.APPROVE_RELEASE,
        writes=True,
        body=_obj(
            ["folder", "decision", "reason"],
            folder=_TEXT,
            decision={"enum": ["approve", "reject"]},
            reason=_TEXT,
        ),
    ),
    Op("GET", "/connections", "list_connections", "connections", "Connections and versions"),
    Op(
        "POST",
        "/connections",
        "create_connection",
        "connections",
        "Propose a connection or a new version of it (hosts, scope, effect class)",
        action=Action.CREATE_CONNECTION,
        writes=True,
        body=_obj(
            ["name", "contract", "provider", "effect", "data_class"],
            name=_TEXT,
            contract=_TEXT,
            provider=_TEXT,
            effect={"enum": ["read", "write", "send"]},
            hosts={"type": "array", "items": _TEXT},
            scope={"type": "array", "items": _TEXT},
            data_class=_TEXT,
            folder=_TEXT,
            config={"type": "object"},
        ),
        status=201,
    ),
    Op(
        "GET",
        "/connections/{name}",
        "get_connection",
        "connections",
        "Versions, decisions and rights of use of a connection",
    ),
    Op(
        "POST",
        "/connections/{name}/versions/{version}/decision",
        "decide_connection",
        "connections",
        "Approve or reject one slot of a connection version (admin or data owner)",
        writes=True,
        body=_obj(
            ["slot", "decision", "reason"],
            slot={"enum": ["admin", "data_owner"]},
            decision={"enum": ["approve", "reject"]},
            reason=_TEXT,
        ),
    ),
    Op(
        "GET",
        "/connections/{name}/usage",
        "use_connection",
        "connections",
        "What a draft may declare of a connection (needs a right of use)",
        action=Action.USE_CONNECTION,
    ),
    Op(
        "POST",
        "/connections/{name}/use-rights",
        "grant_use_right",
        "connections",
        "Grant a right of use of a connection",
        action=Action.CREATE_CONNECTION,
        writes=True,
        body=_obj(
            ["kind", "subject"],
            kind={"enum": ["group", "person", "service"]},
            subject=_TEXT,
            environment=_TEXT,
        ),
        status=201,
    ),
    Op(
        "POST",
        "/use-rights/{right_id}/revoke",
        "revoke_use_right",
        "connections",
        "Revoke a right of use",
        action=Action.CREATE_CONNECTION,
        writes=True,
    ),
    Op(
        "GET",
        "/connections/{name}/secrets",
        "list_secrets",
        "connections",
        "Names and versions of the secrets of a connection, never values",
        action=Action.CREATE_CONNECTION,
    ),
    Op(
        "POST",
        "/connections/{name}/secrets",
        "set_secret",
        "connections",
        "Set a secret of a connection (write-only)",
        action=Action.CREATE_CONNECTION,
        writes=True,
        body=_obj(["name", "value"], name=_TEXT, value={"type": "string", "writeOnly": True}),
        secret=("value",),
    ),
    Op(
        "POST",
        "/connections/{name}/secrets/{secret}/delete",
        "delete_secret",
        "connections",
        "Delete a secret of a connection",
        action=Action.CREATE_CONNECTION,
        writes=True,
    ),
    Op("GET", "/providers", "list_providers", "providers", "Registered providers"),
    Op(
        "POST",
        "/providers",
        "register_provider",
        "providers",
        "Register or update a provider from its manifest",
        action=Action.REGISTER_PROVIDER,
        writes=True,
        body=_obj(
            ["manifest"],
            manifest={"type": "object"},
            endpoint=_TEXT,
            trust={"enum": ["platform", "operator", "partner", "external"]},
            signing_keys={"type": "array", "items": _TEXT},
            publisher=_obj(["image", "keys"], image=_TEXT, keys={"type": "array", "items": _TEXT}),
            image_digest=_TEXT,
        ),
        status=201,
    ),
    Op("GET", "/providers/{name}", "get_provider", "providers", "One provider with its manifest"),
    Op(
        "POST",
        "/providers/{name}/maintenance",
        "maintain_provider",
        "providers",
        "A new image of an accepted provider, signed by its registered publisher (SE-96 a)",
        action=Action.REGISTER_PROVIDER,
        writes=True,
        body=_obj(
            ["manifest", "image_digest", "signature"],
            manifest={"type": "object"},
            image_digest=_TEXT,
            signature=_obj(["payload", "signature"], payload=_TEXT, signature=_TEXT),
        ),
    ),
    Op(
        "POST",
        "/providers/{name}/decision",
        "decide_provider",
        "providers",
        "Approve or reject a proposed provider registration (four-eyes rule of the platform)",
        action=Action.APPROVE_PROVIDER,
        writes=True,
        body=_obj(["decision", "reason"], decision={"enum": ["approve", "reject"]}, reason=_TEXT),
    ),
    Op(
        "GET",
        "/providers/{name}/verification",
        "verify_provider",
        "providers",
        "Check the stored manifest against contract, digest and state",
    ),
    Op(
        "GET",
        "/subscriptions",
        "list_subscriptions",
        "subscriptions",
        "Trigger subscriptions",
        action=Action.VIEW_WORKFLOW,
        query=("provider",),
    ),
    Op(
        "GET",
        "/subscriptions/{sub_id}",
        "get_subscription",
        "subscriptions",
        "One subscription",
        action=Action.VIEW_WORKFLOW,
    ),
    Op(
        "POST",
        "/subscriptions/{sub_id}/reset-position",
        "reset_position",
        "subscriptions",
        "Set the position marker; the current lease becomes stale",
        action=Action.SET_TRIGGER,
        writes=True,
        body=_obj([], position={"type": ["string", "null"]}),
    ),
    Op(
        "GET",
        "/events",
        "list_events",
        "events",
        "Accepted events, newest first",
        action=Action.VIEW_RUN_METADATA,
        query=("subscription", "before", "limit"),
    ),
    Op(
        "GET",
        "/events/{seq}",
        "get_event",
        "events",
        "One event with its envelope",
        action=Action.VIEW_RUN_METADATA,
    ),
    Op(
        "POST",
        "/events/{seq}/replay",
        "replay_event",
        "events",
        "Start a new run for an accepted event",
        action=Action.RETRY_RUN,
        writes=True,
        status=201,
    ),
)

# Links of add-ons and the catalogue of usable types (ADR 0115); the
# handlers live in links_api.
OPERATIONS += (
    Op("GET", "/catalogue", "catalogue", "providers", "Every usable trigger and step type"),
    Op("GET", "/links", "list_links", "providers", "Links of add-ons with their state"),
    Op("GET", "/links/{addon}", "get_link", "providers", "One link with its declaration"),
    Op(
        "POST",
        "/links/{addon}/decision",
        "decide_link",
        "providers",
        "Approve or reject the declaration of an add-on, or resume a suspended link",
        action=Action.APPROVE_PROVIDER,
        writes=True,
        body=_obj(
            ["decision", "reason", "declaration_digest"],
            decision={"enum": ["approve", "reject"]},
            reason=_TEXT,
            declaration_digest={"type": "string", "pattern": "^sha256:[0-9a-f]{64}$"},
            # The functions an approval releases; absent: every proposed one
            # (ADR 0174).
            functions={
                "type": "array",
                "items": {"type": "string", "maxLength": 63},
                "minItems": 1,
                "maxItems": 64,
                "uniqueItems": True,
            },
        )
        | {"additionalProperties": False},
    ),
    Op(
        "POST",
        "/links/{addon}/install-approval",
        "approve_link_at_install",
        "providers",
        "Approve the declaration of an add-on at its installation, as the installing"
        " administrator, where the policy of the installation allows it (ADR 0122)",
        action=Action.REGISTER_PROVIDER,
        writes=True,
        body=_obj(
            ["declaration_digest", "addon_version"],
            declaration_digest={"type": "string", "pattern": "^sha256:[0-9a-f]{64}$"},
            addon_version=_TEXT,
            reason=_TEXT,
        ),
    ),
    Op(
        "POST",
        "/links/{addon}/suspend",
        "suspend_link",
        "providers",
        "Suspend an active link at once",
        action=Action.REGISTER_PROVIDER,
        writes=True,
        body=_obj(["reason"], reason=_TEXT),
    ),
    Op(
        "POST",
        "/links/{addon}/secret",
        "set_link_secret",
        "providers",
        "Set the signing secret of the link's receiver; the one before stays valid once",
        action=Action.REGISTER_PROVIDER,
        writes=True,
        body=_obj(["value"], value=_TEXT),
        secret=("value",),
    ),
    Op(
        "GET",
        "/links/{addon}/quarantine",
        "list_link_events",
        "providers",
        "Events of the link that reached no subscription (untrusted content)",
        action=Action.REGISTER_PROVIDER,
        no_store=True,
    ),
    Op(
        "POST",
        "/links/{addon}/quarantine/{event}/replay",
        "replay_link_event",
        "providers",
        "Hand a quarantined event to the receiver again",
        action=Action.REGISTER_PROVIDER,
        writes=True,
        body=_obj([]),
    ),
    Op(
        "POST",
        "/links/{addon}/quarantine/{event}/discard",
        "discard_link_event",
        "providers",
        "Drop a quarantined event for good; its content is deleted at once",
        action=Action.REGISTER_PROVIDER,
        writes=True,
        body=_obj([]),
    ),
)

_SUBJECT = _obj(
    ["roles"],
    person_id=_TEXT,
    subject=_TEXT,
    roles={"type": "array", "items": _TEXT},
    groups={"type": "array", "items": _TEXT},
    service={"type": "boolean"},
)
_TARGET = _obj(
    [],
    folder=_TEXT,
    environment=_TEXT,
    run_person=_TEXT,
    run_mode=_TEXT,
    authors={"type": "array", "items": _TEXT},
    risk_level=_TEXT,
    connection=_TEXT,
)

# Service accounts of workflows (FL-14; FLO-27-A4/A5; ADR 0152).
_SA_RIGHT_FIELDS = ("right", "kind", "subject", "environment")
# A reason of an operator action (AR-48) is one short line.
_REASON_MAX = 500
OPERATIONS += (
    Op(
        "GET",
        "/service-accounts",
        "list_service_accounts",
        "access",
        "Service accounts the caller may choose as the identity of a workflow (right of use)",
    ),
    Op(
        "GET",
        "/service-accounts/{account}/rights",
        "list_service_account_rights",
        "access",
        "Active rights of use and of assignment of a service account",
        action=Action.CREATE_CONNECTION,
    ),
    Op(
        "POST",
        "/service-accounts/{account}/rights",
        "grant_service_account_right",
        "access",
        "Grant the use of a service account (person, group, service identity) or its"
        " assignment (a person, who then approves releases naming it)",
        action=Action.CREATE_CONNECTION,
        writes=True,
        body=_obj(
            ["right", "kind", "subject"],
            right={"enum": ["use", "assign"]},
            kind={"enum": ["group", "person", "service"]},
            subject={"type": "string", "minLength": 1, "maxLength": 255},
            environment={"enum": list(ENVIRONMENTS)},
        )
        | {"additionalProperties": False},
        status=201,
    ),
    Op(
        "POST",
        "/service-account-rights/{right_id}/revoke",
        "revoke_service_account_right",
        "access",
        "Revoke a right on a service account; effective with the next request",
        action=Action.CREATE_CONNECTION,
        writes=True,
    ),
)

OPERATIONS += (
    Op(
        "GET",
        "/access/bindings",
        "list_bindings",
        "access",
        "Active bindings of a folder in an environment",
        action=Action.MANAGE_BINDINGS,
        query=("folder", "environment"),
    ),
    Op(
        "POST",
        "/access/bindings",
        "create_binding",
        "access",
        "Bind a group, person or service identity to a folder role in an environment",
        action=Action.MANAGE_BINDINGS,
        writes=True,
        body=_obj(
            ["kind", "subject", "folder", "role"],
            kind={"enum": [k.value for k in SubjectKind]},
            subject=_TEXT,
            folder=_TEXT,
            role={"enum": [r.value for r in FolderRole]},
            environment={"enum": list(ENVIRONMENTS)},
        ),
        status=201,
    ),
    Op(
        "POST",
        "/access/bindings/{binding_id}/revoke",
        "revoke_binding",
        "access",
        "Revoke a binding; effective with the next request",
        action=Action.MANAGE_BINDINGS,
        writes=True,
    ),
    Op(
        "POST",
        "/access/folders",
        "create_folder",
        "access",
        "Create a folder below an existing one (depth at most 4)",
        action=Action.MANAGE_BINDINGS,
        writes=True,
        body=_obj(["path"], path=_TEXT),
        status=201,
    ),
    Op(
        "POST",
        "/access/simulate",
        "simulate_access",
        "access",
        "What may a subject do on a target (SE-36); reads nothing but bindings",
        action=Action.AUDIT,
        body=_obj(["subject", "target"], subject=_SUBJECT, target=_TARGET),
    ),
    Op(
        "GET",
        "/switches",
        "list_switches",
        "switches",
        "Is Flow stopped by the platform halt or the global kill switch, with the fixed"
        " notice for every interface (FL-40); the single switches for those who may set them",
    ),
    Op(
        "GET",
        "/services",
        "list_services",
        "providers",
        "Connected services: what this installation has of the platform, each with its state"
        " and the fixed line in German and English (FLO-24); in the stack the source of the"
        " notification preference (FL-25)",
    ),
    Op(
        "POST",
        "/switches",
        "set_switch",
        "switches",
        "Turn the kill switch of a folder or workflow on or off (AR-22)",
        action=Action.KILL_SWITCH,
        writes=True,
        body=_obj(["scope", "on", "reason"], scope=_TEXT, on={"type": "boolean"}, reason=_TEXT)
        | {"additionalProperties": False},
    ),
)

OPERATIONS += (
    Op(
        "POST",
        "/releases",
        "submit_release",
        "releases",
        "Submit a definition for approval: risk level, slots, change class, diff (SE-11 to 14)",
        action=Action.EDIT_DRAFT,
        writes=True,
        body=_obj(
            ["definition"],
            definition=_TEXT,
            express={
                "type": "boolean",
                "default": False,
                "description": "express path up to level H (SE-56 d)",
            },
            change_note=_NOTE,
            deputy={
                "type": "string",
                "maxLength": 255,
                "description": "person id of the deputy; stored with the submission (GV-18)",
            },
        ),
        status=201,
    ),
    Op(
        "GET",
        "/releases",
        "list_releases",
        "releases",
        "Releases, newest first; overdue=true keeps the due items (P-23, ADR 0059)",
        action=Action.VIEW_WORKFLOW,
        query=("workflow", "overdue"),
    ),
    Op(
        "GET",
        "/releases/{release_id}",
        "get_release",
        "releases",
        "One release with its decisions; each decision (name) and the submitter"
        " (submitter_name) carry the display name of the directory, else the id",
        action=Action.VIEW_WORKFLOW,
    ),
    Op(
        "POST",
        "/releases/{release_id}/decision",
        "decide_release",
        "releases",
        "Approve or reject one slot of a release (not own work, SE-12)",
        # Reviewers of the folder, or a person an entry of the release names
        # (ADR 0218); checked by the handler.
        action=None,
        writes=True,
        body=_obj(
            ["slot", "decision"],
            slot={
                "enum": [
                    "reviewer",
                    "data_owner",
                    "dpo",
                    "works_council",
                    "service_account",
                    "entry:1",
                    "entry:2",
                ]
            },
            decision={"enum": ["approve", "reject"]},
            on_behalf_of={"type": "string", "description": "person you stand in for (SE-28)"},
            reason={
                "type": "string",
                "maxLength": REASON_MAX,
                "description": "required for a rejection; shown to the author (FLO-07-A5)",
            },
        ),
    ),
    Op(
        "POST",
        "/releases/{release_id}/evaluation",
        "evaluate_release",
        "releases",
        "Start the test-set run of the language-model steps against the pinned routes (ADR 0083)",
        action=Action.EDIT_DRAFT,
        writes=True,
        status=201,
    ),
    Op(
        "POST",
        "/workflows/{name}/versions/{version}/judgements",
        "judge_version",
        "workflows",
        "Queue the judged checks of the evaluation cases without a verdict for a model"
        " judge in the worker; with 'against' those of both versions (ADR 0191)",
        action=Action.EDIT_DRAFT,
        writes=True,
        status=201,
        query=("against",),
    ),
    Op(
        "GET",
        "/releases/{release_id}/evaluation",
        "release_evaluation",
        "releases",
        "The newest test-set run for the pins of a release: state and failed checks per case",
        action=Action.VIEW_WORKFLOW,
    ),
    Op(
        "POST",
        "/releases/{release_id}/activate",
        "activate_release",
        "releases",
        "Activate an approved release in the environment of the API",
        action=Action.SET_TRIGGER,
        writes=True,
        body=_obj([], change_note=_NOTE, label=_LABEL),
        status=201,
    ),
    Op(
        "GET",
        "/workflows/{name}/export",
        "export_workflow",
        "workflows",
        "Bundle of the active deployment for a promotion (AR-37)",
        action=Action.VIEW_WORKFLOW,
    ),
    Op(
        "POST",
        "/workflows/{name}/rollback",
        "rollback_workflow",
        "workflows",
        "Activate an earlier deployment, named by its digest or its version, after a check"
        " against the current policy (AR-38)",
        action=Action.SET_TRIGGER,
        writes=True,
        body=_obj(
            [],
            deployment_digest=_TEXT,
            version={"type": "string", "description": "major.minor, instead of the digest"},
        ),
        status=201,
    ),
    Op(
        "POST",
        "/workflows/{name}/retire",
        "retire_workflow",
        "workflows",
        "Retire a workflow: no active deployment, triggers deactivated; running runs finish",
        action=Action.SET_TRIGGER,
        writes=True,
        body=_obj(["reason"], reason=_TEXT),
    ),
    Op(
        "POST",
        "/promotions",
        "promote_workflow",
        "releases",
        "Submit the bundle of another environment here (AR-37); approved in this installation",
        action=Action.EXECUTE_PROMOTION,
        writes=True,
        body=_obj(
            ["kind", "workflow", "environment", "definition", "definition_digest"],
            kind={"enum": ["FlowBundle"]},
            workflow=_TEXT,
            environment={"enum": ["prod", "dev", "test"]},
            definition=_TEXT,
            definition_digest=_TEXT,
            deployment_digest=_TEXT,
            authors={"type": "array", "items": _TEXT},
            deputy={
                "type": "string",
                "maxLength": 255,
                "description": "person id of the deputy here; stored with the submission (GV-18)",
            },
        ),
        status=201,
    ),
    Op(
        "POST",
        "/releases/{release_id}/confirm",
        "confirm_promotion",
        "releases",
        "Confirm a promotion that needs no release approval here (AR-37, 3.3)",
        action=Action.CONFIRM_PROMOTION,
        writes=True,
        body=_obj(["decision"], decision={"enum": ["approve", "reject"]}),
    ),
    Op(
        "GET",
        "/releases/{release_id}/evidence",
        "release_evidence",
        "releases",
        "Approval evidence of a release (SE-57)",
        # Auditors or the designated data owner; checked by the handler (SE-57).
        action=None,
    ),
    Op(
        "GET",
        "/evidence",
        "search_evidence",
        "releases",
        "Approval evidence by business key (SE-57)",
        # Auditors or the designated data owner; checked by the handler (SE-57).
        action=None,
        query=("key",),
    ),
    Op(
        "GET",
        "/access/designations",
        "list_designations",
        "access",
        "Designations for approval slots (data owner, data protection officer)",
        action=Action.MANAGE_BINDINGS,
        query=("folder",),
    ),
    Op(
        "POST",
        "/access/designations",
        "create_designation",
        "access",
        "Designate a person as data owner of a folder or as data protection officer",
        action=Action.MANAGE_BINDINGS,
        writes=True,
        body=_obj(
            ["kind", "person", "folder"],
            kind={"enum": ["data_owner", "dpo", "works_council"]},
            person=_TEXT,
            folder=_TEXT,
        ),
        status=201,
    ),
    Op(
        "GET",
        "/access/delegations",
        "list_delegations",
        "access",
        "Active delegations in which you are delegator or deputy (SE-28)",
        action=None,
    ),
    Op(
        "POST",
        "/access/delegations",
        "create_delegation",
        "access",
        "Name your deputy, or as flow-admin the deputy of a designated person (SE-28)",
        # Own rights or manage_bindings on the folder; checked by the handler.
        action=None,
        writes=True,
        body=_obj(
            ["delegate", "folder", "until", "reason"],
            delegate=_TEXT,
            folder=_TEXT,
            until={
                "type": "string",
                "description": "end, ISO 8601, within the deputy period (ADR 0126)",
            },
            reason=_TEXT,
            delegator=_TEXT,
        ),
        status=201,
    ),
    Op(
        "POST",
        "/access/delegations/{delegation_id}/end",
        "end_delegation",
        "access",
        "End a delegation (delegator, deputy or flow-admin of the folder)",
        action=None,
        writes=True,
    ),
    Op(
        "POST",
        "/access/delegations/{delegation_id}/renew",
        "renew_delegation",
        "access",
        "Renew an active delegation for at most the deputy period from now (delegator, or"
        " flow-admin for a designated person; never the deputy)",
        # Delegator, or manage_bindings on the folder; checked by the handler.
        action=None,
        writes=True,
        body=_obj(
            ["until"],
            until={
                "type": "string",
                "description": "new end, ISO 8601, within the deputy period (ADR 0126)",
            },
        ),
        status=201,
    ),
    Op(
        "POST",
        "/access/designations/{designation_id}/revoke",
        "revoke_designation",
        "access",
        "Revoke a designation",
        action=Action.MANAGE_BINDINGS,
        writes=True,
    ),
    # -- break-glass and support view (SE-27, SE-55; ADR 0060) ------------------------
    Op(
        "GET",
        "/breakglass",
        "list_breakglass",
        "access",
        "Break-glass activations: your own; flow-auditor sees all (SE-27)",
        action=None,
    ),
    Op(
        "POST",
        "/breakglass",
        "activate_breakglass",
        "access",
        "Activate break-glass with a reason for at most 240 minutes (SE-27, P-12)",
        # The realm role flow-breakglass; checked by the handler.
        action=None,
        writes=True,
        body=_obj(["reason", "minutes"], reason=_TEXT, minutes={"type": "integer"}),
        status=201,
    ),
    Op(
        "POST",
        "/breakglass/{activation_id}/confirm",
        "confirm_breakglass",
        "access",
        "Confirm access to payloads (SE-27); by a second person while four eyes are on",
        # flow-admin or flow-breakglass, never the activating person.
        action=None,
        writes=True,
        body=_obj(["reason"], reason=_TEXT),
    ),
    Op(
        "POST",
        "/breakglass/{activation_id}/end",
        "end_breakglass",
        "access",
        "End your break-glass activation",
        action=None,
        writes=True,
    ),
    Op(
        "POST",
        "/runs/{run_id}/support-view",
        "open_support_view",
        "runs",
        "Open the payload of a service or owner run for 60 minutes with a reason (SE-55)",
        action=Action.VIEW_SERVICE_PAYLOAD,
        writes=True,
        body=_obj(["reason"], reason=_TEXT),
        status=201,
    ),
    Op(
        "GET",
        "/access/directory/tasks",
        "list_directory_tasks",
        "access",
        "Follow-up tasks of locked persons: hand-over of ownership, secret rotation (SE-26)",
        action=Action.MANAGE_BINDINGS,
        query=("all",),
    ),
    Op(
        "POST",
        "/access/directory/tasks/{task_id}/done",
        "finish_directory_task",
        "access",
        "Mark a follow-up task of a lock as done, with a note (SE-26)",
        action=Action.MANAGE_BINDINGS,
        writes=True,
        body=_obj(["note"], note=_TEXT),
    ),
    Op(
        "GET",
        "/access/directory/host-locks",
        "list_host_locks",
        "access",
        "Locks set on the host during an IdP outage that are not lifted (SE-27)",
        action=Action.MANAGE_BINDINGS,
    ),
    Op(
        "POST",
        "/access/directory/host-locks/{action_id}/lift",
        "lift_host_lock",
        "access",
        "Lift a lock set on the host during an IdP outage (SE-27)",
        action=Action.MANAGE_BINDINGS,
        writes=True,
        body=_obj(["reason"], reason=_TEXT),
    ),
    Op(
        "GET",
        "/access/recertification",
        "list_recertification",
        "access",
        "Rights to recertify with due date and state (SE-29, P-16)",
        action=Action.AUDIT,
        query=("state",),
    ),
    Op(
        "POST",
        "/access/recertification/campaigns",
        "start_recertification",
        "access",
        "Start a recertification campaign over the rights due or overdue (SE-29)",
        action=Action.MANAGE_BINDINGS,
        writes=True,
        body=_obj([]),
        status=201,
    ),
    Op(
        "POST",
        "/access/recertification/{kind}/{ref}/confirm",
        "confirm_recertification",
        "access",
        "Confirm one right; a service identity with its source owner in the note (SE-29)",
        action=Action.MANAGE_BINDINGS,
        writes=True,
        body=_obj([], note=_TEXT),
    ),
    Op(
        "GET",
        "/support-views",
        "support_report",
        "access",
        "Monthly report of support views (SE-55)",
        action=Action.AUDIT,
        query=("month",),
    ),
)

OPERATIONS += (
    Op(
        "GET",
        "/workflows/{name}/versions",
        "list_versions",
        "workflows",
        "Versions of a workflow, newest first: number, change note, generated changelog, labels",
        action=Action.VIEW_WORKFLOW,
    ),
    Op(
        "GET",
        "/workflows/{name}/versions/{version}",
        "get_version",
        "workflows",
        "One version of a workflow with its definition, for the compare of versions (FL-06)",
        action=Action.VIEW_WORKFLOW,
    ),
    Op(
        "GET",
        "/workflows/{name}/versions/{version}/changes",
        "get_version_changes",
        "workflows",
        "What changed by step from the version named in 'from' to this one: added, removed,"
        " moved and changed steps with the changed fields (ADR 0190)",
        action=Action.VIEW_WORKFLOW,
        query=("from",),
    ),
    Op(
        "POST",
        "/workflows/{name}/versions/{version}/restore",
        "restore_version",
        "workflows",
        "Submit the content of an earlier version as a new version for review; the active"
        " version stays active (FL-06, FLO-07-A3)",
        action=Action.EDIT_DRAFT,
        writes=True,
        body=_obj([], change_note=_NOTE),
        status=201,
    ),
    # Signed bundles, the trust store, import and clone (ADR 0114); the
    # handlers are in papaia_flow_services.bundle_api.
    Op(
        "GET",
        "/workflows/{name}/bundle",
        "export_bundle",
        "workflows",
        "Signed bundle of a workflow as a file in canonical form (format 2): definitions,"
        " version, changelog and what it needs; no value of a connection; a definition that"
        " names persons itself is refused unless include_persons=true (marked and recorded)",
        action=Action.VIEW_WORKFLOW,
        query=("version", "include_persons"),
    ),
    Op(
        "GET",
        "/export-key",
        "get_export_key",
        "workflows",
        "Public key this installation signs its bundles with, and its installation id",
    ),
    Op(
        "GET",
        "/bundle-publishers",
        "list_publishers",
        "workflows",
        "Trust store: publisher keys whose bundles are imported as trusted",
    ),
    Op(
        "POST",
        "/bundle-publishers",
        "propose_publisher",
        "workflows",
        "Propose a publisher key; trusted once accepted",
        action=Action.REGISTER_PROVIDER,
        writes=True,
        body=_obj(
            ["name", "public_key"],
            name=_TEXT,
            public_key={"type": "string", "description": "Ed25519, 32 bytes in base64"},
        ),
        status=201,
    ),
    Op(
        "POST",
        "/bundle-publishers/{key_id}/decision",
        "decide_publisher",
        "workflows",
        "Accept a proposed publisher key (four eyes: not the proposer), or reject a key",
        action=Action.APPROVE_PROVIDER,
        writes=True,
        body=_obj(["decision", "reason"], decision={"enum": ["approve", "reject"]}, reason=_TEXT),
    ),
    Op(
        "POST",
        "/imports",
        "import_bundle",
        "workflows",
        "Import a bundle: signature and digests checked, drafts only, with a report of what"
        " is missing here; the same bundle again returns the first result",
        action=Action.EDIT_DRAFT,
        writes=True,
        body=_obj(
            ["bundle"],
            bundle={"type": "string", "description": "the file of GET /workflows/{name}/bundle"},
            accept_untrusted={
                "type": "boolean",
                "default": False,
                "description": "take a bundle without a trusted signature; the administrator"
                " who owns the folder only, and the draft stays marked",
            },
        ),
        status=201,
    ),
    Op(
        "POST",
        "/workflows/{name}/clone",
        "clone_workflow",
        "workflows",
        "Copy a workflow under a new name as a draft that names where it comes from",
        action=Action.EDIT_DRAFT,
        writes=True,
        body=_obj(
            ["new_name"],
            new_name=_TEXT,
            folder={
                "type": "string",
                "description": "an existing folder, /sales/eu (as move takes it) or sales/eu;"
                " default: the folder of the workflow",
            },
            version={"type": "string", "description": "major.minor; default: the active one"},
        ),
        status=201,
    ),
)
# Operations whose handlers live in modules of their own (ADR 0117).
EXTENSIONS: dict[str, Callable[[FlowApi, Call], Awaitable[tuple[int, Any]]]] = {
    **authoring.HANDLERS,
    **workflow_settings.HANDLERS,
    **trace_modes.HANDLERS,
    **trace_debug.HANDLERS,
    **run_ratings.HANDLERS,
    **trace_notice.HANDLERS,
    **api_limits.HANDLERS,
    **channels.HANDLERS,
    **me_settings.HANDLERS,
    **me_delegations.HANDLERS,
    **person_settings.HANDLERS,
    **library_api.HANDLERS,
    **folders_api.HANDLERS,
    **inventory_api.HANDLERS,
    **references_api.HANDLERS,
    **workflow_requests.HANDLERS,
    **responsibility_api.HANDLERS,
    **trial.HANDLERS,
    **figures.HANDLERS,
    **start_api.HANDLERS,
    **drafts.HANDLERS,
    **admin_api.HANDLERS,
}
OPERATIONS += tuple(Op(**spec) for spec in authoring.OPERATIONS)
OPERATIONS += tuple(Op(**spec) for spec in trial.OPERATIONS)
OPERATIONS += tuple(Op(**spec) for spec in figures.OPERATIONS)
OPERATIONS += tuple(Op(**spec) for spec in workflow_settings.OPERATIONS)
OPERATIONS += tuple(Op(**spec) for spec in trace_modes.OPERATIONS)
OPERATIONS += tuple(Op(**spec) for spec in trace_debug.OPERATIONS)
OPERATIONS += tuple(Op(**spec) for spec in run_ratings.OPERATIONS)
OPERATIONS += tuple(Op(**spec) for spec in trace_notice.OPERATIONS)
OPERATIONS += tuple(Op(**spec) for spec in api_limits.OPERATIONS)
OPERATIONS += tuple(Op(**spec) for spec in channels.OPERATIONS)
OPERATIONS += tuple(Op(**spec) for spec in me_settings.OPERATIONS)
OPERATIONS += tuple(Op(**spec) for spec in me_delegations.OPERATIONS)
OPERATIONS += tuple(Op(**spec) for spec in person_settings.OPERATIONS)
OPERATIONS += tuple(Op(**spec) for spec in library_api.OPERATIONS)
OPERATIONS += tuple(Op(**spec) for spec in folders_api.OPERATIONS)
OPERATIONS += tuple(Op(**spec) for spec in inventory_api.OPERATIONS)
OPERATIONS += tuple(Op(**spec) for spec in references_api.OPERATIONS)
OPERATIONS += tuple(Op(**spec) for spec in workflow_requests.OPERATIONS)
OPERATIONS += tuple(Op(**spec) for spec in responsibility_api.OPERATIONS)
OPERATIONS += tuple(Op(**spec) for spec in start_api.OPERATIONS)
OPERATIONS += tuple(Op(**spec) for spec in drafts.OPERATIONS)
OPERATIONS += tuple(Op(**spec) for spec in admin_api.OPERATIONS)

RESOURCES = (
    "workflows",
    "releases",
    "runs",
    "providers",
    "subscriptions",
    "events",
    "access",
    "switches",
    "connections",
    "lookups",
    "tasks",
    "compliance",
)


def plain(value: Any) -> Any:
    """JSON-ready form of dataclasses, enums and timestamps."""
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {f.name: plain(getattr(value, f.name)) for f in dataclasses.fields(value)}
    if isinstance(value, dict):
        return {str(k): plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [plain(v) for v in value]
    if isinstance(value, dt.datetime):
        return value.isoformat()
    if isinstance(value, enum.Enum):
        return value.value
    return value


def run_list_body(
    seen: Sequence[RunSummary],
    *,
    next_before: int | None,
    names: Mapping[str, str],
    versions: Mapping[str, str | None],
    titles: Mapping[str, str | None],
    step_titles: Mapping[tuple[str, str], str] | None = None,
) -> dict[str, Any]:
    """The answer of ``GET /runs``: the runs the caller may see, each with
    the version and title of its workflow and who it ran as in the shape of
    the run view (``{kind, subject, name}``, FLOW-052) instead of the D-06
    record. ``next_before`` is the last run scanned, also one the caller may
    not see, so the scan goes on past a page without a visible run."""
    return {
        "runs": [
            plain(r)
            | {
                "identity": run_view.who(r, names),
                "version": versions.get(run_key(r.deployment_digest, r.started_at)),
                "workflow_title": titles.get(r.deployment_digest),
                # The name of the step a run stands at, from its version's definition.
                "at_step_title": (step_titles or {}).get((r.deployment_digest, r.at_step or "")),
            }
            for r in seen
        ],
        "next_before": next_before,
    }


def openapi(stack: bool = False) -> dict[str, Any]:
    """The description of the API; in the stack without the routes that read
    audit rows, which Flow does not have there (ADR 0132)."""
    problem_ref = {"$ref": "#/components/responses/Problem"}
    paths: dict[str, dict[str, Any]] = {}
    for op in OPERATIONS:
        if stack and op.name in platform_audit.AUDIT_READ_OPERATIONS:
            continue
        params: list[dict[str, Any]] = [
            {"name": part[1:-1], "in": "path", "required": True, "schema": _TEXT}
            for part in op.path.split("/")
            if part.startswith("{")
        ]
        params += [{"name": q, "in": "query", "schema": _TEXT} for q in op.query]
        if op.writes:
            params.append({"$ref": "#/components/parameters/IdempotencyKey"})
        entry: dict[str, Any] = {
            "operationId": op.name,
            "summary": op.summary,
            "tags": [op.resource],
            "parameters": params,
            "x-action": op.action.value if op.action else None,
            "responses": {str(op.status): {"description": "OK"}, "default": problem_ref},
        }
        if op.body is not None:
            entry["requestBody"] = {
                "required": True,
                "content": {"application/json": {"schema": op.body}},
            }
        paths.setdefault(PREFIX + op.path, {})[op.method.lower()] = entry
    return {
        "openapi": "3.1.0",
        "info": {"title": "papaia Flow API", "version": VERSION},
        "tags": [{"name": r} for r in RESOURCES],
        "security": [{"bearer": []}],
        "paths": paths,
        "components": {
            "securitySchemes": {"bearer": {"type": "http", "scheme": "bearer"}},
            "parameters": {
                "IdempotencyKey": {
                    "name": "Idempotency-Key",
                    "in": "header",
                    "required": True,
                    "schema": {"type": "string", "minLength": 1, "maxLength": 255},
                }
            },
            "responses": {
                "Problem": {
                    "description": "Problem details with a catalogue code (FA-30)",
                    "content": {"application/problem+json": {"schema": {"type": "object"}}},
                }
            },
        },
    }


@dataclass
class Call:
    principal: Principal
    params: dict[str, str]
    query: dict[str, str]
    body: dict[str, Any]
    guard: Guard
    # Id of the command to flow-control: caller, idempotency key and request
    # (ADR 0044); empty for reading operations.
    command: str = ""
    # Request headers a handler needs (``if-match``, ADR 0124); lower case.
    headers: Mapping[str, str] = field(default_factory=dict)


Handler = Callable[[Call], Awaitable[tuple[int, Any]]]


def _str(body: dict[str, Any], name: str, required: bool = True) -> str | None:
    value = body.get(name)
    if value is None and not required:
        return None
    if not isinstance(value, str) or (required and not value):
        raise ApiError("FLOW-API-INVALID-REQUEST", f"{name} must be a string")
    return value


def _run_number(value: Any) -> int:
    """A run id from a body: a whole number of the database, never a boolean
    or a fraction that would become another run."""
    if type(value) is not int or not 0 < value < 2**63:
        raise ApiError("FLOW-API-INVALID-REQUEST", "run_id must be a whole number from 1")
    return value


def _older_than(value: str | None) -> int | None:
    """``before``: the id of a run, or None."""
    number = _int(value, "before")
    if number is not None and not 0 < number < 2**63:
        raise ApiError("FLOW-API-INVALID-REQUEST", "before is the id of a run")
    return number


def _int(value: str | None, name: str) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except ValueError as exc:
        raise ApiError("FLOW-API-INVALID-REQUEST", f"{name} must be an integer") from exc


# One view of what did not arrive (ADR 0119); the handler is in dead_letters.
OPERATIONS += (
    Op(
        "GET",
        "/audit",
        "list_audit",
        "runs",
        "Audit view of the installation or of one run, newest first: the start of every run"
        " (run.started: person or service account, way of the start, deployment digest as"
        " version), the operator actions of the run audit (cancel, continue, erase, kill"
        " switch, restriction) and the outcomes of approval decisions (approval.decided:"
        " task, result, code). Filters: run, action, actor (subject id or exact display"
        " name), since and until (ISO 8601 with time zone, both included), limit (1 to"
        " 1000, default 200). A row carries at, action, actor, actor_name, run, scope,"
        " object, result (done, denied, error), code, version, version_number and"
        " reason; no detail. Standalone only; in the stack the route does not exist and"
        " audit rows are read in the audit of the platform (ADR 0132)",
        action=Action.AUDIT,
        query=("run", "action", "actor", "since", "until", "limit"),
        no_store=True,
    ),
    Op(
        "GET",
        "/dead-letters",
        "list_dead_letters",
        "runs",
        "Failed deliveries, quarantined and dropped events, runs in review and failed runs,"
        " each with the operation that drives it again",
        action=Action.RETRY_RUN,
        query=("kind", "limit"),
    ),
)


AUDIT_LIMIT_DEFAULT, AUDIT_LIMIT_MAX = audit_view.LIMIT_DEFAULT, audit_view.LIMIT_MAX


def audit_page(rows: list[dict[str, Any]], query: Mapping[str, str]) -> list[dict[str, Any]]:
    """Rows of one source, oldest first, as the page "Audit-Log" (FL-37)
    shows them: newest first, only those of ``action`` and of ``actor`` when
    given, at most ``limit``."""
    limit, wanted = audit_view.query(query)
    kept = [r for r in reversed(rows) if all(r.get(k) == v for k, v in wanted.items())]
    return kept[:limit]


def _access_folder(folder: Any) -> str:
    """The access path of a task's folder: ``metadata.folder`` is written
    without the leading slash (``sales`` is ``/sales``)."""
    text = str(folder or "")
    return text if text.startswith("/") else definition_folder(text)


@dataclass
class FlowApi(NotificationApi, DeadLettersApi):
    """The API. It reads with its own database role and sends every change of
    runs, subscriptions, providers and every activation as a command to
    flow-control (``control``, ADR 0044)."""

    layer: PgExecutionLayer  # reading only
    interpreter: Interpreter  # builds the start of a run; never executes
    catalog: Catalog
    deployments: Deployments
    idempotency: Idempotency
    verifier: OidcVerifier
    access: AccessStore
    control: ControlPort
    environment: Environment = field(default_factory=lambda: Environment("dev"))
    # Approved connections (ADR 0052); None: only those of the installation file.
    connections: ConnectionStore | None = None
    # Highest data class a support view may open (SE-55, ADR 0060).
    support_max_class: str = SUPPORT_DEFAULT_CLASS
    # Purpose categories of the installation (ADR 0073).
    codetermination: Codetermination = field(default_factory=Codetermination)
    # Rate limits of the installation (ADR 0117); None: nothing is limited.
    limits: api_limits.ApiLimits | None = None
    # In the stack of the platform Flow has no route that reads audit rows
    # (``PAPAIA_MODE=suite``; ISB-P16, ADR 0132).
    stack: bool = field(default_factory=platform_audit.stack_mode)
    # FLOW_PREFS_URL is set: the preference of a person comes from the core,
    # Flow offers no channel choice of its own (FLO-38-A5, ADR 0153).
    core_preference: bool = False
    # Addresses of the connected services the page asks (FLO-12-A3), and how.
    service_urls: Mapping[str, str] = field(default_factory=dict)
    service_reach: connected_services.Reach = connected_services.reachable
    # FLOW_CONSOLE_URL and FLOW_PUBLIC_URL: links on their hosts stay in the
    # texts of the task list (ADR 0159); empty: every address is removed.
    own_urls: tuple[str, ...] = ()
    # FLOW_BUILD_MAX_CLASS: the highest data class per build role (ADR 0167).
    build_ceilings: Ceilings = field(default_factory=Ceilings)
    # FLOW_DECISION_CLIENTS: the clients of the bundle that decide (FL-16).
    decision_clients: frozenset[str] = DECISION_CLIENTS
    # FLOW_MANIFEST: the service accounts Flow declares (PLT-15, ADR 0169);
    # None outside the platform.
    declared_accounts: DeclaredAccounts | None = None
    # FLOW_EVIDENCE_YEARS and FLOW_EVIDENCE_PLAIN_YEARS: how long the approval
    # evidence of the audit log is kept and named (GW-33, P-21), shown above it.
    evidence_retention: evidence_lifecycle.Retention = field(
        default_factory=evidence_lifecycle.Retention
    )
    # FLOW_OTEL_EXPORTER_OTLP_ENDPOINT is usable: runs can leave traces at a
    # collector, and there is a mode to set (ADR 0240).
    collector: bool = False
    base_environment: Environment = field(init=False)
    emergency: Emergency = field(init=False)

    def __post_init__(self) -> None:
        self.base_environment = self.environment
        self.emergency = Emergency(self.access.pool)

    def checks(self, **settings: Any) -> ValidatorSettings:
        """The rules of the validator in this installation: a person run may
        wait only where the delegation key is configured (addendum to
        ADR 0137); ``settings`` adds the rest."""
        return workflows.checks(self.environment, ValidatorSettings(**settings))

    async def _plan_env(self, text: str) -> Environment:
        """The environment of a plan, with the released children of an
        answering workflow (ADR 0121)."""
        return await answer_sources.environment_for(self.deployments.pool, self.environment, text)

    async def _registry(self) -> Any:
        manifests = [
            (await self.catalog.provider(p["name"]))["manifest"]
            for p in await self.catalog.providers()
        ]
        return await links_api.registry(self, workflows.registry_of(manifests))

    # -- links of add-ons and the catalogue (ADR 0115) -------------------------------

    async def catalogue(self, call: Call) -> tuple[int, Any]:
        return await links_api.catalogue(self, call)

    async def list_links(self, call: Call) -> tuple[int, Any]:
        return await links_api.list_links(self, call)

    async def get_link(self, call: Call) -> tuple[int, Any]:
        return await links_api.get_link(self, call)

    async def decide_link(self, call: Call) -> tuple[int, Any]:
        return await links_api.decide_link(self, call)

    async def approve_link_at_install(self, call: Call) -> tuple[int, Any]:
        return await links_api.approve_link_at_install(self, call)

    async def suspend_link(self, call: Call) -> tuple[int, Any]:
        return await links_api.suspend_link(self, call)

    async def set_link_secret(self, call: Call) -> tuple[int, Any]:
        return await links_api.set_link_secret(self, call)

    async def list_link_events(self, call: Call) -> tuple[int, Any]:
        return await links_api.list_link_events(self, call)

    async def replay_link_event(self, call: Call) -> tuple[int, Any]:
        return await links_api.replay_link_event(self, call)

    async def discard_link_event(self, call: Call) -> tuple[int, Any]:
        return await links_api.discard_link_event(self, call)

    # -- workflows ------------------------------------------------------------------

    def _wf(self, folder: str, workflow: str = "") -> Any:
        """``workflow``: a share of that workflow counts (FL-03)."""
        return workflow_target(folder, self.environment.name, workflow=workflow)

    @property
    def versions(self) -> Versions:
        return Versions(self.deployments.pool)

    async def list_workflows(self, call: Call) -> tuple[int, Any]:
        channel = _startable_listing(call.query)
        if channel == conversation.CHANNEL:
            return await self._conversation_workflows(call)
        if channel == STUDIO_CHANNEL:
            return await self._studio_workflows(call)
        rows = await self.deployments.workflows()
        seen = [
            w
            for w in rows
            if call.guard.allows(Action.VIEW_WORKFLOW, self._wf(w["folder"], w["workflow"]))
        ]
        await self.versions.annotate(seen)
        for row in seen:
            row.update(await submission_preview.row_state(self, call, str(row["workflow"])))
        return 200, {"workflows": seen}

    async def _conversation_workflows(self, call: Call) -> tuple[int, Any]:
        """Released workflows a person may start from a conversation (FL-26,
        FLO-39-A2): active, declared startable there, and both visible to
        and startable by the caller. A workflow not shared with the person
        is not named, also not as refused."""
        if call.principal.service or not call.principal.person_id:
            raise ApiError("FLOW-CONVERSATION-PERSON-ONLY")
        out = []
        active = await self.deployments.all_active()
        await self.versions.annotate(active)
        for dep in active:
            target = self._wf(dep["folder"], dep["workflow"])
            if not (
                call.guard.allows(Action.VIEW_WORKFLOW, target)
                and call.guard.allows(Action.START_WORKFLOW, target)
            ):
                continue
            data = load(dep["definition"]).data
            if not conversation.startable(data):
                continue
            meta = data.get("metadata") or {}
            triggers = (data.get("spec") or {}).get("triggers") or []
            trigger: dict[str, Any] = triggers[0] if triggers else {}
            out.append(
                {
                    "workflow": meta.get("name"),
                    "title": meta.get("title"),
                    "description": meta.get("description"),
                    "input_schema": trigger.get("input_schema") or {"type": "object"},
                    "reply": conversation.reply(data) is not None,
                    "digest": dep["deployment_digest"],
                    "version": dep["version"],
                }
            )
        return 200, {"channel": conversation.CHANNEL, "workflows": out}

    async def _studio_workflows(self, call: Call) -> tuple[int, Any]:
        """Released workflows a person may start from Studio (FL-22,
        FLO-37-A1): active, and both visible to and startable by the caller,
        the rule of ``POST /runs`` for a start by name. Flow keeps no
        Studio-specific declaration (FLO-36-A6); an invisible workflow is
        not named."""
        if call.principal.service or not call.principal.person_id:
            raise ApiError("FLOW-STUDIO-PERSON-ONLY")
        out = []
        active = await self.deployments.all_active()
        await self.versions.annotate(active)
        for dep in active:
            target = self._wf(dep["folder"], dep["workflow"])
            if not (
                call.guard.allows(Action.VIEW_WORKFLOW, target)
                and call.guard.allows(Action.START_WORKFLOW, target)
            ):
                continue
            data = load(dep["definition"]).data
            meta = data.get("metadata") or {}
            out.append(
                {
                    "workflow": meta.get("name"),
                    "title": meta.get("title"),
                    "description": meta.get("description"),
                    "input_schema": _start_schema(data),
                    "digest": dep["deployment_digest"],
                    "version": dep["version"],
                }
            )
        return 200, {"channel": STUDIO_CHANNEL, "workflows": out}

    async def find_workflows(self, call: Call) -> tuple[int, Any]:
        """Active workflows that fit ``purpose``, compared with the caller's
        rights only (ADR 0070): an invisible workflow is never described."""
        purpose = call.query.get("purpose") or ""
        limit = _int(call.query.get("limit"), "limit") or find.FIND_DEFAULT
        try:
            find.check(purpose, limit)
        except find.FindError as exc:
            raise ApiError("FLOW-API-INVALID-REQUEST", str(exc)) from exc
        items = []
        for dep in await self.deployments.all_active():
            target = self._wf(dep["folder"], dep["workflow"])
            # Find never names the check folder, not even to its persons (ADR 0176).
            if in_check_folder(dep["folder"]) or not call.guard.allows(
                Action.VIEW_WORKFLOW, target
            ):
                continue
            data = load(dep["definition"]).data
            may_start = call.guard.allows(Action.START_WORKFLOW, target)
            items.append(find.describe(data, may_start=may_start))
        found = find.rank(items, purpose, limit)
        return 200, {"format": find.FORMAT, "items": found, "note": find.NOTE}

    async def workflow_access(self, call: Call) -> list[dict[str, Any]]:
        """The active workflows the caller may see, each with the rights the
        caller has on it (``read``, and ``start`` where they may start a run),
        sorted by name; the check folder is never named (ADR 0176). Names and
        rights only: the standard operations ``describe_access`` and
        ``check_access`` of the MCP surface use (ADR 0070)."""
        rows = []
        for dep in await self.deployments.all_active():
            target = self._wf(dep["folder"], dep["workflow"])
            if in_check_folder(dep["folder"]) or not call.guard.allows(
                Action.VIEW_WORKFLOW, target
            ):
                continue
            rights = ["read"]
            if call.guard.allows(Action.START_WORKFLOW, target):
                rights.append("start")
            rows.append({"id": str(dep["workflow"]), "rights": rights})
        return sorted(rows, key=lambda row: row["id"])

    async def exposed_workflows(self, call: Call) -> tuple[int, Any]:
        """Active workflows with an ``mcp`` trigger that the caller may see and
        start; the chat client offers each as a typed tool (FA-11)."""
        out = []
        active = await self.deployments.all_active()
        await self.versions.annotate(active)
        for dep in active:
            target = self._wf(dep["folder"], dep["workflow"])
            if not (
                call.guard.allows(Action.VIEW_WORKFLOW, target)
                and call.guard.allows(Action.START_WORKFLOW, target)
            ):
                continue
            data = load(dep["definition"]).data
            spec = data.get("spec") or {}
            trigger = next(
                (t for t in spec.get("triggers") or [] if t.get("type") == "mcp@1"), None
            )
            if trigger is None:
                continue
            meta = data.get("metadata") or {}
            out.append(
                {
                    "workflow": meta.get("name"),
                    "title": trigger.get("title") or meta.get("title"),
                    "description": trigger.get("description") or meta.get("description"),
                    "input_schema": trigger.get("input_schema") or {"type": "object"},
                    "examples": trigger.get("examples") or [],
                    # Changes with every release: a client that showed the
                    # workflow can tell that it is no longer the same.
                    "digest": dep["deployment_digest"],
                    "version": dep["version"],
                }
            )
        return 200, {"workflows": out}

    async def list_templates(self, _call: Call) -> tuple[int, Any]:
        """The shipped templates, without their text (ADR 0093)."""
        out = []
        for t in templates.templates():
            meta = load(t.workflow).data.get("metadata") or {}
            out.append(
                {
                    "template": t.directory,
                    "case": t.case,
                    "name": meta.get("name"),
                    "title": meta.get("title"),
                    "cases": len(t.regression.get("cases") or []),
                    "settings": sorted(setting_rules.declared(load(t.workflow).data)),
                }
            )
        return 200, {"templates": out}

    async def get_template(self, call: Call) -> tuple[int, Any]:
        """One template: the definition to start a draft from and its
        regression file (cases with scripted results, FA-15)."""
        name = call.params["template"]
        found = next((t for t in templates.templates() if t.directory == name), None)
        if found is None:
            raise ApiError("FLOW-API-NOT-FOUND")
        return 200, {
            "template": found.directory,
            "case": found.case,
            "definition": found.workflow,
            "regression": found.regression,
            "settings": setting_rules.declared(load(found.workflow).data),
        }

    async def get_workflow(self, call: Call) -> tuple[int, Any]:
        name = call.params["name"]
        history = await self.deployments.history(name)
        if not history:
            raise ApiError("FLOW-API-NOT-FOUND")
        for folder in {h["folder"] for h in history}:
            call.guard.visible(Action.VIEW_WORKFLOW, self._wf(folder, name))
        active = await self.deployments.active(name)
        await self.versions.annotate([active, *history])
        await Origins(self.deployments.pool).annotate(history)
        return 200, {"active": active, "history": history}

    async def list_versions(self, call: Call) -> tuple[int, Any]:
        name = call.params["name"]
        history = await self.deployments.history(name)
        if not history:
            raise ApiError("FLOW-API-NOT-FOUND")
        for folder in {h["folder"] for h in history}:
            call.guard.visible(Action.VIEW_WORKFLOW, self._wf(folder, name))
        return 200, {"workflow": name, "versions": await self.versions.listing(name)}

    async def _version(self, call: Call) -> dict[str, Any]:
        """The version of the path with its definition, if the caller may see
        every folder the workflow lived in."""
        name = call.params["name"]
        history = await self.deployments.history(name)
        if not history:
            raise ApiError("FLOW-API-NOT-FOUND")
        for folder in {h["folder"] for h in history}:
            call.guard.visible(Action.VIEW_WORKFLOW, self._wf(folder, name))
        try:
            found = await self.versions.definition(name, call.params["version"])
        except VersionError as exc:
            raise ApiError("FLOW-API-INVALID-REQUEST", str(exc)) from exc
        if found is None:
            raise ApiError("FLOW-API-NOT-FOUND")
        return found

    async def get_version(self, call: Call) -> tuple[int, Any]:
        found = await self._version(call)
        # The number a restore now would create, for the confirmation
        # sentence "Version <n> wird als neuer Entwurf <m> angelegt" (FL-06).
        found["restore_as"] = await self.versions.restore_preview(
            found["workflow"], str(found["definition"]), found["capabilities"]
        )
        return 200, found

    async def get_version_changes(self, call: Call) -> tuple[int, Any]:
        """The comparison of two versions by step (ADR 0190); both versions
        are read with the same rights as one."""
        other = call.query.get("from")
        if not isinstance(other, str) or not other:
            raise ApiError("FLOW-API-INVALID-REQUEST", "from names a version")
        new = await self._version(call)
        old = await self._version(
            dataclasses.replace(call, params={**call.params, "version": other})
        )
        try:
            changes = step_changes(
                load(str(old["definition"])).data, load(str(new["definition"])).data
            )
        except DefinitionError as exc:
            raise ApiError("FLOW-API-INVALID-REQUEST", "a version does not load") from exc
        return 200, {"from": old["version"], "to": new["version"], "steps": changes}

    async def restore_version(self, call: Call) -> tuple[int, Any]:
        """FLO-07-A3: the content of an earlier version becomes a submission
        under a new number (ADR 0170); it needs a review like every change,
        and the active version stays active until the new one is reviewed and
        activated."""
        unknown = sorted(set(call.body) - {"change_note"})
        if unknown:
            raise ApiError("FLOW-API-INVALID-REQUEST", f"unknown field {unknown[0]}")
        found = await self._version(call)
        note = (
            note_and_label(call.body)["change_note"] or f"restored from version {found['version']}"
        )
        return await self._submit(
            call,
            str(found["definition"]),
            express=False,
            note=note,
            restored_from=str(found["version"]),
        )

    async def validate_workflow(self, call: Call) -> tuple[int, Any]:
        text = call.body.get("definition")
        if not isinstance(text, str):  # an empty text is a finding, not a bad request
            raise ApiError("FLOW-API-INVALID-REQUEST", "definition must be a string")
        return 200, workflows.validate(
            text, await self._registry(), self.checks(codetermination=self.codetermination)
        )

    async def _assignee_issues(self, text: str) -> list[dict[str, Any]]:
        """The findings about who decides the approvals of ``text`` (FLO-30)
        and about messages no channel carries (ADR 0113); a text that does
        not load has none here (the plan names why)."""
        try:
            data = load(text).data
        except DefinitionError:
            return []
        found = await assignee_check.issues(self.access.pool, data)
        if not await self._outbox().channel_exists():
            found += assignee_check.without_channel(data)
        return found

    async def _known_person(self, kind: object, subject: str, call: Call) -> None:
        """Refuse a right or a duty for a person the directory does not know;
        an installation whose directory is empty is not checked, and the
        caller is known by the own token."""
        if str(kind) != SubjectKind.PERSON.value or subject == call.principal.person_id:
            return
        if await directory.unknown(self.access.pool, subject):
            raise ApiError("FLOW-API-PERSON-UNKNOWN")

    async def _require_assignees(self, text: str) -> None:
        """Refuse a definition whose approvals name a role, group or person
        the installation does not know, or reach nobody (FLO-30)."""
        found = assignee_check.errors(await self._assignee_issues(text))
        if found:
            raise ApiError("FLOW-API-DEFINITION-INVALID", "see issues", issues=found)

    async def check_assignees(self, call: Call) -> tuple[int, Any]:
        """The editor's question about the assignees of a draft: findings
        with code, step, field and the kind and name of the assignee.

        Any author may ask, as with a plan: the answer says whether a named
        person or group is known and reaches an active person, never who is
        in a group (accepted in the addendum to ADR 0077)."""
        text = call.body.get("definition")
        if not isinstance(text, str) or len(text.encode()) > drafts.DEFINITION_MAX_BYTES:
            raise ApiError(
                "FLOW-API-INVALID-REQUEST",
                f"definition must be a string of at most {drafts.DEFINITION_MAX_BYTES} bytes",
            )
        return 200, {"issues": await self._assignee_issues(text)}

    async def plan_workflow(self, call: Call) -> tuple[int, Any]:
        text = str(_str(call.body, "definition"))
        registry = await self._registry()
        out = workflows.plan(text, registry, await self._plan_env(text))
        found = await self._assignee_issues(text)
        out["issues"] += found
        out["ok"] = out["ok"] and not assignee_check.errors(found)
        out["diff"] = None
        name = workflows.workflow_name(text)
        active = await self.deployments.active(name) if name else None
        if active is not None and not call.guard.allows(
            Action.VIEW_WORKFLOW, self._wf(active["folder"])
        ):
            active = None
        if out["ok"] and active is not None:
            out["diff"] = workflows.diff(active["definition"], text, registry, self.environment)
        out["version"] = None
        if out["ok"] and name and (active is not None or not await self.deployments.history(name)):
            # What an activation now would be called (ADR 0114); never for a
            # workflow the caller may not see.
            out["version"] = await self.versions.preview(
                name, text, out["definition_digest"], out["capabilities"]
            )
        out["values_withheld"] = self._withhold_values(call, text, out, active)
        # What a submission of this text would be (FLOW-092); read only.
        out["submission"] = await submission_preview.preview(self, call, text)
        return 200, out

    def _withhold_values(
        self, call: Call, text: str, out: dict[str, Any], active: dict[str, Any] | None
    ) -> bool:
        """The plan of a definition names the values of the environment it
        reads. Their content goes only to who could store this definition as
        a draft (the lock of a stored draft is on record): the right to edit
        drafts in the folder it names and in the folder of the active
        version. Everyone else gets the names and where they are used; the
        digests are those of the full lock."""
        lock = out.get("lock")
        if not isinstance(lock, dict):
            return False
        folders = {workflows.metadata(text)["folder"]}
        if active is not None:
            folders.add(active["folder"])
        if all(call.guard.allows(Action.EDIT_DRAFT, self._wf(f)) for f in folders):
            return False
        for component in ("governed", "values"):
            for entry in (lock.get(component) or {}).values():
                if isinstance(entry, dict):
                    entry.pop("value", None)
        return True

    async def diff_workflows(self, call: Call) -> tuple[int, Any]:
        old, new = str(_str(call.body, "old")), str(_str(call.body, "new"))
        return 200, workflows.diff(old, new, await self._registry(), self.environment)

    def require_draft_rights(
        self,
        call: Call,
        name: str,
        folder: str,
        history: list[dict[str, Any]],
        *,
        move: bool = False,
    ) -> None:
        """The right to store a draft of ``name`` in ``folder``: ``edit_draft``
        in that folder and in every folder the workflow lived in. A share of
        the workflow counts only while the folder stays its current one (the
        newest version's or the active one's) and never for a ``move``; a
        new folder needs the caller's own right everywhere, so a share never
        takes the workflow out of the owner's folder (FL-03, ADR 0156,
        points 3 and 8)."""
        lived = {str(h["folder"]) for h in history}
        current = {str(h["folder"]) for h in history[:1]}
        current |= {str(h["folder"]) for h in history if h["state"] == "active"}
        scope = name if not move and folder in current else ""
        for each in sorted(lived | {folder}):
            call.guard.require(Action.EDIT_DRAFT, self._wf(each, scope))

    def keep_check_folder(
        self, call: Call, name: str, folder: str, history: list[dict[str, Any]]
    ) -> None:
        """No workflow moves into or out of the check folder (ADR 0176). The
        refusal names the check folder only to whom sees the workflow;
        anybody else gets the refusal of the rights, as before."""
        if not history or in_check_folder(folder) == in_check_folder(str(history[0]["folder"])):
            return
        if call.guard.allows(Action.VIEW_WORKFLOW, self._wf(str(history[0]["folder"]), name)):
            raise ApiError(code("check_folder"))

    async def require_folder(self, call: Call, folder: str, history: list[dict[str, Any]]) -> None:
        """``metadata.folder`` names a folder that exists (ADR 0210): no typo
        creates a folder without a row, a binding or a display name. A
        folder the workflow lives in already stays valid, and the check
        folder exists by migration. Only who may edit drafts there learns
        that it is missing; anybody else gets the refusal of the rights."""
        if folder in {str(h["folder"]) for h in history} or in_check_folder(folder):
            return
        try:
            path = definition_folder(folder)
        except FolderError:
            return  # the definition check names it
        if not call.guard.allows(Action.EDIT_DRAFT, self._wf(folder)):
            return
        if not await self.access.exists(path):
            raise ApiError("FLOW-API-FOLDER-UNKNOWN", path)

    async def apply_workflow(self, call: Call, *, force_draft: bool = False) -> tuple[int, Any]:
        text = str(_str(call.body, "definition"))
        state = "draft" if force_draft else call.body.get("state", "active")
        if state not in ("active", "draft"):
            raise ApiError("FLOW-API-INVALID-REQUEST", "state must be active or draft")
        planned = workflows.plan(text, await self._registry(), await self._plan_env(text))
        if not planned["ok"]:
            await bundle_api.refuse_unmet(self, text, planned)
            raise ApiError("FLOW-API-DEFINITION-INVALID", "see issues", issues=planned["issues"])
        meta = workflows.metadata(text)
        # The folder of the definition and every folder the workflow lived in
        # before: a name cannot be taken over from a folder out of reach.
        history = await self.deployments.history(meta["name"])
        self.keep_check_folder(call, meta["name"], meta["folder"], history)
        await self.require_folder(call, meta["folder"], history)
        if state == "active":
            await self._require_assignees(text)
            folders = {meta["folder"]} | {h["folder"] for h in history}
            return 201, await self._activate(call, text, meta, sorted(folders))
        self.require_draft_rights(call, meta["name"], meta["folder"], history)
        # A block of an integration the person may not use (FLO-04-A4).
        drafts.require_block_rights(self, call, meta["folder"], planned)
        self._account_selectable(call, text)
        if await Recertification(self.access.pool).blocked(meta["folder"]):
            raise ApiError("FLOW-ACCESS-RECERT-OVERDUE", meta["folder"])  # T-21
        # Refused while another person holds the edit lock (FLO-04-A8).
        dep = await drafts.store(self, call, text, meta, planned)
        dep.pop("definition")
        return 201, dep

    # -- releases (WP5, ADR 0048) ---------------------------------------------------

    @property
    def _env(self) -> str:
        return self.environment.name

    @property
    def releases(self) -> Releases:
        return Releases(self.deployments.pool, self.access)

    def _release_target(self, release: dict[str, Any], reviewing: Iterable[str] = ()) -> Target:
        """``reviewing``: the persons who decide on the release (the caller and
        the person they act for); flow-control decides their own work under
        the four-eyes setting (ADR 0151, ADR 0205), so it is not refused
        here."""
        return workflow_target(
            release["folder"],
            release["environment"],
            authors=frozenset(authors_of(release) - set(reviewing)),
        ).replace(risk_level=release["risk_level"])

    async def prepare_only(self, call: Call, text: str) -> Prepared:
        """:func:`prepare` for the caller, as the submission does it; only
        reads (the preview of a submission uses it as well)."""
        return await prepare(
            text,
            registry=await self._registry(),
            environment=self.environment,
            deployments=self.deployments,
            access=self.access,
            submitter=call.principal.person_id,
            use_rights=call.guard.principal.use_rights,
            codetermination=self.codetermination,
            planner=self.interpreter,
        )

    async def _prepare(self, call: Call, text: str) -> Prepared:
        try:
            return await self.prepare_only(call, text)
        except ReleaseError as exc:
            if exc.issues is not None:
                raise ApiError(exc.code, exc.detail, issues=exc.issues) from exc
            planned = workflows.plan(text, await self._registry(), await self._plan_env(text))
            await bundle_api.refuse_unmet(self, text, planned)
            raise ApiError(exc.code, exc.detail, issues=planned["issues"]) from exc

    def _command_args(self, call: Call, text: str, **extra: Any) -> dict[str, Any]:
        return {
            "definition": text,
            "actor": self._actor(call),
            "person": call.principal.person_id,
            "service": call.principal.service,
            "use_rights": sorted(call.guard.principal.use_rights),
            "service_accounts": sorted(self._usable_accounts(call)),
            **extra,
        }

    async def _activate(
        self, call: Call, text: str, meta: dict[str, str], folders: list[str]
    ) -> Any:
        """Activation in the environment of the API: an approved release of
        exactly this deployment digest, the self approval of level G by an
        editor, or the adoption of a change outside the behaviour digest
        (SE-56 a). Every other change stays submitted; the active version
        keeps running (T-65)."""
        # Every folder the workflow lived in: a name cannot be taken over
        # from a folder out of reach. This is the editor's path; operators
        # activate an approved release by its id (activate_release).
        targets = [self._wf(f) for f in folders]
        for target in targets:
            call.guard.require(Action.EDIT_DRAFT, target)
        prepared = await self._prepare(call, text)
        responsibility_api.require_class(self, call, text)
        digest = prepared.planned["deployment_digest"]
        approved = await self.releases.approved(meta["name"], self.environment.name, digest)
        person = call.guard.principal.person_id
        if approved is not None:
            path = "approved"
            await responsibility_api.require_deputy(
                self, call, meta["name"], prepared.planned["capabilities"]
            )
            for target in targets:
                call.guard.require(
                    Action.SET_TRIGGER, target.replace(risk_level=approved["risk_level"])
                )
        elif prepared.change == "cosmetic" and person and not prepared.second_person:
            # SE-56 a; a deployer never activates, so only a person adopts.
            # Alone, the editor proposes the account (FLO-27-A5).
            self._account_selectable(call, text)
            path = "adopt"
        elif prepared.alone and person and not prepared.second_person:
            self._account_selectable(call, text)
            path = "self"
            for target in targets:
                call.guard.require(Action.SET_TRIGGER, target.replace(risk_level="G"))
        else:
            raise ApiError(
                "FLOW-RELEASE-APPROVAL-REQUIRED",
                f"level {prepared.assessment.level}",
                risk={**prepared.assessment.to_dict(), "slots": prepared.release["slots"]},
                change_class=prepared.change,
            )
        return await self.control.send(
            "activate",
            self._command_args(call, text, path=path, **note_and_label(call.body)),
            call.command,
        )

    async def submit_release(self, call: Call) -> tuple[int, Any]:
        text = str(_str(call.body, "definition"))
        express = call.body.get("express", False) is True
        note = note_and_label(call.body)["change_note"]
        deputy = responsibility_api.deputy_of_body(call.body)
        return await self._submit(call, text, express=express, note=note, deputy=deputy)

    async def _submit(  # noqa: PLR0913 - the facts of one submission
        self,
        call: Call,
        text: str,
        *,
        express: bool,
        note: str,
        deputy: str = "",
        restored_from: str = "",
    ) -> tuple[int, Any]:
        meta = workflows.metadata(text) if workflows.workflow_name(text) else None
        if meta is None:
            planned = workflows.plan(text, await self._registry(), await self._plan_env(text))
            raise ApiError("FLOW-API-DEFINITION-INVALID", "see issues", issues=planned["issues"])
        history = await self.deployments.history(meta["name"])
        folders = {meta["folder"]} | {h["folder"] for h in history}
        for folder in sorted(folders):
            call.guard.require(Action.EDIT_DRAFT, self._wf(folder))
        await self.require_folder(call, meta["folder"], history)
        prepared = await self._prepare(call, text)  # a definition that does not plan is a 422 here
        await self._require_assignees(text)
        # GV-20 and GV-18 (ADR 0167): the class within a build role of the
        # caller, owner and deputy two different active persons.
        responsibility_api.require_class(self, call, text)
        await responsibility_api.require_deputy(
            self, call, meta["name"], prepared.planned["capabilities"], deputy
        )
        # A subscriber sees its source and is of its data class (ADR 0119).
        await workflow_events.check_subscriber(
            text,
            self.deployments,
            lambda action, folder: call.guard.allows(action, self._wf(folder)),
        )
        self._account_selectable(call, text)
        if express and declared_account(load(text).data) is not None:
            # FLO-27-A4: a release naming a service account takes no express
            # path; the assigner of the account decides first (ADR 0152).
            raise ApiError("FLOW-RELEASE-EXPRESS-NOT-ALLOWED", SERVICE_ACCOUNT_SLOT)
        named: dict[str, str] = {"deputy": deputy} if deputy else {}
        if restored_from:
            named["restored_from"] = restored_from
        return 201, await self.control.send(
            "submit_release",
            self._command_args(call, text, express=express, change_note=note, **named),
            call.command,
        )

    async def activate_release(self, call: Call) -> tuple[int, Any]:
        release = await self._visible_release(call, Action.SET_TRIGGER)
        if release["state"] != "approved":
            raise ApiError("FLOW-API-CONFLICT", f"release is {release['state']}")
        if release["environment"] != self.environment.name:
            raise ApiError("FLOW-API-CONFLICT", "release of another environment")
        text = await self.releases.definition(release["id"])
        assert text is not None  # noqa: S101 - the release exists
        await responsibility_api.require_deputy(
            self, call, release["workflow"], release.get("capabilities") or []
        )
        return 201, await self.control.send(
            "activate",
            self._command_args(call, text, path="approved", **note_and_label(call.body)),
            call.command,
        )

    async def export_workflow(self, call: Call) -> tuple[int, Any]:
        """The bundle of the active deployment (AR-37): definition, digests,
        environment and the authors of its release. Importing it elsewhere is
        always a submission there (SE-12 c)."""
        name = call.params["name"]
        active = await self.deployments.active(name)
        if active is None:
            raise ApiError("FLOW-API-NOT-FOUND")
        call.guard.visible(Action.VIEW_WORKFLOW, self._wf(active["folder"]))
        release = await self.releases.active(name, self._env)
        authors = [] if release is None else [*release["authors"], release["submitter"]]
        return 200, {
            "kind": BUNDLE_KIND,
            "workflow": name,
            "environment": self._env,
            "definition": active["definition"],
            "definition_digest": active["definition_digest"],
            "deployment_digest": active["deployment_digest"],
            "authors": sorted({a for a in authors if a}),
        }

    async def promote_workflow(self, call: Call) -> tuple[int, Any]:
        body = call.body
        if body.get("kind") != BUNDLE_KIND:
            raise ApiError("FLOW-API-INVALID-REQUEST", "kind must be FlowBundle")
        source = str(_str(body, "environment"))
        if source not in ENVIRONMENTS:
            raise ApiError("FLOW-API-INVALID-REQUEST", "unknown environment")
        if source == self._env:
            raise ApiError("FLOW-PROMOTION-SAME-ENVIRONMENT", source)
        text = str(_str(body, "definition"))
        meta = workflows.metadata(text) if workflows.workflow_name(text) else None
        if meta is None or meta["name"] != body.get("workflow"):
            raise ApiError("FLOW-API-INVALID-REQUEST", "definition of another workflow")
        if validate_text(text).definition_digest != body.get("definition_digest"):
            raise ApiError("FLOW-PROMOTION-DIGEST-MISMATCH")
        folders = {meta["folder"]} | {
            h["folder"] for h in await self.deployments.history(meta["name"])
        }
        for folder in sorted(folders):
            call.guard.require(Action.EXECUTE_PROMOTION, self._wf(folder))
        authors = body.get("authors") or []
        if not isinstance(authors, list) or not all(isinstance(a, str) for a in authors):
            raise ApiError("FLOW-API-INVALID-REQUEST", "authors must be a list of texts")
        source_ref = {
            "environment": source,
            "definition_digest": body["definition_digest"],
            "deployment_digest": str(body.get("deployment_digest") or ""),
        }
        # GV-18 (ADR 0167): a promotion is a submission here; the deputy it
        # names is checked as with a submission and stored with it, so that
        # the release can be activated in an environment without a version.
        deputy = responsibility_api.deputy_of_body(body)
        if deputy:
            await responsibility_api.require_named_deputy(self, call, meta["name"], deputy)
        named = {"deputy": deputy} if deputy else {}
        args = self._command_args(call, text, authors=authors, **{"from": source_ref}, **named)
        return 201, await self.control.send("promote", args, call.command)

    async def confirm_promotion(self, call: Call) -> tuple[int, Any]:
        release = await self._visible_release(call, Action.CONFIRM_PROMOTION, review=True)
        if not release.get("promoted_from") or CONFIRM not in release["slots"]:
            raise ApiError("FLOW-API-CONFLICT", "nothing to confirm")
        decision = str(_str(call.body, "decision"))
        if decision not in {"approve", "reject"}:
            raise ApiError("FLOW-API-INVALID-REQUEST", "unknown decision")
        args = {
            "release": release["id"],
            "slot": CONFIRM,
            "decision": decision,
            "person": call.principal.person_id,
            "actor": self._actor(call),
        }
        return 200, await self.control.send("decide_release", args, call.command)

    async def rollback_workflow(self, call: Call) -> tuple[int, Any]:
        name = call.params["name"]
        digest = await self._rollback_digest(name, call.body)
        release = await self.releases.earlier(name, self._env, digest)
        if release is None:
            raise ApiError("FLOW-API-NOT-FOUND")
        target = self._release_target(release)
        call.guard.visible(Action.VIEW_WORKFLOW, target)
        call.guard.require(Action.SET_TRIGGER, target)
        args = {"workflow": name, "deployment_digest": digest, "actor": self._actor(call)}
        return 201, await self.control.send("rollback", args, call.command)

    async def _rollback_digest(self, name: str, body: dict[str, Any]) -> str:
        """The deployment digest a rollback names: itself, or by its version."""
        if ("version" in body) == ("deployment_digest" in body):
            raise ApiError("FLOW-API-INVALID-REQUEST", "name deployment_digest or version")
        if "deployment_digest" in body:
            return str(_str(body, "deployment_digest"))
        try:
            digest = await self.versions.deployment_digest(name, str(_str(body, "version")))
        except VersionError as exc:
            raise ApiError("FLOW-API-INVALID-REQUEST", str(exc)) from exc
        if digest is None:
            raise ApiError("FLOW-API-NOT-FOUND")
        return digest

    # -- bundles (ADR 0114) ---------------------------------------------------------

    async def export_bundle(self, call: Call) -> tuple[int, Any]:
        return await bundle_api.export_bundle(self, call)

    async def get_export_key(self, call: Call) -> tuple[int, Any]:
        return await bundle_api.get_export_key(self, call)

    async def list_publishers(self, call: Call) -> tuple[int, Any]:
        return await bundle_api.list_publishers(self, call)

    async def propose_publisher(self, call: Call) -> tuple[int, Any]:
        return await bundle_api.propose_publisher(self, call)

    async def decide_publisher(self, call: Call) -> tuple[int, Any]:
        return await bundle_api.decide_publisher(self, call)

    async def import_bundle(self, call: Call) -> tuple[int, Any]:
        return await bundle_api.import_bundle(self, call)

    async def clone_workflow(self, call: Call) -> tuple[int, Any]:
        return await bundle_api.clone_workflow(self, call)

    async def retire_workflow(self, call: Call) -> tuple[int, Any]:
        name = call.params["name"]
        dep = await self.deployments.active(name)
        if dep is None:
            raise ApiError("FLOW-API-NOT-FOUND")
        release = await self.releases.active(name, self._env)
        target = self._wf(dep["folder"]) if release is None else self._release_target(release)
        call.guard.visible(Action.VIEW_WORKFLOW, target)
        call.guard.require(Action.SET_TRIGGER, target)
        reason = str(_str(call.body, "reason")).strip()
        if not reason:
            raise ApiError("FLOW-API-INVALID-REQUEST", "a retirement needs a reason")
        args = {"workflow": name, "reason": reason, "actor": self._actor(call)}
        return 200, await self.control.send("retire", args, call.command)

    async def _visible_release(
        self, call: Call, action: Action, *, review: bool = False, slot: str = ""
    ) -> dict[str, Any]:
        """The release of the path if the caller may ``action`` it. ``review``:
        a decision on a slot, whose own-work rule flow-control applies under
        the four-eyes setting (ADR 0151, ADR 0205). A person an entry of the
        release names (ADR 0218) sees it and decides that entry (``slot``)
        without a role in the folder."""
        release_id = _int(call.params["release_id"], "release_id")
        assert release_id is not None  # noqa: S101 - path parameter
        release = await self.releases.get(release_id)
        if release is None:
            raise ApiError("FLOW-API-NOT-FOUND")
        acting = call.guard.principal
        named = await self._named_entries(call, release)
        if named and (
            action is Action.VIEW_WORKFLOW
            or (action is Action.APPROVE_RELEASE and review and slot in named)
        ):
            return release
        target = self._release_target(release, acting.persons() if review else ())
        # A right on the release lets its holder see it (break-glass, SE-27).
        if action is Action.VIEW_WORKFLOW or not call.guard.allows(action, target):
            call.guard.visible(Action.VIEW_WORKFLOW, self._release_target(release))
        if action is not Action.VIEW_WORKFLOW:
            call.guard.require(action, target)
        return release

    async def list_releases(self, call: Call) -> tuple[int, Any]:
        overdue = call.query.get("overdue", "false")
        if overdue not in {"true", "false"}:
            raise ApiError("FLOW-API-INVALID-REQUEST", "overdue must be true or false")
        rows = await self.releases.listing(
            call.query.get("workflow") or None, overdue=overdue == "true"
        )
        seen = [r for r in rows if call.guard.allows(Action.VIEW_WORKFLOW, self._release_target(r))]
        return 200, {"releases": seen}

    async def _before(self, release: dict[str, Any]) -> dict[str, Any] | None:
        """The deployment a release is compared with: the active one, or once
        the release itself is active, the one active before it."""
        active = await self.deployments.active(release["workflow"])
        if active is not None and active["definition_digest"] != release["definition_digest"]:
            return active
        for item in await self.deployments.history(release["workflow"]):
            if (
                item["state"] != "draft"
                and item["definition_digest"] != release["definition_digest"]
            ):
                return await self.deployments.get(item["id"])
        return None

    async def get_release(self, call: Call) -> tuple[int, Any]:
        release = await self._visible_release(call, Action.VIEW_WORKFLOW)
        # What the review shows (FL-06, FLO-07-A1): the changes against the
        # version active before, a text compare, the model-dependent steps,
        # and whether the caller is kept from reviewing their own version
        # (display only).
        after = await self.releases.definition(release["id"]) or ""
        before = await self._before(release)
        if before is not None and not call.guard.allows(
            Action.VIEW_WORKFLOW, self._wf(before["folder"], release["workflow"])
        ):
            before = None  # a folder the workflow left is out of reach (SE-16)
        old = None if before is None else str(before["definition"])
        release["review"] = {
            "changes": review_view.changes(
                None if old is None else load(old).data, load(after).data
            ),
            "compare": review_view.compare(old, after),
            # Steps whose value or condition comes from a model answer (FLO-45-A9).
            "model_dependent": review_view.model_dependent(after),
            # What the workflow does, in order (round 2, no. 9).
            "outline": review_view.outline(load(after).data) if after else [],
            # Folder triggers that will pick up the files already there.
            "existing_files": review_view.existing_files(
                None if old is None else load(old).data, load(after).data
            ),
            "version_before": None
            if before is None
            else await self.versions.known(release["workflow"], before["definition_digest"]),
        }
        on = await four_eyes.in_force(self.deployments.pool)
        release["self_review"] = review_view.self_review(
            release, call.principal.person_id or "", review_needs(release, four_eyes=on)
        )
        release["review"]["unfillable"] = await self._unfillable(release)
        release["evaluation"] = await self._evaluation(call, release, after)
        # Display only: the page offers "Aktivieren" to whom the guard of
        # POST /releases/{id}/activate lets through, and names the workflow
        # by its title.
        release["may_activate"] = call.guard.allows(
            Action.SET_TRIGGER, self._release_target(release)
        )
        meta = load(after).data.get("metadata") if after else None
        title = meta.get("title") if isinstance(meta, dict) else None
        release["title"] = title if isinstance(title, str) and title else release["workflow"]
        return 200, await self._release_names(release)

    async def _evaluation(
        self, call: Call, release: dict[str, Any], definition: str
    ) -> dict[str, Any] | None:
        """The test-set run the release gate asks for (ADR 0083, #262), for the
        review page; None without a model step. Display only: flow-control
        decides the gate, and ``may_start`` is the right of
        ``POST /releases/{id}/evaluation``."""
        llm = LlmControl(self.deployments.pool)
        lock = await self._lock_of(release["id"])
        key = evaluation_key(lock)
        if key is None:
            return None
        shown = review_view.evaluation(
            definition, lock, await llm.of_release(lock), await llm.latest(key)
        )
        if shown is not None:
            shown["may_start"] = call.guard.allows(Action.EDIT_DRAFT, self._release_target(release))
        return shown

    async def _lock_of(self, release_id: int) -> dict[str, Any] | None:
        lock: dict[str, Any] | None = await self.deployments.pool.fetchval(
            "SELECT lock FROM flow_api.releases WHERE id = $1", release_id
        )
        return lock

    async def _unfillable(self, release: dict[str, Any]) -> dict[str, str] | None:
        """The open slot ``service_account`` of a submitted release that no
        one can fill any more (round 2, no. 11): every person who holds
        ``assign`` for the account wrote the version or already decided
        another slot. Display only; the decision checks it again."""
        if release["state"] != "submitted" or SERVICE_ACCOUNT_SLOT not in release["slots"]:
            return None
        taken = [
            Decision(d["slot"], d["person"], d["decision"])
            for d in await self.releases.decisions(release["id"])
        ]
        if SERVICE_ACCOUNT_SLOT not in open_slots(release, [d.slot for d in taken]):
            return None
        account, persons = await self.releases.assigners(release["id"])
        able = [
            p
            for p in persons
            if not refusal(
                slots=release["slots"],
                authors=authors_of(release),
                decisions=taken,
                person=p,
                slot=SERVICE_ACCOUNT_SLOT,
                designated=True,
            )
        ]
        return None if able else {"slot": SERVICE_ACCOUNT_SLOT, "account": account}

    async def _release_names(self, release: dict[str, Any]) -> dict[str, Any]:
        """The display name of the directory next to the id of each person a
        release names (FLOW-108): ``name`` on a decision, ``submitter_name``
        on the release; a person without one is named by the id. Shown only
        to who may see the release, so no further right is read."""
        decisions = release.get("decisions") or []
        submitter = str(release.get("submitter") or "")
        names = await self._display_names(
            {str(d["person"]) for d in decisions if d.get("person")} | ({submitter} - {""})
        )
        release["decisions"] = [
            {**d, "name": names.get(str(d.get("person") or ""), str(d.get("person") or ""))}
            for d in decisions
        ]
        release["submitter_name"] = names.get(submitter, submitter)
        return release

    async def decide_release(self, call: Call) -> tuple[int, Any]:
        decision = str(_str(call.body, "decision"))
        slot = str(_str(call.body, "slot"))
        if decision not in {"approve", "reject"} or slot not in {
            "reviewer",
            "data_owner",
            "dpo",
            "works_council",
            SERVICE_ACCOUNT_SLOT,
            f"{ENTRY_SLOT}1",
            f"{ENTRY_SLOT}2",
        }:
            raise ApiError("FLOW-API-INVALID-REQUEST", "unknown slot or decision")
        reason = call.body.get("reason", "")
        if not isinstance(reason, str) or len(reason.strip()) > REASON_MAX:
            raise ApiError("FLOW-API-INVALID-REQUEST", f"reason: a text of at most {REASON_MAX}")
        if decision == "reject" and not reason.strip():
            # FL-06: a rejection names its reason (FLO-07-A5).
            raise ApiError("FLOW-API-INVALID-REQUEST", "a rejection needs a reason")
        if not slot.startswith(ENTRY_SLOT):
            # Every other slot is decided by a reviewer of the folder.
            call.guard.capable(Action.APPROVE_RELEASE)
        release = await self._visible_release(call, Action.APPROVE_RELEASE, review=True, slot=slot)
        acting = call.guard.principal
        args = {
            "release": release["id"],
            "slot": slot,
            "decision": decision,
            "reason": reason.strip(),
            # Acting for someone (SE-28): the slot is theirs, the deputy decides.
            "person": acting.person_id,
            "deputy": acting.acting_person,
            "actor": self._actor(call),
        }
        if await self._check_owner(call, slot, release["folder"]):
            args["check_owner"] = True
        if slot.startswith(ENTRY_SLOT):
            # ADR 0218: an entry may name groups and the reviewers of the folder.
            args["groups"] = await self._assignee_groups(call)
            args["reviewer"] = self._reviews(call, release)
        decided = await self.control.send("decide_release", args, call.command)
        return 200, await self._release_names(decided)

    def _reviews(self, call: Call, release: dict[str, Any]) -> bool:
        """Whether the caller is a reviewer of the release's folder; the own
        work is decided by flow-control under the four-eyes setting."""
        target = self._release_target(release, call.guard.principal.persons())
        return call.guard.allows(Action.APPROVE_RELEASE, target)

    async def _named_entries(self, call: Call, release: dict[str, Any]) -> set[str]:
        """The entry slots of ``release`` that name the person the caller
        decides as (ADR 0218): by id, by a group, as a designated person or
        as a reviewer of the folder. Empty for a release without entries."""
        approvers = release.get("approvers")
        if not approvers:
            return set()
        person = call.guard.principal.person_id
        if not person:
            return set()
        groups = await self._assignee_groups(call)
        folder = access_folder(release["folder"])
        roles = {"reviewer"} if self._reviews(call, release) else set()
        for kind in ("data_owner", "dpo"):
            if await self.access.designated(kind, person, folder):
                roles.add(kind)
        out = set()
        for slot in release["slots"]:
            entry = entry_of(str(slot), approvers)
            if entry is not None and entry.names(person=person, groups=groups, roles=roles):
                out.add(str(slot))
        return out

    async def _check_owner(self, call: Call, slot: str, folder: str) -> bool:
        """Whether the caller is check identity C deciding the data owner slot
        of a version in the check folder (FLO-20-A1; ADR 0176, addendum):
        the one designation the check folder knows. Never for a deputy."""
        return (
            slot == "data_owner"
            and access_folder(folder) == CHECK_FOLDER
            and not call.guard.principal.acting_person
            and call.guard.principal.check
            and await self.access.is_check_owner(call.principal)
        )

    async def evaluate_release(self, call: Call) -> tuple[int, Any]:
        release = await self._visible_release(call, Action.EDIT_DRAFT)
        args = {"release": release["id"], "actor": self._actor(call)}
        return 201, await self.control.send("evaluate_release", args, call.command)

    async def judge_version(self, call: Call) -> tuple[int, Any]:
        _body, version, items = await authoring.evaluated(self, call)
        for folder in {h["folder"] for h in await self.deployments.history(version["workflow"])}:
            call.guard.visible(Action.EDIT_DRAFT, self._wf(folder, version["workflow"]))
        args = {
            "workflow": version["workflow"],
            "definition_digest": version["definition_digest"],
            "items": items,
            "actor": self._actor(call),
        }
        return 201, await self.control.send("judge_version", args, call.command)

    async def release_evaluation(self, call: Call) -> tuple[int, Any]:
        release = await self._visible_release(call, Action.VIEW_WORKFLOW)
        lock = await self._lock_of(release["id"])
        evaluation = await LlmControl(self.deployments.pool).of_release(lock)
        if evaluation is None:
            raise ApiError("FLOW-API-NOT-FOUND")
        return 200, evaluation

    async def _evidence(self, call: Call, **where: Any) -> tuple[int, Any]:
        """SE-57: auditors and the data owner of the folder only. Whoever is
        neither gets the code of the missing role before anything is read;
        evidence of a folder out of reach is not found (SE-16)."""
        person = call.guard.principal.person_id
        auditor = capable(call.guard.principal, Action.VIEW_APPROVAL_EVIDENCE, call.guard.now)
        if not auditor and not await self.access.data_owner_anywhere(person):
            call.guard.capable(Action.VIEW_APPROVAL_EVIDENCE)
        rows = await self.releases.evidence(**where)
        if not rows:
            raise ApiError("FLOW-API-NOT-FOUND")
        target = self._wf(rows[0]["folder"])
        if not call.guard.allows(Action.VIEW_APPROVAL_EVIDENCE, target) and not (
            await self.access.designated("data_owner", person, target.folder)
        ):
            raise ApiError("FLOW-API-NOT-FOUND")
        return 200, {"evidence": rows}

    async def release_evidence(self, call: Call) -> tuple[int, Any]:
        release_id = _int(call.params["release_id"], "release_id")
        assert release_id is not None  # noqa: S101 - path parameter
        return await self._evidence(call, release_id=release_id)

    async def search_evidence(self, call: Call) -> tuple[int, Any]:
        key = str(call.query.get("key") or "")
        if not key:
            raise ApiError("FLOW-API-INVALID-REQUEST", "key is required")
        return await self._evidence(call, key=key)

    async def list_designations(self, call: Call) -> tuple[int, Any]:
        folder = self._folder_param(call.query.get("folder", "/"))
        call.guard.require(Action.MANAGE_BINDINGS, self._bindings_target(folder, self._env))
        return 200, {"designations": await self.access.designations(folder)}

    async def create_designation(self, call: Call) -> tuple[int, Any]:
        folder = self._folder_param(call.body.get("folder"))
        call.guard.require(Action.MANAGE_BINDINGS, self._bindings_target(folder, self._env))
        person = str(_str(call.body, "person"))
        await self._known_person(SubjectKind.PERSON.value, person, call)
        try:
            designation_id = await self.access.designate(
                str(_str(call.body, "kind")),
                person,
                folder,
                actor=self._actor(call),
            )
        except AccessStoreError as exc:
            raise ApiError("FLOW-API-ACCESS-CHANGE-REFUSED", exc.code) from exc
        return 201, {"id": designation_id}

    async def revoke_designation(self, call: Call) -> tuple[int, Any]:
        designation_id = _int(call.params["designation_id"], "designation_id")
        assert designation_id is not None  # noqa: S101 - path parameter
        folder = await self.access.designation_folder(designation_id)
        if folder is None:
            raise ApiError("FLOW-API-NOT-FOUND")
        call.guard.visible(Action.MANAGE_BINDINGS, self._bindings_target(folder, self._env))
        try:
            await self.access.revoke_designation(designation_id, actor=self._actor(call))
        except AccessStoreError as exc:
            raise ApiError("FLOW-API-ACCESS-CHANGE-REFUSED", exc.code) from exc
        return 200, {"id": designation_id, "revoked": True}

    # -- runs -----------------------------------------------------------------------

    async def _ensure_loaded(self, digest: str) -> None:
        """A run starts only from an active deployment (AR-05)."""
        dep = await self.deployments.by_digest(digest, active=True)
        if dep is None:
            raise ApiError("FLOW-API-NOT-ACTIVE", f"no active deployment with digest {digest}")
        if digest not in self.interpreter.workflows:
            load_deployment(self.interpreter, dep, digest)

    async def _start(self, call: Call, start: RunStart) -> Any:
        # A repeated run takes over the state of the earlier one instead (ADR 0246).
        args: dict[str, Any] = start_args(start) | {"notices": trace_notice.shown(call)}
        # OP-29: the run continues the trace of the request that starts it.
        span = tracing.current()
        if start.traceparent is None and span is not None:
            args["start"]["traceparent"] = span.header
        if start.run_mode == "caller":
            # The session token goes to flow-control over mTLS and is kept
            # nowhere here (SE-39 a); a service identity cannot start it.
            if call.principal.service or not call.principal.person_id:
                raise ApiError("FLOW-IDENTITY-SUBJECT-REFUSED", "no_person")
            args["subject_token"] = call.principal.token
        return await self.control.send("start", args, call.command)

    async def hand_over_run(self, call: Call) -> tuple[int, Any]:
        """SE-08, G4-14: the holder hands the run to another person, a deputy
        of the holder takes it over themselves, or flow-admin of the folder
        hands it to someone. The receiver continues with their own token and
        rights (reauth checks them)."""
        view = await self._visible_run(call)
        if view.run_mode != "caller" or view.state != "needs_reauth":
            raise ApiError("FLOW-API-HANDOVER-REFUSED", "not_waiting")
        person = call.principal.person_id
        if call.principal.service or not person:
            raise ApiError("FLOW-API-HANDOVER-REFUSED", "no_person")
        to = str(_str(call.body, "to"))
        holder = await self.access.run_holder(view.run_id, view.started_by)
        target = self._run(view)
        deputy_for = ""
        if person == holder:
            pass
        elif to == person and await self._deputy_of(holder, person, target.folder):
            deputy_for = holder
        else:
            admin = self._bindings_target(target.folder, self._env)
            call.guard.require(Action.MANAGE_BINDINGS, admin)
        try:
            await self.access.hand_over(
                view.run_id,
                from_person=holder,
                to_person=to,
                reason=str(_str(call.body, "reason")),
                handed_by=person,
                deputy_for=deputy_for,
                folder=target.folder,
            )
        except AccessStoreError as exc:
            raise ApiError("FLOW-API-HANDOVER-REFUSED", exc.code) from exc
        return 200, {"run_id": view.run_id, "holder": to}

    async def _deputy_of(self, delegator: str, person: str, folder: str) -> bool:
        found = await self.access.active_delegation(delegator, person, self._env)
        return found is not None and found.covers(folder)

    async def list_delegations(self, call: Call) -> tuple[int, Any]:
        person = call.principal.person_id
        rows = await self.access.delegations_of(person) if person else []
        return 200, {"delegations": plain(rows)}

    async def create_delegation(self, call: Call) -> tuple[int, Any]:
        acting = call.guard.principal
        if acting.service or not acting.person_id:
            raise ApiError("FLOW-API-DELEGATION-REFUSED", "no_person")
        folder = self._folder_param(call.body.get("folder"))
        delegator = str(call.body.get("delegator") or acting.person_id)
        if delegator != acting.person_id:
            # flow-admin names the deputy of a designated person (SE-28).
            call.guard.require(Action.MANAGE_BINDINGS, self._bindings_target(folder, self._env))
        try:
            until = dt.datetime.fromisoformat(str(_str(call.body, "until")))
        except ValueError as exc:
            raise ApiError("FLOW-API-INVALID-REQUEST", "until must be ISO 8601") from exc
        if until.tzinfo is None:
            raise ApiError("FLOW-API-INVALID-REQUEST", "until needs a time zone")
        try:
            delegation_id = await self.access.create_delegation(
                actor=acting,
                delegator=delegator,
                delegate=str(_str(call.body, "delegate")),
                folder=folder,
                environment=self._env,
                until=until,
                reason=str(_str(call.body, "reason")),
            )
        except AccessStoreError as exc:
            raise ApiError(
                "FLOW-API-DELEGATION-REFUSED", exc.code, **self.access.refusal(exc.code)
            ) from exc
        return 201, {"id": delegation_id}

    async def end_delegation(self, call: Call) -> tuple[int, Any]:
        delegation_id = _int(call.params["delegation_id"], "delegation_id")
        assert delegation_id is not None  # noqa: S101 - path parameter
        found = await self.access.delegation(delegation_id)
        person = call.principal.person_id
        if found is None:
            raise ApiError("FLOW-API-NOT-FOUND")
        if person not in {found["delegator"], found["delegate"]} or not person:
            call.guard.visible(
                Action.MANAGE_BINDINGS, self._bindings_target(str(found["folder"]), self._env)
            )
        try:
            await self.access.end_delegation(delegation_id, actor=self._actor(call))
        except AccessStoreError as exc:
            raise ApiError(
                "FLOW-API-DELEGATION-REFUSED", exc.code, **self.access.refusal(exc.code)
            ) from exc
        return 200, {"id": delegation_id, "ended": True}

    async def renew_delegation(self, call: Call) -> tuple[int, Any]:
        delegation_id = _int(call.params["delegation_id"], "delegation_id")
        assert delegation_id is not None  # noqa: S101 - path parameter
        acting = call.guard.principal
        if acting.service or not acting.person_id:
            raise ApiError("FLOW-API-DELEGATION-REFUSED", "no_person")
        found = await self.access.delegation(delegation_id)
        if found is None:
            raise ApiError("FLOW-API-NOT-FOUND")
        if acting.person_id not in {found["delegator"], found["delegate"]}:
            call.guard.visible(
                Action.MANAGE_BINDINGS, self._bindings_target(str(found["folder"]), self._env)
            )
        try:
            until = dt.datetime.fromisoformat(str(_str(call.body, "until")))
        except ValueError as exc:
            raise ApiError("FLOW-API-INVALID-REQUEST", "until must be ISO 8601") from exc
        if until.tzinfo is None:
            raise ApiError("FLOW-API-INVALID-REQUEST", "until needs a time zone")
        try:
            new_id = await self.access.renew_delegation(delegation_id, actor=acting, until=until)
        except AccessStoreError as exc:
            raise ApiError(
                "FLOW-API-DELEGATION-REFUSED", exc.code, **self.access.refusal(exc.code)
            ) from exc
        return 201, {"id": new_id, "renews": delegation_id}

    # -- break-glass and support view (SE-27, SE-55; ADR 0060) ----------------------

    def _emergency_error(self, exc: EmergencyError) -> ApiError:
        return ApiError("FLOW-API-EMERGENCY-REFUSED", exc.code)

    async def list_breakglass(self, call: Call) -> tuple[int, Any]:
        acting = call.guard.principal
        audits = capable(acting, Action.AUDIT, call.guard.now)
        if not audits and RealmRole.BREAKGLASS.value not in acting.roles:
            raise ApiError(code("no_role"))
        rows = await self.emergency.activations(None if audits else acting.person_id)
        return 200, {"activations": rows}

    async def activate_breakglass(self, call: Call) -> tuple[int, Any]:
        acting = call.guard.principal
        if RealmRole.BREAKGLASS.value not in acting.roles:
            raise ApiError(code("no_role"))
        if acting.service or not acting.person_id or acting.deputy_for:
            raise ApiError("FLOW-API-EMERGENCY-REFUSED", "person_required")
        minutes = _int(call.body.get("minutes"), "minutes")
        try:
            row = await self.emergency.activate(
                acting.person_id,
                reason=str(_str(call.body, "reason")),
                minutes=minutes or 0,
                actor=self._actor(call),
            )
        except EmergencyError as exc:
            raise self._emergency_error(exc) from exc
        return 201, row

    async def confirm_breakglass(self, call: Call) -> tuple[int, Any]:
        acting = call.guard.principal
        if not {RealmRole.ADMIN.value, RealmRole.BREAKGLASS.value} & acting.roles:
            raise ApiError(code("no_role"))
        if acting.service or not acting.person_id or acting.deputy_for:
            raise ApiError("FLOW-API-EMERGENCY-REFUSED", "person_required")
        activation = _int(call.params["activation_id"], "activation_id")
        assert activation is not None  # noqa: S101 - path parameter
        try:
            row = await self.emergency.confirm_payload(
                activation,
                confirmer=acting.person_id,
                reason=str(_str(call.body, "reason")),
                actor=self._actor(call),
                # As flow-control recorded it; on while nothing is (ADR 0205).
                four_eyes=await four_eyes.in_force(self.deployments.pool),
            )
        except EmergencyError as exc:
            raise self._emergency_error(exc) from exc
        return 200, row

    async def end_breakglass(self, call: Call) -> tuple[int, Any]:
        activation = _int(call.params["activation_id"], "activation_id")
        assert activation is not None  # noqa: S101 - path parameter
        try:
            await self.emergency.end(
                activation, person=call.principal.person_id, actor=self._actor(call)
            )
        except EmergencyError as exc:
            raise ApiError("FLOW-API-NOT-FOUND") from exc
        return 200, {"id": activation, "ended": True}

    async def open_support_view(self, call: Call) -> tuple[int, Any]:
        """SE-55: the folder role support, a service or owner run of the
        folder, a data class up to the installation's bound, a reason."""
        view = await self._visible_run(call)
        target = self._run(view)
        decision = call.guard.decide(Action.VIEW_SERVICE_PAYLOAD, target)
        if not decision.allowed or "justification" not in decision.obligations:
            raise ApiError(code(decision.reason if not decision.allowed else "no_role"))
        acting = call.guard.principal
        if acting.service or not acting.person_id or acting.deputy_for:
            raise ApiError("FLOW-API-EMERGENCY-REFUSED", "person_required")
        data_class = await self._run_data_class(view)
        if not class_allowed(data_class, self.support_max_class):
            raise ApiError("FLOW-API-EMERGENCY-REFUSED", "data_class")
        try:
            row = await self.emergency.open_support_view(
                person=acting.person_id,
                run_id=view.run_id,
                folder=target.folder,
                data_class=data_class,
                reason=str(_str(call.body, "reason")),
                actor=self._actor(call),
            )
        except EmergencyError as exc:
            raise self._emergency_error(exc) from exc
        return 201, row

    async def _run_data_class(self, view: Any) -> str:
        """The data class of the definition the run was started from; the
        highest class when it cannot be found, so nothing opens by mistake."""
        row = await self.access.pool.fetchrow(
            # A run names its deployment digest; one started before spec
            # change 32 the digest of its definition.
            "SELECT definition FROM flow_api.deployments"
            " WHERE deployment_digest = $1 OR definition_digest = $1"
            " ORDER BY id DESC LIMIT 1",
            view.deployment_digest,
        )
        if row is None:
            return DATA_CLASSES[-1]
        spec = load(row["definition"]).data.get("spec") or {}
        value = spec.get("data_class") if isinstance(spec, dict) else None
        return str(value) if value in DATA_CLASSES else DATA_CLASSES[-1]

    async def support_report(self, call: Call) -> tuple[int, Any]:
        raw = call.query.get("month") or dt.datetime.now(dt.UTC).strftime("%Y-%m")
        try:
            month = dt.date.fromisoformat(f"{raw}-01")
        except ValueError as exc:
            raise ApiError("FLOW-API-INVALID-REQUEST", "month must be YYYY-MM") from exc
        return 200, await self.emergency.support_report(month)

    async def reauth_run(self, call: Call) -> tuple[int, Any]:
        """The holder of a ``caller`` run (who started it, or received it by
        hand-over) continues it with the token of this request (SE-08)."""
        view = await self._visible_run(call)
        call.guard.require(Action.START_WORKFLOW, self._run(view))
        holder = await self.access.run_holder(view.run_id, view.started_by)
        if call.principal.service or call.principal.person_id != holder:
            raise ApiError("FLOW-IDENTITY-SUBJECT-REFUSED", "other_person")
        return 200, await self.control.send(
            "reauth",
            {
                "run_id": view.run_id,
                "person": call.principal.person_id,
                "subject_token": call.principal.token,
            },
            call.command,
        )

    async def start_run(self, call: Call) -> tuple[int, Any]:
        if call.body.get("channel") != conversation.CHANNEL:
            return await self._start_run(call)
        try:
            return await self._start_run(call)
        except ApiError as exc:
            if not (exc.code in HIDDEN_CODES or exc.code.startswith("FLOW-ACCESS-")):
                raise
            # FLO-39-A2: from a conversation, a workflow that does not exist,
            # is not shared with the person, is not released or is not
            # startable there gets one answer; none of them names more.
            raise ApiError("FLOW-CONVERSATION-NOT-STARTABLE") from exc

    async def _start_run(self, call: Call) -> tuple[int, Any]:
        unknown = sorted(set(call.body) - START_FIELDS)
        if unknown:
            raise ApiError("FLOW-API-INVALID-REQUEST", f"unknown fields {unknown}")
        name = str(_str(call.body, "workflow"))
        data = call.body.get("input", {})
        if not isinstance(data, dict):
            raise ApiError("FLOW-API-INVALID-REQUEST", "input must be an object")
        channel = call.body.get("channel")
        if channel is not None and channel != conversation.CHANNEL:
            raise ApiError("FLOW-API-INVALID-REQUEST", "channel is conversation or absent")
        from_conversation = channel == conversation.CHANNEL
        origin = _conversation_origin(call.body.get("origin"), from_conversation=from_conversation)
        if from_conversation and (call.principal.service or not call.principal.person_id):
            raise ApiError("FLOW-CONVERSATION-PERSON-ONLY")
        dep = await self.deployments.active(name)
        if dep is None:
            history = await self.deployments.history(name)
            if history and call.guard.allows(
                Action.VIEW_WORKFLOW, self._wf(history[0]["folder"], name)
            ):
                raise ApiError("FLOW-API-NOT-ACTIVE", name)
            raise ApiError("FLOW-API-NOT-FOUND")
        call.guard.visible(Action.VIEW_WORKFLOW, self._wf(dep["folder"], name))
        call.guard.require(Action.START_WORKFLOW, self._wf(dep["folder"], name))
        await self._ensure_loaded(dep["deployment_digest"])
        workflow = self.interpreter.workflows[dep["deployment_digest"]]
        if from_conversation and not conversation.startable(workflow.data):
            # Only the release opens a workflow for the conversation (FL-26).
            raise ApiError("FLOW-CONVERSATION-NOT-STARTABLE", name)
        event = {
            "id": str(uuid.uuid4()),
            "source": conversation.SOURCE if from_conversation else "urn:papaia:flow:api",
            "type": conversation.CHANNEL if from_conversation else "manual",
            "time": dt.datetime.now(dt.UTC).isoformat(),
            "data": data,
            # Who started the run, by person id only (ADR 0104): the same
            # value the run keeps as started_by; no name, no mail address.
            "started_by": call.principal.person_id or None,
        }
        if origin is not None:
            event["conversation_origin"] = origin
        # The run acts as its declared account or as the person who started
        # it (FL-14, D-06); a module that started it for the person is the
        # initiator, never the identity.
        azp = call.principal.azp
        by_hand = not call.principal.service and (not azp or names.is_flow_client(azp))
        trigger = "manual" if by_hand else "module"
        if not from_conversation:
            _check_start(workflow.data, name, data, by_hand=by_hand)
        if trigger == "module" and not from_conversation:
            # The origin another module names ("Studio / <App>") stays with the run.
            label = relay_routes.origin_label(call.headers.get(relay_routes.ORIGIN_HEADER))
            if label is not None and azp in relay_routes.clients():
                event["origin"] = label
        try:
            start = self.interpreter.run_start(
                workflow,
                event,
                trigger=conversation.TRIGGER if from_conversation else trigger,
                started_by=call.principal.person_id,
                initiator_azp=azp,
            )
        except RunIdentityError as exc:
            raise ApiError(exc.code, exc.reason) from exc
        return 201, await self._start(call, start)

    async def start_webhook(self, call: Call) -> tuple[int, Any]:
        """A webhook called with a person's token (FLO-28-A4 a, ADR 0169).

        Issuer, audience and expiry of the token were checked like on every
        call (401 without a valid one). The run acts as the person of the
        token, never as a service account; the token goes to flow-control
        for the check of the person's delegation and is stored nowhere. Only
        a workflow with the trigger ``webhook@1`` answers; any other is 404
        like one that does not exist."""
        if call.principal.service or not call.principal.person_id:
            raise ApiError("FLOW-WEBHOOK-PERSON-ONLY")
        unknown = sorted(set(call.body) - {"input"})
        if unknown:
            raise ApiError("FLOW-API-INVALID-REQUEST", f"unknown fields {unknown}")
        name = call.params["name"]
        data = call.body.get("input", {})
        if not isinstance(data, dict):
            raise ApiError("FLOW-API-INVALID-REQUEST", "input must be an object")
        dep = await self.deployments.active(name)
        if dep is None:
            raise ApiError("FLOW-API-NOT-FOUND")
        target = self._wf(dep["folder"], name)
        call.guard.visible(Action.VIEW_WORKFLOW, target)
        call.guard.require(Action.START_WORKFLOW, target)
        await self._ensure_loaded(dep["deployment_digest"])
        workflow = self.interpreter.workflows[dep["deployment_digest"]]
        triggers = (workflow.data.get("spec") or {}).get("triggers") or []
        hook = next((t for t in triggers if t.get("type") == PERSON_WEBHOOK), None)
        if hook is None:
            raise ApiError("FLOW-API-NOT-FOUND")
        schema = hook.get("input_schema")
        errors = forms.field_errors(dict(schema) if schema else {"type": "object"}, data)
        if errors:
            raise ApiError("FLOW-RUN-INPUT-INVALID", name, errors=errors)
        event = {
            "id": str(uuid.uuid4()),
            "source": "urn:papaia:flow:webhook",
            "type": "webhook",
            "time": dt.datetime.now(dt.UTC).isoformat(),
            "data": data,
            "started_by": call.principal.person_id,
        }
        try:
            start = self.interpreter.run_start(
                workflow,
                event,
                trigger="webhook",
                started_by=call.principal.person_id,
                initiator_azp=call.principal.azp,
            )
        except RunIdentityError as exc:
            raise ApiError(exc.code, exc.reason) from exc
        return 201, await self._start(call, start)

    async def workflow_input_schema(self, call: Call) -> tuple[int, Any]:
        """What a start of the workflow takes (FL-22). A workflow that does
        not exist, is not active or is not startable by the caller gets one
        answer (403), so nothing about it is confirmed."""
        refused = ApiError("FLOW-API-FORBIDDEN", "workflow")
        dep = await self.deployments.active(str(call.params["name"]))
        if dep is None:
            raise refused
        target = self._wf(dep["folder"])
        if not (
            call.guard.allows(Action.VIEW_WORKFLOW, target)
            and call.guard.allows(Action.START_WORKFLOW, target)
        ):
            raise refused
        return 200, {
            "workflow": dep["workflow"],
            "version": dep.get("version"),
            "digest": dep["deployment_digest"],
            "input_schema": _start_schema(load(dep["definition"]).data),
        }

    async def signal_workflow(self, call: Call) -> tuple[int, Any]:
        """A signal from a form or a system (FA-35, ADR 0095): it wakes only
        runs of this workflow, and only who may start the workflow sends it.
        What a client may send here is its rule (``relay_routes.SIGNAL_RULES``)."""
        signal = str(_str(call.body, "signal"))
        refusal = relay_routes.signal_rule(call.principal.azp).refusal(signal, call.body)
        if refusal is not None:
            raise ApiError("FLOW-SIGNAL-CLIENT-REFUSED", refusal)
        name = call.params["name"]
        if "run_id" in call.body:
            return await self._signal_run(call, name, _run_number(call.body["run_id"]))
        dep = await self.deployments.active(name)
        if dep is None:
            raise ApiError("FLOW-API-NOT-FOUND")
        call.guard.visible(Action.VIEW_WORKFLOW, self._wf(dep["folder"], name))
        call.guard.require(Action.START_WORKFLOW, self._wf(dep["folder"], name))
        args = {
            "workflow": name,
            "signal": str(_str(call.body, "signal")),
            "correlation": str(_str(call.body, "correlation")),
            "payload": call.body.get("payload", {}),
        }
        return 200, await self.control.send("signal", args, call.command)

    async def _signal_run(self, call: Call, name: str, run_id: int) -> tuple[int, Any]:
        """A signal for one run of the caller (ADR 0238). The run decides
        before the workflow does: a run that is not hers, does not exist or
        has ended is ``gone``, whether or not there is such a workflow, so the
        answer tells nothing about runs or workflows of others. Only a signal
        that wakes goes to flow-control and into the governance chain."""
        signal, correlation = str(_str(call.body, "signal")), str(_str(call.body, "correlation"))
        person = call.principal.person_id
        target = await self.layer.signal_target(
            run_id, signal, correlation, workflow=name, person=person
        )
        if target is None:
            log.info("signal for one run: gone")
            return 200, {"workflow": name, "signal": signal, "woken": [], "result": "gone"}
        # A switched-off workflow finishes its runs: the folder is the run's then.
        dep = await self.deployments.active(name)
        place = self._wf(dep["folder"] if dep is not None else target.folder, name)
        call.guard.visible(Action.VIEW_WORKFLOW, place)
        call.guard.require(Action.START_WORKFLOW, place)
        if not target.waiting:
            log.info("signal for one run: not_waiting_yet")
            raise ApiError("FLOW-SIGNAL-NOT-WAITING-YET", result="not_waiting_yet")
        args = {
            "workflow": name,
            "signal": signal,
            "correlation": correlation,
            "payload": call.body.get("payload", {}),
            "run_id": target.run_id,
            "person": person,
        }
        return 200, await self.control.send("signal", args, call.command)

    def _run(self, view: Any) -> Any:
        return run_target(
            view.folder, view.started_by, view.run_mode, self.environment.name, view.workflow
        )

    async def my_tasks(self, call: Call) -> tuple[int, Any]:
        """Shared task items of the caller (review panel item 8): runs that
        wait for a decision the caller may make, own runs that need a new
        sign-in, release slots the caller may decide. No run data."""
        return 200, {"format": TASK_FORMAT, "tasks": ordered(await self._task_items(call))}

    async def my_tasks_summary(self, call: Call) -> tuple[int, Any]:
        """The count of the same list (FL-23, PLT-81)."""
        items = ordered(await self._task_items(call))
        return 200, task_summary(items, dt.datetime.now(dt.UTC))

    async def _task_items(self, call: Call) -> list[TaskItem]:
        person = call.principal.person_id
        items: list[TaskItem] = []
        for r in await self.layer.runs(state="needs_review", limit=TASK_SCAN):
            if call.guard.allows(Action.RESOLVE_REVIEW, self._run(r)):
                items.append(run_item(r, "run_review"))
        if person:
            # Approval tasks belong to their assignees (ADR 0077); a step
            # with a form is a form to fill in (FL-09).
            waits = await self.layer.waits("approval")
            with_form = {
                (w.run_id, w.position)
                for w in waits
                if isinstance(w.config, Mapping) and isinstance(w.config.get("form"), Mapping)
            }
            # A step served by a Studio app lists as such (FL-24).
            apps = {(w.run_id, w.position): studio_app_of(w.config) for w in waits}
            groups, roles = await self._assignee(call)
            # What flow-control follows, as it recorded it (ADR 0151, ADR 0205).
            followed = await four_eyes.in_force(self.deployments.pool)
            mine = await self._approvals().open_for(person, groups, roles, four_eyes=followed)
            for task in mine:
                # Tasks of check runs belong to the check persons, and they
                # have no other (ADR 0176).
                if in_check_folder(str(task["folder"])) != call.guard.principal.check:
                    continue
                place = (task["run_id"], task["position"])
                items.append(
                    approval_item(
                        task,
                        form=place in with_form,
                        app_ref=apps.get(place),
                        escalated=task["escalated"],
                    )
                )
            items += await self._deputy_tasks(
                person, {i.id for i in items}, with_form, apps, four_eyes=followed
            )
            for r in await self.layer.runs(state="needs_reauth", limit=TASK_SCAN):
                if r.started_by == person:
                    items.append(run_item(r, "run_reauth"))
            for release in await self.releases.listing():
                items += await self._release_tasks(call, release, person, followed)
        return items

    async def _deputy_tasks(
        self,
        deputy: str,
        listed: set[str],
        with_form: set[tuple[int, int]],
        apps: Mapping[tuple[int, int], str | None],
        *,
        four_eyes: bool = True,
    ) -> list[TaskItem]:
        """The approvals of the persons ``deputy`` stands in for, within the
        period of the deputy record and its folder only (FLO-41-A5, N-08,
        ADR 0175). Assigned to the delegator by name, through the delegator's
        groups or roles of the directory, never through the deputy's own.
        While ``four_eyes`` is on a run the deputy or the delegator started
        is never theirs to decide (FL-16), so it is not listed (ADR 0205)."""
        items: list[TaskItem] = []
        for found in await self.access.in_force_for_deputy(deputy, self.environment.name):
            delegator = str(found["delegator"])
            groups, roles = await self._directory_assignee(delegator)
            tasks = await self._approvals().open_for(delegator, groups, roles, four_eyes=four_eyes)
            for task in tasks:
                tid = f"flow:approval:{task['id']}"
                if (
                    tid in listed
                    or (four_eyes and task["started_by"] in {deputy, delegator})
                    or not within(_access_folder(task["folder"]), str(found["folder"]))
                ):
                    continue
                place = (task["run_id"], task["position"])
                items.append(
                    approval_item(
                        task,
                        form=place in with_form,
                        app_ref=apps.get(place),
                        deputy_for=delegator,
                    )
                )
                listed.add(tid)
        return items

    # -- built-in forms (FL-09) ---------------------------------------------------------

    async def list_forms(self, call: Call) -> tuple[int, Any]:
        """Form triggers of active workflows the caller may see and start."""
        out = []
        active = await self.deployments.all_active()
        await self.versions.annotate(active)
        for dep in active:
            target = self._wf(dep["folder"])
            if not (
                call.guard.allows(Action.VIEW_WORKFLOW, target)
                and call.guard.allows(Action.START_WORKFLOW, target)
            ):
                continue
            described = forms.describe(
                load(dep["definition"]).data,
                digest=dep["deployment_digest"],
                version=dep.get("version"),
            )
            if described is not None:
                out.append(described)
        return 200, {"forms": out}

    async def submit_form(self, call: Call) -> tuple[int, Any]:
        """FLO-10-A2/A3: a person fills in a form. A form that does not exist,
        is not shared with the person or has no form trigger gets one answer
        (403); a submission that does not fit gets 422 per field and starts
        nothing."""
        unknown = sorted(set(call.body) - {"input"})
        if unknown:
            raise ApiError("FLOW-API-INVALID-REQUEST", f"unknown fields {unknown}")
        person = call.principal.person_id
        if call.principal.service or not person:
            raise ApiError("FLOW-API-FORBIDDEN", "a form is filled in by a person")
        refused = ApiError("FLOW-API-FORBIDDEN", "form")
        dep = await self.deployments.active(str(call.params["name"]))
        if dep is None:
            raise refused
        target = self._wf(dep["folder"])
        if not (
            call.guard.allows(Action.VIEW_WORKFLOW, target)
            and call.guard.allows(Action.START_WORKFLOW, target)
        ):
            raise refused
        await self._ensure_loaded(dep["deployment_digest"])
        workflow = self.interpreter.workflows[dep["deployment_digest"]]
        trigger = forms.form_trigger(workflow.data)
        if trigger is None:
            raise refused
        value = call.body.get("input")
        schema = trigger.get("input_schema") or {"type": "object"}
        errors = forms.field_errors(schema, value)
        if errors or not isinstance(value, dict):
            raise ApiError("FLOW-FORM-INVALID", "form", errors=errors)
        event = {
            "id": str(uuid.uuid4()),
            "source": "urn:papaia:flow:form",
            "type": "form",
            "time": dt.datetime.now(dt.UTC).isoformat(),
            "data": forms.submitted(value),
            "started_by": person,
        }
        try:
            start = self.interpreter.run_start(
                workflow,
                event,
                trigger="form",
                started_by=person,
                initiator_azp=call.principal.azp,
            )
        except RunIdentityError as exc:
            raise ApiError(exc.code, exc.reason) from exc
        return 201, await self._start(call, start)

    # -- approval tasks and calendars (ADR 0077) ----------------------------------

    def _approvals(self) -> Approvals:
        return Approvals(self.access.pool, self.layer, self._env)

    async def _directory_assignee(self, person: str) -> tuple[list[str], list[str]]:
        """Groups and roles of ``person`` as the directory records them; a
        directory that records no roles names none (the delegator's token
        is not at hand)."""
        known = await standing(self.access.pool, person)
        if known is None or not known.active:
            return [], []
        return sorted(known.groups - {CHECK_GROUP}), sorted(known.roles or ())

    async def _assignee(self, call: Call) -> tuple[list[str], list[str]]:
        """Groups and roles of the assignee (addendum to ADR 0077): the
        caller's own, or for a deputy those of the delegator from the
        directory (SE-28). Roles come from the directory where it records
        them (the bundled provider), else from the signed token; never from
        a request field. The check group belongs to the check identities
        alone, and they hold no role (ADR 0176)."""
        access = call.guard.principal
        if access.acting_person:
            return await self._directory_assignee(access.person_id)
        groups = await self._assignee_groups(call)
        if access.check:
            return groups, []
        known = await standing(self.access.pool, access.person_id)
        if known is not None and known.roles is not None:
            return groups, sorted(known.roles)
        return groups, sorted(call.principal.roles)

    async def _assignee_groups(self, call: Call) -> list[str]:
        """Groups of the assignee: the caller's own from the token, or for a
        deputy those of the delegator from the person directory (SE-28). The
        check group belongs to the check identities alone (ADR 0176)."""
        access = call.guard.principal
        if access.check:
            # A check identity's tasks are those of the check group, whatever
            # other group its token names, and a person sees a group task only
            # when the signed token names the group: without it, a refusal in
            # plain text, never a silent empty task list (FLO-20, FLO-30).
            if CHECK_GROUP not in call.principal.groups:
                raise ApiError(
                    "FLOW-CHECK-GROUP-MISSING",
                    f"claim {self.verifier.mapping.groups}: no {CHECK_GROUP}",
                )
            return [CHECK_GROUP]
        if not access.acting_person:
            return sorted(call.principal.groups - {CHECK_GROUP})
        rows = await self.access.pool.fetch(
            "SELECT group_name FROM flow_directory.memberships WHERE person_id = $1",
            access.person_id,
        )
        return [r["group_name"] for r in rows]

    async def _task_for(self, call: Call) -> dict[str, Any]:
        task_id = _int(call.params["task"], "task")
        row = await self.access.pool.fetchrow(
            "SELECT * FROM flow_api.approval_tasks WHERE id = $1", task_id
        )
        person = call.guard.principal.person_id
        groups, roles = await self._assignee(call)
        assigned = (
            row is not None
            and assigned_as(row, person=person, groups=groups, roles=roles) is not None
        )
        # Tasks of others are not even confirmed to exist (SE-10): an unknown
        # task and one of others get the same 403 (FLO-09-A2). A task that
        # names the person, or a group of theirs by its full path, is theirs
        # to open without a role on the folder; a short group name or a role
        # matches several entries and needs one (ADR 0077, addendum 3).
        if not assigned:
            raise ApiError("FLOW-APPROVAL-NOT-ASSIGNED")
        if not (
            named_exactly(row, person=person or "", groups=groups)
            or call.guard.allows(Action.VIEW_WORKFLOW, self._wf(row["folder"]))
        ):
            # The task is the person's and stands in their list: the reason
            # they cannot open it is said, it confirms nothing new.
            raise ApiError("FLOW-APPROVAL-FOLDER-ROLE")
        return dict(row)

    async def get_approval(self, call: Call) -> tuple[int, Any]:
        task = await self._task_for(call)
        approvals = self._approvals()
        added = (await approvals.added_by_stages([task["id"]])).get(task["id"], [])
        # Reading a task is not delegable (DELEGABLE_OPS): person and groups
        # are both the caller's own, so the badge names the caller.
        person = call.guard.principal.person_id
        groups, roles = await self._assignee(call)
        escalated = escalated_for(person, groups, added, roles=roles)
        config: Any = None
        for wait in await self.layer.waits("approval"):
            if (wait.run_id, wait.position) == (task["run_id"], task["position"]):
                config = wait.config
        # A task opened again after its decision says who decided and when,
        # instead of offering the decision once more.
        decided: dict[str, Any] = {}
        if task["state"] != "open":
            voters = await self.access.pool.fetch(
                "SELECT person FROM flow_api.approval_votes"
                " WHERE task_id = $1 AND outcome = $2 ORDER BY decided_at",
                task["id"],
                task["decision"],
            )
            people = [str(v["person"]) for v in voters]
            names = await self._display_names(set(people))
            decided = {
                "decision": task["decision"],
                "decided_at": plain(task["decided_at"]),
                "decided_by": [names.get(p, "") for p in people],
            }
        starter = str(task["started_by"] or "")
        return 200, {
            **decided,
            "task": task["id"],
            "run_id": task["run_id"],
            # Who asks and since when: the least a person needs to decide,
            # also where the step names no details. The name as the
            # directory shows it; a run nobody started by hand names nobody.
            "started_by_name": (await self._display_names({starter})).get(starter, ""),
            "since": plain(task["since"]),
            "workflow": task["workflow"],
            "folder": task["folder"],
            "state": task["state"],
            "title": task["title"],
            "outcomes": task["outcomes"],
            "quorum": task["quorum"],
            # The original due time, also when the task reached the person
            # through an escalation stage (FLO-09-A4).
            "due_at": plain(task["due_at"]),
            "escalated": escalated,
            "reminded_at": plain(task["reminded_at"]),
            "deployment_digest": task["deployment_digest"],
            "workflow_title": (await self._workflow_titles([task["deployment_digest"]])).get(
                task["deployment_digest"]
            ),
            # What the person decides on; the decision repeats this hash (SE-48).
            "parameters": config,
            "parameter_hash": task["parameter_hash"],
        }

    async def decide_approval(self, call: Call) -> tuple[int, Any]:
        if APPROVAL_SCOPE not in call.principal.scopes:
            # SE-48 (b): chat and assistant clients never carry this scope.
            raise ApiError("FLOW-APPROVAL-SCOPE-REQUIRED")
        access = call.guard.principal
        if not access.person_id:
            raise ApiError("FLOW-RELEASE-PERSON-REQUIRED", "a decision needs a person")
        unknown = sorted(set(call.body) - DECISION_FIELDS)
        if unknown:
            raise ApiError("FLOW-API-INVALID-REQUEST", f"unknown fields {unknown}")
        task = await self._task_for(call)
        form = call.body.get("form")
        if form is not None and not isinstance(form, dict):
            raise ApiError("FLOW-API-INVALID-REQUEST", "form is an object")
        groups, roles = await self._assignee(call)
        return 200, await self.control.send(
            "decide_approval",
            {
                "task": task["id"],
                "outcome": str(_str(call.body, "outcome")),
                "parameter_hash": str(_str(call.body, "parameter_hash")),
                "form": form,
                "comment": _comment(call.body),
                "person": access.person_id,
                "deputy": access.acting_person,
                "groups": groups,
                "roles": roles,
                "actor": self._actor(call),
                "notices": trace_notice.shown(call),
            },
            call.command,
        )

    # -- tasks for the apps of other modules (FL-22, FL-24) --------------------------

    async def _step_config(self, task: Mapping[str, Any]) -> Any:
        for wait in await self.layer.waits("approval"):
            if (wait.run_id, wait.position) == (task["run_id"], task["position"]):
                return wait.config
        return None

    async def get_task(self, call: Call) -> tuple[int, Any]:
        """The task as an app shows it: the same as ``GET /approvals/{task}``
        and which step it is (approval, form, Studio app)."""
        _, answer = await self.get_approval(call)
        config = answer["parameters"]
        form = config.get("form") if isinstance(config, Mapping) else None
        return 200, answer | {
            "kind": "form" if isinstance(form, Mapping) else "approval",
            "form": form.get("schema") if isinstance(form, Mapping) else None,
            "app_ref": studio_app_of(config),
        }

    def _decision_way(self, call: Call) -> str:
        """How the decision came (FLO-37-A4): the origin label a module client
        sent through the relay, or the client itself."""
        azp = call.principal.azp
        label = relay_routes.origin_label(call.headers.get(relay_routes.ORIGIN_HEADER))
        if label is not None and azp in relay_routes.clients():
            return label
        return azp or "api"

    async def decide_task(self, call: Call) -> tuple[int, Any]:
        """FL-16, FLO-37-A4/A5: a decision from the app of a module named for
        this route in the relay contract, or with the scope of Flow's own
        deciding clients. Assignment and self-approval are checked by
        flow-control as for every decision."""
        unknown = sorted(set(call.body) - {"outcome", "parameter_hash", "form", "comment"})
        if unknown:
            raise ApiError("FLOW-API-INVALID-REQUEST", f"unknown fields {unknown}")
        return await self._decide_task(call, str(_str(call.body, "outcome")), call.body.get("form"))

    async def submit_task_form(self, call: Call) -> tuple[int, Any]:
        """A form step filled in from an app (FL-24): the form is checked by
        flow-control against the step's schema; the step goes on with its
        first outcome."""
        unknown = sorted(set(call.body) - {"form", "parameter_hash"})
        if unknown:
            raise ApiError("FLOW-API-INVALID-REQUEST", f"unknown fields {unknown}")
        form = call.body.get("form")
        if not isinstance(form, dict):
            raise ApiError("FLOW-API-INVALID-REQUEST", "form is an object")
        task = await self._task_for(call)
        config = await self._step_config(task)
        if not (isinstance(config, Mapping) and isinstance(config.get("form"), Mapping)):
            raise ApiError("FLOW-TASK-NOT-A-FORM", f"task {task['id']}")
        return await self._decide_task(call, str(task["outcomes"][0]), form)

    async def _decide_task(self, call: Call, outcome: str, form: Any) -> tuple[int, Any]:
        deciders = relay_routes.callers_of("POST", "/tasks/{task}/decision")
        if APPROVAL_SCOPE not in call.principal.scopes and call.principal.azp not in deciders:
            # Only Flow's console and the apps the contract names decide (FL-16).
            raise ApiError("FLOW-APPROVAL-SCOPE-REQUIRED")
        if call.principal.service or not call.principal.person_id:
            raise ApiError("FLOW-RELEASE-PERSON-REQUIRED", "a decision needs a person")
        task = await self._task_for(call)
        if form is not None and not isinstance(form, dict):
            raise ApiError("FLOW-API-INVALID-REQUEST", "form is an object")
        return 200, await self.control.send(
            "decide_approval",
            {
                "task": task["id"],
                "outcome": outcome,
                "parameter_hash": str(_str(call.body, "parameter_hash")),
                "form": form,
                "comment": _comment(call.body),
                "person": call.guard.principal.person_id,
                "deputy": call.guard.principal.acting_person,
                "groups": await self._assignee_groups(call),
                "actor": self._actor(call),
                "via": self._decision_way(call),
            },
            call.command,
        )

    async def get_calendar(self, call: Call) -> tuple[int, Any]:
        folder = self._folder_param(call.query.get("folder", "/"))
        call.guard.require(Action.VIEW_WORKFLOW, self._wf(folder.strip("/")))
        approvals = self._approvals()
        await approvals.load_calendars()
        own = await self.access.pool.fetchrow(
            "SELECT spec, version, updated_by, updated_at FROM flow_api.calendars"
            " WHERE folder = $1",
            folder.strip("/"),
        )
        return 200, {
            "folder": folder,
            "own": None if own is None else {**dict(own), "updated_at": plain(own["updated_at"])},
            "effective": approvals.calendars.for_folder(folder.strip("/")).plain(),
        }

    async def set_calendar(self, call: Call) -> tuple[int, Any]:
        folder = self._folder_param(call.body.get("folder"))
        if not folder.strip("/"):
            raise ApiError("FLOW-API-INVALID-REQUEST", "the default calendar is configured")
        call.guard.require(Action.MANAGE_BINDINGS, self._bindings_target(folder, self._env))
        calendar = call.body.get("calendar")
        if not isinstance(calendar, dict):
            raise ApiError("FLOW-API-INVALID-REQUEST", "calendar is an object")
        return 200, await self.control.send(
            "set_calendar",
            {"folder": folder.strip("/"), "calendar": calendar, "actor": self._actor(call)},
            call.command,
        )

    # -- approval rules of the installation (ADR 0218) -----------------------------

    async def _rules_shown(self) -> dict[str, Any]:
        shown = await approval_rules.shown(self.deployments.pool)
        rules = await approval_rules.in_force(self.deployments.pool)
        rows = approval_rule_rows(rules)
        # The settings page shows a person by name; the document keeps the id.
        named = [a for row in rows for e in row["entries"] for a in e["alternatives"]]
        names = await self._display_names({a["id"] for a in named if a["kind"] == "person"})
        for a in named:
            a["label"] = names.get(a["id"], a["id"]) if a["kind"] == "person" else a["id"]
        known = await self._known_approvers(named)
        for row in rows:
            for e in row["entries"]:
                e["known"] = any((a["kind"], a["id"]) in known for a in e["alternatives"])
        return {**shown, "rows": rows}

    async def _known_approvers(self, named: list[dict[str, Any]]) -> set[tuple[str, str]]:
        """The alternatives somebody can decide as, as far as the directory
        tells: an active person, a group with an active member, a designated
        role. The reviewers of a folder depend on the folder and count as
        known. A hint for the settings page (ADR 0218), never a decision."""
        pool = self.access.pool
        ids = {
            kind: sorted({a["id"] for a in named if a["kind"] == kind})
            for kind in ("person", "group")
        }
        known = {("role", "reviewer")}
        for r in await pool.fetch(
            "SELECT person_id FROM flow_directory.persons"
            " WHERE person_id = ANY($1::text[]) AND active",
            ids["person"],
        ):
            known.add(("person", r["person_id"]))
        for r in await pool.fetch(
            "SELECT DISTINCT m.group_name FROM flow_directory.memberships m"
            " JOIN flow_directory.persons p USING (person_id)"
            " WHERE m.group_name = ANY($1::text[]) AND p.active",
            ids["group"],
        ):
            known.add(("group", r["group_name"]))
        for r in await pool.fetch(
            "SELECT DISTINCT kind FROM flow_access.designations WHERE revoked_at IS NULL"
        ):
            known.add(("role", r["kind"]))
        return known

    async def get_approval_rules(self, call: Call) -> tuple[int, Any]:
        auditor = capable(call.guard.principal, Action.VIEW_APPROVAL_EVIDENCE, call.guard.now)
        if not auditor and not self._admin(call):
            raise ApiError("FLOW-API-FORBIDDEN", "flow-admin or an auditor")
        return 200, await self._rules_shown()

    async def set_approval_rules(self, call: Call) -> tuple[int, Any]:
        if not self._admin(call):
            raise ApiError("FLOW-API-FORBIDDEN", "flow-admin")
        document = call.body.get("document")
        try:
            approval_rule_parse(document)
        except RulesError as exc:
            raise ApiError("FLOW-API-INVALID-REQUEST", str(exc)) from exc
        await self.control.send(
            "set_approval_rules",
            {"document": document, "actor": self._actor(call)},
            call.command,
        )
        return 200, await self._rules_shown()

    async def records_of_processing(self, call: Call) -> tuple[int, Any]:
        """ADR 0073 point 5: auditors and the data protection officer."""
        person = call.guard.principal.person_id
        auditor = capable(call.guard.principal, Action.VIEW_APPROVAL_EVIDENCE, call.guard.now)
        if not auditor and not await self.access.designated("dpo", person, "/"):
            call.guard.capable(Action.VIEW_APPROVAL_EVIDENCE)
        entries = []
        for release in await self.releases.current(self._env, {"active"}):
            data = load(release["definition"]).data
            if records.in_records(data):
                entries.append(records.record(release, data))
        entries.sort(key=lambda e: e["record_id"])
        return 200, {
            "format": records.RECORDS_FORMAT,
            "environment": self._env,
            "columns": list(records.COLUMNS),
            "records": entries,
        }

    async def _require_dpo(self, call: Call) -> str:
        """DS-09, ADR 0087: the designated data protection officer only."""
        person = call.guard.principal.person_id
        if not person or not await self.access.designated("dpo", person, "/"):
            raise ApiError("FLOW-SUBJECT-DPO-ONLY")
        return person

    async def create_subject_request(self, call: Call) -> tuple[int, Any]:
        person = await self._require_dpo(call)
        try:
            subject_rights.parse(call.body)
        except subject_rights.SubjectRequestError as exc:
            raise ApiError(exc.code, exc.detail) from exc
        return 201, await self.control.send(
            "subject_request", {"request": call.body, "actor": person}, call.command
        )

    async def list_subject_requests(self, call: Call) -> tuple[int, Any]:
        await self._require_dpo(call)
        rows = await self.access.pool.fetch(
            "SELECT id, kind, reference, person_id, identifiers, run_ids, state_entries,"
            " requested_by, requested_at, done_at, result FROM flow_api.subject_requests"
            " ORDER BY id DESC LIMIT 200"
        )
        return 200, {"requests": [plain(dict(r)) for r in rows]}

    async def export_subject_request(self, call: Call) -> tuple[int, Any]:
        person = await self._require_dpo(call)
        request = _int(call.params["request"], "request")
        limit = _int(call.query.get("limit"), "limit")
        args = {
            "request": request,
            "actor": person,
            "before": _older_than(call.query.get("before")),
            "limit": subject_rights.RUNS_MAX if limit is None else limit,
        }
        return 200, await self.control.send("subject_export", args, secrets.token_hex(32))

    async def subject_request_overview(self, call: Call) -> tuple[int, Any]:
        person = await self._require_dpo(call)
        args = {
            "request": _int(call.params["request"], "request"),
            "actor": person,
            "before": _older_than(call.query.get("before")),
        }
        return 200, await self.control.send("subject_overview", args, secrets.token_hex(32))

    async def works_council_feed(self, call: Call) -> tuple[int, Any]:
        """ADR 0073 point 4: auditors see every item, a member of the works
        council the items of the folders they are designated for."""
        person = call.guard.principal.person_id
        auditor = capable(call.guard.principal, Action.VIEW_APPROVAL_EVIDENCE, call.guard.now)
        items = []
        for release in await self.releases.current(self._env, {"submitted", "approved", "active"}):
            if records.route_of(release) is None:
                continue
            if not auditor and not await self.access.designated(
                "works_council", person, access_folder(release["folder"])
            ):
                continue
            data = load(release["definition"]).data
            decisions = await self.releases.decisions(release["id"])
            items.append(records.feed_item(release, data, decisions))
        if not items and not auditor and not await self._works_council_member(person):
            call.guard.capable(Action.VIEW_APPROVAL_EVIDENCE)
        return 200, {"format": records.FEED_FORMAT, "items": items}

    async def _works_council_member(self, person: str) -> bool:
        return bool(person) and any(
            d["kind"] == "works_council" and d["person"] == person
            for d in await self.access.designations("/")
        )

    async def _release_tasks(
        self, call: Call, release: dict[str, Any], person: str, four_eyes_on: bool
    ) -> list[TaskItem]:
        """The slots of ``release`` the caller may decide. The own version is
        a task of its author only while four eyes are off (E-18, ADR 0151,
        ADR 0205); otherwise it is missing."""
        if release["state"] not in {"submitted", "approved", "active"}:
            return []
        acting = call.guard.principal
        authors = authors_of(release)
        own = person in authors and not acting.deputy_for
        if four_eyes_on:
            target = self._release_target(release, (person,) if own else ())
        else:
            target = self._release_target(release, acting.persons())
        named = await self._named_entries(call, release)
        if not named and not call.guard.allows(Action.APPROVE_RELEASE, target):
            return []
        decisions = await self.releases.decisions(release["id"])
        taken = [Decision(d["slot"], d["person"], d["decision"]) for d in decisions]
        needs = review_needs(release, four_eyes=four_eyes_on)
        out = []
        title: str | None = None
        for slot in open_slots(release, [d.slot for d in taken]):
            if own and self_review(slot=slot, deputy="", needs=needs):
                continue
            if slot.startswith(ENTRY_SLOT):
                designated = slot in named
            elif named and not call.guard.allows(Action.APPROVE_RELEASE, target):
                # Named by an entry only: the other slots are not theirs.
                continue
            elif slot == SERVICE_ACCOUNT_SLOT:
                designated = await self.releases.may_assign(release["id"], person)
            else:
                designated = slot != REVIEWER and (
                    await self.access.designated(slot, person, access_folder(release["folder"]))
                    or await self._check_owner(call, slot, release["folder"])
                )
            reason = refusal(
                slots=release["slots"],
                authors=authors - {person} if own else authors,
                decisions=[d for d in taken if d.slot != slot],
                person=person,
                slot=slot,
                designated=designated,
                four_eyes=four_eyes_on,
            )
            if not reason:
                if title is None:
                    title = await self._release_title(release)
                out.append(release_item(release, slot, title))
        return out

    async def _release_title(self, release: dict[str, Any]) -> str:
        """The title in the release's definition, or "" (the task names the workflow)."""
        text = await self.releases.definition(release["id"])
        try:
            meta = load(text).data.get("metadata") if text else None
        except DefinitionError:
            return ""
        found = meta.get("title") if isinstance(meta, dict) else None
        return found if isinstance(found, str) else ""

    async def list_runs(self, call: Call) -> tuple[int, Any]:
        """Runs the caller may see; ``next_before`` continues the scan even
        when a page holds fewer visible runs than ``limit``.

        ``note=<name>:<text>`` finds runs by a note (ADR 0187), only among
        runs whose payload the caller sees in full: the search tells nothing
        about runs whose notes the caller may not read."""
        note = _note_filter(call.query.get("note"))
        runs = await self.layer.runs(
            workflow=call.query.get("workflow"),
            state=call.query.get("state"),
            before=_int(call.query.get("before"), "before"),
            limit=_int(call.query.get("limit"), "limit") or LIST_DEFAULT,
            note=note,
            **recovery.search(call.query),
        )
        seen = [r for r in runs if call.guard.allows(Action.VIEW_RUN_METADATA, self._run(r))]
        if note:
            seen = [
                r
                for r in seen
                if not r.restricted and payload_view(call.guard, self._run(r)) == "full"
            ]
        return 200, run_list_body(
            seen,
            next_before=runs[-1].run_id if runs else None,
            names=await self._display_names(run_view.persons_of(seen)),
            versions=await self.versions.of_runs((r.deployment_digest, r.started_at) for r in seen),
            titles=await self._workflow_titles(r.deployment_digest for r in seen),
            step_titles=await self._step_titles(seen),
        )

    def _run_id(self, call: Call) -> int:
        run_id = _int(call.params["run_id"], "run_id")
        assert run_id is not None  # noqa: S101 - path parameter
        return run_id

    async def _visible_run(self, call: Call) -> Any:
        try:
            view = await self.layer.run(self._run_id(call))
        except RunNotFoundError as exc:
            raise ApiError("FLOW-API-NOT-FOUND") from exc
        target = self._run(view)
        # The folder role support sees the service runs of its folder, whose
        # payload it may open with a reason (SE-55).
        if not call.guard.allows(Action.VIEW_SERVICE_PAYLOAD, target):
            call.guard.visible(Action.VIEW_RUN_METADATA, target)
        return view

    async def get_run(self, call: Call) -> tuple[int, Any]:
        view = await self._visible_run(call)
        target = self._run(view)
        person = call.principal.person_id
        support = await self.emergency.support_view_open(person, view.run_id)
        mode = payload_view(call.guard, target, support=support)
        if view.restricted:
            mode = "withheld"  # Art. 18: restricted runs are shown to nobody (ADR 0087)
        if mode == "full" and payload_view(call.guard, target, breakglass=False) != "full":
            # Shown only through break-glass or a support view: recorded.
            kind = "support" if support else "breakglass"
            await self.emergency.viewed(kind, run_id=view.run_id, person=person, actor=person)
        out = plain(view)
        own_trace = out.pop("own_trace")
        if own_trace is not None:
            # The trace a collector knows the run by (ADR 0237).
            out["traceparent"] = own_trace
        key = run_key(view.deployment_digest, view.started_at)
        out["version"] = (
            await self.versions.of_runs([(view.deployment_digest, view.started_at)])
        ).get(key)
        deployment = await self.deployments.by_digest(view.deployment_digest)
        definition = deployment["definition"] if deployment else None
        out["workflow_title"] = library.title_of(definition) if definition else None
        # The block structure for the run tree on the computed canvas (FLOW-066).
        out["tree"] = run_view.tree(definition) if definition else None
        # The step a waiting run waits at, displayable for callers outside
        # Flow (issue 291, ADR 0236): metadata of the version, no payload.
        out["waiting_step"] = run_view.waiting_step(view, definition)
        # Whether "Technische Angaben" are there for the caller; the details
        # endpoint checks the role again on every request.
        out["technical"] = self._technical(call)
        out["payload_view"] = mode
        # The values of secret form fields never leave in a view (FLO-53-A6):
        # redacted before the payload is shaped, so no hash of them leaves either.
        secrets = self._form_secrets(definition, view.input)
        out["input"] = shape(redaction.redact(out["input"], secrets), mode)
        out["output"] = shape(redaction.redact(out["output"], secrets), mode)
        # Notes are payload (ADR 0187).
        out["notes"] = shape(redaction.redact(out["notes"], secrets), mode)
        for step in out["steps"]:
            step["output"] = shape(redaction.redact(step["output"], secrets), mode)
            step["error"] = error_shape(redaction.redact(step["error"], secrets), mode)
        out["decisions"] = await self._decisions(view.run_id, mode)
        out["unreachable_approvals"] = await self._unreachable(view.run_id)
        out["unreached_notices"] = await self._outbox().unreached(view.run_id)
        decorated = run_view.decorate(
            out,
            view,
            names=await self._display_names(run_view.persons(view)),
            effects=await run_view.effects(view, self._manifest),
            actions=self._run_actions(call, view),
        )
        return 200, redaction.redact(decorated, secrets)

    @staticmethod
    def _form_secrets(definition: str | None, start: Any) -> set[str]:
        """The values of the secret fields of the run's form (FLO-53-A6)."""
        if not definition:
            return set()
        try:
            names = forms.secret_fields_of(load(definition).data)
        except DefinitionError:
            return set()
        return redaction.secret_values(start, names)

    async def _view_secrets(self, view: Any) -> set[str]:
        """The secret form values of a run; a run without trigger data has none."""
        start = view.input
        if not isinstance(start, Mapping) or not isinstance(start.get("data"), Mapping):
            return set()
        deployment = await self.deployments.by_digest(view.deployment_digest)
        return self._form_secrets(deployment["definition"] if deployment else None, start)

    async def _run_secrets(self, run_id: int) -> set[str]:
        """The secret form values of one run; none for a run that is gone."""
        try:
            view = await self.layer.run(run_id)
        except RunNotFoundError:
            return set()
        return await self._view_secrets(view)

    @staticmethod
    def _admin(call: Call) -> bool:
        """Whether the caller acts as flow-admin: by the roles of the access
        check, not of the token, so a check identity with flow-admin at the
        issuer is none (FLO-20, BE-33, ADR 0176)."""
        return RealmRole.ADMIN.value in call.guard.principal.acting_roles()

    @staticmethod
    def _technical(call: Call) -> bool:
        """Technical details of runs are for flow-admin only (FLO-08-A2)."""
        return FlowApi._admin(call)

    async def get_run_details(self, call: Call) -> tuple[int, Any]:
        """ "Technische Angaben" of a run (FLO-08-A2): a run outside the
        caller's rights is not found; one they may see is refused without the
        role flow-admin. Ids, attempts, timings and codes only, never payload
        (``run_view.details``)."""
        view = await self._visible_run(call)
        if not self._technical(call):
            raise ApiError(code("no_role"))
        return 200, run_view.details(view)

    async def _unreachable(self, run_id: int) -> list[dict[str, Any]]:
        """The waiting approvals of a run that no active person can decide
        any more (FLO-30): step, since when, the groups and roles it names
        and how many persons by name. The run page says so in plain text."""
        rows = await self.access.pool.fetch(
            "SELECT step, unreachable_at, persons, groups, roles FROM flow_api.approval_tasks"
            " WHERE run_id = $1 AND state = 'open' AND unreachable_at IS NOT NULL ORDER BY id",
            run_id,
        )
        return [
            {
                "step": r["step"],
                "since": plain(r["unreachable_at"]),
                "persons": len(r["persons"]),
                "groups": list(r["groups"]),
                "roles": list(r["roles"]),
            }
            for r in rows
        ]

    async def _decisions(self, run_id: int, mode: str) -> list[dict[str, Any]]:
        """The votes on the run's approvals (FLO-09-A1): who decided what and
        when for everyone who sees the run; the comment is run data and
        follows the payload rights of the run like its step outputs."""
        votes = await self._approvals().decisions_of(run_id)
        names = await self._display_names(
            {v["person"] for v in votes} | {v["deputy"] for v in votes if v["deputy"]}
        )
        return [
            {
                "step": v["step"],
                "person": v["person"],
                "name": me_settings.display_of(names.get(v["person"]), v["person"]),
                # The person who acted for the assignee (SE-28), by name.
                "deputy": (
                    me_settings.display_of(names.get(v["deputy"]), v["deputy"])
                    if v["deputy"]
                    else None
                ),
                "outcome": v["outcome"],
                "decided_at": plain(v["decided_at"]),
                "comment": v["comment"] if mode == "full" else None,
                "has_comment": v["comment"] is not None,
            }
            for v in votes
        ]

    async def _workflow_titles(self, digests: Iterable[str]) -> dict[str, str]:
        """The title of the workflow of each deployment digest a run or a task
        names; a deployment without a title is absent (the console shows the
        name). Metadata of the definition, never payload (FLOW-051)."""
        out: dict[str, str] = {}
        for digest in dict.fromkeys(d for d in digests if d):
            deployment = await self.deployments.by_digest(digest)
            title = library.title_of(deployment["definition"]) if deployment else None
            if title is not None:
                out[digest] = title
        return out

    async def _step_titles(self, seen: Sequence[RunSummary]) -> dict[tuple[str, str], str]:
        """The title of the step each run stands at, by digest and step id;
        a step without a title is absent (the console shows its id)."""
        wanted: dict[str, set[str]] = {}
        for r in seen:
            if r.at_step:
                wanted.setdefault(r.deployment_digest, set()).add(r.at_step)
        out: dict[tuple[str, str], str] = {}
        for digest, ids in wanted.items():
            deployment = await self.deployments.by_digest(digest)
            try:
                data = load(deployment["definition"]).data if deployment else None
            except DefinitionError:
                continue
            for step_id in ids:
                # A step in a branch is named by its path in the run (ADR 0236).
                title = run_view.step_title(run_view.definition_step(data, step_id))
                if title is not None:
                    out[(digest, step_id)] = title
        return out

    async def _display_names(self, persons: set[str]) -> dict[str, str]:
        """Display names of the directory; a person without one is absent, and
        so is a display name that holds a mail address (never shown, as in the
        person search)."""
        if not persons:
            return {}
        rows = await self.access.pool.fetch(
            "SELECT person_id, display_name FROM flow_directory.persons"
            " WHERE person_id = ANY($1::text[]) AND display_name IS NOT NULL"
            " AND strpos(display_name, '@') = 0",
            sorted(persons),
        )
        return {str(r["person_id"]): str(r["display_name"]) for r in rows}

    async def _manifest(self, provider: str) -> dict[str, Any]:
        manifest: dict[str, Any] = (await self.catalog.provider(provider))["manifest"]
        return manifest

    def _run_actions(self, call: Call, view: Any) -> list[str]:
        """What the run view offers the caller (FLO-08-A5): the same checks
        as ``retry_run`` from the failed step and ``cancel_run``, which
        repeat them when the action is taken."""
        target = self._run(view)
        out = []
        if run_view.resumable(
            view, person=call.principal.person_id, service=call.principal.service
        ) and call.guard.allows(Action.RETRY_RUN, target):
            out.append("resume")
        if not view.finished and call.guard.allows(Action.CANCEL_RUN, target):
            out.append("cancel")
        return out

    async def list_batch_errors(self, call: Call) -> tuple[int, Any]:
        """The rows of a batch that failed, with the step and the chunk run;
        the error detail follows the payload rights of the run (SE-55)."""
        view = await self._visible_run(call)
        limit = min(max(_int(call.query.get("limit"), "limit") or LIST_DEFAULT, 1), 500)
        after = _int(call.query.get("after"), "after")
        errors = await Batches(self.access.pool, self.layer, self.interpreter).errors(
            view.run_id, call.query.get("step") or "", -1 if after is None else after, limit
        )
        if errors is None:
            raise ApiError("FLOW-API-NOT-FOUND")
        mode = "withheld" if view.restricted else payload_view(call.guard, self._run(view))
        for entry in errors:
            entry["error"] = error_shape(entry["error"], mode)
        return 200, {
            "errors": errors,
            "next_after": errors[-1]["row"] if len(errors) == limit else None,
        }

    async def cancel_run(self, call: Call) -> tuple[int, Any]:
        view = await self._visible_run(call)
        call.guard.require(Action.CANCEL_RUN, self._run(view))
        reason = _str(call.body, "reason")  # AR-48: actor and reason
        return 200, await self.control.send(
            "cancel",
            {"run_id": view.run_id, "actor": self._actor(call), "reason": reason},
            call.command,
        )

    @staticmethod
    def _actor(call: Call) -> str:
        return call.principal.person_id or call.principal.subject

    async def retry_run(self, call: Call) -> tuple[int, Any]:
        view = await self._visible_run(call)
        call.guard.require(Action.RETRY_RUN, self._run(view))
        # DS-02: no retry once the payload is erased; Art. 18: none while restricted.
        if view.erased_at is not None:
            raise ApiError("FLOW-RUN-ERASED")
        if view.restricted:
            raise ApiError("FLOW-RUN-RESTRICTED")
        if is_chunk_run(view.input):
            # A chunk belongs to its batch: a second run of it would process
            # its rows twice (FA-33, ADR 0078).
            raise ApiError("FLOW-BATCH-CHUNK-RETRY")
        if not view.finished or view.state not in RETRYABLE_STATES:
            raise ApiError("FLOW-API-CONFLICT", f"run is {view.state}")
        origin = call.body.get("from", recovery.FROM_START)
        if origin == recovery.FROM_FAILED_STEP:
            return await self._resume(call, view)
        if origin != recovery.FROM_START:
            raise ApiError("FLOW-API-INVALID-REQUEST", "from is start or failed_step")
        new = await self._start(
            call, recovery.retry_start(view, call.principal.person_id, call.principal.azp)
        )
        return 201, {"run_id": new["run_id"], "retry_of": view.run_id}

    async def _resume(self, call: Call, view: Any) -> tuple[int, Any]:
        """Retry from the failed step (AR-30, ADR 0116): flow-control starts
        a run that keeps what succeeded; the rights of the steps that run
        are checked when they run, as in any run."""
        args: dict[str, Any] = {"run_id": view.run_id, "started_by": call.principal.person_id}
        span = tracing.current()
        if span is not None:
            args["traceparent"] = span.header
        if view.run_mode == "caller":
            if call.principal.service or not call.principal.person_id:
                raise ApiError("FLOW-IDENTITY-SUBJECT-REFUSED", "no_person")
            args["subject_token"] = call.principal.token
        new = await self.control.send("resume", args, call.command)
        return 201, {
            "run_id": new["run_id"],
            "retry_of": view.run_id,
            "from": recovery.FROM_FAILED_STEP,
        }

    async def bulk_runs(self, call: Call) -> tuple[int, Any]:
        """One action on the runs a filter finds (ADR 0116). The ceiling
        ``max`` is required: more matching runs refuse the whole call with
        the count, and ``dry_run`` only counts. Each run is decided as for
        its single call; what the caller may not do is skipped with the
        reason, and runs the caller may not see do not count."""
        request = recovery.bulk_request(call.body)
        need = Action.CANCEL_RUN if request.action == "cancel" else Action.RETRY_RUN
        runs = await self.layer.runs(**request.search, limit=recovery.BULK_MAX)
        # Exactly the ceiling is allowed (max: 1 to 500); one run beyond the
        # page says the filter is wider than any call may act on.
        beyond = len(runs) >= recovery.BULK_MAX and bool(
            await self.layer.runs(**request.search, before=runs[-1].run_id, limit=1)
        )
        allowed: list[int] = []
        skipped: list[dict[str, Any]] = []
        for summary in runs:
            target = self._run(summary)
            if not call.guard.allows(Action.VIEW_RUN_METADATA, target):
                continue
            decision = call.guard.decide(need, target)
            if decision.allowed:
                allowed.append(summary.run_id)
            else:
                skipped.append({"run_id": summary.run_id, "reason": code(decision.reason)})
        matched = len(allowed) + len(skipped)
        counts = {"action": request.action, "matched": matched, "max": request.max}
        if request.dry_run:
            return 200, {**counts, "allowed": len(allowed), "dry_run": True}
        if matched > request.max or beyond:
            raise ApiError(
                "FLOW-RUN-BULK-OVER-MAX",
                f"{matched} runs match, max is {request.max}",
                matched=matched,
                max=request.max,
            )
        answer = await self.control.send(
            "bulk_runs",
            {
                "action": request.action,
                "runs": allowed,
                "skipped": skipped,
                "matched": matched,
                "filters": sorted(request.filters),
                "actor": self._actor(call),
                "started_by": call.principal.person_id,
                "reason": request.reason,
                "command": call.command,
            },
            call.command,
        )
        return 200, {**counts, **answer}

    async def review_run(self, call: Call) -> tuple[int, Any]:
        view = await self._visible_run(call)
        call.guard.require(Action.RESOLVE_REVIEW, self._run(view))
        try:
            decision = ReviewDecision(str(_str(call.body, "decision")))
        except ValueError as exc:
            raise ApiError("FLOW-API-INVALID-REQUEST", "unknown decision") from exc
        return 200, await self.control.send(
            "review",
            {
                "run_id": view.run_id,
                "decision": decision.value,
                "actor": self._actor(call),
                "reason": _str(call.body, "reason"),
            },
            call.command,
        )

    async def continue_run(self, call: Call) -> tuple[int, Any]:
        """Continue a held run ("Fortsetzen") (FL-41, FLO-31-A2): the right is
        checked here on the run, flow-control checks the state again and
        writes the audit entry with actor and reason (AR-48)."""
        unknown = sorted(set(call.body) - {"reason"})
        if unknown:
            raise ApiError("FLOW-API-INVALID-REQUEST", f"unknown fields {unknown}")
        reason = str(_str(call.body, "reason"))
        if len(reason) > _REASON_MAX:
            raise ApiError("FLOW-API-INVALID-REQUEST", f"reason is at most {_REASON_MAX} long")
        view = await self._visible_run(call)
        call.guard.require(Action.RETRY_RUN, self._run(view))
        if view.state != "paused" or not view.held:
            raise ApiError("FLOW-API-CONFLICT", f"run is {view.state}, not held")
        return 200, await self.control.send(
            "continue_held",
            {"run_id": view.run_id, "actor": self._actor(call), "reason": reason},
            call.command,
        )

    async def run_logs(self, call: Call) -> tuple[int, Any]:
        view = await self._visible_run(call)
        run_id = view.run_id
        logs = {"journal": plain(await self.layer.journal(run_id))}
        if not self.stack:
            # In the stack audit rows are read in the audit of the platform only.
            logs["audit"] = plain(await self.layer.audit(run_id))
        return 200, redaction.redact(logs, await self._view_secrets(view))

    async def list_audit(self, call: Call) -> tuple[int, Any]:
        """Standalone: the own audit view (FL-37, FLO-52-A1), of one run with
        ``run``: the run audit (starts and operator actions) and the outcomes
        of approval decisions from the governance chain, newest first. The
        capability ``audit`` is checked before the handler runs; in the stack
        the route does not exist (ADR 0132)."""
        unknown = sorted(set(call.query) - {"run", "action", "actor", "limit", "since", "until"})
        if unknown:
            raise ApiError("FLOW-API-INVALID-REQUEST", f"unknown query parameters {unknown}")
        run = call.query.get("run")
        if run is not None and not _RUN_ID.fullmatch(run):
            raise ApiError("FLOW-API-INVALID-REQUEST", "run must be a run id")
        limit, wanted = audit_view.query(call.query)
        # The period of an auditor (#66): both sources filter it before the limit.
        period = recovery.search({k: call.query[k] for k in ("since", "until") if k in call.query})
        run_id = None if run is None else int(run)
        action = wanted.get("action")
        actors = None
        if "actor" in wanted:
            # The subject id or the display name of the directory, exactly.
            actors = frozenset({wanted["actor"], *await self._persons_named(wanted["actor"])})
        # Both sources are asked for one page each, filtered and limited in the
        # database; the merge keeps the newest ``limit`` of the two pages.
        rows = []
        if action != audit_view.DECIDED:
            rows = [
                audit_view.run_row(r)
                for r in reversed(
                    await self.layer.audit(
                        run_id, limit=limit, action=action, actors=actors, **period
                    )
                )
            ]
        if action in (None, audit_view.DECIDED):
            rows += [
                audit_view.decision_row(d)
                for d in await self._audit_decisions(run_id, actors, limit, **period)
            ]
        page = audit_view.page(rows, action=action, actors=actors, limit=limit)
        page = audit_view.named(page, await self._display_names({str(r["actor"]) for r in page}))
        # The version a start ran, as a number instead of only its digest (#66).
        starts = {
            (str(r["version"]), dt.datetime.fromisoformat(str(r["at"])) if r.get("at") else None)
            for r in page
            if r.get("version")
        }
        if starts:
            page = audit_view.numbered(page, await self.versions.of_runs(starts))
        # Secret form values of a run never show in its rows (FLO-53-A6).
        secrets: dict[int, set[str]] = {}
        for row in page:
            row_run = row.get("run")
            if isinstance(row_run, int) and row_run not in secrets:
                secrets[row_run] = await self._run_secrets(row_run)
        return 200, {
            "audit": [
                redaction.redact(row, secrets.get(row["run"], set()))
                if isinstance(row.get("run"), int)
                else row
                for row in page
            ],
            # What the sweep of flow-control does with the approval evidence
            # (#66 study): kept so many years, the person named so many.
            "retention": {
                "evidence_years": self.evidence_retention.years,
                "evidence_plain_years": self.evidence_retention.plain_years,
            },
        }

    async def _audit_decisions(
        self,
        run_id: int | None,
        actors: frozenset[str] | None,
        limit: int,
        *,
        since: dt.datetime | None = None,
        until: dt.datetime | None = None,
    ) -> list[governance.Decision]:
        """The outcomes of approval decisions, through the read functions of
        the chain the API role may execute (ADR 0046)."""
        return await governance.run_decisions(
            self.access.pool, run_id, actors, limit, since=since, until=until
        )

    async def _persons_named(self, name: str) -> set[str]:
        """Persons of the directory with exactly this display name."""
        rows = await self.access.pool.fetch(
            "SELECT person_id FROM flow_directory.persons WHERE display_name = $1", name
        )
        return {str(r["person_id"]) for r in rows}

    # -- connections (ADR 0052) -----------------------------------------------------------

    def _connection_store(self) -> ConnectionStore:
        return self.connections or ConnectionStore(self.deployments.pool)

    def _lookup_folder(self, call: Call, value: Any, action: Action) -> str:
        folder = self._folder_param(value)
        if not folder.strip("/"):
            raise ApiError("FLOW-API-INVALID-REQUEST", "lookup tables belong to a folder")
        call.guard.require(action, self._wf(folder.strip("/")))
        # Runs carry the definition folder "a/b" (ADR 0076).
        return folder.strip("/")

    async def list_lookups(self, call: Call) -> tuple[int, Any]:
        folder = self._lookup_folder(call, call.query.get("folder"), Action.VIEW_WORKFLOW)
        return 200, {"lookups": await state_store.lookups(self.access.pool, folder)}

    async def propose_lookup(self, call: Call) -> tuple[int, Any]:
        folder = self._lookup_folder(call, call.body.get("folder"), Action.EDIT_DRAFT)
        name = str(_str(call.body, "name"))
        if not LOOKUP_NAME.match(name):
            raise ApiError("FLOW-API-INVALID-REQUEST", "name must match ^[a-z][a-z0-9_]{0,63}$")
        if "value" not in call.body:
            raise ApiError("FLOW-API-INVALID-REQUEST", "value is required")
        return 201, await self.control.send(
            "propose_lookup",
            {
                "folder": folder,
                "name": name,
                "value": call.body["value"],
                "actor": self._actor(call),
            },
            call.command,
        )

    async def decide_lookup(self, call: Call) -> tuple[int, Any]:
        folder = self._lookup_folder(call, call.body.get("folder"), Action.APPROVE_RELEASE)
        decision = str(_str(call.body, "decision"))
        if decision not in {"approve", "reject"}:
            raise ApiError("FLOW-API-INVALID-REQUEST", "decision is approve or reject")
        return 200, await self.control.send(
            "decide_lookup",
            {
                "folder": folder,
                "name": call.params["name"],
                "version": _int(call.params["version"], "version"),
                "decision": decision,
                "reason": str(_str(call.body, "reason")),
                "person": call.principal.person_id,
                "actor": self._actor(call),
            },
            call.command,
        )

    async def list_connections(self, call: Call) -> tuple[int, Any]:
        return 200, {"connections": await self._connection_store().overview()}

    async def get_connection(self, call: Call) -> tuple[int, Any]:
        name = call.params["name"]
        try:
            out = await self._connection_store().get(name)
        except LookupError as exc:
            raise ApiError("FLOW-API-NOT-FOUND", name) from exc
        out["use_rights"] = await UseRights(self.deployments.pool).of_connection(name)
        return 200, out

    async def create_connection(self, call: Call) -> tuple[int, Any]:
        try:
            ConnectionSpec.parse(call.body)
        except ConnectionChangeError as exc:
            raise ApiError(exc.code, exc.detail) from exc
        return 201, await self.control.send(
            "create_connection",
            {"spec": call.body, "actor": self._actor(call)},
            call.command,
        )

    async def decide_connection(self, call: Call) -> tuple[int, Any]:
        name = call.params["name"]
        version = _int(call.params["version"], "version")
        if await self._connection_store().folder_of(name) is None:
            raise ApiError("FLOW-API-NOT-FOUND", name)
        slot = _str(call.body, "slot")
        if slot == "admin":
            call.guard.capable(Action.CREATE_CONNECTION)
        return 200, await self.control.send(
            "decide_connection",
            {
                "name": name,
                "version": version,
                "slot": slot,
                "decision": _str(call.body, "decision"),
                "reason": _str(call.body, "reason"),
                "person": call.principal.person_id,
                "admin": self._admin(call),
                "actor": self._actor(call),
            },
            call.command,
        )

    async def use_connection(self, call: Call) -> tuple[int, Any]:
        name = call.params["name"]
        try:
            detail = await self._connection_store().get(name)
        except LookupError as exc:
            raise ApiError("FLOW-API-NOT-FOUND", name) from exc
        in_force = [v for v in detail["versions"] if v["state"] == "approved"]
        folder = (in_force or detail["versions"])[-1]["folder"]
        call.guard.require(
            Action.USE_CONNECTION,
            Target(folder=folder, environment=self.environment.name, connection=name),
        )
        if not in_force:
            raise ApiError("FLOW-CONNECTION-NOT-APPROVED", name)
        v = in_force[-1]
        return 200, {
            key: v[key]
            for key in ("name", "version", "contract", "provider", "effect", "scope", "data_class")
        }

    # -- service accounts (FL-14; FLO-27-A4/A5; ADR 0152) ---------------------------

    def _usable_accounts(self, call: Call) -> frozenset[str]:
        """The accounts of the caller's rights of use that Flow declares
        (FLO-27-A5, PLT-15)."""
        usable = call.guard.principal.service_accounts
        return usable if self.declared_accounts is None else self.declared_accounts.usable(usable)

    def _account_selectable(self, call: Call, text: str) -> None:
        """FLO-27-A5: a draft names only a declared account the caller may use."""
        account = declared_account(load(text).data)
        try:
            if self.declared_accounts is not None:
                self.declared_accounts.check(account)
            selectable(account, call.guard.principal.service_accounts)
        except ServiceAccountError as exc:
            raise ApiError(exc.code) from exc

    async def list_service_accounts(self, call: Call) -> tuple[int, Any]:
        """What the editor offers under the identity of a workflow: the
        declared accounts of the caller's rights of use in this environment,
        nothing about other accounts."""
        return 200, {"service_accounts": sorted(self._usable_accounts(call))}

    async def list_service_account_rights(self, call: Call) -> tuple[int, Any]:
        account = call.params["account"]
        if not is_service_account(account):
            raise ApiError("FLOW-API-INVALID-REQUEST", "account is svc-flow-<purpose>")
        rights = await ServiceAccountRights(self.access.pool).of_account(account)
        return 200, {"account": account, "rights": rights}

    async def grant_service_account_right(self, call: Call) -> tuple[int, Any]:
        unknown = sorted(set(call.body) - set(_SA_RIGHT_FIELDS))
        if unknown:
            raise ApiError("FLOW-API-INVALID-REQUEST", f"unknown fields {unknown}")
        environment = call.body.get("environment", self._env)
        if not isinstance(environment, str):
            raise ApiError("FLOW-API-INVALID-REQUEST", "environment must be a string")
        await self._known_person(call.body.get("kind"), str(_str(call.body, "subject")), call)
        try:
            right = await ServiceAccountRights(self.access.pool).grant(
                call.params["account"],
                str(_str(call.body, "right")),
                str(_str(call.body, "kind")),
                str(_str(call.body, "subject")),
                environment,
                actor=self._actor(call),
            )
        except ServiceAccountError as exc:
            raise ApiError(exc.code, exc.detail) from exc
        return 201, {"id": right, "account": call.params["account"]}

    async def revoke_service_account_right(self, call: Call) -> tuple[int, Any]:
        right_id = _int(call.params["right_id"], "right_id")
        assert right_id is not None  # noqa: S101 - path parameter
        rights = ServiceAccountRights(self.access.pool)
        if not await rights.revoke(right_id, actor=self._actor(call)):
            raise ApiError("FLOW-API-NOT-FOUND", str(right_id))
        return 200, {"id": right_id, "revoked": True}

    async def grant_use_right(self, call: Call) -> tuple[int, Any]:
        name = call.params["name"]
        # A right of a connection that does not exist would wait unseen for
        # any later connection of that name.
        try:
            await self._connection_store().get(name)
        except LookupError as exc:
            raise ApiError("FLOW-API-NOT-FOUND", name) from exc
        await self._known_person(call.body.get("kind"), str(_str(call.body, "subject")), call)
        try:
            right = await UseRights(self.deployments.pool).grant(
                name,
                str(_str(call.body, "kind")),
                str(_str(call.body, "subject")),
                str(call.body.get("environment") or self.environment.name),
                actor=self._actor(call),
            )
        except ConnectionChangeError as exc:
            raise ApiError(exc.code, exc.detail) from exc
        except ValueError as exc:
            raise ApiError("FLOW-API-INVALID-REQUEST", str(exc)) from exc
        return 201, {"id": right, "connection": name}

    async def revoke_use_right(self, call: Call) -> tuple[int, Any]:
        right_id = _int(call.params["right_id"], "right_id")
        assert right_id is not None  # noqa: S101 - path parameter
        if not await UseRights(self.deployments.pool).revoke(right_id, actor=self._actor(call)):
            raise ApiError("FLOW-API-NOT-FOUND", str(right_id))
        return 200, {"id": right_id, "revoked": True}

    async def list_secrets(self, call: Call) -> tuple[int, Any]:
        return 200, await self.control.send(
            "list_secrets",
            {"connection": call.params["name"]},
            hashlib.sha256(uuid.uuid4().bytes).hexdigest(),
        )

    async def set_secret(self, call: Call) -> tuple[int, Any]:
        return 200, await self.control.send(
            "set_secret",
            {
                "connection": call.params["name"],
                "name": _str(call.body, "name"),
                "value": _str(call.body, "value"),
                "actor": self._actor(call),
            },
            call.command,
        )

    async def delete_secret(self, call: Call) -> tuple[int, Any]:
        return 200, await self.control.send(
            "delete_secret",
            {
                "connection": call.params["name"],
                "name": call.params["secret"],
                "actor": self._actor(call),
            },
            call.command,
        )

    # -- providers, subscriptions, events --------------------------------------------

    async def list_providers(self, call: Call) -> tuple[int, Any]:
        return 200, {"providers": await self.catalog.providers()}

    async def get_provider(self, call: Call) -> tuple[int, Any]:
        return 200, await self.catalog.provider(call.params["name"])

    async def register_provider(self, call: Call) -> tuple[int, Any]:
        manifest = call.body.get("manifest")
        keys = call.body.get("signing_keys", [])
        if not isinstance(manifest, dict) or not isinstance(keys, list):
            raise ApiError("FLOW-API-INVALID-REQUEST", "manifest must be an object")
        return 201, await self.control.send(
            "register_provider",
            {
                "manifest": manifest,
                "endpoint": _str(call.body, "endpoint", required=False),
                "trust": str(call.body.get("trust", "operator")),
                "signing_keys": [str(k) for k in keys],
                "publisher": call.body.get("publisher"),
                "image_digest": _str(call.body, "image_digest", required=False),
                "actor": self._actor(call),
            },
            call.command,
        )

    async def maintain_provider(self, call: Call) -> tuple[int, Any]:
        name = call.params["name"]
        manifest = call.body.get("manifest")
        signature = call.body.get("signature")
        if not isinstance(manifest, dict) or not isinstance(signature, dict):
            raise ApiError("FLOW-API-INVALID-REQUEST", "manifest and signature must be objects")
        if (manifest.get("metadata") or {}).get("name") != name:
            raise ApiError("FLOW-API-INVALID-REQUEST", "the manifest names another provider")
        await self.catalog.provider(name)  # 404 for an unknown name
        return 200, await self.control.send(
            "maintain_provider",
            {
                "manifest": manifest,
                "image_digest": _str(call.body, "image_digest"),
                "signature": {
                    "payload": str(signature.get("payload", "")),
                    "signature": str(signature.get("signature", "")),
                },
                "actor": self._actor(call),
            },
            call.command,
        )

    async def decide_provider(self, call: Call) -> tuple[int, Any]:
        name = call.params["name"]
        await self.catalog.provider(name)  # 404 for an unknown name
        return 200, await self.control.send(
            "decide_provider",
            {
                "name": name,
                "decision": _str(call.body, "decision"),
                "reason": _str(call.body, "reason"),
                "actor": self._actor(call),
            },
            call.command,
        )

    async def verify_provider(self, call: Call) -> tuple[int, Any]:
        return 200, await self.catalog.verify_provider(call.params["name"])

    async def list_subscriptions(self, call: Call) -> tuple[int, Any]:
        subs = await self.catalog.subscriptions(call.query.get("provider"))
        seen = [s for s in subs if call.guard.allows(Action.VIEW_WORKFLOW, self._wf(s["folder"]))]
        return 200, {"subscriptions": seen}

    async def _visible_subscription(self, call: Call, sub_id: str) -> dict[str, Any]:
        try:
            sub = await self.catalog.subscription(sub_id)
        except NotFoundError as exc:
            raise ApiError("FLOW-API-NOT-FOUND") from exc
        call.guard.visible(Action.VIEW_WORKFLOW, self._wf(sub["folder"]))
        return sub

    async def get_subscription(self, call: Call) -> tuple[int, Any]:
        return 200, await self._visible_subscription(call, call.params["sub_id"])

    async def reset_position(self, call: Call) -> tuple[int, Any]:
        sub = await self._visible_subscription(call, call.params["sub_id"])
        call.guard.require(Action.SET_TRIGGER, self._wf(sub["folder"]))
        position = _str(call.body, "position", required=False)
        return 200, await self.control.send(
            "reset_position",
            {"subscription": sub["id"], "position": position, "actor": self._actor(call)},
            call.command,
        )

    def _trigger_run(self, folder: str) -> Any:
        # A trigger event starts a service run without a person (SE-05).
        return run_target(folder, "", "service", self.environment.name)

    async def list_events(self, call: Call) -> tuple[int, Any]:
        events = await self.catalog.events(
            call.query.get("subscription"),
            _int(call.query.get("before"), "before"),
            _int(call.query.get("limit"), "limit") or LIST_DEFAULT,
        )
        folders = {s["id"]: s["folder"] for s in await self.catalog.subscriptions()}
        seen = [
            e
            for e in events
            if e["subscription"] in folders
            and call.guard.allows(
                Action.VIEW_RUN_METADATA, self._trigger_run(folders[e["subscription"]])
            )
        ]
        return 200, {"events": seen, "next_before": events[-1]["sequence"] if events else None}

    async def _visible_event(self, call: Call) -> tuple[dict[str, Any], str]:
        try:
            event = await self.catalog.event(self._seq(call))
            folder = (await self.catalog.subscription(event["subscription"]))["folder"]
        except NotFoundError as exc:
            raise ApiError("FLOW-API-NOT-FOUND") from exc
        call.guard.visible(Action.VIEW_RUN_METADATA, self._trigger_run(folder))
        return event, folder

    def _seq(self, call: Call) -> int:
        seq = _int(call.params["seq"], "seq")
        assert seq is not None  # noqa: S101 - path parameter
        return seq

    async def get_event(self, call: Call) -> tuple[int, Any]:
        event, folder = await self._visible_event(call)
        envelope = event.get("envelope")
        if isinstance(envelope, dict) and "data" in envelope:
            mode = payload_view(call.guard, self._trigger_run(folder))
            envelope["data"] = shape(envelope["data"], mode)
            event["payload_view"] = mode
        return 200, event

    async def replay_event(self, call: Call) -> tuple[int, Any]:
        event, folder = await self._visible_event(call)
        call.guard.require(Action.RETRY_RUN, self._trigger_run(folder))
        return 201, await self.control.send(
            "replay", {"sequence": int(event["sequence"]), "actor": self._actor(call)}, call.command
        )

    # -- access model -----------------------------------------------------------------

    def _env_param(self, value: Any) -> str:
        # Only a missing value is the running environment: an empty one is an
        # unset variable of a script, and a guess would give rights nobody named.
        env = self.environment.name if value is None else str(value)
        if env not in ENVIRONMENTS:
            raise ApiError("FLOW-API-INVALID-REQUEST", "unknown environment")
        return env

    @staticmethod
    def _folder_param(value: Any) -> str:
        folder = str(value or "")
        if not folder.startswith("/"):
            raise ApiError("FLOW-API-INVALID-REQUEST", "folder must be a path like /a/b")
        return folder

    def _bindings_target(self, folder: str, environment: str) -> Target:
        return Target(folder=folder, environment=environment)

    async def list_recertification(self, call: Call) -> tuple[int, Any]:
        items = await Recertification(self.access.pool).items()
        state = call.query.get("state")
        return 200, {"items": [i.plain() for i in items if not state or i.state == state]}

    async def start_recertification(self, call: Call) -> tuple[int, Any]:
        call.guard.require(
            Action.MANAGE_BINDINGS, self._bindings_target("/", self.environment.name)
        )
        return 201, await Recertification(self.access.pool).start(actor=self._actor(call))

    async def confirm_recertification(self, call: Call) -> tuple[int, Any]:
        recert = Recertification(self.access.pool)
        try:
            ref = int(call.params["ref"])
        except ValueError as exc:
            raise ApiError("FLOW-API-NOT-FOUND", "right") from exc
        kind = call.params["kind"]
        item = next((i for i in await recert.items() if (i.kind, i.ref) == (kind, ref)), None)
        if item is None:
            raise ApiError("FLOW-API-NOT-FOUND", "right")
        # The owners of the folder of the right confirm it (SE-29).
        call.guard.require(
            Action.MANAGE_BINDINGS, self._bindings_target(item.folder, self.environment.name)
        )
        try:
            done = await recert.confirm(
                kind, ref, actor=self._actor(call), note=str(call.body.get("note") or "")
            )
        except RecertError as exc:
            raise ApiError("FLOW-ACCESS-RECERT-REFUSED", exc.code) from exc
        return 200, done

    async def list_directory_tasks(self, call: Call) -> tuple[int, Any]:
        # Tasks of the whole installation: flow-admin with reach on "/" only.
        call.guard.require(
            Action.MANAGE_BINDINGS, self._bindings_target("/", self.environment.name)
        )
        rows = await self.access.pool.fetch(
            "SELECT id, kind, person_id, object_kind, object_id, created_at, done_by, done_at,"
            " note FROM flow_directory.tasks WHERE $1 OR done_at IS NULL ORDER BY id",
            call.query.get("all") in {"1", "true"},
        )
        return 200, {"tasks": [plain(dict(r)) for r in rows]}

    async def list_host_locks(self, call: Call) -> tuple[int, Any]:
        call.guard.require(
            Action.MANAGE_BINDINGS, self._bindings_target("/", self.environment.name)
        )
        rows = await self.access.pool.fetch(
            "SELECT id, person_id, actor, reason, requested_at, applied_at"
            " FROM flow_directory.host_actions"
            " WHERE kind = 'lock' AND lifted_at IS NULL ORDER BY id"
        )
        return 200, {"locks": [plain(dict(r)) for r in rows]}

    async def lift_host_lock(self, call: Call) -> tuple[int, Any]:
        """flow-admin lifts a host lock once the IdP is back (ADR 0065); the
        host command itself cannot lift anything."""
        call.guard.require(
            Action.MANAGE_BINDINGS, self._bindings_target("/", self.environment.name)
        )
        reason = str(call.body.get("reason") or "").strip()
        if not 1 <= len(reason) <= 1000:  # noqa: PLR2004
            raise ApiError("FLOW-API-INVALID-REQUEST", "reason of 1 to 1000 characters")
        try:
            action_id = int(call.params["action_id"])
        except ValueError as exc:
            raise ApiError("FLOW-API-NOT-FOUND", "lock") from exc
        actor = self._actor(call)
        async with self.access.pool.acquire() as con, con.transaction():
            person = await con.fetchval(
                "UPDATE flow_directory.host_actions SET lifted_by = $2,"
                " lifted_at = clock_timestamp()"
                " WHERE id = $1 AND kind = 'lock' AND lifted_at IS NULL RETURNING person_id",
                action_id,
                actor,
            )
            if person is None:
                raise ApiError("FLOW-API-NOT-FOUND", "lock")
            await governance.append(
                con,
                "outage.lock_lifted",
                object_kind="person",
                object_id=person,
                actor=actor,
                detail={"action": action_id},
            )
        return 200, {"id": action_id, "lifted": True}

    async def finish_directory_task(self, call: Call) -> tuple[int, Any]:
        call.guard.require(
            Action.MANAGE_BINDINGS, self._bindings_target("/", self.environment.name)
        )
        note = str(call.body.get("note") or "").strip()
        if not 1 <= len(note) <= 1000:  # noqa: PLR2004
            raise ApiError("FLOW-API-INVALID-REQUEST", "note of 1 to 1000 characters")
        try:
            task_id = int(call.params["task_id"])
        except ValueError as exc:
            raise ApiError("FLOW-API-NOT-FOUND", "task") from exc
        actor = self._actor(call)
        async with self.access.pool.acquire() as con, con.transaction():
            row = await con.fetchrow(
                "UPDATE flow_directory.tasks SET done_by = $2, done_at = clock_timestamp(),"
                " note = $3 WHERE id = $1 AND done_at IS NULL"
                " RETURNING kind, person_id, object_kind, object_id",
                task_id,
                actor,
                note,
            )
            if row is None:
                raise ApiError("FLOW-API-NOT-FOUND", "open task")
            await governance.append(
                con,
                "directory.task_done",
                object_kind=row["object_kind"],
                object_id=row["object_id"],
                actor=actor,
                detail={"task": task_id, "kind": row["kind"], "person": row["person_id"]},
            )
        return 200, {"id": task_id, "done_by": actor}

    async def list_bindings(self, call: Call) -> tuple[int, Any]:
        folder = self._folder_param(call.query.get("folder", "/"))
        env = self._env_param(call.query.get("environment"))
        call.guard.require(Action.MANAGE_BINDINGS, self._bindings_target(folder, env))
        return 200, {
            "bindings": await self.access.listing(folder, env),
            "environment": env,
            "running_environment": self.environment.name,
        }

    async def create_binding(self, call: Call) -> tuple[int, Any]:
        folder = self._folder_param(call.body.get("folder"))
        env = self._env_param(call.body.get("environment"))
        call.guard.require(Action.MANAGE_BINDINGS, self._bindings_target(folder, env))
        try:
            kind = SubjectKind(str(call.body.get("kind")))
            role = FolderRole(str(call.body.get("role")))
        except ValueError as exc:
            raise ApiError("FLOW-API-INVALID-REQUEST", "unknown kind or role") from exc
        subject = str(_str(call.body, "subject"))
        await self._known_person(kind.value, subject, call)
        try:
            binding_id = await self.access.bind(kind, subject, folder, role, env, self._actor(call))
        except AccessStoreError as exc:
            raise ApiError("FLOW-API-ACCESS-CHANGE-REFUSED", exc.code) from exc
        # A right counts in its environment only: the answer names it, and the
        # one this installation runs in, where the right has to be to work here.
        return 201, {
            "id": binding_id,
            "kind": kind.value,
            "subject": call.body["subject"],
            "folder": folder,
            "role": role.value,
            "environment": env,
            "running_environment": self.environment.name,
            # A hint, never a refusal: the right takes effect with the first
            # member of the group the directory learns of.
            **(
                {"nobody_known": True}
                if kind is SubjectKind.GROUP
                and await directory.nobody_in(self.access.pool, subject)
                else {}
            ),
        }

    async def revoke_binding(self, call: Call) -> tuple[int, Any]:
        binding_id = _int(call.params["binding_id"], "binding_id")
        assert binding_id is not None  # noqa: S101 - path parameter
        binding = await self.access.binding(binding_id)
        if binding is None:
            raise ApiError("FLOW-API-NOT-FOUND")
        call.guard.visible(
            Action.MANAGE_BINDINGS, self._bindings_target(binding.folder, binding.environment)
        )
        try:
            await self.access.revoke(binding_id, actor=self._actor(call))
        except AccessStoreError as exc:
            raise ApiError("FLOW-API-ACCESS-CHANGE-REFUSED", exc.code) from exc
        return 200, {"id": binding_id, "revoked": True}

    async def create_folder(self, call: Call) -> tuple[int, Any]:
        path = self._folder_param(call.body.get("path"))
        parent = path.rsplit("/", 1)[0] or "/"
        call.guard.require(
            Action.MANAGE_BINDINGS, self._bindings_target(parent, self.environment.name)
        )
        try:
            await self.access.create_folder(path, actor=self._actor(call))
        except AccessStoreError as exc:
            raise ApiError("FLOW-API-ACCESS-CHANGE-REFUSED", exc.code) from exc
        return 201, {"path": path}

    async def simulate_access(self, call: Call) -> tuple[int, Any]:
        """SE-36 "what may X": the asker states realm roles and groups of X
        (they live in the identity provider); the bindings come from the store."""
        subject = call.body.get("subject")
        target = call.body.get("target", {})
        if not isinstance(subject, dict) or not isinstance(target, dict):
            raise ApiError("FLOW-API-INVALID-REQUEST", "subject and target must be objects")
        token = Principal(
            subject=str(subject.get("subject") or subject.get("person_id") or "simulated"),
            person_id=str(subject.get("person_id", "")),
            roles=frozenset(str(r) for r in subject.get("roles", [])),
            groups=frozenset(str(g) for g in subject.get("groups", [])),
            service=bool(subject.get("service", False)),
        )
        try:
            simulated: AccessPrincipal = await self.access.principal(token)
        except AccessStoreError:
            # A locked person may do nothing (SE-26): no bindings at all.
            simulated = await self.access.principal(
                dataclasses.replace(token, person_id="", groups=frozenset())
            )
        try:
            where = Target(
                folder=self._folder_param(target.get("folder", "/")),
                environment=self._env_param(target.get("environment")),
                run_person=str(target.get("run_person", "")),
                run_mode=str(target.get("run_mode", "")),
                authors=frozenset(str(a) for a in target.get("authors", [])),
                risk_level=str(target.get("risk_level", "")),
                connection=str(target.get("connection", "")),
            )
        except (TypeError, ValueError) as exc:
            raise ApiError("FLOW-API-INVALID-REQUEST", "bad target") from exc
        answers = what_may(call.guard.principal, simulated, where, call.guard.now)
        # SE-60: simulations are part of the governance chain.
        await governance.append(
            self.access.pool,
            "access.simulated",
            object_kind="folder",
            object_id=where.folder,
            actor=self._actor(call),
            detail={
                "subject": token.person_id or token.subject,
                "environment": where.environment,
            },
        )
        return 200, {
            "decisions": [
                {
                    "action": action.value,
                    "allowed": d.allowed,
                    "reason": d.reason,
                    "obligations": sorted(d.obligations),
                }
                for action, d in answers
            ]
        }

    async def list_switches(self, call: Call) -> tuple[int, Any]:
        """The stop of the whole installation, for the notice every signed-in
        person sees (FLO-55-A1, PLT-61-A1). The scopes of folders, workflows,
        providers and capabilities name objects: they are listed only for
        callers who may set a kill switch at the root."""
        scopes = await self.layer.kill_switches()
        stopped = switches.installation_switch(scopes)
        notice = None
        if stopped is not None:
            notice = (
                platform_halt.NOTICE
                if stopped == platform_halt.SCOPE
                else platform_halt.GLOBAL_NOTICE
            )
        root = Target(folder="/", environment=self.environment.name)
        answer: dict[str, Any] = {"stopped": stopped is not None, "by": stopped, "notice": notice}
        if call.guard.allows(Action.KILL_SWITCH, root):
            answer["switches"] = scopes
        return 200, answer

    async def services_report(self) -> dict[str, Any]:
        """The report of the page "Angebundene Dienste", as ``flow-doctor
        --services`` makes it (FLO-12-A3)."""
        return await connected_services.diagnose(
            stack=self.stack,
            model_gateway=self.environment.model_gateway,
            prefs=self.core_preference,
            urls=self.service_urls,
            reach=self.service_reach,
        )

    async def list_services(self, call: Call) -> tuple[int, Any]:
        """What Flow has of the platform, for every signed-in person
        (FLO-24). It names services of the installation, no object of a
        folder, and takes no parameter."""
        if call.query:
            raise ApiError("FLOW-API-INVALID-REQUEST", "no query parameter is known")
        return 200, await self.services_report()

    async def set_switch(self, call: Call) -> tuple[int, Any]:
        """Kill switch of a folder or a workflow; global, provider and
        capability switches only under break-glass (SE-27, ADR 0060)."""
        scope = str(_str(call.body, "scope"))
        on = call.body.get("on")
        if not isinstance(on, bool):
            raise ApiError("FLOW-API-INVALID-REQUEST", "on must be true or false")
        kind, _, name = scope.partition(":")
        if kind == "folder" and name.strip("/"):
            # Access paths are "/a/b"; runs carry the definition folder "a/b".
            path = self._folder_param("/" + name.strip("/"))
            target = Target(folder=path, environment=self.environment.name)
            scope = "folder:" + path[1:]
        elif kind == "workflow" and name:
            history = await self.deployments.history(name)
            if not history:
                raise ApiError("FLOW-API-NOT-FOUND")
            target = self._wf(history[0]["folder"]).replace(
                authors=frozenset(h["created_by"] for h in history)
            )
            if not call.guard.allows(Action.KILL_SWITCH, target):
                call.guard.visible(Action.VIEW_WORKFLOW, target)
        elif scope == "global" or (kind in {"provider", "capability"} and name):
            # Installation-wide switches only under break-glass (SE-27, ADR 0060);
            # flow-control checks the activation again.
            target = Target(folder="/", environment=self.environment.name)
            decision = call.guard.require(Action.KILL_SWITCH, target)
            if "breakglass" not in decision.obligations:
                raise ApiError(code("breakglass_inactive"))
        else:
            raise ApiError(
                "FLOW-API-INVALID-REQUEST",
                "scope must be folder:/path, workflow:name, global, provider:name"
                " or capability:name",
            )
        call.guard.require(Action.KILL_SWITCH, target)
        # AR-48: actor and reason in the audit, for setting and for clearing
        # (FLO-55-A3); one person suffices (KE-15).
        reason = str(_str(call.body, "reason"))
        if len(reason) > _REASON_MAX:
            raise ApiError(
                "FLOW-API-INVALID-REQUEST", f"reason is at most {_REASON_MAX} characters"
            )
        unknown = sorted(set(call.body) - {"scope", "on", "reason"})
        if unknown:
            raise ApiError("FLOW-API-INVALID-REQUEST", f"unknown fields {unknown}")
        return 200, await self.control.send(
            "kill_switch",
            {"scope": scope, "on": on, "reason": reason, "actor": self._actor(call)},
            call.command,
        )

    # -- HTTP -----------------------------------------------------------------------

    async def authenticate(self, request: Request, surface: str = "") -> Principal:
        """The caller of ``request``. ``surface`` is the audience of the catalog
        entry the route belongs to (names.USE for the MCP surface ``use``,
        names.ME for the module API of the personal area), empty elsewhere."""
        auth = request.headers.get("authorization", "")
        if not auth.lower().startswith("bearer "):
            raise ApiError("FLOW-API-UNAUTHENTICATED", "no bearer token")
        try:
            principal = await self.verifier.verify(auth[7:].strip())
        except TokenError as exc:
            raise ApiError("FLOW-API-UNAUTHENTICATED", str(exc)) from exc
        except KeysUnavailableError as exc:
            raise keys_unavailable() from exc
        if not _audience_fits(principal, surface):
            raise ApiError("FLOW-API-UNAUTHENTICATED", "token for another surface")
        # A check identity of the smoke carries no realm role; the access
        # check gives it the check grant only (ADR 0176).
        if not principal.roles and not await self.access.is_check_identity(principal):
            raise ApiError("FLOW-API-FORBIDDEN", "no flow role")
        return principal

    async def invoke(  # noqa: PLR0917 - the parts of one request
        self,
        op: Op,
        principal: Principal,
        params: dict[str, str],
        query: dict[str, str],
        body: dict[str, Any],
        key: str | None,
        handler: Handler | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> tuple[int, Any, bool]:
        """Access check, idempotency and the handler; returns status, body, replayed.

        The capability is checked here; the reach on the concrete object is
        checked by the handler, which knows the object (SE-10)."""
        governance.begin_request()
        _decision_token_decides_only(op, principal)
        self._decided_by_a_listed_client(op, principal)
        self._no_audit_read_in_the_stack(op)
        if self.limits is not None:
            await self.limits.admit(principal, op.name)
        if self.connections is not None:
            self.environment = await self.connections.environment(self.base_environment)
        try:
            access = await self.access.principal(principal, self.environment.name)
        except AccessStoreError as exc:
            # Locked in the directory (SE-26, P-11): the session ends here.
            raise ApiError("FLOW-API-UNAUTHENTICATED", exc.code) from exc
        on_behalf = body.get("on_behalf_of") if op.name in DELEGABLE_OPS else None
        if on_behalf:
            # SE-28: act for the delegator, never with more than either of both.
            try:
                access = await self.access.acting_for(access, str(on_behalf), self.environment.name)
            except AccessStoreError as exc:
                raise ApiError("FLOW-ACCESS-NO-DELEGATION") from exc
        guard = Guard(access, self.environment.name, dt.datetime.now(dt.UTC))
        if op.action is not None:
            guard.capable(op.action)
        run = handler or self._handler(op.name)
        if not op.writes:
            status, answer = await run(
                Call(principal, params, query, body, guard, headers=dict(headers or {}))
            )
            return status, answer, False
        if not key or len(key) > 255:  # noqa: PLR2004
            raise ApiError("FLOW-API-IDEMPOTENCY-KEY-REQUIRED", "header Idempotency-Key")
        path = op.path.format(**params)
        printed = {k: ("<secret>" if k in op.secret else v) for k, v in body.items()}
        fingerprint = hashlib.sha256(
            json.dumps([op.method, path, printed], sort_keys=True).encode()
        ).hexdigest()
        begun = await self.idempotency.begin(principal.subject, key, fingerprint)
        if isinstance(begun, Stored):
            return begun.status, begun.body, True
        if begun == "mismatch":
            raise ApiError("FLOW-API-IDEMPOTENCY-KEY-REUSED", key)
        if begun == "pending":
            raise ApiError("FLOW-API-IDEMPOTENCY-IN-PROGRESS", key)
        command = hashlib.sha256(
            json.dumps([principal.subject, key, fingerprint]).encode()
        ).hexdigest()
        call = Call(principal, params, query, body, guard, command, dict(headers or {}))
        try:
            status, answer = await run(call)
        except BaseException:
            await self.idempotency.abandon(principal.subject, key)
            raise
        await self.idempotency.finish(principal.subject, key, status, answer)
        return status, answer, False

    def _no_audit_read_in_the_stack(self, op: Op) -> None:
        """Before any store is asked and the same for everyone: no word on
        whether rows exist (FLO-52-A6 as changed, PLT-64-A1)."""
        if self.stack and op.name in platform_audit.AUDIT_READ_OPERATIONS:
            raise ApiError("FLOW-API-NOT-FOUND", **{"class": "forbidden_or_not_found"})

    def _handler(self, name: str) -> Handler:
        extension = EXTENSIONS.get(name)
        if extension is None:
            handler: Handler = getattr(self, name)
            return handler
        return functools.partial(extension, self)

    def _endpoint(self, op: Op) -> Callable[[Request], Awaitable[Response]]:
        async def endpoint(request: Request) -> Response:
            lang = language(request.headers.get("accept-language"))
            correlation = platform_audit.correlation_of(request.headers)
            principal: Principal | None = None
            try:
                principal = await self.authenticate(
                    request, names.ME if me_settings.of_contract(op.path) else ""
                )
                body: dict[str, Any] = {}
                # A DELETE carries no body; one sent is read, so that it is
                # refused and never replays the answer of another request.
                if request.method in ("POST", "PUT", "DELETE"):
                    raw = await request.body()
                    if len(raw) > BODY_MAX_BYTES:
                        raise ApiError("FLOW-API-BODY-TOO-LARGE", f"at most {BODY_MAX_BYTES}")
                    try:
                        parsed = json.loads(raw or b"{}")
                    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                        raise ApiError("FLOW-API-INVALID-REQUEST", "body is not JSON") from exc
                    if not isinstance(parsed, dict):
                        raise ApiError("FLOW-API-INVALID-REQUEST", "body must be an object")
                    body = parsed
                # Rows written for this request carry its correlation id and
                # the authorized party of its token (PLT-19, ADR 0132).
                with platform_audit.request(
                    correlation_id=correlation,
                    azp=principal.azp or None,
                    service=principal.subject if principal.service else None,
                ):
                    status, answer, replayed = await self.invoke(
                        op,
                        principal,
                        dict(request.path_params),
                        dict(request.query_params),
                        body,
                        request.headers.get("idempotency-key"),
                        headers=_passed(request),
                    )
            except ApiError as exc:
                if principal is not None:
                    await self._audit_refusal(op, principal, exc, correlation)
                return _refusal(op, exc, request, lang)
            except (NotFoundError, RunNotFoundError) as exc:
                return error_response(ApiError("FLOW-API-NOT-FOUND", str(exc)), lang)
            except InvalidTransitionError as exc:
                return error_response(ApiError("FLOW-API-CONFLICT", str(exc)), lang)
            except FolderError as exc:
                return error_response(ApiError("FLOW-API-INVALID-REQUEST", str(exc)), lang)
            if isinstance(answer, Response):
                return answer  # a file with its own bytes (the bundle, ADR 0114)
            headers = _answer_headers(op, request, status, answer)
            if replayed:
                headers["Idempotency-Replayed"] = "true"
            return JSONResponse(answer, status_code=status, headers=headers)

        return endpoint

    async def _audit_refusal(
        self, op: Op, principal: Principal, error: ApiError, correlation: str
    ) -> None:
        """PLT-19-A2: in the stack a write that flow-api refuses for the
        rights of the caller is one ``denied`` row, named by the operation
        and its code, never by what was sent."""
        if not op.writes or error.status not in _REFUSED_STATUS or error.audited:
            return
        if platform_audit.forwarder() is None:
            return
        with platform_audit.request(
            correlation_id=correlation,
            azp=principal.azp or None,
            service=principal.subject if principal.service else None,
        ):
            async with self.deployments.pool.acquire() as con, con.transaction():
                await platform_audit.forward(
                    con,
                    f"api.{op.name}",
                    object_kind="operation",
                    object_id=op.name,
                    actor=principal.person_id or principal.subject,
                    result="denied",
                    error_code=error.code,
                )

    def routes(self) -> list[Route]:
        routes = [
            Route(
                PREFIX + "/openapi.json",
                lambda _r: JSONResponse(openapi(self.stack)),
                methods=["GET"],
            )
        ]
        # Fixed paths before templated ones (/workflows/validate before /workflows/{name}).
        ordered = sorted(OPERATIONS, key=lambda o: "{" in o.path)
        routes += [
            Route(PREFIX + op.path, self._endpoint(op), methods=[op.method], name=op.name)
            for op in ordered
        ]
        return routes

    def app(
        self,
        probes: Mapping[str, Probe] | None = None,
        security: str | None = None,
        state: ProcessState | None = None,
    ) -> Starlette:
        """The API, the MCP surfaces, ``/healthz``, ``/readyz`` with ``probes`` and
        ``/.well-known/security.txt`` (``security`` replaces the shipped text)."""
        from papaia_flow_services.mcp import McpSurface  # noqa: PLC0415 - mutual use

        mcp = [
            Route("/mcp/use", McpSurface(self, "use").endpoint, methods=["POST"]),
            Route("/mcp/build", McpSurface(self, "build").endpoint, methods=["POST"]),
        ]
        # FLO-56-A6: the strict content policy on every answer.
        return SafeApp(
            routes=health_routes(probes, security=security, state=state) + self.routes() + mcp
        )

    def _decided_by_a_listed_client(self, op: Op, principal: Principal) -> None:
        """FLO-30-A6: a decision comes from a decision client of the bundle or
        from a module client the relay contract names for its route; any
        other client is refused before a store is asked, whatever its scope."""
        if op.name not in DECISION_OPS:
            return
        allowed = set(self.decision_clients)
        if op.name in DECISION_RELAY_ROUTES:
            allowed |= relay_routes.callers_of(*DECISION_RELAY_ROUTES[op.name])
        if principal.azp not in allowed:
            raise ApiError("FLOW-APPROVAL-CLIENT-REFUSED", principal.azp or "no azp")


def _audience_fits(principal: Principal, surface: str) -> bool:
    """Whether the token of ``principal`` may be used on a route of ``surface``
    (ADR 0183): Flow's own audience fits every route; the audience of flow.use
    or flow.me fits its own surface only. The chat's token, made for the MCP
    surface ``use``, thus opens neither the personal area nor the API, and the
    personal area's token opens no tool. A principal without accepted
    audiences was made by no verifier with surfaces; it fits as before."""
    own = principal.audiences
    return not own or bool(own - names.SURFACE_AUDIENCES) or surface in own


def _decision_token_decides_only(op: Op, principal: Principal) -> None:
    """A token with the decision scope decides and does nothing else (ADR 0147)."""
    if APPROVAL_SCOPE in principal.scopes and op.name not in DECISION_OPS:
        raise ApiError("FLOW-APPROVAL-SCOPE-DECISION-ONLY", op.name)


def _refusal(op: Op, error: ApiError, request: Request, lang: str) -> JSONResponse:
    """A refusal; on the routes of the personal area in the shape of its contract."""
    error = me_settings.contract_error(op.path, error)
    if me_settings.of_contract(op.path):
        correlation = platform_audit.correlation_of(request.headers)
        return me_settings.contract_error_response(error, correlation)
    return error_response(error, lang)


def _answer_headers(op: Op, request: Request, status: int, answer: Any) -> dict[str, str]:
    headers = {"Cache-Control": "no-store"} if op.no_store else {}
    if op.max_age:
        headers["Cache-Control"] = f"private, max-age={op.max_age}"
    if me_settings.of_contract(op.path):
        headers |= me_settings.contract_headers(answer)
    where = me_settings.location(op.name, request.path_params, status, answer)
    if where is not None:
        headers["Location"] = where
    return headers


START_FIELDS = frozenset({"workflow", "input", "channel", "origin"})


def _conversation_origin(value: Any, *, from_conversation: bool) -> str | None:
    """Where a conversation took place (ADR 0193): platform-chat by default,
    only with a start from a conversation; None for any other start."""
    if value is not None and (not from_conversation or value not in conversation.ORIGINS):
        raise ApiError(
            "FLOW-API-INVALID-REQUEST", "origin is platform-chat or work, with a conversation"
        )
    if not from_conversation:
        return None
    return str(value) if value is not None else conversation.ORIGINS[0]


# Refusals for the rights of the caller (PLT-19-A2); a 404 of a route that
# hides whether an object exists counts as one.
_REFUSED_STATUS = frozenset({403, 404})


def _start_schema(data: Mapping[str, Any], prefer: str | None = None) -> dict[str, Any]:
    """The input schema of a start: that of the trigger of type ``prefer``
    when the workflow declares one (ADR 0202), else that of the first
    trigger, as the listing for a conversation shows it (ADR 0150); any
    object without one."""
    triggers = [t for t in (data.get("spec") or {}).get("triggers") or [] if isinstance(t, dict)]
    chosen = next((t for t in triggers if prefer and t.get("type") == prefer), None)
    if chosen is None and triggers:
        chosen = triggers[0]
    schema = chosen.get("input_schema") if chosen else None
    return dict(schema) if isinstance(schema, Mapping) else {"type": "object"}


# Triggers of a start by a person over POST /runs (ADR 0202); webhook@1 has
# a route of its own, a conversation start is opened by the release.
START_TRIGGERS = frozenset({"manual@1", "api@1", "mcp@1", "form@1"})


def _check_start(
    data: Mapping[str, Any], name: str, given: dict[str, Any], *, by_hand: bool
) -> None:
    """A start over POST /runs outside a conversation (ADR 0202): only of a
    workflow that declares a start by a person, a timed or received one
    starts by its trigger; and the input fits the schema or nothing starts
    (422): another module's start as the person (FL-24, FLO-37-A1/A2), a
    start by hand against its manual trigger."""
    if not _start_triggers(data):
        raise ApiError("FLOW-RUN-NO-START-TRIGGER", name)
    errors = forms.field_errors(_start_schema(data, "manual@1" if by_hand else None), given)
    if errors:
        raise ApiError("FLOW-RUN-INPUT-INVALID", name, errors=errors)


def _start_triggers(data: Mapping[str, Any]) -> list[str]:
    """The declared triggers of ``data`` a person starts a run by."""
    triggers = (data.get("spec") or {}).get("triggers") or []
    return [
        str(t["type"]) for t in triggers if isinstance(t, dict) and t.get("type") in START_TRIGGERS
    ]


# Refusals of a start from a conversation that would tell whether a workflow
# exists or is shared; they are answered as not startable (FLO-39-A2).
HIDDEN_CODES = frozenset({"FLOW-API-NOT-FOUND", "FLOW-API-NOT-ACTIVE", "FLOW-API-FORBIDDEN"})


# The channel of the listing of workflows a person may start from Studio (FL-22).
STUDIO_CHANNEL = "studio"
LISTING_CHANNELS = (conversation.CHANNEL, STUDIO_CHANNEL)


def _startable_listing(query: Mapping[str, str]) -> str | None:
    """``startable`` and ``channel`` come together and name the conversation
    (FL-26) or Studio (FL-22); anything else is refused rather than read as
    the plain list. None: the plain list."""
    if "startable" not in query and "channel" not in query:
        return None
    channel = query.get("channel")
    if query.get("startable") != "true" or channel not in LISTING_CHANNELS:
        raise ApiError(
            "FLOW-API-INVALID-REQUEST",
            "startable=true goes together with channel=conversation or channel=studio",
        )
    return channel


def _passed(request: Request) -> dict[str, str]:
    """The request headers a handler may read (ADR 0124)."""
    return {h: request.headers[h] for h in PASSED_HEADERS if h in request.headers}


# ``if-none-match``: the first save of a new workflow draft (ADR 0166).
PASSED_HEADERS = (
    "if-match",
    "if-none-match",
    relay_routes.ORIGIN_HEADER,
    trace_notice.HEADER,
)


def error_response(error: ApiError, lang: str = "en") -> JSONResponse:
    headers = {"WWW-Authenticate": "Bearer"} if error.status == 401 else {}  # noqa: PLR2004
    if "retry_after" in error.extra:
        # Rate limits and quotas say when to come back (ADR 0117).
        headers["Retry-After"] = str(error.extra["retry_after"])
    return JSONResponse(
        problem(error, lang),
        status_code=error.status,
        media_type="application/problem+json",
        headers=headers or None,
    )


OPS_BY_NAME = {op.name: op for op in OPERATIONS}


def _note_filter(value: Any) -> tuple[str, str] | None:
    """``<name>:<text>`` of the note search (ADR 0187)."""
    if value is None or value == "":
        return None
    name, sep, text = str(value).partition(":")
    if (
        not sep
        or not re.fullmatch(ID_PATTERN, name)
        or not text.strip()
        or len(text) > NOTE_MAX_LENGTH
    ):
        raise ApiError("FLOW-API-INVALID-REQUEST", "note is <name>:<text>")
    return name, text.strip()
