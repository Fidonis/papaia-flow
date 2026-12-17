"""The rights matrix of part 3.3 and the decision per API action (SE-10).

``MATRIX`` maps an action and a realm role to a :class:`Rule`; a missing
entry is no right. A rule names the reach (where the role acts) and the
folder role a binding must include. ``flow-deployer`` and ``flow-breakglass``
have their own tables; the folder role ``support`` appears in the row
``view_service_payload`` (SE-55).

Decisions carry a reason code only. The code never names an object, so a
denial does not reveal what the caller may not see (SE-16).
"""

from __future__ import annotations

import dataclasses
import datetime as dt
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType

from papaia_flow_access.model import (
    CHECK_FOLDER,
    Binding,
    FolderRole,
    Principal,
    RealmRole,
    ShareLevel,
    SubjectKind,
    Target,
    in_check_folder,
    within,
)


class Action(StrEnum):
    VIEW_WORKFLOW = "view_workflow"
    START_WORKFLOW = "start_workflow"
    EDIT_DRAFT = "edit_draft"
    APPROVE_RELEASE = "approve_release"
    CONFIRM_PROMOTION = "confirm_promotion"
    EXECUTE_PROMOTION = "execute_promotion"
    SET_TRIGGER = "set_trigger"
    CANCEL_RUN = "cancel_run"
    RETRY_RUN = "retry_run"
    VIEW_RUN_METADATA = "view_run_metadata"
    VIEW_RUN_PAYLOAD = "view_run_payload"
    VIEW_SERVICE_PAYLOAD = "view_service_payload"
    CREATE_CONNECTION = "create_connection"
    REGISTER_PROVIDER = "register_provider"
    APPROVE_PROVIDER = "approve_provider"
    USE_CONNECTION = "use_connection"
    CONFIRM_CONNECTION_USE = "confirm_connection_use"
    KILL_SWITCH = "kill_switch"
    AUDIT = "audit"
    MANAGE_BINDINGS = "manage_bindings"
    RESOLVE_REVIEW = "resolve_review"
    VIEW_APPROVAL_EVIDENCE = "view_approval_evidence"


class Reach(StrEnum):
    FOLDER = "folder"
    OWN_RUN = "own_run"
    OWN_WORKFLOW = "own_workflow"
    INSTALLATION = "installation"
    STAGE_G = "stage_g"
    USE_RIGHT = "use_right"
    SERVICE_RUN = "service_run"


@dataclass(frozen=True)
class Rule:
    reach: Reach
    folder_role: FolderRole | None = None
    redacted: bool = False

    def __post_init__(self) -> None:
        if self.reach is not Reach.INSTALLATION and self.folder_role is None:
            raise ValueError("a rule with a folder reach names the folder role")


@dataclass(frozen=True)
class Decision:
    allowed: bool
    reason: str
    obligations: frozenset[str] = frozenset()


ALLOWED = "allowed"
_SERVICE_MODES = frozenset({"service", "owner"})
# Decisions about someone else's work: never by an author of that work (SE-12).
_NOT_OWN = frozenset(
    {
        Action.APPROVE_RELEASE,
        Action.CONFIRM_PROMOTION,
        Action.CONFIRM_CONNECTION_USE,
        Action.APPROVE_PROVIDER,
    }
)
_PAYLOAD = frozenset({Action.VIEW_RUN_PAYLOAD, Action.VIEW_SERVICE_PAYLOAD})

_U, _A, _R, _O, _AU, _AD = (
    RealmRole.USER,
    RealmRole.AUTHOR,
    RealmRole.REVIEWER,
    RealmRole.OPERATOR,
    RealmRole.AUDITOR,
    RealmRole.ADMIN,
)
_I = Rule(Reach.INSTALLATION)


def _f(role: FolderRole, reach: Reach = Reach.FOLDER, *, redacted: bool = False) -> Rule:
    return Rule(reach, role, redacted)


_VIEWER, _RUNNER, _EDITOR, _REVIEWER, _SUPPORT, _OWNER = (
    FolderRole.VIEWER,
    FolderRole.RUNNER,
    FolderRole.EDITOR,
    FolderRole.REVIEWER,
    FolderRole.SUPPORT,
    FolderRole.OWNER,
)

_TABLE: dict[Action, dict[RealmRole, Rule]] = {
    Action.VIEW_WORKFLOW: {
        _U: _f(_VIEWER),
        _A: _f(_VIEWER),
        _R: _f(_VIEWER),
        _O: _f(_VIEWER),
        _AU: _I,
        _AD: _f(_OWNER),
    },
    Action.START_WORKFLOW: {
        _U: _f(_RUNNER),
        _A: _f(_RUNNER),
        _R: _f(_RUNNER),
        _O: _f(_RUNNER),
        _AD: _f(_OWNER),
    },
    Action.EDIT_DRAFT: {_A: _f(_EDITOR), _AD: _f(_OWNER)},
    # flow-admin as owner of the folder (FL-06 after E-18): with four eyes
    # off the administrator may review the own version (ADR 0151).
    Action.APPROVE_RELEASE: {_R: _f(_REVIEWER), _AD: _f(_OWNER)},
    Action.CONFIRM_PROMOTION: {_R: _f(_REVIEWER), _AD: _f(_OWNER)},
    Action.EXECUTE_PROMOTION: {_O: _f(_RUNNER), _AD: _f(_OWNER)},
    Action.SET_TRIGGER: {_A: _f(_EDITOR, Reach.STAGE_G), _O: _f(_RUNNER), _AD: _f(_OWNER)},
    Action.CANCEL_RUN: {
        _U: _f(_VIEWER, Reach.OWN_RUN),
        _A: _f(_VIEWER, Reach.OWN_RUN),
        _O: _f(_RUNNER),
        _AD: _f(_OWNER),
    },
    Action.RETRY_RUN: {
        _U: _f(_RUNNER, Reach.OWN_RUN),
        _A: _f(_RUNNER, Reach.OWN_RUN),
        _O: _f(_RUNNER, Reach.SERVICE_RUN),
    },
    Action.VIEW_RUN_METADATA: {
        _U: _f(_VIEWER, Reach.OWN_RUN),
        _A: _f(_VIEWER),
        _R: _f(_VIEWER),
        _O: _f(_VIEWER),
        _AU: _I,
        _AD: _I,
    },
    Action.VIEW_RUN_PAYLOAD: {
        _U: _f(_VIEWER, Reach.OWN_RUN),
        _A: _f(_VIEWER, redacted=True),
        _R: _f(_VIEWER, redacted=True),
    },
    Action.VIEW_SERVICE_PAYLOAD: {
        _U: _f(_SUPPORT, Reach.SERVICE_RUN),
        _A: _f(_SUPPORT, Reach.SERVICE_RUN),
        _R: _f(_SUPPORT, Reach.SERVICE_RUN),
    },
    Action.CREATE_CONNECTION: {_AD: _I},
    Action.REGISTER_PROVIDER: {_AD: _I},
    Action.APPROVE_PROVIDER: {_R: _I},
    Action.USE_CONNECTION: {_A: _f(_EDITOR, Reach.USE_RIGHT), _AD: _I},
    Action.CONFIRM_CONNECTION_USE: {_R: _f(_REVIEWER)},
    Action.KILL_SWITCH: {_A: _f(_EDITOR, Reach.OWN_WORKFLOW), _O: _f(_RUNNER), _AD: _f(_OWNER)},
    Action.AUDIT: {_AU: _I, _AD: _I},
    Action.MANAGE_BINDINGS: {_AD: _f(_OWNER)},
    # Decision about a run in needs_review (AR-48): operator duty, not in the
    # table of 3.3 (ADR 0042, point 12).
    Action.RESOLVE_REVIEW: {_O: _f(_RUNNER), _AD: _f(_OWNER)},
    # Approval evidence (SE-57): auditors; the data owner of the folder by
    # designation, checked by the API (ADR 0048). Not in the table of 3.3.
    Action.VIEW_APPROVAL_EVIDENCE: {_AU: _I},
}

MATRIX: Mapping[Action, Mapping[RealmRole, Rule]] = MappingProxyType(
    {a: MappingProxyType(rules) for a, rules in _TABLE.items()}
)

# flow-deployer: service accounts only; submits drafts, never approves or activates.
DEPLOYER_RULES: Mapping[Action, Rule] = MappingProxyType({Action.EDIT_DRAFT: _f(_EDITOR)})

# flow-breakglass (SE-27): only with an activation in Flow, limited in time;
# payloads only after a confirmation (a second person while four eyes are on).
BREAKGLASS_RULES: Mapping[Action, Rule] = MappingProxyType(
    {
        Action.CANCEL_RUN: _I,
        Action.SET_TRIGGER: _I,
        Action.KILL_SWITCH: _I,
        Action.VIEW_RUN_METADATA: _I,
        Action.VIEW_RUN_PAYLOAD: _I,
        Action.VIEW_SERVICE_PAYLOAD: _I,
    }
)


# What a deputy may do for the delegator (SE-28, ADR 0058).
DELEGABLE_ACTIONS = frozenset(
    {
        Action.VIEW_WORKFLOW,
        Action.START_WORKFLOW,
        Action.EDIT_DRAFT,
        Action.APPROVE_RELEASE,
        Action.CANCEL_RUN,
        Action.RETRY_RUN,
        Action.VIEW_RUN_METADATA,
        Action.RESOLVE_REVIEW,
    }
)


# What a share of each level opens (FL-03, FLO-03-A3), and the reach the
# share itself demands on top of the rule of the realm role. A share stands
# for "Ausführen", "Bearbeiten" or "Prüfen" and nothing else: duties that
# come with a binding of the same folder role (promotion, triggers outside
# stage G, kill switch, review decisions, other people's runs) are handed
# out by administrators only (``manage_bindings``), never by a share.
_RUN_GRANTS: dict[Action, Reach] = {
    Action.VIEW_WORKFLOW: Reach.FOLDER,
    Action.START_WORKFLOW: Reach.FOLDER,
    Action.CANCEL_RUN: Reach.OWN_RUN,
    Action.RETRY_RUN: Reach.OWN_RUN,
    Action.VIEW_RUN_METADATA: Reach.OWN_RUN,
    Action.VIEW_RUN_PAYLOAD: Reach.OWN_RUN,
}
SHARE_GRANTS: Mapping[ShareLevel, Mapping[Action, Reach]] = MappingProxyType(
    {
        ShareLevel.RUN: MappingProxyType(_RUN_GRANTS),
        ShareLevel.EDIT: MappingProxyType(
            _RUN_GRANTS
            | {
                Action.EDIT_DRAFT: Reach.FOLDER,
                Action.VIEW_RUN_METADATA: Reach.FOLDER,
                Action.SET_TRIGGER: Reach.STAGE_G,
                Action.KILL_SWITCH: Reach.OWN_WORKFLOW,
                Action.USE_CONNECTION: Reach.USE_RIGHT,
            }
        ),
        ShareLevel.REVIEW: MappingProxyType(
            {Action.VIEW_WORKFLOW: Reach.FOLDER, Action.APPROVE_RELEASE: Reach.FOLDER}
        ),
    }
)


def _has_binding(principal: Principal, target: Target, role: FolderRole) -> bool:
    return any(
        principal.matches(b)
        and b.environment == target.environment
        and role in b.role.implied()
        and within(target.folder, b.folder)
        for b in principal.bindings
    )


def _share_reaches(
    principal: Principal, action: Action, target: Target, role: FolderRole, now: dt.datetime
) -> list[Reach]:
    """The reaches active shares demand for ``action`` with ``role`` on ``target``."""
    return [
        SHARE_GRANTS[s.level][action]
        for s in principal.shares
        if action in SHARE_GRANTS[s.level]
        and principal.matches_share(s)
        and s.active(now)
        and role in s.level.role.implied()
        and s.covers(target)
    ]


def _reach(
    principal: Principal, action: Action, rule: Rule, target: Target, now: dt.datetime
) -> str:
    """Empty when ``target`` lies in the reach of ``rule``, else the reason.
    A binding gives the reach of the rule; a share gives it only for the
    actions of its level and within the reach the share demands."""
    if rule.reach is Reach.INSTALLATION:
        return ""
    if rule.folder_role is None:
        return "no_binding"
    person = principal.person_id
    checks = {
        Reach.FOLDER: True,
        Reach.OWN_RUN: bool(person) and target.run_person == person,
        Reach.OWN_WORKFLOW: bool(person) and person in target.authors,
        # The check grant activates an approved version of any level in the
        # check folder (the smoke's example of level H): the approval slots
        # stay as they are (ADR 0176, addendum of 2026-11-24).
        Reach.STAGE_G: target.risk_level == "G"
        or (principal.check and in_check_folder(target.folder)),
        Reach.USE_RIGHT: bool(target.connection) and target.connection in principal.use_rights,
        Reach.SERVICE_RUN: target.run_mode in _SERVICE_MODES,
    }
    if _has_binding(principal, target, rule.folder_role):
        demanded = [Reach.FOLDER]
    else:
        demanded = _share_reaches(principal, action, target, rule.folder_role, now)
    if not demanded:
        return "no_binding"
    if not checks[rule.reach]:
        return rule.reach.value
    return "" if any(checks[r] for r in demanded) else demanded[0].value


def _obligations(action: Action, rule: Rule) -> frozenset[str]:
    out: set[str] = set()
    if rule.redacted:
        out.add("redact")
    if rule.folder_role is FolderRole.SUPPORT:
        out |= {"justification", "time_limited"}
    return frozenset(out)


def _roles(principal: Principal) -> list[tuple[RealmRole, Mapping[Action, Rule]]]:
    out: list[tuple[RealmRole, Mapping[Action, Rule]]] = []
    # A check identity acts with the roles of the check grant only (ADR 0176).
    names = principal.acting_roles()
    for role in RealmRole:
        if role.value not in names:
            continue
        if role is RealmRole.DEPLOYER:
            if principal.service:
                out.append((role, DEPLOYER_RULES))
        elif role is RealmRole.BREAKGLASS:
            out.append((role, BREAKGLASS_RULES))
        else:
            out.append((role, {a: rules[role] for a, rules in MATRIX.items() if role in rules}))
    return out


def _breakglass(principal: Principal, action: Action, now: dt.datetime) -> str:
    activation = principal.breakglass
    if activation is None or activation.until <= now:
        return "breakglass_inactive"
    if action in _PAYLOAD and not activation.payload_confirmed_by:
        # The confirmation follows the four-eyes setting in force when it was
        # given (ADR 0186); without one no payload is opened.
        return "second_person"
    return ""


def capable(principal: Principal, action: Action, now: dt.datetime) -> bool:
    """Whether some role of ``principal`` has a rule for ``action`` at all
    (the capability, before any reach). Break-glass counts only while active.
    A check identity acts in the check folder only (ADR 0176): an
    installation-wide rule never makes it capable, a folder rule does, and
    ``decide`` then confines it to the check folder."""
    for role, rules in _roles(principal):
        rule = rules.get(action)
        if rule is None:
            continue
        if principal.check and rule.reach is Reach.INSTALLATION:
            continue
        if role is RealmRole.BREAKGLASS and _breakglass(principal, Action.AUDIT, now):
            continue
        return True
    return False


def _checker(principal: Principal, environment: str) -> Principal | None:
    """The principal as it acts in the check folder (ADR 0176), or None.

    Only the check grant of a person reaches into the folder: as owner and
    reviewer of it, with the roles of the grant (CHECK_ROLES). Bindings, shares and
    break-glass that reach the folder from above count for nothing there."""
    if not principal.check or principal.service or not principal.person_id:
        return None
    bindings = tuple(
        Binding(SubjectKind.PERSON, principal.person_id, CHECK_FOLDER, role, environment)
        for role in (FolderRole.OWNER, FolderRole.REVIEWER)
    )
    return dataclasses.replace(principal, bindings=bindings, shares=(), breakglass=None)


def _check_scope(principal: Principal, target: Target) -> Principal | Decision:
    """The principal that decides on ``target``, or the refusal the check
    folder gives (ADR 0176)."""
    if in_check_folder(target.folder):
        if principal.deputy_for:
            # A deputy would carry the delegator's grant to another person.
            return Decision(False, "delegation_scope")
        checker = _checker(principal, target.environment)
        return Decision(False, "no_binding") if checker is None else checker
    if principal.check:
        # A check identity exists for the smoke only: outside the folder
        # neither its grant nor its realm roles give it anything.
        return Decision(False, "no_binding")
    return principal


def decide(principal: Principal, action: Action, target: Target, now: dt.datetime) -> Decision:
    """Whether ``principal`` may perform ``action`` on ``target``.

    Every realm role of the principal is tried; the widest allowed view wins
    (an unredacted view before a redacted one). Without any allowing role the
    reason of the first role with a rule is returned, or ``no_role``.
    In the check folder only the check grant counts; a principal with the
    check grant acts nowhere else (ADR 0176).
    """
    if action in _NOT_OWN and principal.persons() & target.authors:
        return Decision(False, "own_work")
    scoped = _check_scope(principal, target)
    if isinstance(scoped, Decision):
        return scoped
    principal = scoped
    if principal.deputy_for and action not in DELEGABLE_ACTIONS:
        # Payloads, administration, audit and break-glass are never delegated.
        return Decision(False, "delegation_scope")
    granted: list[Decision] = []
    reasons: list[str] = []
    for role, rules in _roles(principal):
        rule = rules.get(action)
        if rule is None:
            continue
        reason = _reach(principal, action, rule, target, now)
        obligations = _obligations(action, rule)
        if not reason and role is RealmRole.BREAKGLASS:
            reason = _breakglass(principal, action, now)
            obligations |= {"breakglass", "notify_out_of_band"}
        if reason:
            reasons.append(reason)
        else:
            granted.append(Decision(True, ALLOWED, obligations))
    if granted:
        return min(granted, key=lambda d: ("redact" in d.obligations, len(d.obligations)))
    return Decision(False, reasons[0] if reasons else "no_role")
