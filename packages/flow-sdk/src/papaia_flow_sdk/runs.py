"""The run a call belongs to, for a provider that declares it (ADR 0230).

``Provider(..., run_context=True)`` declares in the manifest that the provider
needs the context of the run. Flow then adds it to every action call and an
action reads it with :func:`run_context`::

    @provider.action(effect="send", retry="idempotent")
    async def reply(data: Reply, call: Call) -> Sent:
        run = run_context(call)
        event = run.event
        if event is None or (event.origin, event.id) != ("provider:desk", stored.event_id):
            raise ActionFailure("forbidden", "not the event of this run")

Compare the origin with the id: the sender chooses the id of an event, and
another provider may deliver the same one.

The values come from Flow's records, never from the definition or the input.
``identity.subject`` is personal data when ``kind`` is ``person``: do not log
it and do not put it into an error message. The classes here leave it out of
their ``repr``.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class RunActor:
    """Whom the run acts as: ``person`` or ``service`` and its subject."""

    kind: str
    subject: str = field(repr=False)


@dataclass(frozen=True)
class StartEvent:
    """The event that started the run, or the first run of its chain.
    ``origin`` and ``id`` together name it; ``id`` alone does not, and
    different senders may share the ``provider`` name of a link."""

    origin: str
    provider: str
    type: str
    subscription: str
    id: str


@dataclass(frozen=True)
class RunContext:
    """``run`` and ``first_run`` are None in a test run (``test``);
    ``first_run`` differs from ``run`` in a run continued at its failed step."""

    workflow: str
    version: str
    identity: RunActor
    test: bool
    run: int | None = None
    first_run: int | None = None
    event: StartEvent | None = None


def run_context(call: Mapping[str, Any]) -> RunContext:
    """The context of the run of ``call``. The SDK has checked it before the
    action runs; a provider that does not declare it gets a ``LookupError``."""
    block = call.get("run_context")
    if not isinstance(block, dict):
        raise LookupError("the manifest does not declare run_context")
    event = block.get("event")
    return RunContext(
        workflow=block["workflow"],
        version=block["version"],
        identity=RunActor(block["identity"]["kind"], block["identity"]["subject"]),
        test=block["test"],
        run=block.get("run"),
        first_run=block.get("first_run"),
        event=None if event is None else StartEvent(**event),
    )
