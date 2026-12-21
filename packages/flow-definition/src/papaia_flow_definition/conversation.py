"""Start from a conversation with the assistant and the reply into it (FL-26, ADR 0150).

A definition opts in with ``spec.conversation``; without the block a workflow
cannot be started from a conversation (the default is off)::

    conversation:
      startable: true                       # offered to the assistant
      reply:                                # optional: the closing message
        subject: Bestellung angelegt
        text: "Bestellung ${steps.file.output.number} ist angelegt."

The block is part of the released definition: who may start the workflow
there is decided by the release and the rights of the folder, never by the
assistant. ``reply`` is a text template over the outputs of steps; the run
started from a conversation sends it once, to the person who started it,
when it ends successfully. Nothing in a conversation decides an approval
(KE-28): a notice about a task carries only the way to the task.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

# The value of ``channel`` in a start request and in the listing query.
CHANNEL = "conversation"
# The trigger of the run identity (D-06): the origin "assistant".
TRIGGER = "assistant"
# The source of the start event; only flow-api sets it. Trigger sources are
# ``urn:papaia:flow:<workflow>:<trigger>``, so no event names it by chance.
SOURCE = "urn:papaia:flow:assistant"
# The step the planner adds after the last step for the reply. A dot is no
# character of a step id, so no step of a definition can have this path.
REPLY_STEP = "conversation.reply"
# The channel name the reply step asks for; flow-control maps it to the
# notification channel of the assistant of the installation.
REPLY_CHANNEL = "@conversation"
# Where a conversation took place (ADR 0193): the chat of the platform or
# papaia-work. The reply goes back to the same place; "work" asks for its
# own channel, which flow-control maps like the one of the assistant.
ORIGINS = ("platform-chat", "work")
WORK_REPLY_CHANNEL = "@conversation-work"
SUBJECT_MAX = 200
TEXT_MAX = 4000


def block(data: Any) -> Mapping[str, Any]:
    """The ``conversation`` block of a definition; empty without one."""
    spec = data.get("spec") if isinstance(data, Mapping) else None
    value = spec.get("conversation") if isinstance(spec, Mapping) else None
    return value if isinstance(value, Mapping) else {}


def startable(data: Any) -> bool:
    """The workflow may be started from a conversation."""
    return block(data).get("startable") is True


def reply(data: Any) -> Mapping[str, Any] | None:
    """The declared reply of a workflow that is startable; None without one."""
    if not startable(data):
        return None
    value = block(data).get("reply")
    return value if isinstance(value, Mapping) and isinstance(value.get("text"), str) else None


def reply_step(data: Any, person: str, origin: str = "platform-chat") -> dict[str, Any] | None:
    """The notify step of the reply for the person who started the run, to
    the place the conversation took place (ADR 0193).

    It never fails the run: a reply that cannot be sent leaves the outcome
    of the run as it is (``on_error: continue``)."""
    declared = reply(data)
    if declared is None or not person:
        return None
    step: dict[str, Any] = {
        "id": REPLY_STEP,
        "type": "notify@1",
        "to": {"persons": [person]},
        "text": declared["text"],
        "channel": WORK_REPLY_CHANNEL if origin == "work" else REPLY_CHANNEL,
        "urgency": "info",
        "on_error": "continue",
    }
    if isinstance(declared.get("subject"), str):
        step["subject"] = declared["subject"]
    return step


def is_reply(step_id: str) -> bool:
    return step_id == REPLY_STEP
