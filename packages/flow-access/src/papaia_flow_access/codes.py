"""Error codes of the reason codes (FA-30, SE-16).

Every reason code of a denial maps to one code of the error catalogue with a
text in German and English. The texts name no object, so a denial does not
reveal what the caller may not see.
"""

from __future__ import annotations

ACCESS_CODES = {
    "no_role": "FLOW-ACCESS-NO-ROLE",
    "no_binding": "FLOW-ACCESS-NO-BINDING",
    "own_run": "FLOW-ACCESS-OWN-RUN-ONLY",
    "own_workflow": "FLOW-ACCESS-OWN-WORKFLOW-ONLY",
    "stage_g": "FLOW-ACCESS-STAGE-G-ONLY",
    "use_right": "FLOW-ACCESS-NO-USE-RIGHT",
    "service_run": "FLOW-ACCESS-SERVICE-RUN-ONLY",
    "own_work": "FLOW-ACCESS-OWN-WORK",
    "breakglass_inactive": "FLOW-ACCESS-BREAKGLASS-INACTIVE",
    "second_person": "FLOW-ACCESS-SECOND-PERSON",
    "delegation_scope": "FLOW-ACCESS-DELEGATION-SCOPE",
    # Sharing (FL-03, ADR 0156).
    "share_beyond_own": "FLOW-ACCESS-SHARE-BEYOND-OWN",
    "share_until_past": "FLOW-ACCESS-SHARE-UNTIL-PAST",
    "share_expired": "FLOW-ACCESS-SHARE-EXPIRED",
    # The check folder is fixed and never shared (FLO-20-A3, ADR 0176).
    "check_folder": "FLOW-ACCESS-CHECK-FOLDER",
}

STEP_CODES = {
    "killed": "FLOW-STEP-KILLED",
    "undeclared": "FLOW-STEP-UNDECLARED",
    "unapproved": "FLOW-STEP-UNAPPROVED",
    "caller_forbidden": "FLOW-STEP-CALLER-FORBIDDEN",
    "identity_forbidden": "FLOW-STEP-IDENTITY-FORBIDDEN",
    "author_ceiling": "FLOW-STEP-AUTHOR-CEILING",
    "connection": "FLOW-STEP-CONNECTION",
    "class": "FLOW-STEP-CLASS",
    "taint": "FLOW-STEP-TAINT",
    "constraint": "FLOW-STEP-CONSTRAINT",
    "change_window": "FLOW-STEP-CHANGE-WINDOW",
    "rate_limited": "FLOW-STEP-RATE-LIMITED",
}


def code(reason: str) -> str:
    return ACCESS_CODES.get(reason) or STEP_CODES[reason]
