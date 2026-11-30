"""Enforcement of the access model in the API (SE-10, SE-17; ADR 0042, 0043).

Every operation names an :class:`~papaia_flow_access.matrix.Action`. The
guard checks first the capability (some realm role has a rule for the
action), then the reach on the concrete object:

* an object the caller may not see answers ``FLOW-API-NOT-FOUND`` without a
  detail, so its existence is not revealed (SE-16);
* an object the caller may see but not act on answers the error code of the
  reason (``FLOW-ACCESS-*``, 403), again without naming objects.

Run payloads follow SE-17: the acting person sees them, authors and
reviewers get a redacted view (structure, types, sizes, hashes of longer
texts), everybody else gets nothing. Rights with obligations give a payload
only when their record exists (ADR 0060): an active break-glass activation
with a second person, or an open support view of the run.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
from dataclasses import dataclass
from typing import Any, Literal

from papaia_flow_access.codes import code
from papaia_flow_access.matrix import Action, Decision, capable, decide
from papaia_flow_access.model import (
    FolderError,
    Principal,
    Target,
    definition_folder,
    in_check_folder,
)
from papaia_flow_services import governance
from papaia_flow_services.problems import ApiError

# Shorter texts are not hashed: their hash could be found by trying.
HASH_MIN_CHARS = 32
FULFILLED = frozenset({"redact"})


def _folder(folder: str) -> str:
    try:
        return definition_folder(folder)
    except FolderError:
        return "/"


def workflow_target(
    folder: str,
    environment: str,
    *,
    authors: frozenset[str] = frozenset(),
    workflow: str = "",
) -> Target:
    """``workflow`` lets a share of that workflow count (FL-03); without it
    only the rights on the folder decide."""
    return Target(
        folder=_folder(folder), environment=environment, authors=authors, workflow=workflow
    )


def run_target(  # noqa: PLR0917 - the facts of a run that decide
    folder: str, started_by: str, run_mode: str, environment: str, workflow: str = ""
) -> Target:
    return Target(
        folder=_folder(folder),
        environment=environment,
        run_person=started_by,
        run_mode=run_mode,
        workflow=workflow,
    )


@dataclass(frozen=True)
class Guard:
    principal: Principal
    environment: str
    now: dt.datetime

    def decide(self, action: Action, target: Target) -> Decision:
        decision = decide(self.principal, action, target, self.now)
        if decision.allowed and in_check_folder(target.folder):
            # Entries of this request carry the folder kind (ADR 0176).
            governance.mark_check_folder()
        return decision

    def allows(self, action: Action, target: Target) -> bool:
        return self.decide(action, target).allowed

    def capable(self, action: Action) -> None:
        if not capable(self.principal, action, self.now):
            raise ApiError(code("no_role"))

    def visible(self, action: Action, target: Target) -> None:
        if not self.allows(action, target):
            if self.share_ended(target):
                # The person knew the object through the share; telling
                # that it ended reveals nothing new (FLO-03-A4, ADR 0156).
                raise ApiError(code("share_expired"))
            raise ApiError("FLOW-API-NOT-FOUND")

    def share_ended(self, target: Target) -> bool:
        """Whether an ended share of the principal covers ``target``."""
        principal = self.principal
        return any(
            principal.matches_share(s) and not s.active(self.now) and s.covers(target)
            for s in principal.shares
        )

    def require(self, action: Action, target: Target) -> Decision:
        decision = self.decide(action, target)
        if not decision.allowed:
            raise ApiError(code(decision.reason))
        return decision


View = Literal["full", "redacted", "withheld"]


# Obligations met by records of ADR 0060: an active break-glass activation
# carries its out-of-band notice; an open support view its reason and limit.
BREAKGLASS_MET = frozenset({"breakglass", "notify_out_of_band"})
SUPPORT_MET = frozenset({"justification", "time_limited"})


def payload_view(
    guard: Guard, target: Target, *, support: bool = False, breakglass: bool = True
) -> View:
    """The view of a run's payload. Break-glass obligations are met while the
    activation is active (the decision checks time and second person); the
    support obligations only with an open support view of this run."""
    met = (
        FULFILLED
        | (BREAKGLASS_MET if breakglass else frozenset())
        | (SUPPORT_MET if support else frozenset())
    )
    views: list[View] = []
    for action in (Action.VIEW_RUN_PAYLOAD, Action.VIEW_SERVICE_PAYLOAD):
        decision = guard.decide(action, target)
        if decision.allowed and decision.obligations <= met:
            views.append("redacted" if "redact" in decision.obligations else "full")
    if "full" in views:
        return "full"
    return "redacted" if views else "withheld"


def _type(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int | float):
        return "number"
    return "string"


def redact(value: Any) -> Any:
    """Structure, types and sizes of ``value``; hashes only of longer texts."""
    if isinstance(value, dict):
        return {str(k): redact(v) for k, v in value.items()}
    if isinstance(value, list):
        return [redact(v) for v in value]
    text = value if isinstance(value, str) else json.dumps(value)
    out: dict[str, Any] = {"type": _type(value), "size": len(text)}
    if isinstance(value, str) and len(value) >= HASH_MIN_CHARS:
        out["sha256"] = hashlib.sha256(value.encode()).hexdigest()
    return out


def shape(value: Any, view: View) -> Any:
    if view == "full":
        return value
    if view == "redacted":
        return redact(value)
    return None


def error_shape(error: Any, view: View) -> Any:
    """Error codes stay visible in every view; messages may carry data."""
    if view == "full" or not isinstance(error, dict):
        return error if view == "full" else None
    return {k: error[k] for k in ("class", "code") if k in error}
