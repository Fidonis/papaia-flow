"""Every code the check of a definition can report (FL-04 no. 12, FLO-05-A4).

The console keeps a plain text in German and English for each of them
(``apps/console/src/i18n/validation.{de,en}.json``); ``make lint`` compares
the two files with this list. A test keeps the list equal to the codes the
sources of this package report, plus the codes below that other packages add
to the same check.

``POST /workflows/validate`` also checks the trigger fields against the
provider manifests (``papaia_flow_release.trigger_fields``); its code is
listed here, and a test of ``flow-release`` keeps it so. The same API
check applies the settings schema of every provider and link block
(``papaia_flow_release.block_settings``) with the editor's
``FLOW-REQUIRED-MISSING`` and the schema codes of this package.

The ``FLOW-REL-*`` codes come from planning a release against an environment
(``plan``, also on every submission), not from the check of a definition.
They are listed apart in ``PLAN_CODES``; the console shows them in the same
plain words, so ``make check-validation-texts`` asks a text for both lists
(FLO-05-A4). A test of ``flow-release`` keeps ``PLAN_CODES`` equal to the
``FLOW-REL-*`` codes the sources report.
"""

from __future__ import annotations

# Codes of the editor's check of a block's settings against its schema in the
# catalogue (fixed texts of FL-11): a required value left empty, a value taken
# from a step or trigger field the workflow no longer has, and a draft without
# a trigger (ADR 0211), and a step of a block that acts through a connection
# without one (a warning: the release does not refuse it, the run cannot work).
EDITOR_CODES: frozenset[str] = frozenset(
    {
        "FLOW-REQUIRED-MISSING",
        "FLOW-REF-MISSING",
        "FLOW-TRIGGER-MISSING",
        "FLOW-CONNECTION-MISSING",
    }
)

# Codes the API's check adds from other packages: a trigger field read that no
# provider of the workflow's triggers supplies (flow-release, trigger_fields).
API_CODES: frozenset[str] = frozenset({"FLOW-TRIGGER-FIELD-UNKNOWN"})

# Codes the sources of this package report.
DEFINITION_CODES: frozenset[str] = frozenset(
    {
        "FLOW-ANSWER-CLASS-TOO-HIGH",
        "FLOW-ANSWER-NO-WAITING-TRIGGER",
        "FLOW-ANSWER-TOO-LARGE",
        "FLOW-ANSWER-TRIGGER-TYPE",
        "FLOW-APPROVAL-REJECT-OUTCOME",
        "FLOW-BATCH-END",
        "FLOW-BATCH-NESTED",
        "FLOW-COMPLIANCE-ANNEX-AREA",
        "FLOW-COMPLIANCE-AUTOMATED-DECISION",
        "FLOW-COMPLIANCE-BASIS-CONFLICT",
        "FLOW-COMPLIANCE-BDSG26",
        "FLOW-COMPLIANCE-CATEGORY-CONFLICT",
        "FLOW-COMPLIANCE-CATEGORY-MISSING",
        "FLOW-COMPLIANCE-CONSENT-EMPLOYMENT",
        "FLOW-COMPLIANCE-DISCLOSURE",
        "FLOW-COMPLIANCE-DPIA-MISSING",
        "FLOW-COMPLIANCE-HUMAN-OVERSIGHT",
        "FLOW-COMPLIANCE-MISSING",
        "FLOW-COMPLIANCE-PROHIBITED",
        "FLOW-COMPLIANCE-PURPOSE-CATEGORY",
        "FLOW-COMPLIANCE-PURPOSE-FORBIDDEN",
        "FLOW-COMPLIANCE-REFERENCE-MISSING",
        "FLOW-COMPLIANCE-RETENTION",
        "FLOW-COMPLIANCE-SPECIAL-CONDITION",
        "FLOW-COMPLIANCE-SUBJECTS-CLASS",
        "FLOW-COMPLIANCE-TRANSFER-MECHANISM",
        "FLOW-CONVERSATION-REPLY-NOT-STARTABLE",
        "FLOW-CONVERSATION-REPLY-SCOPE",
        "FLOW-DEF-DUPLICATE-ID",
        "FLOW-DEF-HOST",
        "FLOW-DEF-SECRET",
        "FLOW-EVENT-NO-SA",
        "FLOW-EXPR-EMPTY",
        "FLOW-EXPR-FORWARD-REFERENCE",
        "FLOW-EXPR-INPUT-OUTSIDE",
        "FLOW-EXPR-INVALID",
        "FLOW-EXPR-ITEM-OUTSIDE",
        "FLOW-EXPR-NOT-EXPRESSION",
        "FLOW-EXPR-OUTSIDE-SUBSET",
        "FLOW-EXPR-PREVIOUS-OUTSIDE",
        "FLOW-EXPR-PREVIOUS-STEP",
        "FLOW-EXPR-SETTING-UNDECLARED",
        "FLOW-EXPR-SETTINGS-OUTSIDE",
        "FLOW-EXPR-STARTED-BY-UNAVAILABLE",
        "FLOW-EXPR-SYNTAX",
        "FLOW-EXPR-TEXT-BYTES",
        "FLOW-EXPR-TOO-DEEP",
        "FLOW-EXPR-TOO-LONG",
        "FLOW-EXPR-TYPE",
        "FLOW-EXPR-UNDECLARED",
        "FLOW-EXPR-UNKNOWN-STEP",
        "FLOW-EXPR-UNTERMINATED",
        "FLOW-IDENTITY-CALLER-WAITING",
        "FLOW-IDENTITY-MODE-UNAVAILABLE",
        "FLOW-IDENTITY-SECTION-LONG",
        "FLOW-IDENTITY-SECTION-ORDER",
        "FLOW-IDENTITY-SECTION-TOO-LONG",
        "FLOW-IDENTITY-SERVICE-IDENTITY",
        "FLOW-IDENTITY-SERVICE-NAME",
        "FLOW-IDENTITY-SERVICE-REQUIRED",
        "FLOW-IDENTITY-WEBHOOK-PERSON",
        "FLOW-KNOWLEDGE-NEEDS-PERSON",
        "FLOW-KNOWLEDGE-NO-FEEDBACK",
        "FLOW-MCP-UNPINNED",
        "FLOW-MODEL-DEPENDENT",
        "FLOW-MODEL-SELECTS-TARGET",
        "FLOW-NOTES-SCOPE",
        "FLOW-SCHEDULE-NO-SA",
        "FLOW-SCHEMA-INVALID",
        "FLOW-SCHEMA-ONE-OF",
        "FLOW-SCHEMA-PATTERN",
        "FLOW-SCHEMA-RANGE",
        "FLOW-SCHEMA-REQUIRED",
        "FLOW-SCHEMA-TYPE",
        "FLOW-SCHEMA-UNKNOWN-FIELD",
        "FLOW-SCHEMA-VALUE",
        "FLOW-SETTING-INVALID",
        "FLOW-SIGNAL-TRIGGER-TYPE",
        "FLOW-SIGNAL-UNKNOWN",
        "FLOW-SOAP-OPERATION-DYNAMIC",
        "FLOW-SQL-STATEMENT-DYNAMIC",
        "FLOW-STEP-SYNC-TIMEOUT",
        "FLOW-STEP-UNKNOWN-TYPE",
        "FLOW-VALIDATE-REVIEW-MISSING",
        "FLOW-WAIT-UNTIL-TIME",
        "FLOW-YAML-ANCHOR",
        "FLOW-YAML-DUPLICATE-KEY",
        "FLOW-YAML-EMPTY",
        "FLOW-YAML-FLOAT",
        "FLOW-YAML-KEY-TYPE",
        "FLOW-YAML-MERGE-KEY",
        "FLOW-YAML-MULTI-DOCUMENT",
        "FLOW-YAML-ROOT",
        "FLOW-YAML-SYNTAX",
        "FLOW-YAML-TAG",
    }
)

VALIDATION_CODES: frozenset[str] = EDITOR_CODES | API_CODES | DEFINITION_CODES

# Codes of planning a release against an environment (capabilities of
# flow-release, the compliance gate of the services).
PLAN_CODES: frozenset[str] = frozenset(
    {
        "FLOW-REL-ANSWER-SOURCE-CLASS",
        "FLOW-REL-COMPLIANCE-INCOMPLETE",
        "FLOW-REL-CONNECTION-EFFECT",
        "FLOW-REL-CONNECTION-PROVIDER",
        "FLOW-REL-DYNAMIC-MODEL",
        "FLOW-REL-KIND-MISMATCH",
        "FLOW-REL-LINK-DATA-CLASS",
        "FLOW-REL-LINK-IDENTITY",
        "FLOW-REL-MODEL-NOT-CONFIGURED",
        "FLOW-REL-EVALUATION-WORSE",
        "FLOW-REL-MODEL-TOOL-EFFECT",
        "FLOW-REL-MODEL-TOOL-WRITES",
        "FLOW-REL-MODEL-ROUTE-FORBIDDEN",
        # The block 'Studio-App' without Studio (FL-24, FLO-37-A6).
        "FLOW-REL-STUDIO-NOT-CONFIGURED",
        "FLOW-REL-UNKNOWN-CAPABILITY",
        "FLOW-REL-UNKNOWN-CONNECTION",
        "FLOW-REL-UNRESOLVED-FORM",
        "FLOW-REL-UNRESOLVED-SUBFLOW",
        "FLOW-REL-UNRESOLVED-VARIABLE",
    }
)

# Codes of the check of who decides an approval against the roles, groups
# and persons of the installation (flow-services, ``assignee_check``; FLO-30,
# addendum to ADR 0077): on a plan, a submission, an activation and in the
# editor.
ASSIGNEE_CODES: frozenset[str] = frozenset(
    {
        "FLOW-APPROVAL-ASSIGNEE-NOBODY",
        "FLOW-APPROVAL-ASSIGNEE-UNKNOWN",
        "FLOW-APPROVAL-GROUP-UNCHECKED",
        "FLOW-APPROVAL-ROLE-UNCHECKED",
    }
)

# A message to persons in an installation without any channel (ADR 0113): a
# warning of the same check.
NOTICE_CODES: frozenset[str] = frozenset({"FLOW-NOTIFY-NO-CHANNEL"})

# Every code the console shows from a check or a plan.
SHOWN_CODES: frozenset[str] = VALIDATION_CODES | PLAN_CODES | ASSIGNEE_CODES | NOTICE_CODES
