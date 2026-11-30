"""SE-16: effective rights per step as a pure function.

``evaluate`` checks the facts in the fixed order of SE-16; the first denial
wins. The facts are computed by the caller from principal, release, step and
call (kill registry, capability list, approval state, run identity, author
ceiling, connection use, data class, taint, constraints, change window, rate
limit); this function only fixes the order and the reason codes, so the order
cannot drift between callers.
"""

from __future__ import annotations

from dataclasses import dataclass

from papaia_flow_access.matrix import ALLOWED, Decision

REASONS = (
    "killed",
    "undeclared",
    "unapproved",
    "caller_forbidden",
    "identity_forbidden",
    "author_ceiling",
    "connection",
    "class",
    "taint",
    "constraint",
    "change_window",
    "rate_limited",
)


@dataclass(frozen=True)
class StepFacts:
    killed: bool = False
    declared: bool = True
    approved: bool = True
    caller_permitted: bool = True
    identity_permitted: bool = True
    within_author_ceiling: bool = True
    # None: the step uses no connection.
    connection_permitted: bool | None = True
    class_permitted: bool = True
    taint_permitted: bool = True
    constraints_met: bool = True
    in_change_window: bool = True
    under_rate_limit: bool = True
    obligations: frozenset[str] = frozenset()


def evaluate(facts: StepFacts) -> Decision:
    denied = (
        facts.killed,
        not facts.declared,
        not facts.approved,
        not facts.caller_permitted,
        not facts.identity_permitted,
        not facts.within_author_ceiling,
        facts.connection_permitted is False,
        not facts.class_permitted,
        not facts.taint_permitted,
        not facts.constraints_met,
        not facts.in_change_window,
        not facts.under_rate_limit,
    )
    for reason, hit in zip(REASONS, denied, strict=True):
        if hit:
            return Decision(False, reason)
    return Decision(True, ALLOWED, facts.obligations)
