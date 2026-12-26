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

Who approves a level that is approved before use is fixed, the reviewers of
the folder, or set per level T and H as one or two *entries*. An entry is a
list of alternatives: a named person, a group of the directory by its full
path, or a role (``reviewer``: the reviewers of the folder; ``data_owner``
and ``dpo``: the designated persons). Any one of an entry decides it; two
entries are two decisions. The entries take the place of the slot
``reviewer``; every other slot of the level stays.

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
# Levels whose approvers an administrator may name.
ENTRY_LEVELS = ("T", "H")
KINDS = ("person", "group", "role")
ROLES = ("reviewer", "data_owner", "dpo")
MAX_ENTRIES = 2
MAX_ALTERNATIVES = 20
ID_MAX = 255
ENTRY_SLOT = "entry:"


class RulesError(ValueError):
    """A document no installation can store; the message names the place."""


@dataclass(frozen=True)
class Alternative:
    """One way to decide an entry: a person by id, a group by its full path
    or a role."""

    kind: str
    id: str

    def plain(self) -> dict[str, str]:
        return {"kind": self.kind, "id": self.id}


@dataclass(frozen=True)
class Entry:
    """One decision of a level; any one of ``alternatives`` gives it."""

    alternatives: tuple[Alternative, ...]

    def plain(self) -> dict[str, Any]:
        return {"alternatives": [a.plain() for a in self.alternatives]}

    def names(self, *, person: str, groups: Iterable[str], roles: Iterable[str]) -> bool:
        """Whether the entry names this person: by id, by a group of theirs
        with its full path, or by a role they hold (``roles``: the roles of
        :data:`ROLES` the caller found for the person and the folder)."""
        mine, held = set(groups), set(roles)
        return any(
            (a.kind == "person" and bool(person) and a.id == person)
            or (a.kind == "group" and a.id in mine)
            or (a.kind == "role" and a.id in held)
            for a in self.alternatives
        )


@dataclass(frozen=True)
class ApprovalRules:
    """The rules in force. ``version`` 0: no document was stored."""

    version: int = 0
    team: str = BEFORE_USE
    # Level -> its entries; a level that is missing keeps the fixed slots.
    entries: tuple[tuple[str, tuple[Entry, ...]], ...] = ()

    def of(self, level: str) -> tuple[Entry, ...]:
        """The entries of ``level``; empty: the reviewers of the folder."""
        return dict(self.entries).get(level, ())

    def document(self) -> dict[str, Any]:
        """The stored form; empty for the default."""
        tiers: dict[str, dict[str, Any]] = {}
        if self.team != BEFORE_USE:
            tiers["T"] = {"mode": self.team}
        for level, entries in self.entries:
            tiers.setdefault(level, {"mode": BEFORE_USE})["entries"] = [e.plain() for e in entries]
        return {"tiers": tiers} if tiers else {}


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
    entries: list[tuple[str, tuple[Entry, ...]]] = []
    for level in sorted(tiers):
        row = tiers[level]
        if level not in ENTRY_LEVELS:
            raise RulesError(f"tiers.{level}: this level is fixed")
        if not isinstance(row, Mapping) or not {"mode"} <= set(row) <= {"mode", "entries"}:
            raise RulesError(f"tiers.{level}: an object with mode and, if wanted, entries")
        choices = CHOICES.get(level, (BEFORE_USE,))
        if row["mode"] not in choices:
            raise RulesError(f"tiers.{level}.mode: one of {', '.join(choices)}")
        if level == "T":
            team = str(row["mode"])
        if "entries" in row:
            if row["mode"] == NONE:
                raise RulesError(f"tiers.{level}.entries: none while the level needs no approval")
            entries.append((level, _entries(row["entries"], f"tiers.{level}.entries")))
    return ApprovalRules(version=version, team=team, entries=tuple(entries))


def _entries(value: object, where: str) -> tuple[Entry, ...]:
    if not isinstance(value, list) or not 1 <= len(value) <= MAX_ENTRIES:
        raise RulesError(f"{where}: one or two entries")
    out = []
    for n, entry in enumerate(value):
        at = f"{where}[{n}]"
        if not isinstance(entry, Mapping) or set(entry) != {"alternatives"}:
            raise RulesError(f"{at}: an object with alternatives")
        given = entry["alternatives"]
        if not isinstance(given, list) or not 1 <= len(given) <= MAX_ALTERNATIVES:
            raise RulesError(f"{at}.alternatives: 1 to {MAX_ALTERNATIVES}")
        alternatives = tuple(
            _alternative(a, f"{at}.alternatives[{m}]") for m, a in enumerate(given)
        )
        if len(set(alternatives)) != len(alternatives):
            raise RulesError(f"{at}.alternatives: one of them twice")
        out.append(Entry(alternatives))
    return tuple(out)


def _alternative(value: object, where: str) -> Alternative:
    if not isinstance(value, Mapping) or set(value) != {"kind", "id"}:
        raise RulesError(f"{where}: an object with kind and id")
    kind, ident = value["kind"], value["id"]
    if kind not in KINDS:
        raise RulesError(f"{where}.kind: one of {', '.join(KINDS)}")
    if (
        not isinstance(ident, str)
        or not ident.strip()
        or len(ident) > ID_MAX
        or ident != ident.strip()
    ):
        raise RulesError(f"{where}.id: a text of at most {ID_MAX} characters")
    if kind == "role" and ident not in ROLES:
        raise RulesError(f"{where}.id: one of {', '.join(ROLES)}")
    if kind == "group" and not ident.startswith("/"):
        # A group by its last segment would match every group of that name.
        raise RulesError(f"{where}.id: the full path of the group, from /")
    return Alternative(str(kind), ident)


def entry_slots(slots: Iterable[str], entries: tuple[Entry, ...]) -> list[str]:
    """``slots`` with the slot of the reviewers replaced by one slot per
    entry (``entry:1``, ``entry:2``); unchanged without entries or without
    that slot."""
    wanted = list(slots)
    if not entries or REVIEWER not in wanted:
        return wanted
    at = wanted.index(REVIEWER)
    return [
        *wanted[:at],
        *(f"{ENTRY_SLOT}{n}" for n in range(1, len(entries) + 1)),
        *wanted[at + 1 :],
    ]


def entry_of(slot: str, frozen: object) -> Entry | None:
    """The entry ``slot`` stands for in the entries frozen with a version
    (their stored form); None for another slot or a form that does not
    parse."""
    if not slot.startswith(ENTRY_SLOT) or not isinstance(frozen, list):
        return None
    number = slot[len(ENTRY_SLOT) :]
    if not number.isdecimal() or int(number) < 1:
        return None
    try:
        return _entries(frozen, "entries")[int(number) - 1]
    except (RulesError, IndexError):
        return None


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
                "entries": [e.plain() for e in rules.of(level)],
                "entries_allowed": level in ENTRY_LEVELS,
                "two_persons": level == "K",
            }
        )
    return out
