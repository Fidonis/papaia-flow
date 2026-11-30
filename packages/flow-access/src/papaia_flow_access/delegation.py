"""Delegation (SE-28, P-14; T-20; ADR 0058).

A person (the delegator) names exactly one other person (the delegate) for a
folder and a time of at most the deputy period of the installation
(``PAPAIA_DEPUTY_MAX_DAYS``, :func:`max_days_from`; ADR 0126). The delegate
then acts *for* the delegator, never with more than either of them may do:

* the reach comes from the delegator's own person bindings, narrowed to the
  folder of the delegation (bindings through groups are not delegated, their
  membership is only known to the IdP at sign-in of the delegator);
* the capability (realm roles) is the intersection of the delegate's own
  roles with the delegable roles and, for a delegation the delegator made
  themselves, with the roles the delegator held when making it;
* payloads, break-glass, administration and audit are never delegated;
* there is no chain: only own rights are delegated, never rights received by
  delegation, and a delegate acting for someone cannot delegate;
* separation of duties stays: a decision "not on own work" is refused when
  either the delegate or the delegator is an author.

A delegation made by ``flow-admin`` (a designated data owner or data
protection officer without a deputy, SE-28) carries no roles of the
delegator; the delegate needs the reviewer role of their own.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import re
from collections.abc import Mapping
from dataclasses import dataclass

from papaia_flow_access.model import Binding, Principal, RealmRole, SubjectKind, within

# The longest deputy period is a customer setting shared by the suite (P-14,
# ADR 0126): the same variable, bounds and default as papaia Studio.
MAX_DAYS_ENV = "PAPAIA_DEPUTY_MAX_DAYS"
DEFAULT_MAX_DAYS = 90
MAX_DAYS_RANGE = (1, 1095)  # one day up to three years (parental leave)
_WHOLE = re.compile(r"[0-9]+")
DELEGABLE_ROLES = frozenset(
    {RealmRole.USER, RealmRole.AUTHOR, RealmRole.REVIEWER, RealmRole.OPERATOR}
)
# Without a role snapshot (made by flow-admin for an approval duty).
ADMIN_MADE_ROLES = frozenset({RealmRole.REVIEWER})


def max_days_from(env: Mapping[str, str]) -> int:
    """The longest deputy period in days of the installation.

    Unset or empty: :data:`DEFAULT_MAX_DAYS`. Anything but a whole number
    within :data:`MAX_DAYS_RANGE` raises :class:`ValueError`: the process
    does not start, a value is never clamped."""
    text = env.get(MAX_DAYS_ENV, "").strip()
    if not text:
        return DEFAULT_MAX_DAYS
    low, high = MAX_DAYS_RANGE
    if not _WHOLE.fullmatch(text) or not low <= int(text) <= high:
        raise ValueError(
            f"{MAX_DAYS_ENV} must be a whole number of days from {low} to {high}, got {text!r}"
        )
    return int(text)


class DelegationError(ValueError):
    """``code`` is the reason: ``delegation_invalid``, ``delegation_self``,
    ``delegation_too_long``, ``delegation_beyond_own_rights``,
    ``delegation_chain``, ``delegation_admin_self``; for a renewal also
    ``delegation_not_active`` and ``delegation_renewal_by_deputy``."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Delegation:
    delegator: str
    delegate: str
    folder: str
    until: dt.datetime
    roles: frozenset[str] | None  # None: made by flow-admin

    def active(self, now: dt.datetime) -> bool:
        return now < self.until

    def covers(self, folder: str) -> bool:
        return within(folder, self.folder)


def check_new(  # noqa: PLR0913 - the facts of one request
    *,
    actor: Principal,
    delegator: str,
    delegate: str,
    folder: str,
    until: dt.datetime,
    now: dt.datetime,
    delegator_bindings: tuple[Binding, ...],
    delegator_designated: bool,
    max_days: int = DEFAULT_MAX_DAYS,
) -> None:
    """Raise :class:`DelegationError` unless the delegation may be made.

    ``actor`` makes it: the delegator themselves, or ``flow-admin`` for a
    delegator who holds a designation for ``folder`` (the caller checks the
    admin's binding). ``delegator_bindings`` are the delegator's own person
    bindings in the environment. ``max_days`` is the deputy period of the
    installation; it is checked here only, when a delegation is made, so a
    lowered setting never shortens one made before."""
    if not delegate or not delegator or len(delegate) > 255:  # noqa: PLR2004
        raise DelegationError("delegation_invalid")
    if actor.deputy_for:
        raise DelegationError("delegation_chain")
    if delegate == delegator:
        raise DelegationError("delegation_self")
    if until <= now:
        raise DelegationError("delegation_invalid")
    if until - now > dt.timedelta(days=max_days):
        raise DelegationError("delegation_too_long")
    by_admin = actor.person_id != delegator
    if by_admin:
        if actor.person_id == delegate:
            # flow-admin may name a deputy but never decide in their place.
            raise DelegationError("delegation_admin_self")
        if not delegator_designated:
            raise DelegationError("delegation_beyond_own_rights")
        return
    covered = any(
        b.kind is SubjectKind.PERSON and (within(folder, b.folder) or within(b.folder, folder))
        for b in delegator_bindings
    )
    if not covered and not delegator_designated:
        raise DelegationError("delegation_beyond_own_rights")


def check_renewal(  # noqa: PLR0913 - the facts of one request
    *,
    actor: Principal,
    current: Delegation,
    ended: bool,
    until: dt.datetime,
    now: dt.datetime,
    delegator_bindings: tuple[Binding, ...],
    delegator_designated: bool,
    max_days: int = DEFAULT_MAX_DAYS,
) -> None:
    """Raise :class:`DelegationError` unless ``current`` may be renewed until
    ``until`` (ADR 0086).

    A renewal is a new period of at most ``max_days`` from now under the
    rules of :func:`check_new`, checked against the delegator's rights of
    today. Only an active delegation is renewed: after it ended or expired a
    new one is named, so a lapse stays visible. The deputy never renews: that
    would extend their own reach."""
    if ended or not current.active(now):
        raise DelegationError("delegation_not_active")
    if actor.person_id == current.delegate and not actor.deputy_for:
        raise DelegationError("delegation_renewal_by_deputy")
    check_new(
        actor=actor,
        delegator=current.delegator,
        delegate=current.delegate,
        folder=current.folder,
        until=until,
        now=now,
        delegator_bindings=delegator_bindings,
        delegator_designated=delegator_designated,
        max_days=max_days,
    )


def _narrow(binding: Binding, folder: str) -> Binding | None:
    if within(binding.folder, folder):
        return binding
    if within(folder, binding.folder):
        return dataclasses.replace(binding, folder=folder)
    return None


def acting_principal(
    delegate: Principal,
    delegation: Delegation,
    delegator_bindings: tuple[Binding, ...],
    now: dt.datetime,
) -> Principal:
    """The principal with which ``delegate`` acts for the delegator.

    ``person_id`` is the delegator's (the reach of "own" and the approval
    slot are theirs); ``deputy_for`` names the delegator and ``acting_person``
    keeps the delegate for separation of duties and the audit "X for Y"."""
    if (
        delegate.service
        or delegate.deputy_for
        or delegate.person_id != delegation.delegate
        or not delegation.active(now)
    ):
        raise DelegationError("delegation_invalid")
    allowed = DELEGABLE_ROLES & (
        delegation.roles if delegation.roles is not None else ADMIN_MADE_ROLES
    )
    roles = frozenset(r for r in delegate.roles if r in allowed)
    narrowed = tuple(
        n
        for b in delegator_bindings
        if b.kind is SubjectKind.PERSON and b.subject == delegation.delegator
        for n in [_narrow(b, delegation.folder)]
        if n is not None
    )
    return Principal(
        subject=delegate.subject,
        person_id=delegation.delegator,
        roles=roles,
        groups=frozenset(),
        service=False,
        bindings=narrowed,
        deputy_for=delegation.delegator,
        acting_person=delegate.person_id,
    )
