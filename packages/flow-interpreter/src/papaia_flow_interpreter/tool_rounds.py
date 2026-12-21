"""The choice of a model among its fixed tools (ADR 0192).

A round of ``llm.tools@1`` answers with text or with calls of tools. Before
anything is planned, each call is checked here against the list the
definition fixed: the tool must be on it, its arguments must be an object
of bounded size that names none of the fixed fields and fits the declared
input schema. A call that does not hold is never made; the model reads why
in the next round. The arguments are data: they are never evaluated as
expressions.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from papaia_flow_definition import closed_schema

# Calls of one round; further ones are refused.
CALLS_PER_ROUND_MAX = 5
ARGUMENTS_MAX_BYTES = 64 * 1024
# Effects that need the approval of a person before the call.
WRITING = frozenset({"write", "send", "delete"})


@dataclass(frozen=True)
class ToolCall:
    ident: str
    name: str
    arguments: Any


def calls_of(answer: Any) -> list[ToolCall]:
    """The calls a model round asked for, in its order."""
    raw = answer.get("tool_calls") if isinstance(answer, Mapping) else None
    if not isinstance(raw, list):
        return []
    out = []
    for index, item in enumerate(raw):
        if not isinstance(item, Mapping):
            out.append(ToolCall(f"call-{index}", "", None))
            continue
        out.append(
            ToolCall(
                str(item.get("id") or f"call-{index}")[:64],
                str(item.get("name") or "")[:64],
                item.get("arguments"),
            )
        )
    return out


def tokens_of(answer: Mapping[str, Any]) -> int:
    """Tokens a round used as the gateway counted them; prompt and answer
    when no total is given, 0 when the gateway counted nothing."""
    usage = answer.get("usage")
    if not isinstance(usage, Mapping):
        return 0
    total = usage.get("total_tokens")
    if isinstance(total, int) and total >= 0:
        return total
    parts = (usage.get("prompt_tokens"), usage.get("completion_tokens"))
    return sum(p for p in parts if isinstance(p, int) and p >= 0)


def writes(tool: Mapping[str, Any]) -> bool:
    """A tool without a declared effect counts as writing."""
    return tool.get("effect", "write") in WRITING


def _refusal(tool: Mapping[str, Any], arguments: Any) -> str:
    """Why the arguments of a call of ``tool`` are refused; empty: they hold."""
    if not isinstance(arguments, dict):
        return "the arguments are not an object"
    if len(json.dumps(arguments, default=str).encode()) > ARGUMENTS_MAX_BYTES:
        return "the arguments are too large"
    fixed = sorted(set(arguments) & set(tool.get("with") or {}))
    if fixed:
        # Connection, server, identity and the like stay as the definition set them.
        return f"fixed fields cannot be given: {', '.join(fixed)}"
    schema = tool.get("input_schema")
    errors = closed_schema.errors(schema, arguments) if isinstance(schema, dict) else []
    return f"the arguments do not fit: {errors[0].message[:200]}" if errors else ""


def check(
    tools: Sequence[Mapping[str, Any]], call: ToolCall, index: int
) -> tuple[Mapping[str, Any] | None, str]:
    """The tool of ``call`` from the fixed list, or why it is refused."""
    if index >= CALLS_PER_ROUND_MAX:
        return None, f"at most {CALLS_PER_ROUND_MAX} calls in one round"
    tool = next((t for t in tools if t.get("name") == call.name), None)
    if tool is None:
        return None, "no such tool"
    refusal = _refusal(tool, call.arguments)
    return (None, refusal) if refusal else (tool, "")


def offered(tools: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """What the model is told of each tool: name, description and the
    schema of its arguments; never its type or its fixed fields."""
    return [
        {
            "name": t["name"],
            "description": t.get("description", ""),
            "input_schema": t.get("input_schema") or {"type": "object"},
        }
        for t in tools
    ]
