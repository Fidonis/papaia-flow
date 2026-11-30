"""Who may share what (FL-03, FLO-03-A3; ADR 0156).

Sharing is part of editing: the caller needs ``edit_draft`` on the object.
On top, nobody grants a level they do not hold themselves on that object
("Sie können kein Recht vergeben, das Sie selbst nicht haben."), and a
level held only until a date is passed on until that date at most, so a
share never outlives the right it came from.
"""

from __future__ import annotations

import datetime as dt

from papaia_flow_access.matrix import Action, Decision, decide
from papaia_flow_access.model import Principal, ShareLevel, Target, in_check_folder, within

BEYOND_OWN = "share_beyond_own"
CHECK_FOLDER = "check_folder"
UNTIL_PAST = "share_until_past"


def held_until(
    principal: Principal, level: ShareLevel, target: Target, now: dt.datetime
) -> tuple[bool, dt.datetime | None]:
    """Whether ``principal`` holds ``level`` on ``target`` and until when
    (``None``: without end). A binding holds without end."""
    role = level.role
    for b in principal.bindings:
        if (
            principal.matches(b)
            and b.environment == target.environment
            and role in b.role.implied()
            and within(target.folder, b.folder)
        ):
            return True, None
    ends: list[dt.datetime | None] = [
        s.until
        for s in principal.shares
        if principal.matches_share(s)
        and s.active(now)
        and role in s.level.role.implied()
        and s.covers(target)
    ]
    if not ends:
        return False, None
    if None in ends:
        return True, None
    return True, max(e for e in ends if e is not None)


def may_share(
    principal: Principal,
    level: ShareLevel,
    target: Target,
    *,
    until: dt.datetime | None,
    now: dt.datetime,
) -> Decision:
    """Whether ``principal`` may give ``level`` on ``target`` until ``until``.
    A deputy never shares: that would pass on the delegator's reach. The
    check folder and its workflows are never shared (ADR 0176)."""
    if in_check_folder(target.folder):
        return Decision(False, CHECK_FOLDER)
    if principal.deputy_for:
        return Decision(False, "delegation_scope")
    edit = decide(principal, Action.EDIT_DRAFT, target, now)
    if not edit.allowed:
        return edit
    if until is not None and until <= now:
        return Decision(False, UNTIL_PAST)
    holds, end = held_until(principal, level, target, now)
    if not holds or (end is not None and (until is None or until > end)):
        return Decision(False, BEYOND_OWN)
    return Decision(True, "allowed")
