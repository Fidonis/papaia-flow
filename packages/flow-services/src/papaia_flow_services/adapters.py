"""Adapters selected by kind (ADR 0109).

A port of the core has a setting that names the kind of its adapter:

========================  ==========================  ===========
port                      setting                     default
========================  ==========================  ===========
``step_tokens``           ``FLOW_STEP_TOKENS``        ``keycloak``
``directory_reader``      ``FLOW_DIRECTORY_READER``   ``keycloak``
``secret_store``          ``FLOW_SECRET_STORE``       ``builtin``
========================  ==========================  ===========

A kind is a built-in adapter of the core or an entry point named
``<port>.<kind>`` in the group :data:`GROUP` of an installed package. An
unknown kind, two entry points of one kind, an entry point that does not
load or one that would replace a built-in adapter refuse the start (fail
closed). The core selects by kind only and never asks which package or
edition provides it.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from importlib.metadata import entry_points
from typing import Any

GROUP = "papaia_flow.adapters"
SETTINGS = {
    "step_tokens": "FLOW_STEP_TOKENS",
    "directory_reader": "FLOW_DIRECTORY_READER",
    "secret_store": "FLOW_SECRET_STORE",
}
DEFAULTS = {"step_tokens": "keycloak", "directory_reader": "keycloak", "secret_store": "builtin"}
_KIND = re.compile(r"[a-z][a-z0-9_-]{0,63}")

__all__ = ["DEFAULTS", "GROUP", "SETTINGS", "AdapterError", "entry_points", "kind_of", "load"]


class AdapterError(ValueError):
    """The adapter of a port cannot be selected; the process does not start."""


def kind_of(env: Mapping[str, str], port: str) -> str:
    setting = SETTINGS[port]
    kind = env.get(setting, "").strip() or DEFAULTS[port]
    if not _KIND.fullmatch(kind):
        raise AdapterError(f"{setting}: a kind of lower-case letters, digits, - and _")
    return kind


def load[F: Callable[..., Any]](port: str, kind: str, builtins: Mapping[str, F]) -> F:
    """The factory of ``kind`` for ``port``: built in, else from exactly one
    entry point ``<port>.<kind>``."""
    found = list(entry_points(group=GROUP, name=f"{port}.{kind}"))
    if kind in builtins:
        if found:
            raise AdapterError(f"an entry point would replace the built-in {port} {kind!r}")
        return builtins[kind]
    if not found:
        raise AdapterError(f"no adapter {kind!r} for {port} (setting {SETTINGS[port]})")
    if len(found) > 1:
        raise AdapterError(f"more than one adapter {kind!r} for {port}")
    try:
        factory = found[0].load()
    except Exception as exc:  # noqa: BLE001 - any failure of a foreign package refuses the start
        raise AdapterError(f"adapter {kind!r} for {port} cannot be loaded") from exc
    if not callable(factory):
        raise AdapterError(f"adapter {kind!r} for {port} is not a factory")
    return factory  # type: ignore[no-any-return]
