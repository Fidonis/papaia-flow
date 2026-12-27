"""An event starts a run only under a named identity (FL-14; FLO-28-A3).

An event of a workflow without a service account starts no run; the
consumer records the refusal in the provider audit, so it is counted and
logged. A document owner in the event never becomes the identity
(FLO-28-A6). No database: the consumer's decision per event."""

from __future__ import annotations

import asyncio
from typing import Any

from papaia_flow_contract.consumer import Consumer
from papaia_flow_engine.interface import RunStart
from papaia_flow_engine.run_identity import (
    EVENT_NO_SA,
    OWNER_DELEGATION_MISSING,
    RunIdentity,
    for_run,
)

DIGEST = "sha256:" + "b" * 64
OWNER = "5f0c1e2a-1111-4222-8333-944455556666"


class Starter:
    def __init__(self) -> None:
        self.started: list[RunStart] = []

    async def start(self, start: RunStart) -> int:
        self.started.append(start)
        return len(self.started)

    async def deliver_signal(self, *_: Any, **__: Any) -> list[int]:
        return []


def _row() -> dict[str, Any]:
    return {
        "seq": 7,
        "envelope": {"id": "e-7", "source": "urn:x", "data": {"owner": OWNER}},
        "subscription": "intake.added",
        "workflow": "intake",
        "folder": "office",
        "deployment_digest": DIGEST,
        "overlap": "allow",
        "active": True,
    }


def test_an_event_of_a_workflow_without_service_account_starts_no_run() -> None:
    async def identify(subscription: str, digest: str) -> RunIdentity:
        assert (subscription, digest) == ("intake.added", DIGEST)
        return for_run("event", "service", service_account=None)

    starter = Starter()
    consumer = Consumer(pool=None, starter=starter, identify=identify)
    action, run_id, detail = asyncio.run(consumer._handle(_row()))  # noqa: SLF001
    assert (action, run_id, detail) == ("refused_identity", None, {"code": EVENT_NO_SA})
    assert starter.started == []


def test_an_event_run_acts_as_the_account_never_as_the_owner_in_the_event() -> None:
    async def identify(_: str, __: str) -> RunIdentity:
        return for_run("event", "service", service_account="svc-flow-events")

    starter = Starter()
    consumer = Consumer(pool=None, starter=starter, identify=identify)
    action, run_id, _ = asyncio.run(consumer._handle(_row()))  # noqa: SLF001
    assert run_id == 1
    assert action == "skipped_overlap"  # audited only when no run starts
    (start,) = starter.started
    assert start.identity is not None
    assert (start.identity.identity_kind, start.identity.subject) == ("service", "svc-flow-events")
    assert OWNER not in (start.identity.subject, start.identity.initiator_sub, start.started_by)


def test_without_an_identity_source_an_event_starts_no_run() -> None:
    starter = Starter()
    consumer = Consumer(pool=None, starter=starter)
    action, run_id, detail = asyncio.run(consumer._handle(_row()))  # noqa: SLF001
    assert (action, run_id) == ("refused_identity", None)
    assert detail == {"code": EVENT_NO_SA}
    assert starter.started == []


# A workflow in mode 'owner' (ADR 0214): the person who submitted its active
# release, never a person named in the event.
RELEASER = "0a1b2c3d-2222-4333-8444-955566667777"


def _owner_identity() -> RunIdentity:
    return for_run("event", "owner", owner=RELEASER)


def test_an_event_run_of_a_workflow_in_mode_owner_acts_as_the_owner_while_delegated() -> None:
    asked: list[tuple[str, str]] = []

    async def identify(_: str, __: str) -> RunIdentity:
        return _owner_identity()

    async def ready(person: str, workflow: str) -> bool:
        asked.append((person, workflow))
        return True

    starter = Starter()
    consumer = Consumer(pool=None, starter=starter, identify=identify, owner_ready=ready)
    _, run_id, _ = asyncio.run(consumer._handle(_row()))  # noqa: SLF001
    assert run_id == 1
    assert asked == [(RELEASER, "intake")]
    (start,) = starter.started
    assert start.run_mode == "owner"
    assert start.started_by == RELEASER
    assert start.identity is not None
    assert (start.identity.identity_kind, start.identity.subject) == ("person", RELEASER)
    assert OWNER not in (start.identity.subject, start.started_by)


def test_without_the_owners_delegation_an_event_starts_no_run() -> None:
    async def identify(_: str, __: str) -> RunIdentity:
        return _owner_identity()

    async def ready(_: str, __: str) -> bool:
        return False

    for check in (ready, None):
        starter = Starter()
        consumer = Consumer(pool=None, starter=starter, identify=identify, owner_ready=check)
        action, run_id, detail = asyncio.run(consumer._handle(_row()))  # noqa: SLF001
        assert (action, run_id) == ("refused_identity", None)
        assert detail == {"code": OWNER_DELEGATION_MISSING}
        assert starter.started == []
