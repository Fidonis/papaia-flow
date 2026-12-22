"""Events of workflows: the step ``emit@1`` and the trigger
``workflow/event@1`` (ADR 0119).

A workflow tells others that something happened. There is no broker and no
new queue: flow-control executes ``emit@1`` itself (like ``state.*`` and
``notify``) and hands one event per subscription to Flow's own event path,
the same ``deliver`` a provider uses. From there everything is what it is
for every event: deduplication on source and id, the filter ``when``, the
signal binding, the overlap rule, taint ``untrusted``.

* The built-in provider ``workflow`` has no process and no endpoint; its
  manifest declares the trigger ``event`` with ``config: {workflow, type}``.
* The source of an event is the emitting workflow
  (``urn:papaia:flow:workflow:<name>``). The id is derived from run, position
  and step, so a repeated attempt of the step is a duplicate; it ends with
  the id of the subscription, so each subscriber has its own key.
* The event has the data class of the workflow that emits it. A subscriber
  of a lower class is refused when its release is submitted, and an event is
  kept from a subscription whose workflow is of a lower class than the run.
* Who submits a subscriber must see the folder of the emitting workflow.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import asyncpg

from papaia_flow_access.matrix import Action
from papaia_flow_contract.ingress import (
    BackpressureError,
    ContractError,
    ForbiddenError,
    PgIngress,
    TooLargeError,
)
from papaia_flow_contract.registry import Binding, Registry
from papaia_flow_definition.errors import DefinitionError
from papaia_flow_definition.schema import DATA_CLASSES
from papaia_flow_definition.strict_yaml import load
from papaia_flow_engine.retry import Outcome
from papaia_flow_interpreter.executors import Call, Result
from papaia_flow_interpreter.planner import Workflow, base_type
from papaia_flow_services.problems import ApiError

log = logging.getLogger(__name__)

PROVIDER = "workflow"
TRIGGER = "event"
TRIGGER_TYPE = f"{PROVIDER}/{TRIGGER}@1"
SOURCE_PREFIX = "urn:papaia:flow:workflow:"
SUBSCRIBERS_MAX = 100

MANIFEST: dict[str, Any] = {
    "apiVersion": "provider.flow.papaia/v1alpha",
    "kind": "Provider",
    "metadata": {
        "name": PROVIDER,
        "vendor": "fidonis",
        "version": "0.1.0",
        "license": "MIT",
        "contract": "v1alpha",
    },
    "spec": {
        "endpoint": {"base_path": "/v1", "auth": ["mtls"]},
        "triggers": [
            {
                "name": TRIGGER,
                "version": 1,
                "title": {"en": "Event of a workflow", "de": "Ereignis eines Ablaufs"},
                "delivery": "push",
                "guarantee": "at_least_once",
                "replay": "none",
                "ordering": "none",
                "config_schema": {
                    "type": "object",
                    "required": ["workflow"],
                    "additionalProperties": False,
                    "properties": {
                        "workflow": {
                            "type": "string",
                            "minLength": 1,
                            "x-title": {"de": "Ablauf", "en": "Workflow"},
                            "x-description": {
                                "de": "Name des Ablaufs, der das Ereignis meldet.",
                                "en": "Name of the workflow that emits the event.",
                            },
                        },
                        "type": {
                            "type": "string",
                            "minLength": 1,
                            "x-title": {"de": "Ereignisart", "en": "Event type"},
                            "x-description": {
                                "de": "Nur Ereignisse dieser Art; leer = jede Art.",
                                "en": "Only events of this type; empty = every type.",
                            },
                        },
                    },
                },
                "events": [{"type": "*", "data_schema": {}}],
                "trust": "untrusted",
                "data_class_hint": "internal",
            }
        ],
    },
}


def is_emit(call_type: str) -> bool:
    return base_type(call_type) == "emit"


def source_of(workflow: str) -> str:
    return SOURCE_PREFIX + workflow


def trigger_source(subscriber: str, trigger: dict[str, Any]) -> str:
    """The source of a subscription: the emitting workflow for the trigger of
    this module, the subscription itself for every other one."""
    if trigger["provider"] == PROVIDER and trigger["trigger"] == TRIGGER:
        return source_of(str(trigger["config"].get("workflow", "")))
    return f"urn:papaia:flow:{subscriber}:{trigger['id']}"


def binding(subscriber: str, trigger_id: str, folder: str, digest: str, emitter: str) -> Binding:
    return Binding(
        id=f"{subscriber}.{trigger_id}",
        provider=PROVIDER,
        trigger=TRIGGER,
        workflow=subscriber,
        folder=folder,
        deployment_digest=digest,
        config={"workflow": emitter},
        source=source_of(emitter),
    )


async def install(registry: Registry) -> None:
    """The built-in provider of workflow events: accepted, without endpoint."""
    await registry.register(MANIFEST, trust="platform")


def _class_of(text: str) -> str:
    try:
        spec = load(text).data.get("spec")
    except DefinitionError:
        return ""
    value = spec.get("data_class") if isinstance(spec, dict) else None
    return value if isinstance(value, str) else ""


def _rank(data_class: str) -> int:
    """Position of the class; an unknown one counts as the highest."""
    return DATA_CLASSES.index(data_class) if data_class in DATA_CLASSES else len(DATA_CLASSES)


def sources_of(text: str) -> list[str]:
    """The workflows whose events a definition subscribes to."""
    try:
        spec = load(text).data.get("spec")
    except DefinitionError:
        return []
    out = []
    for trigger in (spec.get("triggers") or []) if isinstance(spec, dict) else []:
        if isinstance(trigger, dict) and trigger.get("type") == TRIGGER_TYPE:
            config = trigger.get("config")
            out.append(str(config.get("workflow", "")) if isinstance(config, dict) else "")
    return out


async def check_subscriber(
    text: str, deployments: Any, allows: Callable[[Action, str], bool]
) -> None:
    """Refuse a definition that subscribes to a workflow its submitter does
    not see, or whose data class is below the one of that workflow.
    ``allows(action, folder)`` is the decision for the caller."""
    own = _class_of(text)
    for emitter in sources_of(text):
        active = await deployments.active(emitter) if emitter else None
        # A source out of sight is not confirmed to exist (SE-10).
        if active is None or not allows(Action.VIEW_WORKFLOW, active["folder"]):
            raise ApiError("FLOW-EVENT-SOURCE-NOT-VISIBLE", emitter)
        theirs = _class_of(active["definition"])
        if _rank(own) < _rank(theirs):
            raise ApiError(
                "FLOW-EVENT-CLASS-TOO-LOW", f"events of {emitter} have the class {theirs}"
            )


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


@dataclass
class WorkflowEvents:
    pool: asyncpg.Pool
    ingress: PgIngress
    clock: Callable[[], dt.datetime] = field(default=_now)

    async def execute(self, call: Call, workflow: Workflow, *, position: int) -> Result:
        """An ``emit@1`` step: one event per subscription of this workflow
        and type. The step is over once the events are accepted; what the
        subscribers do with them is theirs."""
        config = call.config if isinstance(call.config, dict) else {}
        kind = str(config.get("event_type", ""))
        step = hashlib.sha256(call.step_id.encode()).hexdigest()[:16]
        base = f"{call.run_id}.{position}.{step}"
        event: dict[str, Any] = {
            "specversion": "1.0",
            "source": source_of(workflow.name),
            "type": kind,
            "time": self.clock().isoformat(),
            "datacontenttype": "application/json",
            "data": config.get("data"),
            "flowworkflow": workflow.name,
            "flowrun": str(call.run_id),
        }
        if isinstance(config.get("subject"), str) and config["subject"]:
            event["subject"] = config["subject"][:1024]
        rows = await self.pool.fetch(
            "SELECT s.id, s.epoch, d.definition FROM flow_providers.subscriptions s"
            " LEFT JOIN flow_api.deployments d ON d.deployment_digest = s.deployment_digest"
            " AND d.workflow = s.workflow"
            " WHERE s.provider = $1 AND s.trigger = $2 AND s.active"
            " AND s.config->>'workflow' = $3 AND coalesce(s.config->>'type', $4) = $4"
            " ORDER BY s.id LIMIT $5",
            PROVIDER,
            TRIGGER,
            workflow.name,
            kind,
            SUBSCRIBERS_MAX,
        )
        counts = {"accepted": 0, "duplicates": 0, "refused": 0}
        for row in rows:
            if _rank(_class_of(row["definition"] or "")) < _rank(call.data_class):
                # The subscriber was released before the class of this
                # workflow rose: it gets nothing until it is released again.
                await self._refused(row["id"], base)
                counts["refused"] += 1
                continue
            try:
                delivered = await self.ingress.deliver(
                    None, row["id"], row["epoch"], [{**event, "id": f"{base}/{row['id']}"}]
                )
            except BackpressureError as exc:
                # What was accepted is a duplicate at the next attempt.
                return Result(Outcome.RATE_LIMITED, {"class": exc.reason}, float(exc.retry_after_s))
            except TooLargeError as exc:
                return Result(Outcome.PERMANENT, {"class": "event_too_large", "detail": exc.reason})
            except ForbiddenError as exc:
                return Result(Outcome.PERMANENT, {"class": "events_stopped", "detail": exc.reason})
            except ContractError as exc:
                log.warning("event of run %s to %s: %s", call.run_id, row["id"], exc.reason)
                counts["refused"] += 1
                continue
            status = delivered.results[0].status if delivered.results else "rejected"
            key = {"accepted": "accepted", "duplicate": "duplicates"}.get(status, "refused")
            counts[key] += 1
        return Result(Outcome.OK, {"event": base, "type": kind, "subscribers": len(rows), **counts})

    async def _refused(self, subscription: str, event: str) -> None:
        await self.pool.execute(
            "INSERT INTO flow_providers.audit (subscription, action, detail)"
            " VALUES ($1, 'refused_data_class', $2)",
            subscription,
            {"event": event},
        )
