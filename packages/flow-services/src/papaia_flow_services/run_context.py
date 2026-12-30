"""The context of the run in the call of a provider that declares it (ADR 0230).

A provider whose approved manifest says ``spec.run_context: true`` gets, with
every action call, the block ``run_context`` of the contract: workflow, digest
of its version, identity, run and first run of its chain (``origin_run``,
ADR 0116), the event that started the chain, and whether the call belongs to a
test run (ADR 0180).

Every value comes from the records of flow-control; the definition and the
input of the step are not read. The event is found through the sequence the
engine keeps with the run (``trigger_event``) or the start key of a replay,
never through the run input, which a person may have written.

The subject of a person is personal data: it goes into the block only, never
into a log line, an error, a metric, a span or the hash of the access log. A
context that is not settled raises :class:`UnsettledError` and the step gets no
call.
"""

from __future__ import annotations

from typing import Any, Protocol

from papaia_flow_contract.admin import replayed_event
from papaia_flow_engine.interface import RunNotFoundError, RunView
from papaia_flow_services.exchange import StepAuth

# The run names nobody, or someone other than the step acts as.
IDENTITY = "identity"
# The record of the first run or of its event is gone.
UNSETTLED = "run_context"


class UnsettledError(Exception):
    """No block can be stated; ``reason`` is the class of the refusal."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class Runs(Protocol):
    async def run(self, run_id: int) -> RunView: ...


class Events(Protocol):
    async def starting_event(
        self, run_id: int, seq: int | None
    ) -> dict[str, str | None] | None: ...


def _block(workflow: str, version: str, identity: tuple[str, str], *, test: bool) -> dict[str, Any]:
    kind, subject = identity
    return {
        "workflow": workflow,
        "version": version,
        "identity": {"kind": kind, "subject": subject},
        "test": test,
    }


async def of_run(
    view: RunView, run_as: dict[str, Any], runs: Runs, events: Events
) -> dict[str, Any]:
    """The block of a call of the run ``view`` whose step acts as ``run_as``."""
    record = view.identity or {}
    kind, subject = str(record.get("identity_kind") or ""), str(record.get("subject") or "")
    if not kind or not subject or not StepAuth.acts_as(run_as, (kind, subject)):
        # As for the token of a step: the run record decides, and a step that
        # would act as someone else is not described as the run (FL-14, D-06).
        raise UnsettledError(IDENTITY)
    first = view
    if view.origin_run is not None and view.origin_run != view.run_id:
        try:
            first = await runs.run(view.origin_run)
        except RunNotFoundError as exc:
            raise UnsettledError(UNSETTLED) from exc
    seq = first.trigger_event or replayed_event(first.start_key)
    event = await events.starting_event(first.run_id, seq)
    if (event is None and seq is not None) or (event is not None and not all(event.values())):
        # Gone, or accepted before its origin was kept: an id alone does
        # not name an event, its sender chooses it.
        raise UnsettledError(UNSETTLED)
    block = _block(view.workflow, view.deployment_digest, (kind, subject), test=False)
    block |= {"run": view.run_id, "first_run": first.run_id}
    if event is not None:
        block["event"] = event
    return block


def of_trial(workflow: str, digest: str, identity: tuple[str, str]) -> dict[str, Any]:
    """The block of a reading step of a test run, which has no run record:
    ``identity`` was checked against the custody of the test run's token and
    the rights of use of the caller when the read was queued (ADR 0180)."""
    return _block(workflow, digest, identity, test=True)
