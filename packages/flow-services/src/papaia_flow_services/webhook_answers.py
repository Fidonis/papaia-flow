"""The step ``answer@1`` and the end marks of waiting callers (ADR 0121).

flow-control executes the step itself (like ``state.*``, ``notify`` and
``emit``): the answer goes to :class:`~papaia_flow_contract.answers.AnswerStore`
and from there through flow-ingress to the receiver of the webhook, which
holds the caller. Nothing leaves flow-control towards the outside.

* The answer is built under the shared bounds
  (:mod:`papaia_flow_contract.answer`): allowed status, media type and
  headers, at most 16 KiB.
* The run's data class must not be above the audience the trigger declares
  (``answer.data_class``, ``public`` by default). The validator refuses such
  a definition; the step checks again and fails without recording anything.
* Only the first answer for an event counts; a later one is recorded in the
  audit and ignored, the step succeeds with ``answered: false``.
* A run whose event has no waiting caller (another trigger, ``mode: ack``, a
  signalled run) succeeds with ``answered: false, reason: no_caller``.
* Computed answers are on by default under ``standard`` and off under
  ``kritis``, which refuses to switch them on (owner's decision, ADR 0121
  amended). ``FLOW_ANSWER_COMPUTED=off`` turns them off; while off the step
  fails with ``answer_off`` and the caller gets the fallback.

Every round flow-control marks the events whose run ended without an
answer, or that started no run, so the caller gets the fallback at once
instead of after the wait; the hourly purge deletes expired answers.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import asyncpg

from papaia_flow_contract import answer as rules
from papaia_flow_contract.answers import AnswerStore
from papaia_flow_definition.schema import DATA_CLASSES
from papaia_flow_engine.retry import Outcome
from papaia_flow_interpreter.executors import Call, Result
from papaia_flow_interpreter.planner import base_type
from papaia_flow_services import governance

log = logging.getLogger(__name__)

SWITCH_ENV = "FLOW_ANSWER_COMPUTED"
ACTOR = "flow-control"
_ON = {"1", "true", "yes", "on"}


def is_answer(call_type: str) -> bool:
    return base_type(call_type) == "answer"


def computed_enabled(env: Mapping[str, str]) -> bool:
    """Empty follows the profile: on under ``standard``, off under ``kritis``
    (and under a profile the start refuses). Otherwise on only when set on."""
    value = env.get(SWITCH_ENV, "").strip().lower()
    if not value:
        return env.get("FLOW_SECURITY_PROFILE", "").strip() in {"", "standard"}
    return value in _ON


def _rank(data_class: str) -> int:
    """Position of the class; an unknown one counts as the highest."""
    return DATA_CLASSES.index(data_class) if data_class in DATA_CLASSES else len(DATA_CLASSES)


def binding_config(trigger: Mapping[str, Any]) -> dict[str, Any]:
    """The config of a subscription: the trigger's config with the answer
    declaration of the trigger under the reserved key. A key ``answer`` the
    author put into ``config`` never reaches the receiver."""
    config = {k: v for k, v in dict(trigger.get("config") or {}).items() if k != rules.CONFIG_KEY}
    answer = trigger.get("answer")
    if isinstance(answer, Mapping):
        config[rules.CONFIG_KEY] = dict(answer)
    return config


def preview(result: dict[str, Any]) -> dict[str, Any]:
    """The test of one ``answer`` step (ADR 0117, ADR 0121): the answer the
    caller would get from the rendered call, or the bound it breaks. Nothing
    is kept or sent; the body comes from the author's own samples."""
    call = result.get("call")
    if not is_answer(str(result.get("type", ""))) or not isinstance(call, dict):
        return result
    config = call.get("config")
    try:
        answer = rules.build(config if isinstance(config, dict) else {})
    except rules.AnswerError as exc:
        return {
            **result,
            "ok": False,
            "answer": {"code": "FLOW-ANSWER-INVALID", "detail": exc.reason},
        }
    return {
        **result,
        "answer": {
            "status": answer.status,
            "media_type": answer.media_type,
            "headers": dict(answer.headers),
            "size": len(answer.body),
            "body": answer.body.decode("utf-8"),
        },
    }


@dataclass
class WebhookAnswers:
    pool: asyncpg.Pool
    layer: Any
    computed: bool = False
    governance: bool = True

    @property
    def store(self) -> AnswerStore:
        return AnswerStore(self.pool)

    async def execute(self, call: Call) -> Result:
        if not self.computed:
            return Result(Outcome.PERMANENT, {"class": "answer_off", "code": "FLOW-ANSWER-OFF"})
        try:
            answer = rules.build(call.config if isinstance(call.config, dict) else {})
        except rules.AnswerError as exc:
            return Result(
                Outcome.PERMANENT,
                {"class": "answer_invalid", "code": "FLOW-ANSWER-INVALID", "detail": exc.reason},
            )

        def admit(policy: rules.Policy) -> bool:
            return _rank(call.data_class) <= _rank(policy.data_class)

        recorded = await self.store.record(call.run_id, call.step_id, answer, admit=admit)
        if recorded.status == "refused":
            return Result(
                Outcome.PERMANENT,
                {"class": "answer_class_too_high", "code": "FLOW-ANSWER-CLASS-TOO-HIGH"},
            )
        if recorded.status != "answered":
            return Result(Outcome.OK, {"answered": False, "reason": recorded.status})
        if self.governance:
            await governance.append(
                self.pool,
                "webhook.answered",
                object_kind="run",
                object_id=str(call.run_id),
                actor=ACTOR,
                detail={
                    "step": call.step_id,
                    "status": answer.status,
                    "size": len(answer.body),
                    "digest": answer.digest,
                },
            )
        return Result(
            Outcome.OK,
            {
                "answered": True,
                "status": answer.status,
                "size": len(answer.body),
                "digest": answer.digest,
            },
        )

    async def settle(self, limit: int = 200) -> int:
        """Mark the waiting events that will get no answer: no run started
        (the event was consumed without one) or the run ended."""
        marked = 0
        store = self.store
        for row in await store.open_events(limit):
            reason: str | None = None
            if row["run_id"] is None:
                reason = "no_run" if row["consumed"] else None
            else:
                view = await self.layer.run(row["run_id"])
                reason = view.state if view.finished else None
            if reason is not None and await store.ended(
                row["source"], row["event_id"], row["subscription"], reason
            ):
                marked += 1
        return marked

    async def purge(self) -> int:
        return await self.store.purge()
