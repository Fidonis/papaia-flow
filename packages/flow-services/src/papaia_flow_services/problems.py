"""Error answers of the API, the MCP surfaces and the CLI (FA-14, FA-30).

Every error carries a stable code. Text, cause and next step come from the
catalogue in German and English (``catalogue/de.json``, ``catalogue/en.json``,
checked in CI by ``scripts/check_error_catalogue.py``). Answers are problem
details (RFC 9457) with the code as extension member.
"""

from __future__ import annotations

import functools
import json
from importlib import resources
from typing import Any

from papaia_flow_access.codes import ACCESS_CODES

LANGUAGES = ("en", "de")

STATUS = {
    "FLOW-API-UNAUTHENTICATED": 401,
    "FLOW-API-FORBIDDEN": 403,
    # Start from a conversation (FL-26, ADR 0150).
    "FLOW-CONVERSATION-NOT-STARTABLE": 403,
    "FLOW-CONVERSATION-PERSON-ONLY": 403,
    # Listing of the workflows a person may start from Studio (FL-22).
    "FLOW-STUDIO-PERSON-ONLY": 403,
    "FLOW-API-NOT-FOUND": 404,
    "FLOW-API-INVALID-REQUEST": 400,
    "FLOW-API-BODY-TOO-LARGE": 413,
    "FLOW-API-IDEMPOTENCY-KEY-REQUIRED": 400,
    "FLOW-API-IDEMPOTENCY-KEY-REUSED": 422,
    "FLOW-API-IDEMPOTENCY-IN-PROGRESS": 409,
    "FLOW-API-CONFLICT": 409,
    "FLOW-API-JUDGE-REFUSED": 409,
    "FLOW-IDENTITY-SUBJECT-REFUSED": 401,
    "FLOW-API-CONCURRENCY-LIMIT": 409,
    "FLOW-API-DEFINITION-INVALID": 422,
    "FLOW-REL-COMPLIANCE-INCOMPLETE": 422,
    "FLOW-REL-EVALUATION-WORSE": 422,
    "FLOW-API-NOT-RUNNABLE": 422,
    "FLOW-API-NOT-ACTIVE": 409,
    "FLOW-API-CONTROL-UNAVAILABLE": 503,
    # No signing keys of the issuer to judge a token by.
    "FLOW-API-KEYS-UNAVAILABLE": 503,
    # Platform halt or global kill switch (FL-40, ADR 0134): nothing starts.
    "FLOW-EMERGENCY-STOP": 503,
    "FLOW-API-ACCESS-CHANGE-REFUSED": 409,
    "FLOW-API-PERSON-UNKNOWN": 409,
    # The editor's draft (FL-04 no. 14, FLO-04-A8; ADR 0166).
    "FLOW-DRAFT-CONFLICT": 412,
    "FLOW-DRAFT-LOCKED": 409,
    "FLOW-DRAFT-PRECONDITION-REQUIRED": 428,
}
# Denials of the access model (SE-16): one code per reason, all 403.
STATUS.update(dict.fromkeys(ACCESS_CODES.values(), 403))
STATUS.update(
    {
        "FLOW-RELEASE-NOT-NEEDED": 409,
        "FLOW-PROMOTION-SAME-ENVIRONMENT": 409,
        "FLOW-PROMOTION-DIGEST-MISMATCH": 422,
        "FLOW-ROLLBACK-BLOCKED": 409,
        "FLOW-ROLLBACK-POLICY-CHANGED": 409,
        "FLOW-RELEASE-APPROVAL-REQUIRED": 409,
        "FLOW-ACCESS-RECERT-OVERDUE": 409,
        "FLOW-ACCESS-RECERT-REFUSED": 409,
        "FLOW-RELEASE-UNSIGNED-SUBMISSION": 403,
        "FLOW-RELEASE-PERSON-REQUIRED": 403,
        # A check account whose token does not name the check group (FLO-20).
        "FLOW-CHECK-GROUP-MISSING": 403,
        "FLOW-RELEASE-SLOT-UNKNOWN": 400,
        "FLOW-RELEASE-SLOT-TAKEN": 409,
        "FLOW-RELEASE-SAME-PERSON": 403,
        "FLOW-REVIEW-SELF": 403,
        "FLOW-RELEASE-NOT-DESIGNATED": 403,
        "FLOW-RELEASE-EXPRESS-NOT-ALLOWED": 409,
        # Release gate of language-model steps (ADR 0083).
        "FLOW-RELEASE-LLM-ROUTE-UNKNOWN": 409,
        "FLOW-RELEASE-LLM-PROMPT-DYNAMIC": 409,
        "FLOW-RELEASE-LLM-TESTSET-MISSING": 409,
        "FLOW-RELEASE-LLM-EVALUATION-REQUIRED": 409,
        "FLOW-RELEASE-LLM-EVALUATION-STANDIN": 409,
        "FLOW-PROVIDER-NOT-PROPOSED": 409,
        "FLOW-PROVIDER-SAME-PERSON": 403,
        "FLOW-PROVIDER-SIGNATURE-REFUSED": 403,
        "FLOW-PROVIDER-NOT-MAINTAINABLE": 409,
        "FLOW-LINK-NOT-PROPOSED": 409,
        "FLOW-LINK-DECLARATION-CHANGED": 409,
        "FLOW-LINK-SAME-PERSON": 403,
        "FLOW-LINK-NOT-ACTIVE": 409,
        "FLOW-LINK-NOT-QUARANTINED": 409,
        "FLOW-CONNECTION-IDENTITY-CHANGED": 409,
        "FLOW-CONNECTION-REGISTRY-LINKED": 409,
        # A secret the contract of the connection does not declare (FLOW-112).
        "FLOW-CONNECTION-SECRET-NOT-DECLARED": 422,
        "FLOW-CONNECTION-SLOT-UNKNOWN": 400,
        "FLOW-CONNECTION-NOT-PROPOSED": 409,
        "FLOW-CONNECTION-NOT-ENTITLED": 403,
        "FLOW-CONNECTION-SAME-PERSON": 403,
        "FLOW-CONNECTION-NOT-APPROVED": 409,
        "FLOW-PROTECTED-HOST": 403,
        "FLOW-LOOKUP-SAME-PERSON": 403,
        "FLOW-LOOKUP-NOT-PROPOSED": 409,
        "FLOW-LOOKUP-PENDING": 409,
        "FLOW-APPROVAL-SCOPE-REQUIRED": 403,
        # The identity provider gives the console no decision scope (SE-48 b):
        # the installation is not set up, the person can do nothing about it.
        "FLOW-APPROVAL-NOT-SET-UP": 503,
        # A token with the decision scope outside the decision (ADR 0147).
        "FLOW-APPROVAL-SCOPE-DECISION-ONLY": 403,
        # A decision from a client that is no decision client (FLO-30-A6).
        "FLOW-APPROVAL-CLIENT-REFUSED": 403,
        "FLOW-APPROVAL-NOT-ASSIGNED": 403,
        # Assigned by a role or a short group name, without a role on the
        # folder of the workflow (ADR 0077, addendum 3).
        "FLOW-APPROVAL-FOLDER-ROLE": 403,
        # A built-in form with fields that do not fit (FL-09, FLO-10-A3).
        "FLOW-FORM-INVALID": 422,
        "FLOW-APPROVAL-SELF": 403,
        "FLOW-APPROVAL-STALE": 409,
        "FLOW-APPROVAL-NOT-OPEN": 409,
        "FLOW-APPROVAL-ALREADY-DECIDED": 409,
        # A start from another module whose input does not fit (FL-24, FLO-37-A2).
        "FLOW-RUN-INPUT-INVALID": 422,
        # A start over POST /runs of a workflow without a start by a person (ADR 0202).
        "FLOW-RUN-NO-START-TRIGGER": 409,
        "FLOW-TASK-NOT-A-FORM": 409,
        "FLOW-BATCH-CHUNK-RETRY": 409,
        # Notifications to persons (ADR 0113).
        "FLOW-NOTIFY-CHANNEL-INVALID": 400,
        "FLOW-NOTIFY-NOT-REDELIVERABLE": 409,
        "FLOW-NOTIFY-CHANNEL-SAME-PERSON": 403,
        "FLOW-NOTIFY-CHANNEL-NOT-PROPOSED": 409,
        # Requests for workflows (ADR 0235).
        "FLOW-REQUEST-INVALID": 400,
        "FLOW-REQUEST-LIMIT": 409,
        "FLOW-REQUEST-CLOSED": 409,
        "FLOW-TRACE-DEBUG-ALONE": 403,
        "FLOW-TRACE-DEBUG-APPOINTED": 403,
        "FLOW-TRACE-DEBUG-CLOSED": 409,
        "FLOW-TRACE-DEBUG-DESIGNATION": 403,
        "FLOW-TRACE-DEBUG-OFF": 409,
        "FLOW-TRACE-DEBUG-PENDING": 409,
        "FLOW-TRACE-DEBUG-SAME-PERSON": 403,
        "FLOW-NOTIFY-CHANNEL-TARGET-CHANGED": 409,
        "FLOW-SUBJECT-DPO-ONLY": 403,
        "FLOW-SUBJECT-NOT-CONFIGURED": 409,
        "FLOW-SUBJECT-RUN-ACTIVE": 409,
        "FLOW-SUBJECT-RUN-STATE": 409,
        "FLOW-RUN-ERASED": 409,
        "FLOW-RUN-RESTRICTED": 409,
        # Events of workflows (ADR 0119).
        "FLOW-EVENT-SOURCE-NOT-VISIBLE": 403,
        "FLOW-EVENT-CLASS-TOO-LOW": 422,
        # Recovery (ADR 0116).
        "FLOW-RUN-RESUME-UNSOUND": 409,
        "FLOW-RUN-RESUME-NOTHING": 409,
        # Named identity of a run (FL-14, D-06).
        "FLOW-RUN-IDENTITY-MISSING": 422,
        # Delegation flow.run and revocation (FL-15, FL-17, D-09).
        "FLOW-DELEGATION-REQUIRED": 409,
        # A signal for one run, and what a client may send (ADR 0238).
        "FLOW-SIGNAL-NOT-WAITING-YET": 409,
        "FLOW-SIGNAL-CLIENT-REFUSED": 403,
        # The silent sign-in of a test run (FL-05, FL-15 exception; ADR 0179).
        "FLOW-TRIAL-SIGN-IN-REQUIRED": 401,
        "FLOW-TRIAL-SIGN-IN-FAILED": 502,
        # Reading steps of a test run under the person (FLO-06; ADR 0180).
        "FLOW-TRIAL-READ-FAILED": 502,
        "FLOW-TRIAL-READ-TIMEOUT": 504,
        "FLOW-TRIAL-READ-REFUSED": 403,
        "FLOW-TRIAL-WRITE-REFUSED": 409,
        "FLOW-PERSON-INACTIVE": 409,
        "FLOW-SCHEDULE-NO-SA": 422,
        "FLOW-EVENT-NO-SA": 422,
        # Runs as the owner of a workflow (ADR 0214).
        "FLOW-OWNER-ONLY": 403,
        "FLOW-OWNER-DELEGATION-MISSING": 409,
        # Service accounts of workflows (FLO-27-A5; ADR 0152).
        "FLOW-SERVICE-ACCOUNT-NOT-ALLOWED": 403,
        # Declared accounts and webhooks with a person's token (ADR 0169).
        "FLOW-SERVICE-ACCOUNT-UNDECLARED": 403,
        "FLOW-WEBHOOK-PERSON-ONLY": 403,
        "FLOW-RUN-BULK-OVER-MAX": 409,
        "FLOW-RUN-BULK-CALLER": 409,
        "FLOW-SECRETS-NOT-CONFIGURED": 409,
        "FLOW-ACCESS-NO-DELEGATION": 403,
        "FLOW-API-DELEGATION-REFUSED": 409,
        "FLOW-API-HANDOVER-REFUSED": 409,
        "FLOW-API-EMERGENCY-REFUSED": 409,
    }
)
# Versions, bundles, import and clone (ADR 0114).
STATUS.update(
    {
        "FLOW-VERSION-CHANGE-NOTE-REQUIRED": 422,
        "FLOW-BUNDLE-INVALID": 422,
        "FLOW-BUNDLE-TAMPERED": 422,
        "FLOW-BUNDLE-UNKNOWN-SIGNER": 403,
        "FLOW-BUNDLE-NO-KEY": 409,
        "FLOW-BUNDLE-PERSONS": 409,
        "FLOW-IMPORT-REQUIREMENTS-UNMET": 409,
        "FLOW-CLONE-NAME-TAKEN": 409,
        # metadata.folder names no folder (ADR 0210).
        "FLOW-API-FOLDER-UNKNOWN": 422,
        "FLOW-PUBLISHER-NOT-PROPOSED": 409,
        "FLOW-PUBLISHER-SAME-PERSON": 403,
    }
)


# Settings of a workflow per installation (ADR 0117).
STATUS.update(
    {
        "FLOW-SETTINGS-REFUSED": 422,
        "FLOW-SETTINGS-PENDING": 409,
        "FLOW-SETTINGS-NOT-PROPOSED": 409,
        "FLOW-SETTINGS-SAME-PERSON": 403,
        # A preview or a dry run past its ceiling of evaluations or its deadline.
        "FLOW-AUTHORING-LIMIT": 422,
        # Rate limits and quotas; the answer carries Retry-After.
        "FLOW-API-RATE-LIMITED": 429,
        "FLOW-QUOTA-RUNS-EXCEEDED": 429,
        "FLOW-QUOTA-CONCURRENT-EXCEEDED": 429,
    }
)


# Deputy of a workflow and the ceiling of the build roles (ADR 0167).
STATUS.update({"FLOW-DEPUTY-REQUIRED": 422, "FLOW-CLASS-ABOVE-ROLE": 403})


# Personal settings over the contract of the settings area (ADR 0124). The
# contract names its own codes; the answer carries them as ``contract_code``.
CONTRACT_CODES = {
    "FLOW-ME-SETTINGS-INVALID": "invalid",
    "FLOW-ME-SETTINGS-STALE": "stale",
    "FLOW-ME-SETTINGS-PRECONDITION-REQUIRED": "precondition_required",
    "FLOW-ME-STEP-UP-REQUIRED": "step_up_required",
    "FLOW-ME-SETTINGS-COLLECTION": "not_allowed_now",
}
STATUS.update(
    {
        "FLOW-ME-SETTINGS-INVALID": 422,
        "FLOW-ME-SETTINGS-STALE": 412,
        "FLOW-ME-SETTINGS-PRECONDITION-REQUIRED": 428,
        "FLOW-ME-STEP-UP-REQUIRED": 403,
        "FLOW-ME-SETTINGS-COLLECTION": 405,
    }
)


class ApiError(Exception):
    def __init__(self, code: str, detail: str = "", **extra: Any) -> None:
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.status = STATUS[code]
        self.detail = detail
        self.extra = extra
        # The refusal already has its row for the audit of the platform
        # (written by flow-control for a governed command, ADR 0132).
        self.audited = False


@functools.cache
def catalogue(lang: str) -> dict[str, dict[str, str]]:
    text = resources.files("papaia_flow_services").joinpath("catalogue", f"{lang}.json")
    data: dict[str, dict[str, str]] = json.loads(text.read_text(encoding="utf-8"))
    return data


def language(accept: str | None) -> str:
    """First supported language of an ``Accept-Language`` header; English otherwise."""
    for part in (accept or "").split(","):
        tag = part.split(";")[0].strip().lower()[:2]
        if tag in LANGUAGES:
            return tag
    return "en"


def describe(code: str, lang: str = "en") -> dict[str, str]:
    entry = catalogue(lang).get(code) or catalogue("en").get(code) or {}
    return {
        "title": entry.get("text", code),
        "cause": entry.get("cause", ""),
        "next": entry.get("next", ""),
    }


def problem(error: ApiError, lang: str = "en") -> dict[str, Any]:
    return {
        "type": f"urn:papaia:flow:error:{error.code}",
        "status": error.status,
        "code": error.code,
        **describe(error.code, lang),
        "detail": error.detail,
        **({"contract_code": CONTRACT_CODES[error.code]} if error.code in CONTRACT_CODES else {}),
        **error.extra,
    }
