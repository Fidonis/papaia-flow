"""Signing secrets of add-on events that the platform core provisions (ADR 0184).

Core 1.13.0 (contract generation 23) keeps one secret per event entry of a
provider and receiver and renders every secret of Flow into one variable of
the bundle, ``FLOW_EVENT_SECRETS``: per link ``<link>:<secret>``, while a
rotation window is open ``<link>:<secret>:<previous>:<not after>`` (the end of
the window in Unix seconds), the links separated by ``;``. The link is the
entry slug, the name the receiver is posted to (``/links/<link>/events``).

A secret provisioned for a link replaces the one ``flow link secret`` stores;
the old secret of a rotation is accepted until the window ends.
"""

from __future__ import annotations

import base64
import binascii
from dataclasses import dataclass

from papaia_flow_contract import link

VARIABLE = "FLOW_EVENT_SECRETS"
SECRET_BYTES = 32
ITEMS_MAX = 256


@dataclass(frozen=True)
class Provisioned:
    """The secret of one link and, during a rotation, the one before it."""

    current: bytes
    previous: bytes | None = None
    not_after: int = 0

    def secrets(self, now: float) -> tuple[bytes, ...]:
        """The secrets a signature is checked against at ``now`` (Unix seconds)."""
        if self.previous is not None and now < self.not_after:
            return (self.current, self.previous)
        return (self.current,)


def _secret(value: str) -> bytes:
    raw = base64.b64decode(value, validate=True)
    if len(raw) != SECRET_BYTES:
        raise ValueError("not 32 bytes")
    return raw


def parse(value: str) -> tuple[dict[str, Provisioned], list[str]]:
    """The provisioned secrets by link, and one problem per item that was left
    out (named by its position and link, never by its value)."""
    found: dict[str, Provisioned] = {}
    problems: list[str] = []
    items = [item.strip() for item in value.split(";") if item.strip()]
    if len(items) > ITEMS_MAX:
        return {}, [f"{VARIABLE}: more than {ITEMS_MAX} links"]
    for position, item in enumerate(items, start=1):
        parts = item.split(":")
        name = parts[0]
        where = f"{VARIABLE} item {position}"
        if not link.ADDON_NAME.fullmatch(name):
            problems.append(f"{where}: no link name")
            continue
        if name in found:
            problems.append(f"{where}: link {name} named twice")
            continue
        try:
            if len(parts) == 2:  # noqa: PLR2004 - link and secret
                found[name] = Provisioned(_secret(parts[1]))
            elif len(parts) == 4:  # noqa: PLR2004 - and the previous one with its end
                if not parts[3].isdigit():
                    raise ValueError("no end of the window")
                found[name] = Provisioned(_secret(parts[1]), _secret(parts[2]), int(parts[3]))
            else:
                raise ValueError("wrong number of fields")
        except (binascii.Error, ValueError):
            problems.append(f"{where}: link {name} has no valid secret")
    return found, problems
