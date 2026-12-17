"""The request and the answer of a round of ``llm.tools@1`` at the model
gateway (ADR 0192), in the common chat-completions form.

Only a round of ``llm.tools@1`` sends tools: ``llm@1`` never does
(ADR 0159 decision 3), and the gateway client asks for this module only
when the worker runs a round. The model is told the name, the description
and the schema of the arguments of each tool, never its type or its fixed
fields. What earlier calls returned goes back as data of a tool message.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from papaia_flow_services.language_model import messages

# Characters of one tool result sent back to the model.
RESULT_MAX_CHARS = 20_000


def specs(config: Mapping[str, Any]) -> list[dict[str, Any]]:
    tools = config.get("tools")
    return [
        {
            "type": "function",
            "function": {
                "name": str(t.get("name", "")),
                "description": str(t.get("description", "")),
                "parameters": t.get("input_schema") or {"type": "object"},
            },
        }
        for t in (tools if isinstance(tools, list) else [])
        if isinstance(t, Mapping)
    ]


def _result_text(call: Mapping[str, Any]) -> str:
    for key in ("result", "error", "refused"):
        if key in call:
            text = json.dumps({key: call[key]}, ensure_ascii=False, sort_keys=True, default=str)
            return text[:RESULT_MAX_CHARS]
    return "{}"


def round_messages(config: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The messages of a round: the task, then every earlier round as the
    calls the model asked for and what each one returned."""
    out: list[dict[str, Any]] = list(messages(config))
    transcript = config.get("transcript")
    for turn in transcript if isinstance(transcript, list) else []:
        calls = [c for c in turn.get("calls", []) if isinstance(c, Mapping)]
        out.append(
            {
                "role": "assistant",
                "content": turn.get("text"),
                "tool_calls": [
                    {
                        "id": str(c.get("id")),
                        "type": "function",
                        "function": {
                            "name": str(c.get("name")),
                            "arguments": json.dumps(c.get("arguments"), ensure_ascii=False),
                        },
                    }
                    for c in calls
                ],
            }
        )
        out.extend(
            {"role": "tool", "tool_call_id": str(c.get("id")), "content": _result_text(c)}
            for c in calls
        )
    return out


def _parsed(arguments: Any) -> Any:
    if isinstance(arguments, str):
        try:
            return json.loads(arguments)
        except ValueError:
            return arguments
    return arguments


def calls(message: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The calls of tools in an answer; arguments that are no JSON stay
    text, and the walk refuses them."""
    raw = message.get("tool_calls")
    out = []
    for item in raw if isinstance(raw, list) else []:
        function = item.get("function") if isinstance(item, Mapping) else None
        if not isinstance(function, Mapping):
            continue
        arguments: Any = _parsed(function.get("arguments"))
        out.append({"id": item.get("id"), "name": function.get("name"), "arguments": arguments})
    return out
