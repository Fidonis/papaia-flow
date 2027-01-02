"""Retry of runs, single and in bulk (AR-30, ADR 0116).

Shared by ``flow-api`` (which authorises per run) and ``flow-control`` (which
writes): the checks of a retry, the refusals of a retry from the failed step
as catalogue errors, and the bulk operation on runs.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from papaia_flow_engine.interface import (
    InvalidTransitionError,
    ResumeRefusedError,
    RunNotFoundError,
    RunStart,
)
from papaia_flow_engine.run_identity import MISSING, RunIdentity, RunIdentityError, for_run
from papaia_flow_services import governance
from papaia_flow_services.batches import is_chunk_run
from papaia_flow_services.problems import ApiError

if TYPE_CHECKING:
    from papaia_flow_services.commands import LocalControl

RETRYABLE_STATES = ("failed", "cancelled", "timed_out")
FROM_START = "start"
FROM_FAILED_STEP = "failed_step"
BULK_ACTIONS = ("cancel", "retry", "retry_from_failed_step")
BULK_MAX = 500
# Filters of a bulk operation; ``key`` can name a person and stays out of the chain.
BULK_FILTERS = ("state", "workflow", "folder", "error_class", "digest", "since", "until", "key")

_REFUSALS = {
    "erased": "FLOW-RUN-ERASED",
    "restricted": "FLOW-RUN-RESTRICTED",
    "state": "FLOW-API-CONFLICT",
    "live_run": "FLOW-API-CONFLICT",
    "nothing_to_run": "FLOW-RUN-RESUME-NOTHING",
    "no_identity": "FLOW-RUN-IDENTITY-MISSING",
}


# Query parameters of the run search besides workflow, state, before, limit.
SEARCH = ("key", "error_class", "digest", "folder", "since", "until", "stuck", "retry_of")
_BOOL = {"true": True, "false": False}


def _time(value: Any, name: str) -> dt.datetime:
    try:
        parsed = dt.datetime.fromisoformat(str(value))
    except ValueError as exc:
        raise ApiError("FLOW-API-INVALID-REQUEST", f"{name} must be ISO 8601") from exc
    if parsed.tzinfo is None:
        raise ApiError("FLOW-API-INVALID-REQUEST", f"{name} needs a time zone")
    return parsed


def search(query: Mapping[str, Any]) -> dict[str, Any]:
    """The filters of the run search (ADR 0116) from query parameters or
    from the filter of a bulk operation."""
    out: dict[str, Any] = {}
    for name in ("key", "error_class", "digest", "folder"):
        value = query.get(name)
        if value is not None and not isinstance(value, str):
            raise ApiError("FLOW-API-INVALID-REQUEST", f"{name} must be a string")
        if value:
            out[name] = value
    for name in ("since", "until"):
        if query.get(name) is not None:
            out[name] = _time(query[name], name)
    if query.get("stuck") is not None:
        flag = _BOOL.get(str(query["stuck"]).lower())
        if flag is None:
            raise ApiError("FLOW-API-INVALID-REQUEST", "stuck is true or false")
        out["stuck"] = flag
    if query.get("retry_of") is not None:
        try:
            out["retry_of"] = int(query["retry_of"])
        except (TypeError, ValueError) as exc:
            raise ApiError("FLOW-API-INVALID-REQUEST", "retry_of must be an integer") from exc
    return out


@dataclass(frozen=True)
class BulkRequest:
    action: str
    max: int
    reason: str
    dry_run: bool
    filters: tuple[str, ...]
    search: dict[str, Any]


def bulk_request(body: Mapping[str, Any]) -> BulkRequest:
    """The checked body of ``POST /runs/bulk``: an action, a filter that
    names at least one criterion, the required ceiling and a reason."""
    action = body.get("action")
    if action not in BULK_ACTIONS:
        raise ApiError("FLOW-API-INVALID-REQUEST", f"action is one of {', '.join(BULK_ACTIONS)}")
    limit = body.get("max")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= BULK_MAX:
        raise ApiError("FLOW-API-INVALID-REQUEST", f"max is required: 1 to {BULK_MAX}")
    reason = body.get("reason")
    if not isinstance(reason, str) or not reason.strip():
        raise ApiError("FLOW-API-INVALID-REQUEST", "reason must be a string")
    filters = body.get("filter")
    if not isinstance(filters, dict) or not filters or set(filters) - set(BULK_FILTERS):
        raise ApiError(
            "FLOW-API-INVALID-REQUEST", f"filter names at least one of {', '.join(BULK_FILTERS)}"
        )
    found = search(filters)
    for name in ("state", "workflow"):
        value = filters.get(name)
        if value is not None and (not isinstance(value, str) or not value):
            raise ApiError("FLOW-API-INVALID-REQUEST", f"{name} must be a string")
        if value:
            found[name] = value
    return BulkRequest(
        action=str(action),
        max=limit,
        reason=reason,
        dry_run=body.get("dry_run") is True,
        filters=tuple(sorted(filters)),
        search=found,
    )


def refusal(exc: ResumeRefusedError) -> ApiError:
    """The catalogue error of a refused retry from the failed step."""
    code = _REFUSALS.get(exc.reason, "FLOW-RUN-RESUME-UNSOUND")
    detail = exc.reason if not exc.detail else f"{exc.reason}: {exc.detail}"
    return ApiError(code, detail, reason=exc.reason)


def check_retry(view: Any) -> None:
    """What every retry of a run needs, from the start or the failed step."""
    # DS-02: no retry once the payload is erased; Art. 18: none while restricted.
    if view.erased_at is not None:
        raise ApiError("FLOW-RUN-ERASED")
    if view.restricted:
        raise ApiError("FLOW-RUN-RESTRICTED")
    if is_chunk_run(view.input):
        # A chunk belongs to its batch: a second run of it would process
        # its rows twice (FA-33, ADR 0078).
        raise ApiError("FLOW-BATCH-CHUNK-RETRY")
    if not view.finished or view.state not in RETRYABLE_STATES:
        raise ApiError("FLOW-API-CONFLICT", f"run is {view.state}")


def retry_identity(view: Any, started_by: str, azp: str = "") -> RunIdentity:
    """The identity of a new run of ``view`` started by ``started_by`` (FL-14):
    a person run acts as that person, a service run keeps its account and
    names the person as initiator. A run without an identity gets none
    guessed; the retry is refused."""
    record = view.identity if isinstance(view.identity, dict) else None
    if record is None:
        raise ApiError(MISSING, "the run names no identity")
    try:
        return for_run(
            "manual",
            view.run_mode,
            service_account=record.get("subject"),
            person=started_by,
            initiator_azp=azp,
            initiator_sub=started_by,
        )
    except RunIdentityError as exc:
        raise ApiError(exc.code, exc.reason) from exc


def retry_start(view: Any, started_by: str, azp: str = "") -> RunStart:
    """The start of a new run with the input and deployment of ``view``."""
    return RunStart(
        identity=retry_identity(view, started_by, azp),
        workflow=view.workflow,
        folder=view.folder,
        deployment_digest=view.deployment_digest,
        input=view.input,
        started_by=started_by,
        run_mode=view.run_mode,
        data_of=view.run_id,
    )


async def bulk(control: LocalControl, args: dict[str, Any]) -> dict[str, Any]:
    """One bulk operation: the runs flow-api found and authorised, each
    handled as its single call would be. A run that cannot be handled is
    skipped with the code of its refusal. One governance entry carries the
    counts; every cancel is in the operator audit with actor and reason."""
    action = str(args["action"])
    if action not in BULK_ACTIONS:
        raise ApiError("FLOW-API-INVALID-REQUEST", f"unknown action {action}")
    actor, reason = str(args["actor"]), str(args.get("reason") or "")
    started_by = str(args.get("started_by") or "")
    command = str(args.get("command") or "")[:16]
    done: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = [dict(s) for s in args.get("skipped") or []]
    for run_id in [int(r) for r in args["runs"]][:BULK_MAX]:
        try:
            done.append(
                await _one(
                    control,
                    action,
                    run_id,
                    actor=actor,
                    reason=reason,
                    started_by=started_by,
                    command=command,
                )
            )
        except ApiError as exc:
            entry = {"run_id": run_id, "reason": exc.code, "detail": exc.detail}
            if "retry_after" in exc.extra:
                # A quota of run starts refused it (ADR 0117): when to try again.
                entry["retry_after"] = exc.extra["retry_after"]
            skipped.append(entry)
        except ResumeRefusedError as exc:
            error = refusal(exc)
            skipped.append({"run_id": run_id, "reason": error.code, "detail": error.detail})
        except InvalidTransitionError as exc:
            skipped.append({"run_id": run_id, "reason": "FLOW-API-CONFLICT", "detail": str(exc)})
        except RunNotFoundError:
            skipped.append({"run_id": run_id, "reason": "FLOW-API-NOT-FOUND", "detail": ""})
    await governance.append(
        control.pool,
        "run.bulk",
        object_kind="runs",
        object_id=action,
        actor=actor,
        detail={
            "count": len(done),
            "skipped": len(skipped),
            "matched": int(args.get("matched") or 0),
            "filters": sorted(str(k) for k in args.get("filters") or []),
        },
    )
    return {"action": action, "count": len(done), "done": done, "skipped": skipped}


async def _one(  # noqa: PLR0913 - the parts of one single call
    control: LocalControl,
    action: str,
    run_id: int,
    *,
    actor: str,
    reason: str,
    started_by: str,
    command: str,
) -> dict[str, Any]:
    if action == "cancel":
        await control.layer.cancel(run_id, actor=actor, reason=reason)
        return {"run_id": run_id, "state": (await control.layer.run(run_id)).state}
    view = await control.layer.run(run_id)
    check_retry(view)
    if view.run_mode == "caller":
        # A caller run needs the session of its person; retry it on its own.
        raise ApiError("FLOW-RUN-BULK-CALLER")
    if action == "retry":
        # The key makes a repeated command find the run it started before.
        start = dataclasses.replace(
            retry_start(view, started_by), start_key=f"retry:{command}:{run_id}"
        )
        new = await control.start_run(start)
    else:
        new = await (await control.resume_run(view, started_by))()
    return {"run_id": run_id, "new_run": new}
