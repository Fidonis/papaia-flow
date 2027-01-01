"""Notifications in the API (FA-39; ADR 0113): a person reads the own
notifications and sets preferences; operators list deliveries by state and
send a failed one again. flow-api reads with its own role; every change is a
command to flow-control.

The handlers are mixed into :class:`papaia_flow_services.api.FlowApi`; the
operations are listed there.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from starlette.responses import JSONResponse

from papaia_flow_access.matrix import Action
from papaia_flow_engine.interface import ExecutionLayer, RunNotFoundError
from papaia_flow_release.environment import Environment
from papaia_flow_services.access_store import AccessStore
from papaia_flow_services.commands import ControlPort
from papaia_flow_services.guard import payload_view, run_target
from papaia_flow_services.notifications import LIST_MAX, Notifications
from papaia_flow_services.problems import ApiError

if TYPE_CHECKING:
    from papaia_flow_services.api import Call

# ``listed``: the entry on the task list, which the person has to look up.
STATES = ("pending", "held", "listed", "sent", "failed", "suppressed", "read")

ID_DIGITS = 18  # fits bigint


def _number(value: str | None, name: str, default: int) -> int:
    try:
        return default if value is None else int(value)
    except ValueError as exc:
        raise ApiError("FLOW-API-INVALID-REQUEST", f"{name} must be an integer") from exc


class NotificationApi:
    access: AccessStore
    control: ControlPort
    environment: Environment
    layer: ExecutionLayer
    # The core decides channel, quiet hours, digest and muting (ADR 0153).
    core_preference: bool
    # Addresses of the installation whose links a text keeps (ADR 0159).
    own_urls: tuple[str, ...]

    def _outbox(self) -> Notifications:
        return Notifications(
            self.access.pool, core_preference=self.core_preference, own_urls=self.own_urls
        )

    @staticmethod
    def _person(call: Call) -> str:
        person = call.principal.person_id
        if not person:
            raise ApiError("FLOW-API-FORBIDDEN", "notifications belong to persons")
        return person

    def _sees_run(self, call: Call) -> Callable[[int], Awaitable[bool]]:
        """Whether the caller sees the data of a run, as the page of the run
        decides it without break-glass: that opens a run, not the
        messages. A run that is gone or restricted shows nothing. Each run is
        asked once per request."""
        known: dict[int, bool] = {}

        async def sees(run_id: int) -> bool:
            if run_id not in known:
                known[run_id] = await ask(run_id)
            return known[run_id]

        async def ask(run_id: int) -> bool:
            try:
                view = await self.layer.run(run_id)
            except RunNotFoundError:
                return False
            target = run_target(
                view.folder, view.started_by, view.run_mode, self.environment.name, view.workflow
            )
            return (
                not view.restricted and payload_view(call.guard, target, breakglass=False) == "full"
            )

        return sees

    async def my_notifications(self, call: Call) -> tuple[int, Any]:
        """The caller's own notifications; another person's are never listed."""
        items = await self._outbox().mine(
            call.principal.person_id,
            unread=call.query.get("unread") in ("true", "1"),
            limit=_number(call.query.get("limit"), "limit", 50),
            sees_run=self._sees_run(call),
            restricted=self.layer.restricted_among,
            tasks=call.query.get("tasks") not in ("false", "0"),
            before=self._older_than(call.query.get("before")),
        )
        return 200, {"notifications": items}

    @staticmethod
    def _older_than(raw: str | None) -> int | None:
        if raw is None:
            return None
        if not raw.isascii() or not raw.isdigit() or len(raw) > ID_DIGITS:
            raise ApiError("FLOW-API-INVALID-REQUEST", "before is the id of a notification")
        return int(raw)

    async def my_notifications_summary(self, call: Call) -> tuple[int, Any]:
        """How many of the caller's messages are unread, tasks left out."""
        person = call.principal.person_id
        return 200, {"unread": await self._outbox().unread(person) if person else 0}

    async def my_notification(self, call: Call) -> tuple[int, Any]:
        """One notification of the caller; one that is not theirs is not found."""
        raw = call.params["notification"]
        if not raw.isascii() or not raw.isdigit() or len(raw) > ID_DIGITS:
            raise ApiError("FLOW-API-NOT-FOUND")
        found = await self._outbox().mine(
            self._person(call),
            only=int(raw),
            sees_run=self._sees_run(call),
            restricted=self.layer.restricted_among,
        )
        if not found:
            raise ApiError("FLOW-API-NOT-FOUND")
        return 200, found[0]

    async def read_notification(self, call: Call) -> tuple[int, Any]:
        args = {
            "person": self._person(call),
            "notification": _number(call.params["notification"], "notification", 0),
        }
        return 200, await self.control.send("notification_read", args, call.command)

    async def get_notification_preferences(self, call: Call) -> tuple[int, Any]:
        prefs, etag = await self._outbox().tagged_preferences(self._person(call))
        return 200, JSONResponse(prefs, headers={"ETag": etag})

    async def set_notification_preferences(self, call: Call) -> tuple[int, Any]:
        """Replaces the preferences: the same request has the same effect, so
        it needs no idempotency key; every request is its own command. With
        ``If-Match`` only while unchanged since it was read (ADR 0124)."""
        args: dict[str, Any] = {"person": self._person(call), "preferences": call.body}
        if call.headers.get("if-match"):
            args["if_match"] = call.headers["if-match"]
        command = hashlib.sha256(json.dumps([args, str(uuid.uuid4())]).encode()).hexdigest()
        saved = dict(await self.control.send("notification_preferences", args, command))
        etag = str(saved.pop("etag", ""))
        return 200, JSONResponse(saved, headers={"ETag": etag} if etag else None)

    def _may_operate(self, call: Call, row: dict[str, Any]) -> bool:
        """Who may retry the run may see and re-drive its deliveries."""
        target = run_target(row["folder"], row["started_by"], "service", self.environment.name)
        return call.guard.allows(Action.RETRY_RUN, target)

    async def list_notification_deliveries(self, call: Call) -> tuple[int, Any]:
        state = call.query.get("state") or "failed"
        if state not in STATES:
            raise ApiError("FLOW-API-INVALID-REQUEST", f"state is one of {', '.join(STATES)}")
        rows = await self._outbox().listing(
            state, _number(call.query.get("limit"), "limit", LIST_MAX)
        )
        seen = []
        for row in rows:
            if self._may_operate(call, row):
                row["updated_at"] = row["updated_at"].isoformat()
                row.pop("started_by")
                seen.append(row)
        return 200, {"deliveries": seen}

    async def redeliver_notification(self, call: Call) -> tuple[int, Any]:
        delivery = _number(call.params["delivery"], "delivery", 0)
        row = await self._outbox().delivery(delivery)
        # A delivery out of reach is not confirmed to exist (SE-10).
        if row is None or not self._may_operate(call, row):
            raise ApiError("FLOW-API-NOT-FOUND")
        actor = call.principal.person_id or call.principal.subject
        return 200, await self.control.send(
            "notification_redeliver", {"delivery": delivery, "actor": actor}, call.command
        )
