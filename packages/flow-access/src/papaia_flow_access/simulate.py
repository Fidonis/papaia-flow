"""SE-36: rights simulation ("what may X", "who may A on O").

Only ``flow-auditor`` and ``flow-admin`` may simulate; the asker needs the
right ``audit``. Every answer carries the reason code of the decision. The
third question of SE-36 ("what could release V do as identity I") needs
releases and is added with them.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterable

from papaia_flow_access.matrix import Action, Decision, decide
from papaia_flow_access.model import Principal, Target


class SimulationForbiddenError(PermissionError):
    pass


def _check(asker: Principal, now: dt.datetime) -> None:
    if not decide(asker, Action.AUDIT, Target(), now).allowed:
        raise SimulationForbiddenError("simulation needs flow-auditor or flow-admin")


def what_may(
    asker: Principal, subject: Principal, target: Target, now: dt.datetime
) -> list[tuple[Action, Decision]]:
    _check(asker, now)
    return [(action, decide(subject, action, target, now)) for action in Action]


def who_may(
    asker: Principal,
    principals: Iterable[Principal],
    action: Action,
    target: Target,
    now: dt.datetime,
) -> list[str]:
    _check(asker, now)
    return [p.person_id or p.subject for p in principals if decide(p, action, target, now).allowed]
