"""The deputy of a workflow and the highest data class of each build role
(OPS-24-A2, OPS-24-A3; GV-18, GV-20; ADR 0167).

* **Deputy.** A workflow that writes, sends or deletes is submitted and
  released only while its owner and its deputy are two different active
  persons (:func:`deputy_problem`). The deputy is kept per workflow in
  ``flow_api.workflow_deputies``; flow-control writes it (command
  ``set_deputy``, an entry of the governance chain and so one
  ``papaia.audit/1`` row), flow-api only reads it.
* **Ceiling.** Building is a role: ``flow-author``, ``flow-admin`` and the
  service role ``flow-deployer`` hold ``edit_draft``; no other role does, and
  no role is handed out by Flow itself. Each build role has a highest data
  class, set in ``FLOW_BUILD_MAX_CLASS`` (``role=class`` pairs, comma
  separated); a role it does not name keeps ``confidential``. A definition of
  a higher class is refused for that role at submission and activation
  (:meth:`Ceilings.allows`). A value that is not understood refuses the start.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any

import asyncpg

from papaia_flow_access.model import RealmRole
from papaia_flow_definition.schema import DATA_CLASSES

SETTING = "FLOW_BUILD_MAX_CLASS"
DEFAULT_CEILING = "confidential"
# The roles that hold ``edit_draft`` (matrix of part 3.3 and DEPLOYER_RULES).
BUILD_ROLES: tuple[str, ...] = (
    RealmRole.AUTHOR.value,
    RealmRole.ADMIN.value,
    RealmRole.DEPLOYER.value,
)
# A person id as the directory and the inventory name it (``sub`` of the kit).
PERSON = re.compile(r"[\x21-\x7e]{1,255}")

# Reasons of :func:`deputy_problem`, in the order they are checked.
MISSING = "deputy_missing"
SAME_PERSON = "deputy_is_owner"
DEPUTY_INACTIVE = "deputy_inactive"
OWNER_INACTIVE = "owner_inactive"


def _rank(data_class: Any) -> int:
    """Position on the scale; a class that is not on it counts as the highest."""
    return DATA_CLASSES.index(data_class) if data_class in DATA_CLASSES else len(DATA_CLASSES)


def _defaults() -> Mapping[str, str]:
    return MappingProxyType(dict.fromkeys(BUILD_ROLES, DEFAULT_CEILING))


@dataclass(frozen=True)
class Ceilings:
    """The highest data class per build role."""

    by_role: Mapping[str, str] = field(default_factory=_defaults)

    def of(self, roles: Iterable[str]) -> str | None:
        """The widest ceiling over the build roles in ``roles``; None without
        a build role (no build right, whatever the class)."""
        held = [self.by_role[r] for r in roles if r in self.by_role]
        return max(held, key=_rank) if held else None

    def allows(self, roles: Iterable[str], data_class: Any) -> bool:
        ceiling = self.of(roles)
        return ceiling is not None and _rank(data_class) <= _rank(ceiling)

    def highest(self) -> str:
        """The widest ceiling any build role has."""
        return max(self.by_role.values(), key=_rank)

    def above_every_role(self, data_class: Any) -> bool:
        """Whether no build role may submit ``data_class`` (inventory flag
        ``class_above_role``)."""
        return _rank(data_class) > _rank(self.highest())


def ceilings_from(text: str | None) -> Ceilings:
    """``FLOW_BUILD_MAX_CLASS``: ``flow-author=internal,flow-admin=special``.
    An unknown role, an unknown class or a role named twice is refused."""
    values = dict(_defaults())
    seen: set[str] = set()
    for part in (text or "").split(","):
        if not part.strip():
            continue
        role, sep, data_class = (p.strip() for p in part.partition("="))
        if not sep or role not in BUILD_ROLES:
            raise ValueError(f"{SETTING}: {role[:40]!r} is not a build role")
        if data_class not in DATA_CLASSES:
            raise ValueError(f"{SETTING}: {data_class[:40]!r} is not a data class")
        if role in seen:
            raise ValueError(f"{SETTING}: {role} is named twice")
        seen.add(role)
        values[role] = data_class
    return Ceilings(MappingProxyType(values))


def deputy_problem(
    owner: str, owner_active: bool | None, deputy: str, deputy_active: bool | None
) -> str:
    """Empty when owner and deputy are two different active persons, else
    the reason. Only the directory makes a deputy active; an owner the
    directory does not know counts as active only when the caller says so
    (``owner_active=True``)."""
    if not deputy:
        return MISSING
    if deputy == owner:
        return SAME_PERSON
    if deputy_active is not True:
        return DEPUTY_INACTIVE
    if owner_active is not True:
        return OWNER_INACTIVE
    return ""


def valid_person(value: Any) -> str:
    """``value`` when it has the shape of a person id, else empty."""
    return value if isinstance(value, str) and PERSON.fullmatch(value) else ""


# -- storage ------------------------------------------------------------------------


@dataclass
class Deputies:
    pool: asyncpg.Pool

    async def of(self, workflow: str) -> str:
        found: str | None = await self.pool.fetchval(
            "SELECT deputy FROM flow_api.workflow_deputies WHERE workflow = $1", workflow
        )
        return found or ""

    async def all(self) -> dict[str, str]:
        rows = await self.pool.fetch("SELECT workflow, deputy FROM flow_api.workflow_deputies")
        return {r["workflow"]: r["deputy"] for r in rows}

    async def active(self, person: str) -> bool | None:
        """What the directory says of ``person``; None when it does not know them."""
        found: bool | None = await self.pool.fetchval(
            "SELECT active FROM flow_directory.persons WHERE person_id = $1", person
        )
        return found

    async def set(self, workflow: str, deputy: str, *, actor: str) -> dict[str, Any]:
        """flow-control only (command ``set_deputy``). Naming the same person once
        more changes nothing: who put them in stays known (ADR 0241)."""
        row = await self.pool.fetchrow(
            "INSERT INTO flow_api.workflow_deputies (workflow, deputy, set_by) VALUES ($1, $2, $3)"
            " ON CONFLICT (workflow) DO UPDATE SET deputy = $2,"
            " set_by = CASE WHEN workflow_deputies.deputy = $2"
            "  THEN workflow_deputies.set_by ELSE $3 END,"
            " set_at = CASE WHEN workflow_deputies.deputy = $2"
            "  THEN workflow_deputies.set_at ELSE clock_timestamp() END"
            " RETURNING workflow, deputy, set_by, set_at",
            workflow,
            deputy,
            actor,
        )
        return {
            "workflow": row["workflow"],
            "deputy": row["deputy"],
            "set_by": row["set_by"],
            "set_at": row["set_at"].isoformat(),
        }
