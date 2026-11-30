"""One base for the fixed networks of the add-on bundle (OPS-22, PLT-65-A6).

The bundle gives some networks a fixed subnet and some services a fixed
address in them: flow-egress listens on one address per network, and the
processes behind it are told that address as their proxy. All of them derive
from ``PAPAIA_FLOW_SUBNET_BASE``, the first two octets of a private /16
(``10.231`` names ``10.231.0.0/16``, the default). Compose cannot compute,
so the compose file writes ``${PAPAIA_FLOW_SUBNET_BASE:-10.231}.21.0/24``;
flow-egress gets the same base in the variable its configuration names
(``subnet_base_env``) and replaces ``{subnet_base}`` in it. An installation
that moves the base moves every subnet, every fixed address and every proxy
address together, and the blocked ranges of flow-egress follow.

A base that is no private /16 is refused here, by the installer's pattern
(the manifest asks for it with :data:`PATTERN`) and by flow-egress, which
does not start without a valid one. Docker refuses a range that overlaps a
network of the host when the add-on starts.
"""

from __future__ import annotations

import copy
import ipaddress
import re
from collections.abc import Mapping
from typing import Any

VARIABLE = "PAPAIA_FLOW_SUBNET_BASE"
DEFAULT = "10.231"
PLACEHOLDER = "{subnet_base}"
CONFIG_KEY = "subnet_base_env"
# The private /16 ranges by their first two octets, without leading zeros:
# 10.0 to 10.255, 172.16 to 172.31, 192.168.
_OCTET = r"(?:25[0-5]|2[0-4][0-9]|1[0-9]{2}|[1-9]?[0-9])"
PATTERN = rf"^(?:10\.{_OCTET}|172\.(?:1[6-9]|2[0-9]|3[01])|192\.168)$"
_BASE = re.compile(PATTERN)
_NAME = re.compile(r"[A-Z][A-Z0-9_]{0,63}")
# A compose reference: ${VAR}, ${VAR:-default} or ${VAR-default}.
_REFERENCE = re.compile(r"\$\{" + VARIABLE + r"(?:(?P<op>:?-)(?P<default>[^}]*))?\}")


class SubnetBaseError(ValueError):
    """A base, or a configuration of it, that is refused."""


def parse(text: str, name: str = VARIABLE) -> ipaddress.IPv4Network:
    """The /16 a base names; :class:`SubnetBaseError` unless it is private."""
    if not _BASE.fullmatch(text):
        raise SubnetBaseError(
            f"{name}={text!r}: the first two octets of a private /16 "
            "(10.0 to 10.255, 172.16 to 172.31, 192.168), e.g. 10.231"
        )
    return ipaddress.IPv4Network(f"{text}.0.0/16")


def interpolate(text: str, env: Mapping[str, str]) -> str:
    """``text`` with every reference to :data:`VARIABLE` resolved as compose
    resolves it (``:-`` also for an empty value); the base is checked."""

    def value(match: re.Match[str]) -> str:
        given = env.get(VARIABLE)
        op, default = match.group("op"), match.group("default")
        if given is None or (given == "" and op == ":-"):
            if op is None:
                raise SubnetBaseError(f"{VARIABLE} is not set and has no default")
            given = default
        parse(given)
        return given

    return _REFERENCE.sub(value, text)


def _substitute(value: Any, base: str) -> Any:
    if isinstance(value, str):
        return value.replace(PLACEHOLDER, base)
    if isinstance(value, list):
        return [_substitute(v, base) for v in value]
    if isinstance(value, dict):
        return {k: _substitute(v, base) for k, v in value.items()}
    return value


def _mentions(value: Any) -> bool:
    if isinstance(value, str):
        return PLACEHOLDER in value
    if isinstance(value, list):
        return any(_mentions(v) for v in value)
    if isinstance(value, dict):
        return any(_mentions(v) for v in value.values())
    return False


def resolve(config: dict[str, Any], env: Mapping[str, str]) -> dict[str, Any]:
    """The egress configuration with :data:`PLACEHOLDER` replaced by the base
    in the variable ``config[subnet_base_env]`` names. A configuration
    without that key is used as written and must not use the placeholder;
    with it, a missing or invalid base is refused (fail closed)."""
    if CONFIG_KEY not in config:
        if _mentions(config):
            raise SubnetBaseError(f"{PLACEHOLDER} is used, but {CONFIG_KEY} names no variable")
        return config
    variable = config[CONFIG_KEY]
    if not isinstance(variable, str) or not _NAME.fullmatch(variable):
        raise SubnetBaseError(f"{CONFIG_KEY}: {variable!r} is no variable name")
    base = env.get(variable, "")
    if not base:
        raise SubnetBaseError(f"{variable} is not set: no address to listen on")
    parse(base, variable)
    rest = {k: v for k, v in copy.deepcopy(config).items() if k != CONFIG_KEY}
    resolved: dict[str, Any] = _substitute(rest, base)
    return resolved
