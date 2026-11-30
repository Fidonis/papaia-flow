"""Release of a link at the installation of its add-on (ADR 0122, as
changed by ADR 0141).

The installer of the platform shows the administrator who installs an
add-on what its entry may do and, on their confirmation, asks Flow to
release that declaration, named by its digest. Whether the installation
releases anything is the policy of the installation (:func:`reasons`):

* only when the switch ``FLOW_LINK_APPROVE_AT_INSTALL`` ("Freigabe bei
  Installation") is on; it is off unless set on (FLO-58), and refused on
  under ``kritis`` (:mod:`papaia_flow_services.security_profile`);
* reads are released up to the highest class they declare; every function
  that writes or sends stays at or below the ceiling
  ``FLOW_LINK_INSTALL_MAX_CLASS`` (default ``internal``, FLO-58-A2), and no
  action leaves the installation: a REST action stays inside only when its
  host is one of the service names the installation lists in
  ``FLOW_LINK_INTERNAL_HOSTS`` (empty by default, so every REST action
  leaves).

Who releases is the rule of four eyes (:func:`second_person`, E-18): with
the platform setting ``approvals.four_eyes`` on (always under ``kritis``) a
second person releases what a first one asked for; with it off one person
releases alone. A function that writes or sends data from the class
``confidential`` up needs a second person in either case (sicherheit §1.4).

The policy is checked against the whole declaration every time, so what a
changed declaration widens is never inherited from an earlier approval;
:func:`widened` names it for the installer and the governance chain.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from papaia_flow_definition.schema import DATA_CLASSES
from papaia_flow_services import security_profile

SWITCH = "FLOW_LINK_APPROVE_AT_INSTALL"
CEILING = "FLOW_LINK_INSTALL_MAX_CLASS"
INTERNAL_HOSTS = "FLOW_LINK_INTERNAL_HOSTS"
DEFAULT_CEILING = "internal"
# From this class up a function that writes is released by two persons only.
CONFIDENTIAL = "confidential"
FOUR_EYES = "four_eyes"
_ON = {"1", "true", "yes", "on"}
_OFF = {"0", "false", "no", "off"}
# What an action does, narrowest first.
_EFFECTS = ("read", "write", "send")
# A service name of a container network: one label that starts with a
# letter. Digits only, ``0x…`` and every other form the resolver of the
# system reads as an address start with a digit and never match.
_SERVICE = re.compile(r"[a-z][a-z0-9-]{0,62}")
_BELOW_CONFIDENTIAL = DATA_CLASSES[DATA_CLASSES.index(CONFIDENTIAL) - 1]


@dataclass(frozen=True)
class InstallPolicy:
    """Whether the installation releases a link and up to which data class
    of its functions that write."""

    enabled: bool = False
    ceiling: str = DEFAULT_CEILING
    kritis: bool = False
    # Service names inside the installation a REST action may call.
    internal_hosts: frozenset[str] = frozenset()


def hosts_from(value: str) -> frozenset[str]:
    """The service names of ``FLOW_LINK_INTERNAL_HOSTS`` (comma-separated).
    Anything but a plain service name refuses the start."""
    if not value.strip():
        return frozenset()
    names = [item.strip().lower() for item in value.split(",")]
    for name in names:
        if not _SERVICE.fullmatch(name):
            raise ValueError(f"{INTERNAL_HOSTS}: {name[:64]!r} is not the name of a service")
    return frozenset(names)


def policy_from(env: Mapping[str, str]) -> InstallPolicy:
    """The policy of the settings in ``env``. A value that is not
    understood refuses the start; it never falls back to a wider one."""
    kritis = security_profile.profile_of(env) == security_profile.KRITIS
    switch = env.get(SWITCH, "").strip().lower()
    if switch and switch not in _ON | _OFF:
        raise ValueError(f"{SWITCH}={switch!r} is not on or off")
    ceiling = env.get(CEILING, "").strip() or DEFAULT_CEILING
    if ceiling not in DATA_CLASSES:
        raise ValueError(f"{CEILING}={ceiling!r} is not a data class")
    return InstallPolicy(
        enabled=not kritis and switch in _ON,
        ceiling=ceiling,
        kritis=kritis,
        internal_hosts=hosts_from(env.get(INTERNAL_HOSTS, "")),
    )


def _above(value: Any, ceiling: str) -> bool:
    """Whether data of class ``value`` may be above ``ceiling``; no class
    (no limit) is above every ceiling."""
    if value not in DATA_CLASSES:
        return True
    return DATA_CLASSES.index(value) > DATA_CLASSES.index(ceiling)


def writes(action: Mapping[str, Any]) -> bool:
    """Whether ``action`` changes or sends data: every effect but reading."""
    return action.get("effect") != "read"


def leaves(action: Mapping[str, Any], internal: frozenset[str] = frozenset()) -> bool:
    """Whether a call of ``action`` leaves the installation: a message to
    third parties, or a REST address whose host is not one of the service
    names in ``internal``. Only the list says what is inside: a number in
    any notation, an IP address, a domain or a name nobody listed leaves.
    Tool servers are named, and their addresses are set by the operator."""
    if action.get("effect") == "send":
        return True
    if action.get("via") != "rest":
        return False
    host = urlsplit(str(action.get("base_url", ""))).hostname or ""
    return host not in internal


def reasons(declaration: Mapping[str, Any], policy: InstallPolicy) -> list[str]:
    """Why the installation does not release ``declaration`` (empty: it
    does, by the rule of :func:`second_person`). Reads and events are
    released up to the highest class they declare; a function that writes
    or sends only up to the ceiling."""
    if policy.kritis:
        return ["kritis"]
    if not policy.enabled:
        return ["switched_off"]
    out = []
    for action in declaration.get("actions", []):
        if writes(action) and _above(action.get("data_class_max"), policy.ceiling):
            out.append(f"data_class:{action['name']}")
        if leaves(action, policy.internal_hosts):
            out.append(f"egress:{action['name']}")
    return out


def second_person(declaration: Mapping[str, Any], *, four_eyes: bool) -> list[str]:
    """Why a release of ``declaration`` needs a second person (empty: one
    person may release it alone): the four-eyes setting, and every function
    that writes or sends data from the class ``confidential`` up, or names
    no limit, whatever the setting says."""
    out = [FOUR_EYES] if four_eyes else []
    for action in declaration.get("actions", []):
        if writes(action) and _above(action.get("data_class_max"), _BELOW_CONFIDENTIAL):
            out.append(f"confidential_write:{action['name']}")
    return out


def _address(action: Mapping[str, Any]) -> tuple[Any, ...]:
    return tuple(action.get(k) for k in ("via", "server", "tool", "base_url", "method", "path"))


def _rank(values: tuple[str, ...], value: Any) -> int:
    return values.index(value) if value in values else len(values)


def widened(approved: Mapping[str, Any] | None, proposed: Mapping[str, Any]) -> list[str]:
    """What ``proposed`` allows beyond ``approved``: new actions and events,
    another identity or address, a higher data class or no limit, a wider
    effect. Nothing is widened when nothing was approved before."""
    if not approved:
        return []
    before = {a["name"]: a for a in approved.get("actions", [])}
    out = []
    for action in proposed.get("actions", []):
        name = action["name"]
        old = before.get(name)
        if old is None:
            out.append(f"action_added:{name}")
            continue
        if action.get("identity") != old.get("identity"):
            out.append(f"identity:{name}")
        limit, was = action.get("data_class_max"), old.get("data_class_max")
        if _rank(DATA_CLASSES, limit) > _rank(DATA_CLASSES, was):
            out.append(f"data_class:{name}")
        if _address(action) != _address(old):
            out.append(f"egress:{name}")
        if _rank(_EFFECTS, action.get("effect")) > _rank(_EFFECTS, old.get("effect")):
            out.append(f"effect:{name}")
    events = {e["name"]: e for e in approved.get("events", [])}
    for event in proposed.get("events", []):
        name = event["name"]
        old = events.get(name)
        if old is None:
            out.append(f"event_added:{name}")
        elif _rank(DATA_CLASSES, event.get("data_class_hint")) > _rank(
            DATA_CLASSES, old.get("data_class_hint")
        ):
            out.append(f"data_class:{name}")
    return out
