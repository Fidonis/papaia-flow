"""Change classes (SE-56) and separation of duties on release decisions (SE-12).

A release is the submitted deployment digest together with its risk
assessment and the approval slots it needs. Each slot is filled by a distinct
person who is neither the submitter nor an author in the diff, compared on
``person_id`` (SE-12 b). Any rejection ends the release.

One exception follows the four-eyes setting of the platform (E-18, Ä-54,
ADR 0151): while it is off, an author may fill the reviewer slot of the own
version (:func:`self_review`), unless the version still needs a second
person (:func:`second_person`).
"""

from __future__ import annotations

import datetime as dt
import hashlib
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from papaia_flow_definition.digest import canonical_json
from papaia_flow_definition.schema import DATA_CLASSES

NEW = "new"
BEHAVIOUR = "behaviour"
COSMETIC = "cosmetic"


@dataclass(frozen=True)
class Version:
    """What decides about the change class: the behaviour digest (AR-66),
    the lock file without environment noise and the capability list."""

    behaviour_digest: str
    lock: Mapping[str, Any] | None
    capabilities: tuple[str, ...]


def change_class(active: Version | None, new: Version) -> str:
    """``cosmetic`` only for a change outside the behaviour digest with an
    unchanged lock file and capability list (SE-56 a); every other change is
    ``behaviour`` (SE-56 b, c); without an active release ``new``."""
    if active is None:
        return NEW
    same = (
        active.behaviour_digest == new.behaviour_digest
        and active.capabilities == new.capabilities
        and _behaviour_lock(active.lock) == _behaviour_lock(new.lock)
    )
    return COSMETIC if same else BEHAVIOUR


def _behaviour_lock(lock: Mapping[str, Any] | None) -> dict[str, Any]:
    """The lock file without pinned values that are not governed: changing
    such a value is an adoption (SE-56 a), not a change of behaviour; a
    governed value stays in and needs a release (spec change 32)."""
    return {k: v for k, v in dict(lock or {}).items() if k != "values"}


def parameter_hash(release: Mapping[str, Any]) -> str:
    """Hash of what a decision approves besides the digest (SE-57)."""
    keys = ("deployment_digest", "risk_level", "slots", "capabilities", "author_ceiling")
    return "sha256:" + hashlib.sha256(canonical_json({k: release.get(k) for k in keys})).hexdigest()


@dataclass(frozen=True)
class Decision:
    slot: str
    person: str
    decision: str  # approve | reject


# A promotion that would need no release (level G, cosmetic change) is still
# a submission in the target and is confirmed in this slot (AR-37, 3.3).
CONFIRM = "confirm"
# The slot of a person who may assign the named service account (FLO-27-A4).
SERVICE_ACCOUNT = "service_account"


def promotion_slots(slots: Iterable[str], level: str, change: str) -> tuple[str, ...]:
    """Slots of a promoted release: those of its level, or the confirmation
    when the target would need no release for it. Every way into an
    environment by promotion is a submission there (AR-37)."""
    if level == "G" or change == "cosmetic":
        return (CONFIRM,)
    return tuple(slots)


def refusal(  # noqa: PLR0911 - one reason per rule
    *,
    slots: Iterable[str],
    authors: Iterable[str],
    decisions: Iterable[Decision],
    person: str,
    slot: str,
    designated: bool,
) -> str:
    """Empty when ``person`` may decide ``slot``, else the reason code."""
    wanted = list(slots)
    if not person:
        return "person_required"
    if person in set(authors):
        return "own_work"
    if slot not in wanted or slot == "self":
        return "slot_unknown"
    taken = list(decisions)
    if any(d.slot == slot for d in taken):
        return "slot_taken"
    if any(d.person == person for d in taken):
        return "same_person"
    if slot not in ("reviewer", CONFIRM) and not designated:
        return "not_designated"
    return ""


REVIEWER = "reviewer"
# Why a review of the own version needs a second person (:func:`second_person`).
FOUR_EYES = "four_eyes"
CONFIDENTIAL_WRITE = "confidential_write"
UNTRUSTED_ORIGIN = "untrusted_origin"
# From this class up a version that writes or sends is reviewed by a second
# person whatever the setting says (sicherheit §1.4).
_CONFIDENTIAL = DATA_CLASSES.index("confidential")
_WRITING = frozenset({"write", "send"})


def _writes(capabilities: Iterable[str]) -> bool:
    for cap in capabilities:
        kind, _, rest = str(cap).partition(":")
        if kind in {"tool", "connection"} and rest.rpartition(":")[2] in _WRITING:
            return True
    return False


def _confidential(risk_reasons: Iterable[str]) -> bool:
    """Whether the data class the risk assessment names is ``confidential``
    or above. ``public`` and ``internal`` raise no reason (level G); a
    missing or unknown class is above every class."""
    for reason in risk_reasons:
        kind, _, value = str(reason).partition(":")
        if kind == "data_class":
            return value not in DATA_CLASSES or DATA_CLASSES.index(value) >= _CONFIDENTIAL
    return False


def second_person(
    *,
    four_eyes: bool,
    risk_reasons: Iterable[str],
    capabilities: Iterable[str],
    untrusted: bool,
) -> list[str]:
    """Why a review of the own version needs a second person (empty: the
    author may review it): the four-eyes setting, a version that writes or
    sends data from the class ``confidential`` up (sicherheit §1.4), and a
    draft of a bundle without a trusted signature (ADR 0114)."""
    out = [FOUR_EYES] if four_eyes else []
    if _writes(capabilities) and _confidential(risk_reasons):
        out.append(CONFIDENTIAL_WRITE)
    if untrusted:
        out.append(UNTRUSTED_ORIGIN)
    return out


def self_review(*, slot: str, deputy: str, needs: Iterable[str]) -> str:
    """Empty when an author may decide ``slot`` of the own version, else the
    reason: ``review_self`` while four eyes are on (PK-REVIEW-SELF), else
    ``own_work``. Only the reviewer slot, only in the author's own name; the
    designated slots are never filled by an author (SE-12)."""
    if slot != REVIEWER or deputy:
        return "own_work"
    reasons = list(needs)
    if FOUR_EYES in reasons:
        return "review_self"
    return "own_work" if reasons else ""


def outcome(slots: Iterable[str], decisions: Iterable[Decision], *, express: bool = False) -> str:
    """``rejected`` after any rejection, ``approved`` when every slot holds an
    approval, else ``submitted``. On the express path (SE-56 d) the reviewer
    approves without the data owner, who reviews afterwards; the assigner of
    a named service account is never skipped (FLO-27-A4)."""
    taken = list(decisions)
    if any(d.decision == "reject" for d in taken):
        return "rejected"
    approved = {d.slot for d in taken if d.decision == "approve"}
    wanted = set(slots)
    needed = {"reviewer"} | (wanted & {SERVICE_ACCOUNT}) if express else wanted
    return "approved" if needed <= approved else "submitted"


# SE-56 d: the express path is open up to level H and needs a data owner
# who reviews afterwards; never for K.
EXPRESS_LEVELS = frozenset({"H"})
REVIEW_WORKING_DAYS = 5  # P-23


def review_due(
    start: dt.datetime,
    working_days: int = REVIEW_WORKING_DAYS,
    holidays: frozenset[dt.date] = frozenset(),
) -> dt.datetime:
    """End of the review period: ``working_days`` working days after ``start``,
    at the same time of day. Working days are Monday to Friday without the
    public holidays of the installation (``FLOW_HOLIDAYS``); the date is taken
    in the time zone of ``start`` (UTC in Flow)."""
    day = start
    left = working_days
    while left:
        day += dt.timedelta(days=1)
        if day.weekday() < 5 and day.date() not in holidays:  # noqa: PLR2004 - Monday to Friday
            left -= 1
    return day


def parse_holidays(text: str) -> frozenset[dt.date]:
    """The public holidays of the installation: ISO dates separated by commas
    (``FLOW_HOLIDAYS``). Anything else is refused, so a typo cannot shorten a
    review period silently."""
    out: set[dt.date] = set()
    for raw in text.split(","):
        item = raw.strip()
        if not item:
            continue
        try:
            if len(item) != 10:  # noqa: PLR2004 - YYYY-MM-DD
                raise ValueError(item)
            out.add(dt.date.fromisoformat(item))
        except ValueError as exc:
            raise ValueError(f"FLOW_HOLIDAYS: not an ISO date (YYYY-MM-DD): {item!r}") from exc
    return frozenset(out)
