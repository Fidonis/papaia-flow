"""MCP servers and tools as providers and capabilities (AR-58, ADR 0075).

A workflow names an MCP server and a tool as people write them
(``KnowledgeMap``, ``find_knowledge_source``). The registry knows the server
as a provider whose name follows the manifest rule ``^[a-z][a-z0-9_]{0,63}$``
(contract v1alpha), and each tool as an action of it. :func:`provider_name`
maps one onto the other the same way everywhere: in the release, in the plan,
at the claim, in the worker and in the bridge that generates the manifest
from the tool list.

:func:`permitted` is the check of ADR 0072 (C7): a step with ``allow`` may
reach only the resolved ``<server>/<tool>`` listed there. It runs at the
claim in flow-control and again in the worker before any call.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

_INVALID = re.compile(r"[^a-z0-9_]")
NAME_MAX = 64


def provider_name(text: str) -> str:
    """Lowercase; every other character than ``a-z0-9_`` becomes ``_``; a
    leading character other than a letter gets the prefix ``t_``."""
    name = _INVALID.sub("_", text.lower())
    if not name or not name[0].isalpha() or not name[0].isascii():
        name = "t_" + name
    return name[:NAME_MAX]


def capability_type(server: str, tool: str) -> str:
    """``provider/action@1`` of a tool of an MCP server."""
    return f"{provider_name(server)}/{provider_name(tool)}@1"


def permitted(server: object, tool: object, allow: Sequence[object] | None) -> bool:
    """True when the resolved target may be called. Without ``allow`` the
    target is the literal one the release pinned."""
    if not (isinstance(server, str) and server and isinstance(tool, str) and tool):
        return False
    if allow is None:
        return True
    wanted = capability_type(server, tool)
    for entry in allow:
        if isinstance(entry, str) and "/" in entry:
            s, t = entry.split("/", 1)
            if capability_type(s, t) == wanted:
                return True
    return False


def _is_mcp(step_type: str) -> bool:
    return step_type.split("@", 1)[0] == "mcp"


def effective_type(step_type: str, config: Mapping[str, Any]) -> str:
    """The capability a step calls: for ``mcp@1`` the tool of the server under
    its provider name, which the release pinned; else the type itself."""
    if _is_mcp(step_type):
        return capability_type(str(config.get("server")), str(config.get("tool")))
    return step_type


def mcp_refused(step_type: str, config: Mapping[str, Any]) -> bool:
    """ADR 0072 (C7): the resolved target of an ``mcp@1`` step with ``allow``
    must be listed there; else the step halts and nothing is sent."""
    if not _is_mcp(step_type):
        return False
    allow = config.get("allow")
    return not permitted(
        config.get("server"), config.get("tool"), allow if isinstance(allow, list) else None
    )
