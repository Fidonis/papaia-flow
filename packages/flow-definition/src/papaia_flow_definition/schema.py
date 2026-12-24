"""JSON Schema of the definition format ``flow.papaia/v1beta1``.

The schema is built here and committed as ``schema/workflow-v1beta1.json`` for
the editor and other consumers; a test keeps both identical. Regenerate with
``python -m papaia_flow_definition.schema <path>``.

Design rules:

* block-structured control flow only (AR-11): nested step lists, no jump target;
* every type name carries a major version ``@<n>`` (AR-27);
* built-in types touch no foreign system (ADR 0186 lifted the bound of 30
  of FA-05); everything that does is a provider action
  ``<provider>/<action>@<n>`` or ``mcp@1``;
* unknown fields are rejected (``unevaluatedProperties: false``).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from papaia_flow_definition import settings as setting_rules

SCHEMA_ID = "https://schemas.papaia.de/flow/workflow-v1beta1.json"
SCHEMA_PATH = Path(__file__).parent / "schema" / "workflow-v1beta1.json"
MAX_EXAMPLES = 12
MAX_EXAMPLE_LENGTH = 80
API_VERSION = "flow.papaia/v1beta1"

# The eight data classes of papaia Studio, lowest first (SE-50).
DATA_CLASSES = (
    "public",
    "internal",
    "partner_contact",
    "personal",
    "employee",
    "confidential",
    "special",
    "professional_secret",
)

IDENTITY_MODES = ("service", "caller", "approver", "owner")

# Compliance fields of a release (review panel item 7). Legal bases of
# Art. 6 (1) GDPR, plus "not_personal" for workflows without personal data.
LEGAL_BASES = (
    "consent",
    "contract",
    "legal_obligation",
    "vital_interests",
    "public_task",
    "legitimate_interests",
    "not_personal",
)
# Retention classes (C5). Recorded and shown; they take effect only after
# the legal review, until then the retention defaults apply.
RETENTION_CLASSES = ("default", "buchungsbeleg", "handelsbrief", "aktenplan", "custom")
# Purpose category under Regulation (EU) 2024/1689.
AI_ACT_CATEGORIES = ("not_ai", "minimal", "transparency", "high_risk", "prohibited")
# The eight areas of Annex III of Regulation (EU) 2024/1689.
ANNEX_III_AREAS = (
    "biometrics",
    "critical_infrastructure",
    "education",
    "employment",
    "essential_services",
    "law_enforcement",
    "migration",
    "justice",
)

# Further compliance fields (ADR 0073).
PURPOSE_CATEGORY_PATTERN = r"^[a-z0-9][a-z0-9_.-]{0,62}$"  # Studio's label pattern
DATA_SUBJECTS = (
    "employees",
    "applicants",
    "customers",
    "prospects",
    "suppliers",
    "members",
    "citizens",
    "patients",
    "students",
    "children",
    "other",
)
# Conditions of Art. 9 (2) GDPR, letters (a) to (j).
SPECIAL_CONDITIONS = (
    "explicit_consent",
    "employment_social_security",
    "vital_interests",
    "foundation_members",
    "made_public",
    "legal_claims",
    "substantial_public_interest",
    "health_care",
    "public_health",
    "archiving_research",
)
AUTOMATED_EXCEPTIONS = ("contract", "law", "explicit_consent")  # Art. 22 (2)
DPIA_STATUS = ("done", "not_required")
TRANSFER_MECHANISMS = ("adequacy", "standard_clauses", "binding_rules", "derogation")

# ``webhook``: a call of flow-api with a person's token; the run acts as that
# person (FLO-28-A4 (a), ADR 0169). Signed webhooks of systems are the
# provider trigger ``webhook/receive``.
BUILTIN_TRIGGER_TYPES = ("manual", "api", "mcp", "form", "workflow", "webhook")

CONTROL_TYPES = (
    "switch",
    "for",
    "repeat",
    "parallel",
    "try",
    "block",
    "batch",
    "wait",
    "wait_signal",
    "subflow",
    "validate",
    "end",
    "set",
    "transform",
    "data",
    # A model with a fixed list of tools (ADR 0192): the walk plans its
    # rounds and every tool call as steps of their own.
    "llm.tools",
)
EFFECT_TYPES = (
    "mcp",
    "llm",
    "approval",
    "notify",
    "artifact.put",
    "artifact.get",
    "state.get",
    "state.set",
    "emit",
    "answer",
)
BUILTIN_STEP_TYPES = CONTROL_TYPES + EFFECT_TYPES
# Steps that call a language model: every rule on models holds for each
# (route, budget, class, answer of a model; ADR 0084, ADR 0159, ADR 0192).
MODEL_TYPES = frozenset({"llm", "llm.tools"})

# Type of an event a workflow emits (ADR 0119): dotted lower-case words.
EVENT_TYPE_PATTERN = r"^[a-z][a-z0-9_]*(\.[a-z0-9_]+)*$"

# Answer of a webhook trigger to its caller (ADR 0121). The same bounds are
# checked again where the answer is built and sent
# (``papaia_flow_contract_core.answer``); a test keeps both equal.
ANSWER_TRIGGER_TYPE = "webhook/receive@1"
ANSWER_MODES = ("ack", "step")
ANSWER_STATUSES = (200, 201, 202, 204, 400, 404, 409, 422)
ANSWER_MEDIA_TYPES = ("application/json", "text/plain")
ANSWER_HEADERS = ("content-language", "etag", "last-modified", "retry-after")
# Who calls a webhook is a system outside: never personal data (SE-40).
ANSWER_CLASSES = ("public", "internal")
ANSWER_TIMEOUT_MAX_S = 30
ANSWER_BODY_MAX_BYTES = 16 * 1024

# Steps that make a run wait (AR-06, AR-16).
MAX_CHOICE_SIGNALS = 16
WAITING_TYPES = ("approval", "wait", "wait_signal", "batch", "subflow")

# Fields that do not touch behaviour (AR-66). Closed list; scopes: absolute
# pointer, "trigger:" relative to every trigger, "step:" relative to every step.
NON_BEHAVIOURAL = (
    "/metadata/title",
    "/metadata/description",
    "/metadata/icon",
    "/metadata/labels",
    "/spec/ui",
    "trigger:/title",
    "trigger:/description",
    "trigger:/ui",
    "step:/title",
    "step:/description",
    "step:/ui",
    "step:/form/ui",
)

# The symbols a workflow may show in the library and the console: names of
# the kit's sprite, a closed list so no other drawing is ever referenced.
WORKFLOW_ICONS = (
    "flow",
    "mail",
    "mail-open",
    "inbox",
    "send",
    "reply-all",
    "file-text",
    "file-spreadsheet",
    "folder",
    "archive",
    "paperclip",
    "calendar",
    "clock",
    "bell",
    "chart-column",
    "chart-line",
    "database",
    "table",
    "server",
    "cloud",
    "shield-check",
    "key",
    "lock",
    "user",
    "house",
    "work",
    "flag",
    "pin",
    "sparkles",
    "messages-square",
    "presentation",
    "search",
    "settings",
    "plug",
)

# The provider part takes ``_`` for the types of a link (ADR 0115).
PROVIDER_TYPE_PATTERN = r"^[a-z][a-z0-9_-]{0,62}/[a-z][a-z0-9_-]{0,62}@[1-9][0-9]*$"
ID_PATTERN = r"^[a-z][a-z0-9_-]{0,62}$"
NAME_PATTERN = r"^[a-z][a-z0-9-]{0,62}$"
# Service accounts of Flow: one per purpose, ``svc-flow-<purpose>`` (D-06,
# V-12, ISB-B18).
SERVICE_ACCOUNT_PATTERN = r"^svc-flow-[a-z][a-z0-9-]{0,53}$"
# Folder path below the root, depth at most 4 (part 3.3), e.g. ``finance/invoices``.
FOLDER_PATTERN = r"^[a-z][a-z0-9-]{0,62}(/[a-z][a-z0-9-]{0,62}){0,3}$"
DURATION_PATTERN = r"^[1-9][0-9]*(ms|s|m|h|d|bh|bd)$"
DIGEST_PATTERN = r"^sha256:[0-9a-f]{64}$"
APP_REF_PATTERN = r"^[A-Za-z0-9._:-]{1,128}$"  # a Studio app id (papaia.task-item/1 app_ref)
MAX_REPEAT = 10_000  # GW-17 upper limit
LLM_MAX_TOKENS = 32_768  # answer tokens of one language-model call
LLM_TEST_CASES_MAX = 50  # cases of one test set (ADR 0083)
LLM_BUDGET_PERIODS = ("day", "month")
BATCH_SIZE_MAX = 5000  # GW-16
BATCH_PARALLEL_MAX = 32  # GW-16
NOTES_MAX = 10  # notes of a run (ADR 0187)
NOTE_MAX_LENGTH = 200  # characters of one note; cut beyond
DATA_OPS_MAX = 20  # operations of one data step (ADR 0186)
TOOLS_MAX = 20  # tools of one llm.tools step (ADR 0192)
TOOL_ROUNDS_MAX = 20  # rounds of one llm.tools step
# A tool is an action of a provider or link, or a tool of a pinned MCP server.
TOOL_TYPE_PATTERN = r"^([a-z][a-z0-9_]*/[a-z][a-z0-9_]*|mcp)@[1-9][0-9]*$"
DATA_ITEMS_MAX = 10_000  # elements of a list a data step reads (ADR 0186)


def _str(**extra: Any) -> dict[str, Any]:
    return {"type": "string", **extra}


def _obj(
    props: dict[str, Any], required: tuple[str, ...] = (), *, closed: bool = True
) -> dict[str, Any]:
    out: dict[str, Any] = {"type": "object", "properties": props}
    if required:
        out["required"] = list(required)
    if closed:
        out["additionalProperties"] = False
    return out


_ANY_OBJECT: dict[str, Any] = {"type": "object"}
_LOCALISED = {**_obj({"de": _str(maxLength=200), "en": _str(maxLength=200)}), "minProperties": 1}
# The settings block (ADR 0117): named, typed values with a default that an
# installation sets on the workflow without changing the definition.
_SETTINGS = {
    "type": "object",
    "maxProperties": setting_rules.MAX_SETTINGS,
    "propertyNames": {"pattern": setting_rules.NAME_PATTERN},
    "additionalProperties": _obj(
        {
            "type": {"enum": list(setting_rules.TYPES)},
            "enum": {"type": "array", "minItems": 1, "maxItems": 50, "uniqueItems": True},
            "title": _LOCALISED,
            "description": _LOCALISED,
            "default": {},
        },
        ("type", "default"),
    ),
}
_DURATION = _str(pattern=DURATION_PATTERN)
_EXPR_OR_VALUE: dict[str, Any] = {}
# A value given by one expression (AR-46: a lone ``${…}`` keeps its type).
_EXPR = _str(pattern=r"^\$\{.*\}$")
_STEPS = {"$ref": "#/$defs/steps"}
_DATA_KEY = _str(minLength=1, maxLength=1000)
_DATA_OPS: list[dict[str, Any]] = [
    _obj({"filter": _str(minLength=1, maxLength=1000)}, ("filter",)),
    _obj(
        {"sort": _obj({"by": _DATA_KEY, "order": {"enum": ["asc", "desc"]}}, ("by",))},
        ("sort",),
    ),
    _obj({"limit": {"type": "integer", "minimum": 1, "maximum": DATA_ITEMS_MAX}}, ("limit",)),
    _obj({"dedupe": _obj({"by": _DATA_KEY})}, ("dedupe",)),
    _obj({"group": _obj({"by": _DATA_KEY}, ("by",))}, ("group",)),
    _obj(
        {
            "split": _obj(
                {"size": {"type": "integer", "minimum": 1, "maximum": DATA_ITEMS_MAX}}, ("size",)
            )
        },
        ("split",),
    ),
    _obj(
        {
            "pick": {
                "type": "array",
                "minItems": 1,
                "maxItems": 50,
                "uniqueItems": True,
                "items": _str(minLength=1, maxLength=100),
            }
        },
        ("pick",),
    ),
    _obj(
        {
            "join": _obj(
                {
                    "with": _EXPR_OR_VALUE,
                    "left": _DATA_KEY,
                    "right": _DATA_KEY,
                    "mode": {"enum": ["inner", "left"]},
                },
                ("with", "left", "right"),
            )
        },
        ("join",),
    ),
    _obj(
        {"compare": _obj({"with": _EXPR_OR_VALUE, "by": _DATA_KEY}, ("with", "by"))}, ("compare",)
    ),
]
_UI = {"type": "object"}
# Test set of an ``llm`` step (ADR 0083): literal cases checked against the
# answer of the pinned model route before a release can be approved.
_LLM_TESTS = _obj(
    {
        "min_pass": {"type": "number", "minimum": 0, "maximum": 1},
        "cases": {
            "type": "array",
            "minItems": 1,
            "maxItems": LLM_TEST_CASES_MAX,
            "items": _obj(
                {
                    "name": _str(pattern=ID_PATTERN),
                    "input": _ANY_OBJECT,
                    "expect": {
                        **_obj(
                            {
                                "schema": {"const": True},
                                "contains": {"type": "array", "items": _str(), "minItems": 1},
                                "excludes": {"type": "array", "items": _str(), "minItems": 1},
                                "equals": {},
                                "fields": {**_ANY_OBJECT, "minProperties": 1},
                            }
                        ),
                        "minProperties": 1,
                    },
                },
                ("input", "expect"),
            ),
        },
    },
    ("cases",),
)
# Language-model budget of a workflow (ADR 0084); cost in the unit the
# gateway reports.
_LLM_BUDGET = _obj(
    {
        "run_tokens": {"type": "integer", "minimum": 1},
        "period_tokens": {"type": "integer", "minimum": 1},
        "period": {"enum": list(LLM_BUDGET_PERIODS)},
        "run_cost": {"type": "number", "exclusiveMinimum": 0},
        "period_cost": {"type": "number", "exclusiveMinimum": 0},
    }
)
# Who decides an approval or gets a notice (FL-16, FLO-30; addendum to
# ADR 0077): persons by id, groups of the directory (full path or last
# segment), roles of the installation (exact name). Three kinds: a role is
# never a group of the same name and the reverse.
# At least one of them: an empty set would leave a task nobody may decide or
# a message nobody receives.
_PRINCIPALS = {
    **_obj(
        {
            "persons": {"type": "array", "items": _str(), "minItems": 1},
            "groups": {"type": "array", "items": _str(), "minItems": 1},
            "roles": {"type": "array", "items": _str(), "minItems": 1},
            "expression": _str(),
        }
    ),
    "minProperties": 1,
}
# Escalation stages of an approval or a review (ADR 0077).
_ESCALATION = {
    "type": "array",
    "items": _obj(
        {
            "after": _DURATION,
            "remind": {"enum": ["assignees"]},
            "add": _PRINCIPALS,
            "then": {"enum": ["cancel", "reject"]},
        },
        ("after",),
    ),
}


def _step_specific() -> dict[str, dict[str, Any]]:
    """Type-specific properties and required fields per built-in step type."""
    return {
        "switch": _obj(
            {
                "cases": {
                    "type": "array",
                    "minItems": 1,
                    "items": _obj({"when": _str(), "steps": _STEPS}, ("when", "steps")),
                },
                "default": _STEPS,
            },
            ("cases",),
            closed=False,
        ),
        "for": _obj(
            {"items": _str(), "steps": _STEPS, "max_parallel": {"type": "integer", "minimum": 1}},
            ("items", "steps"),
            closed=False,
        ),
        "repeat": _obj(
            {
                "until": _str(),
                "max": {"type": "integer", "minimum": 1, "maximum": MAX_REPEAT},
                "steps": _STEPS,
            },
            ("until", "max", "steps"),
            closed=False,
        ),
        "parallel": _obj(
            {
                "branches": {
                    "type": "array",
                    "minItems": 2,
                    "items": _obj({"id": _str(pattern=ID_PATTERN), "steps": _STEPS}, ("steps",)),
                },
                "join": {"enum": ["all", "any"]},
            },
            ("branches",),
            closed=False,
        ),
        "try": _obj(
            {"steps": _STEPS, "catch": _STEPS, "finally": _STEPS}, ("steps",), closed=False
        ),
        "block": _obj(
            {"steps": _STEPS, "as": {"enum": list(IDENTITY_MODES)}, "of": _str(pattern=ID_PATTERN)},
            ("steps",),
            closed=False,
        ),
        "batch": _obj(
            {
                "items": _str(),
                # GW-16: chunk of 1 to 5,000 rows, up to 32 chunks at a time.
                "size": {"type": "integer", "minimum": 1, "maximum": BATCH_SIZE_MAX},
                "parallel": {"type": "integer", "minimum": 1, "maximum": BATCH_PARALLEL_MAX},
                "max_errors": {"type": "integer", "minimum": 0},
                "steps": _STEPS,
            },
            ("items", "steps"),
            closed=False,
        ),
        "wait": {
            **_obj({"duration": _DURATION, "until": _str()}, closed=False),
            "oneOf": [{"required": ["duration"]}, {"required": ["until"]}],
        },
        # One signal, or the first of several (deferred choice, ADR 0116):
        # the output then names the signal that won.
        "wait_signal": {
            **_obj(
                {
                    "signal": _str(pattern=ID_PATTERN),
                    "signals": {
                        "type": "array",
                        "items": _str(pattern=ID_PATTERN),
                        "minItems": 2,
                        "maxItems": MAX_CHOICE_SIGNALS,
                        "uniqueItems": True,
                    },
                    "correlation": _str(),
                },
                ("correlation",),
                closed=False,
            ),
            "oneOf": [{"required": ["signal"]}, {"required": ["signals"]}],
        },
        "subflow": {
            **_obj(
                {
                    "workflow": _str(pattern=NAME_PATTERN),
                    "channel": _str(pattern=NAME_PATTERN),
                    "digest": _str(pattern=DIGEST_PATTERN),
                    "input": _ANY_OBJECT,
                },
                closed=False,
            ),
            "oneOf": [{"required": ["digest"]}, {"required": ["workflow", "channel"]}],
        },
        "validate": _obj(
            {
                "input": _ANY_OBJECT,
                "schema": _ANY_OBJECT,
                "rules": {"type": "array", "items": _str()},
                "on_reject": {"enum": ["approval", "fail"]},
                # Who decides a rejected value (AR-67, ADR 0094).
                "review": _obj(
                    {"assignees": _PRINCIPALS, "due": _DURATION, "escalation": _ESCALATION},
                    ("assignees",),
                ),
            },
            ("input", "schema", "on_reject"),
            closed=False,
        ),
        "end": _obj(
            {
                "outcome": {"enum": ["succeeded", "skipped", "failed"]},
                # Why the run ends here, shown with a failed run (#63).
                "message": _str(minLength=1, maxLength=1000),
            },
            ("outcome",),
            closed=False,
        ),
        "set": _obj({"values": _ANY_OBJECT}, ("values",), closed=False),
        "transform": _obj(
            {"input": _EXPR_OR_VALUE, "output": _EXPR_OR_VALUE}, ("output",), closed=False
        ),
        # Bounded operations on lists (ADR 0186), applied in order. Inside an
        # operation ``item`` is the element at hand; ``with`` reads no element.
        "data": _obj(
            {
                "input": _EXPR_OR_VALUE,
                "ops": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": DATA_OPS_MAX,
                    "items": {"oneOf": _DATA_OPS},
                },
            },
            ("input", "ops"),
            closed=False,
        ),
        "llm.tools": _obj(
            {
                "model": _str(),
                "system": _str(),
                "prompt": _str(),
                "company_memory": {"type": "boolean"},
                "max_rounds": {"type": "integer", "minimum": 1, "maximum": TOOL_ROUNDS_MAX},
                # Tokens of all rounds together, as the gateway counts them.
                "max_total_tokens": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": LLM_MAX_TOKENS * TOOL_ROUNDS_MAX,
                },
                "max_tokens": {"type": "integer", "minimum": 1, "maximum": LLM_MAX_TOKENS},
                # Who approves a call of a tool that writes or sends.
                "assignees": _PRINCIPALS,
                # Literal only: a tool, its type and its fixed fields never
                # come from an expression, so never from a model (ADR 0159).
                "tools": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": TOOLS_MAX,
                    "items": _obj(
                        {
                            "name": _str(pattern=ID_PATTERN),
                            "description": _str(maxLength=500, pattern=r"^[^$]*$"),
                            "type": _str(pattern=TOOL_TYPE_PATTERN),
                            # Absent counts as writing: an approval first.
                            "effect": {"enum": ["read", "write", "send", "delete"]},
                            "with": {
                                "type": "object",
                                "maxProperties": 10,
                                "additionalProperties": {
                                    "oneOf": [
                                        _str(maxLength=500, pattern=r"^[^$]*$"),
                                        {"type": ["number", "boolean"]},
                                    ]
                                },
                            },
                            "input_schema": _ANY_OBJECT,
                        },
                        ("name", "type"),
                    ),
                },
            },
            ("model", "prompt", "tools"),
            closed=False,
        ),
        "mcp": _obj(
            {
                "server": _str(),
                "tool": _str(),
                "input": _ANY_OBJECT,
                "allow": {"type": "array", "items": _str(), "minItems": 1},
            },
            ("server", "tool"),
            closed=False,
        ),
        "llm": _obj(
            {
                "model": _str(),
                "system": _str(),
                "prompt": _str(),
                # The model is told what the company keeps in the memory of the
                # platform (ADR 0217); absent counts as false. Literal only.
                "company_memory": {"type": "boolean"},
                "input": _ANY_OBJECT,
                "output_schema": _ANY_OBJECT,
                "max_tokens": {"type": "integer", "minimum": 1, "maximum": LLM_MAX_TOKENS},
                "tests": _LLM_TESTS,
            },
            ("model",),
            closed=False,
        ),
        "approval": _obj(
            {
                "assignees": _PRINCIPALS,
                # What the person decides on: a label and its value per row,
                # values from the run inserted; the task shows them as given.
                "details": {
                    "type": "object",
                    "maxProperties": 20,
                    "propertyNames": {"maxLength": 80},
                    "additionalProperties": _str(maxLength=2000),
                },
                "form": _obj(
                    {"schema": _ANY_OBJECT, "initial": _ANY_OBJECT, "ui": _UI}, ("schema",)
                ),
                "outcomes": {"type": "array", "items": _str(pattern=ID_PATTERN), "minItems": 1},
                "quorum": {"type": "integer", "minimum": 1},
                "due": _DURATION,
                "escalation": _ESCALATION,
                # The Studio app that serves the step (FL-24): its id as
                # Studio returned it from the picker; Flow keeps it and
                # checks nothing else about it.
                "studio_app": _obj(
                    {"app_ref": _str(pattern=APP_REF_PATTERN)}, ("app_ref",), closed=True
                ),
            },
            ("assignees", "outcomes"),
            closed=False,
        ),
        "notify": _obj(
            {
                "to": _PRINCIPALS,
                "text": _str(),
                "channel": _str(pattern=ID_PATTERN),
                # Notifications to persons (FA-39, ADR 0113).
                "subject": {"type": "string", "maxLength": 200},
                "urgency": {"enum": ["info", "action", "urgent"]},
                "on_undeliverable": {"enum": ["continue", "fail"]},
            },
            ("to", "text"),
            closed=False,
        ),
        "artifact.put": _obj(
            {"name": _str(), "content": _str(), "media_type": _str()}, ("content",), closed=False
        ),
        "artifact.get": _obj({"ref": _str()}, ("ref",), closed=False),
        "state.get": _obj(
            {"scope": {"enum": ["workflow", "folder"]}, "key": _str()},
            ("scope", "key"),
            closed=False,
        ),
        "state.set": _obj(
            {
                "scope": {"enum": ["workflow", "folder"]},
                "key": _str(),
                "value": _EXPR_OR_VALUE,
                "expected": _EXPR_OR_VALUE,
            },
            ("scope", "key", "value"),
            closed=False,
        ),
        # An event other workflows may start on (ADR 0119). The type is a
        # literal: subscribers and the capability list read it.
        "emit": _obj(
            {
                "event_type": _str(pattern=EVENT_TYPE_PATTERN, maxLength=100),
                "subject": _str(),
                "data": _EXPR_OR_VALUE,
            },
            ("event_type", "data"),
            closed=False,
        ),
        # The answer to the caller of the webhook that started the run (ADR
        # 0121). Status and headers from closed lists; no redirect, no HTML.
        "answer": _obj(
            {
                "status": {"anyOf": [{"enum": list(ANSWER_STATUSES)}, _EXPR]},
                "media_type": {"enum": list(ANSWER_MEDIA_TYPES)},
                "headers": {
                    "type": "object",
                    "propertyNames": {"enum": list(ANSWER_HEADERS)},
                    "additionalProperties": _str(maxLength=200),
                },
                "body": _EXPR_OR_VALUE,
            },
            closed=False,
        ),
    }


def _common_step() -> dict[str, Any]:
    return {
        "id": _str(pattern=ID_PATTERN),
        "type": {
            "anyOf": [
                {"enum": [f"{t}@1" for t in BUILTIN_STEP_TYPES]},
                {"type": "string", "pattern": PROVIDER_TYPE_PATTERN},
            ]
        },
        "title": _str(),
        "description": _str(),
        "ui": _UI,
        "when": _str(),
        "timeout": _DURATION,
        "retry": _obj(
            {
                "max_attempts": {"type": "integer", "minimum": 1, "maximum": 100},
                "backoff": {"enum": ["fixed", "exponential"]},
                "initial": _DURATION,
                "max_interval": _DURATION,
            },
            ("max_attempts",),
        ),
        "on_error": {"enum": ["fail", "continue"]},
        "idempotency_key": _str(),
        "compensate": _STEPS,
    }


def _provider_step() -> dict[str, Any]:
    return _obj(
        {"connection": _str(pattern=NAME_PATTERN), "input": _ANY_OBJECT, "config": _ANY_OBJECT},
        closed=False,
    )


def build_schema() -> dict[str, Any]:
    specific = _step_specific()
    step_rules: list[dict[str, Any]] = [
        {
            "if": {"properties": {"type": {"const": f"{name}@1"}}, "required": ["type"]},
            "then": {"$ref": f"#/$defs/step.{name}"},
        }
        for name in BUILTIN_STEP_TYPES
    ]
    step_rules.append(
        {
            "if": {
                "properties": {"type": {"type": "string", "pattern": PROVIDER_TYPE_PATTERN}},
                "required": ["type"],
            },
            "then": {"$ref": "#/$defs/step.provider"},
        }
    )
    defs: dict[str, Any] = {
        "steps": {"type": "array", "minItems": 1, "items": {"$ref": "#/$defs/step"}},
        "step": {
            "type": "object",
            "required": ["id", "type"],
            "properties": _common_step(),
            "allOf": step_rules,
            "unevaluatedProperties": False,
        },
        "step.provider": _provider_step(),
        "trigger": {
            "type": "object",
            "required": ["id", "type"],
            "properties": {
                "id": _str(pattern=ID_PATTERN),
                "type": {
                    "anyOf": [
                        {"enum": [f"{t}@1" for t in BUILTIN_TRIGGER_TYPES]},
                        {"type": "string", "pattern": PROVIDER_TYPE_PATTERN},
                    ]
                },
                "title": _str(),
                "description": _str(),
                # What a person would say to start the workflow; a chat client
                # finds it by these (FA-11).
                "examples": {
                    "type": "array",
                    "maxItems": MAX_EXAMPLES,
                    "uniqueItems": True,
                    "items": _str(minLength=1, maxLength=MAX_EXAMPLE_LENGTH),
                },
                "ui": _UI,
                "connection": _str(pattern=NAME_PATTERN),
                "config": _ANY_OBJECT,
                "when": _str(),
                "input_schema": _ANY_OBJECT,
                # The event wakes a waiting run of this workflow instead of
                # starting one (FA-35, ADR 0095).
                # With or_start an event no run waits for starts one, at
                # most one per correlation at a time (ADR 0116).
                "signal": _obj(
                    {"name": _str(), "correlation": _str(), "or_start": {"type": "boolean"}},
                    ("name", "correlation"),
                ),
                # The caller of a webhook gets an answer (ADR 0121): ``ack``
                # sends the declared fixed answer at once, ``step`` waits for
                # an ``answer`` step of the run, at most ``timeout_s``.
                "answer": _obj(
                    {
                        "mode": {"enum": list(ANSWER_MODES)},
                        "timeout_s": {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": ANSWER_TIMEOUT_MAX_S,
                        },
                        "data_class": {"enum": list(ANSWER_CLASSES)},
                        "fallback": _obj(
                            {
                                "status": {"enum": list(ANSWER_STATUSES)},
                                "media_type": {"enum": list(ANSWER_MEDIA_TYPES)},
                                "body": {},
                            }
                        ),
                    },
                    ("mode",),
                ),
            },
            "additionalProperties": False,
        },
    }
    for name, body in specific.items():
        defs[f"step.{name}"] = body
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": SCHEMA_ID,
        "title": "papaia Flow workflow definition v1beta1",
        "x-flow-non-behavioural": list(NON_BEHAVIOURAL),
        "type": "object",
        "required": ["apiVersion", "kind", "metadata", "spec"],
        "additionalProperties": False,
        "properties": {
            "apiVersion": {"const": API_VERSION},
            "kind": {"const": "Workflow"},
            "metadata": _obj(
                {
                    "name": _str(pattern=NAME_PATTERN),
                    "folder": _str(pattern=FOLDER_PATTERN),
                    "title": _str(),
                    "description": _str(),
                    "icon": {"enum": list(WORKFLOW_ICONS)},
                    "labels": {"type": "object", "additionalProperties": _str()},
                },
                ("name", "folder"),
            ),
            "spec": _obj(
                {
                    "data_class": {"enum": list(DATA_CLASSES)},
                    "compliance": _obj(
                        {
                            "purpose": _str(minLength=1, maxLength=500),
                            "legal_basis": {"enum": list(LEGAL_BASES)},
                            "legal_reference": _str(maxLength=200),
                            "retention": _obj(
                                {
                                    "class": {"enum": list(RETENTION_CLASSES)},
                                    "years": {"type": "integer", "minimum": 1, "maximum": 30},
                                    "reference": _str(maxLength=100),
                                },
                                ("class",),
                            ),
                            "ai_act": {"enum": list(AI_ACT_CATEGORIES)},
                            "annex_iii_area": {"enum": list(ANNEX_III_AREAS)},
                            "ai_disclosure": {"type": "boolean"},
                            "purpose_category": _str(pattern=PURPOSE_CATEGORY_PATTERN),
                            "data_subjects": {
                                "type": "array",
                                "items": {"enum": list(DATA_SUBJECTS)},
                                "minItems": 1,
                                "uniqueItems": True,
                            },
                            "special_condition": {"enum": list(SPECIAL_CONDITIONS)},
                            "consent_reference": _str(minLength=1, maxLength=200),
                            "balancing_reference": _str(minLength=1, maxLength=200),
                            "automated_decision": _obj(
                                {
                                    "legal_effect": {"type": "boolean"},
                                    "exception": {"enum": list(AUTOMATED_EXCEPTIONS)},
                                    "reference": _str(minLength=1, maxLength=200),
                                },
                                ("legal_effect",),
                            ),
                            "dpia": _obj(
                                {
                                    "status": {"enum": list(DPIA_STATUS)},
                                    "reference": _str(minLength=1, maxLength=200),
                                },
                                ("status",),
                            ),
                            "transfers": _obj(
                                {
                                    "third_country": {"type": "boolean"},
                                    "mechanism": {"enum": list(TRANSFER_MECHANISMS)},
                                    "countries": {
                                        "type": "array",
                                        "items": _str(pattern=r"^[A-Z]{2}$"),
                                        "uniqueItems": True,
                                    },
                                },
                                ("third_country",),
                            ),
                        }
                    ),
                    "run_as": _obj(
                        {
                            "mode": {"enum": list(IDENTITY_MODES)},
                            "identity": _str(pattern=NAME_PATTERN),
                        },
                        ("mode",),
                    ),
                    "concurrency": _obj(
                        {
                            "key": _str(),
                            "max": {"type": "integer", "minimum": 1},
                            "on_conflict": {"enum": ["queue", "reject", "cancel_oldest"]},
                        },
                        ("key", "max"),
                    ),
                    "timeout": _DURATION,
                    # The workflow started once when a run of this one ends
                    # failed or timed out (ADR 0116); it gets metadata of the
                    # failure, never run data.
                    "on_failure": _obj(
                        {
                            "workflow": _str(pattern=NAME_PATTERN),
                            "channel": _str(minLength=1, maxLength=100),
                        },
                        ("workflow",),
                    ),
                    "llm_budget": _LLM_BUDGET,
                    # Start from a conversation with the assistant and the
                    # reply into it (FL-26, ADR 0150); without it: off.
                    "conversation": _obj(
                        {
                            "startable": {"type": "boolean"},
                            "reply": _obj(
                                {
                                    "subject": _str(minLength=1, maxLength=200),
                                    "text": _str(minLength=1, maxLength=4000),
                                },
                                ("text",),
                            ),
                        },
                        ("startable",),
                    ),
                    # Notes of a run (ADR 0187): rendered when the walk ends,
                    # kept and shown like the payload, searchable by those
                    # who may see it.
                    "notes": {
                        "type": "object",
                        "maxProperties": NOTES_MAX,
                        "propertyNames": {"pattern": ID_PATTERN},
                        "additionalProperties": _str(minLength=1, maxLength=1000),
                    },
                    "ui": _UI,
                    "settings": _SETTINGS,
                    "triggers": {
                        "type": "array",
                        "minItems": 1,
                        "items": {"$ref": "#/$defs/trigger"},
                    },
                    # A draft starts with its trigger alone and is saved and
                    # tested that way; the run then ends at once. The step
                    # lists inside blocks and branches stay non-empty.
                    "steps": {"type": "array", "items": {"$ref": "#/$defs/step"}},
                },
                ("data_class", "run_as", "triggers", "steps"),
            ),
        },
        "$defs": defs,
    }


def write(path: Path) -> None:
    path.write_text(
        json.dumps(build_schema(), indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    write(Path(args[0]) if args else SCHEMA_PATH)
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
