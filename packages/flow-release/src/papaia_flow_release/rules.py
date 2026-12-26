"""The approval rules of an installation (ADR 0218): what administrators may
set about the approval of versions, and what a version needs under them.

The levels stay those of :mod:`papaia_flow_release.risk`. One of them has a
choice in this version:

=====  ============================================  =====================
Level  Meaning                                       Choice
=====  ============================================  =====================
G      private, only reading                         fixed: no approval
T      for a team                                    ``before_use`` (the
                                                     default) or ``none``
H      personal or confidential data, sending,       fixed: before use
       writing into other systems
K      specially protected                           fixed: before use
=====  ============================================  =====================

Without a stored document nothing changes (:data:`DEFAULT`). The rules never
reach an approval step inside a running workflow.

``none`` for T never holds for a version of an untrusted origin, for one that
names a service account, or for one that needs a slot besides the reviewer's
(the works council stays additive): such a version is approved before use.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

BEFORE_USE = "before_use"
NONE = "none"
# The modes an administrator may choose per level; a level that is missing
# here is fixed.
CHOICES: dict[str, tuple[str, ...]] = {"T": (BEFORE_USE, NONE)}
REVIEWER = "reviewer"
SELF = "self"


class RulesError(ValueError):
    """A document no installation can store; the message names the place."""


@dataclass(frozen=True)
class ApprovalRules:
    """The rules in force. ``version`` 0: no document was stored."""

    version: int = 0
    team: str = BEFORE_USE

    def document(self) -> dict[str, Any]:
        """The stored form; empty for the default."""
        if self.team == BEFORE_USE:
            return {}
        return {"tiers": {"T": {"mode": self.team}}}


DEFAULT = ApprovalRules()


def parse(document: object, *, version: int = 0) -> ApprovalRules:
    """The rules ``document`` states. ``{}`` is the default. Anything a
    document cannot say here is refused, so a setting never looks stored
    while it has no effect."""
    if not isinstance(document, Mapping):
        raise RulesError("document: an object")
    unknown = set(document) - {"tiers"}
    if unknown:
        raise RulesError(f"document: unknown key {sorted(unknown)[0]!r}")
    tiers = document.get("tiers", {})
    if not isinstance(tiers, Mapping):
        raise RulesError("tiers: an object")
    team = BEFORE_USE
    for level, row in tiers.items():
        if level not in CHOICES:
            raise RulesError(f"tiers.{level}: this level is fixed")
        if not isinstance(row, Mapping) or set(row) != {"mode"}:
            raise RulesError(f"tiers.{level}: an object with mode")
        if row["mode"] not in CHOICES[level]:
            raise RulesError(f"tiers.{level}.mode: one of {', '.join(CHOICES[level])}")
        team = str(row["mode"])
    return ApprovalRules(version=version, team=team)


def no_approval(
    rules: ApprovalRules,
    *,
    level: str,
    slots: Iterable[str],
    untrusted_origin: bool,
    service_account: bool,
) -> bool:
    """Whether a version of ``level`` with ``slots`` goes live without an
    approval because the rules say so. Level G is not decided here: it never
    needed one."""
    return (
        level == "T"
        and rules.team == NONE
        and not untrusted_origin
        and not service_account
        and set(slots) <= {REVIEWER}
    )


# What a level means in the words of the settings page, and its mode while
# it is fixed.
_FIXED = {"G": NONE, "H": BEFORE_USE, "K": BEFORE_USE}


def rows(rules: ApprovalRules) -> list[dict[str, Any]]:
    """One row per level for the settings page: the modes an administrator
    may choose (one: the level is fixed) and the mode in force."""
    out = []
    for level in ("G", "T", "H", "K"):
        choices = CHOICES.get(level)
        out.append(
            {
                "level": level,
                "choices": list(choices) if choices else [_FIXED[level]],
                "mode": rules.team if level == "T" else _FIXED[level],
                "two_persons": level == "K",
            }
        )
    return out
