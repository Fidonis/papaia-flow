"""Notifications to persons: outbox, channels and delivery (FA-39, FA-37; ADR 0113).

flow-control owns every write here. A ``notify@1`` step and the events of an
approval task record a notification with its resolved recipients in one
transaction: one row per message, one delivery per person and channel. The
step is over once the rows are committed; delivery follows from the outbox.

* Recipients are persons of the directory only: a group is a group of the
  directory (full path or last segment), a role a role the directory records
  for a person (exact name; addendum to ADR 0077), persons and the value of
  an expression are person ids. A value that names nobody
  in the directory (for example an address from event data) reaches nobody;
  the starter of the run is told on the task list and a warning is recorded.
* The channel ``tasklist`` is built in and always on: the person reads the
  message in Flow after sign-in. Outbound channels are rows of
  ``notification_channels``; kind ``mail`` is sent through the provider
  action ``mail/send`` over an approved connection, by a worker that claims
  the delivery from flow-control. The address comes from the directory.
  Kind ``webhook`` posts a signed event with the person id, the title and
  the link through the provider action ``http/event`` (ADR 0119).
* The assistant is a webhook channel (ADR 0120, ADR 0150). Its events name
  what happened as ``data.event``: ``task.created`` for an approval that
  waits, ``task.closed`` once it is decided, ``run.completed`` for the reply
  of a run started from a conversation. A receiver that does not know the
  person (``404``) is not the end: the next channel of the person is used
  and the delivery log names the reason (``fallback_reason``).
* A run whose data class is above the ceiling of a channel sends a pointer
  through it: the name of the workflow and a link that needs sign-in. The
  built-in messages of approvals are pointers by construction.
* In the stack the person's preference comes from the core (FL-25, PLT-84;
  ADR 0153, :mod:`papaia_flow_services.core_prefs`): the preferred channel
  first, after its quiet hours; the fallback channel ``fallback_after``
  later, sent only if the person has not opened the task by then, and at
  once when the preferred channel fails. Flow's own channel choice is not
  read there (FLO-38-A5). A mail then follows the template of the kit:
  subject ``Aufgabe: <Titel>``, first line ``Aus Flow``, one link, no value
  of a run (PLT-78 in the wording Ä-32, FLO-38-A6).
* ``mail/send`` is at most once. A transient failure before the hand-over is
  retried with backoff; a delivery whose answer never came ends as failed
  with ``unknown_outcome`` and is sent again only by an operator.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import logging
import re
import secrets
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

import asyncpg
from papaia_kit.ui import mail as kit_mail

from papaia_flow_definition import conversation
from papaia_flow_definition.schema import DATA_CLASSES
from papaia_flow_engine.interface import HeldRun
from papaia_flow_engine.pg import restricted_runs
from papaia_flow_engine.retry import Outcome
from papaia_flow_interpreter.calendar import Calendar
from papaia_flow_interpreter.executors import Call, Result
from papaia_flow_interpreter.planner import Workflow, base_type
from papaia_flow_services import addresses, core_prefs, governance, notify_schedule

log = logging.getLogger(__name__)

ACTOR = "flow-control/notifications"
TASKLIST = "tasklist"
URGENCIES = ("info", "action", "urgent")
LOCALES = ("de", "en")
SUBJECT_MAX = 200
TEXT_MAX = 4000
RUN_CAP = 100
RECIPIENTS_MAX = 200
MAX_ATTEMPTS = 5
BACKOFF_S = 30.0
BACKOFF_MAX_S = 3600.0
# Longer than the 60 s the action ``mail/send`` may take.
LEASE_S = 120.0
CLAIM_MAX = 10
LIST_MAX = 200
UNREAD_MAX = 100
RETRIED = frozenset({"retryable", "not_sent"})
MAIL_PROVIDER = "mail"
# Channel kind ``webhook``: a signed event through the provider ``http`` (ADR 0119).
WEBHOOK_PROVIDER = "http"
EVENT_TYPE = "flow.notification"
# The receiver of a webhook channel answered 401: both sides no longer share
# the secret. A code of its own, so that an alert can name it (ADR 0120).
SIGNATURE_REFUSED = "signature_refused"
# What an event over a webhook channel tells the receiver (ADR 0150). Kinds
# without an entry (a step, nobody reached) carry no ``data.event``.
EVENTS = {
    "approval": "task.created",
    "added": "task.created",
    "reminder": "task.created",
    "closed": "task.closed",
    "completed": "run.completed",
}
# Kinds whose own subject and text may go out within the ceiling of a channel;
# every other kind is a built-in line that carries no value of a run.
TEXT_KINDS = frozenset({"step", "completed"})
# Notices of something that waits for the person: it is on the page of the
# tasks, which also knows when it is done. The page of the notices and its
# count leave them out.
TASK_KINDS = ("approval", "reminder", "added", "closed", "release", "release_waiting")
# Why no outbound channel brings a message to a person: none is there for
# them, or their only one is mail and the directory has no address.
NO_CHANNEL = "no_channel"
NO_ADDRESS = "no_address"
# The entry of the task list as an operator and the person read it: it lies
# there and nothing points to it, so it is not called "sent".
UNREACHED = frozenset({NO_CHANNEL, NO_ADDRESS, "unresolved", "channel_unavailable", "no_recipient"})
_STATE = "CASE WHEN d.channel = 'tasklist' AND d.state = 'sent' THEN 'listed' ELSE d.state END"
# The receiver of a webhook channel does not know the person: the next
# channel is tried (FLO-39-A4).
UNKNOWN_PERSON = "not_found"
# A delivery over the fallback channel of the core preference (ADR 0153):
# due ``fallback_after`` after the preferred one, dropped if the person has
# opened the task by then, due at once if the preferred channel fails.
NO_REACTION = "no_reaction"
REACTED = "reacted"
# The mail could not be built from the template of the kit.
MAIL_TEMPLATE = "mail_template"
# What the core service prefs decides for a person in the stack (ADR 0153,
# FLO-38-A5): Flow neither offers nor stores its own choice of them then.
CORE_DECIDED = ("channels", "mute_info", "quiet_hours", "digest")
MODULE = "Flow"
# The notices of a workflow that runs as its owner (ADR 0214).
OWNER_NOTICES = ("owner_delegation_missing", "owner_reauth")
# Titles of the mail of the kit (subject ``<Art>: <Titel>``): the kind of
# Flow stands in the title, never a value of a run (modul-flow 5.4).
MAIL_TITLES: dict[str, dict[str, str]] = {
    "step": {"de": "Nachricht im Ablauf {w}", "en": "Message in workflow {w}"},
    "approval": {"de": "Freigabe {w}", "en": "Approval {w}"},
    "reminder": {"de": "Freigabe {w}", "en": "Approval {w}"},
    "added": {"de": "Freigabe {w}", "en": "Approval {w}"},
    "closed": {"de": "Freigabe {w} erledigt", "en": "Approval {w} done"},
    "completed": {"de": "Ablauf {w} abgeschlossen", "en": "Workflow {w} complete"},
    "unreached": {"de": "Niemand erreicht im Ablauf {w}", "en": "Nobody reached in workflow {w}"},
    "held": {"de": "Lauf angehalten {w}", "en": "Run held {w}"},
    "account_locked": {"de": "Dienstkonto gesperrt {w}", "en": "Service account locked {w}"},
    "owner_delegation_missing": {
        "de": "Ablauf startet nicht {w}",
        "en": "Workflow does not start {w}",
    },
    "owner_reauth": {"de": "Vollmacht erneuern {w}", "en": "Renew delegation {w}"},
    "release": {"de": "Version freigeben {w}", "en": "Approve version {w}"},
    "release_waiting": {
        "de": "Version wartet weiter {w}",
        "en": "Version still waits {w}",
    },
    "trace_debug": {"de": "Debug freigeben {w}", "en": "Release debug {w}"},
    "unreachable": {
        "de": "Freigabe erreicht niemanden {w}",
        "en": "Approval reaches nobody {w}",
    },
}
_MAIL = re.compile(r"^[^\s@<>,;\"]{1,64}@[^\s@<>,;\"]{1,251}\.[^\s@<>,;\".]{1,63}$")
_ERROR = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

# Built-in messages (subject, text). None of them carries a value of a run.
TEXTS: dict[str, dict[str, tuple[str, str]]] = {
    "step": {
        "de": (
            "Nachricht aus dem Ablauf „{w}“",
            "Im Ablauf „{w}“ gibt es eine Nachricht für Sie. Sie lesen sie nach der Anmeldung.",
        ),
        "en": (
            "Message from workflow “{w}”",
            "Workflow “{w}” has a message for you. You read it after signing in.",
        ),
    },
    "approval": {
        "de": (
            "Freigabe im Ablauf „{w}“",
            "Im Ablauf „{w}“ wartet eine Freigabe auf Ihre Entscheidung."
            " Sie entscheiden nach der Anmeldung.",
        ),
        "en": (
            "Approval in workflow “{w}”",
            "An approval in workflow “{w}” waits for your decision. You decide after signing in.",
        ),
    },
    "reminder": {
        "de": (
            "Erinnerung: Freigabe im Ablauf „{w}“",
            "Die Freigabe im Ablauf „{w}“ wartet noch auf Ihre Entscheidung.",
        ),
        "en": (
            "Reminder: approval in workflow “{w}”",
            "The approval in workflow “{w}” still waits for your decision.",
        ),
    },
    "added": {
        "de": (
            "Freigabe im Ablauf „{w}“ wurde Ihnen zugewiesen",
            "Eine Freigabe im Ablauf „{w}“ wartet schon länger."
            " Sie können jetzt ebenfalls entscheiden.",
        ),
        "en": (
            "An approval in workflow “{w}” was assigned to you",
            "An approval in workflow “{w}” has been waiting for a while. You may decide it now.",
        ),
    },
    "closed": {
        "de": (
            "Freigabe im Ablauf „{w}“ ist erledigt",
            "Die Freigabe im Ablauf „{w}“ ist entschieden. Es ist nichts mehr zu tun.",
        ),
        "en": (
            "Approval in workflow “{w}” is done",
            "The approval in workflow “{w}” is decided. Nothing is left to do.",
        ),
    },
    "completed": {
        "de": (
            "Ablauf „{w}“ ist abgeschlossen",
            "Der Ablauf „{w}“, den Sie im Gespräch gestartet haben, ist abgeschlossen.",
        ),
        "en": (
            "Workflow “{w}” is complete",
            "Workflow “{w}”, which you started in the conversation, is complete.",
        ),
    },
    "held": {
        "de": (
            "Lauf angehalten im Ablauf „{w}“",
            "Ein Lauf des Ablaufs „{w}“ ist angehalten: Ein Zielsystem war nach allen"
            " Versuchen nicht erreichbar. Wählen Sie „Fortsetzen“, sobald es wieder läuft.",
        ),
        "en": (
            "Run held in workflow “{w}”",
            "A run of workflow “{w}” is held: a target system was not reachable after every"
            " attempt. Choose “Continue” once it runs again.",
        ),
    },
    "owner_delegation_missing": {
        "de": (
            "Ablauf „{w}“ startet nicht",
            "Der Ablauf „{w}“ läuft unter dem Konto seiner Eigentümerin oder seines"
            " Eigentümers. Er ist gerade nicht gestartet, weil diese Person keine gültige"
            " Vollmacht für Abläufe hat oder gesperrt ist. Erteilen Sie die Vollmacht unter"
            " „Meine Vollmacht“ neu; ist die Person gesperrt, reicht die Vertretung eine neue"
            " Freigabe ein.",
        ),
        "en": (
            "Workflow “{w}” does not start",
            "Workflow “{w}” runs under its owner's account. It did not start just now because"
            " the owner holds no valid delegation for workflows or is locked. Grant the"
            " delegation again under “My delegation”; if the owner is locked, the deputy"
            " submits a new release.",
        ),
    },
    "trace_debug": {
        "de": (
            "Debug für „{w}“ wartet auf Ihre Freigabe",
            "Jemand hat beantragt, Läufe des Ablaufs „{w}“ zur Fehlersuche mit Inhalten"
            " aufzuzeichnen. Sie können das freigeben oder ablehnen. Wird es freigegeben, sehen"
            " alle, die den Ablauf nutzen, einen Hinweis. Ohne Entscheidung verfällt der Antrag"
            " nach 7 Tagen.",
        ),
        "en": (
            "Debug of “{w}” waits for your release",
            "Somebody asked to record runs of workflow “{w}” with their content, to find a"
            " fault. You can release it or turn it down. Once it is released, everybody who"
            " uses the workflow sees a notice. Without a decision the request lapses after"
            " 7 days.",
        ),
    },
    "release_waiting": {
        "de": (
            "Version von „{w}“ wartet weiter auf Freigabe",
            "Eine eingereichte Version des Ablaufs „{w}“ wartet länger als vorgesehen auf"
            " eine Freigabe. Die Verwaltung von Flow kann sie jetzt ebenfalls geben. Öffnen"
            " Sie die Aufgabe, lesen Sie, was sich ändert, und entscheiden Sie.",
        ),
        "en": (
            "A version of “{w}” still waits for approval",
            "A submitted version of workflow “{w}” has waited longer than intended for an"
            " approval. The administrators of Flow can now give it as well. Open the task,"
            " read what changes, and decide.",
        ),
    },
    "release": {
        "de": (
            "Version von „{w}“ wartet auf Freigabe",
            "Eine neue Version des Ablaufs „{w}“ wurde eingereicht und wartet auf eine"
            " Freigabe, die Sie geben können. Öffnen Sie die Aufgabe, lesen Sie, was sich"
            " ändert, und entscheiden Sie.",
        ),
        "en": (
            "A version of “{w}” waits for approval",
            "A new version of workflow “{w}” was submitted and waits for an approval you"
            " can give. Open the task, read what changes, and decide.",
        ),
    },
    "owner_reauth": {
        "de": (
            "Vollmacht erneuern für „{w}“",
            "Ein Lauf des Ablaufs „{w}“ wartet: Die Vollmacht, unter der er läuft, ist"
            " abgelaufen. Melden Sie sich an und erteilen Sie die Vollmacht neu; der Lauf"
            " setzt dann am wartenden Schritt fort.",
        ),
        "en": (
            "Renew the delegation for “{w}”",
            "A run of workflow “{w}” waits: the delegation it runs under has expired. Sign in"
            " and grant the delegation again; the run then continues at the waiting step.",
        ),
    },
    "account_locked": {
        "de": (
            "Dienstkonto gesperrt im Ablauf „{w}“",
            "Ein Lauf des Ablaufs „{w}“ hält am ersten Schritt: Der Anmeldedienst nimmt das"
            " Dienstkonto des Ablaufs nicht mehr an. Der Lauf läuft unter keiner anderen"
            " Identität weiter. Prüfen Sie das Dienstkonto und starten Sie danach einen"
            " neuen Lauf.",
        ),
        "en": (
            "Service account locked in workflow “{w}”",
            "A run of workflow “{w}” halts at its first step: the sign-in service no longer"
            " accepts the workflow's service account. The run never continues under another"
            " identity. Check the service account, then start a new run.",
        ),
    },
    "unreachable": {
        "de": (
            "Freigabe erreicht niemanden im Ablauf „{w}“",
            "Eine Freigabe im Ablauf „{w}“ wartet, aber keine aktive Person kann sie mehr"
            " entscheiden: Die Personen ihrer Rolle oder Gruppe wurden entfernt oder"
            " gesperrt. Geben Sie einer Person die Rolle oder Gruppe, oder brechen Sie den"
            " Lauf ab.",
        ),
        "en": (
            "Approval reaches nobody in workflow “{w}”",
            "An approval in workflow “{w}” waits, but no active person can decide it any"
            " more: the persons of its role or group were removed or locked. Give a person"
            " the role or group, or cancel the run.",
        ),
    },
    "unreached": {
        "de": (
            "Niemand erreicht im Ablauf „{w}“",
            "Im Ablauf „{w}“, den Sie gestartet haben, wurde für eine Freigabe niemand erreicht.",
        ),
        "en": (
            "Nobody reached in workflow “{w}”",
            "In workflow “{w}”, which you started, nobody was reached for an approval.",
        ),
    },
}


class NotifyError(Exception):
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(detail or code)
        self.code = code
        self.detail = detail


def is_notify(call_type: str) -> bool:
    return base_type(call_type) == "notify"


def valid_mail(value: object) -> bool:
    return isinstance(value, str) and _MAIL.match(value) is not None


def above(data_class: str, ceiling: str) -> bool:
    """The class is above the ceiling; an unknown class counts as the highest."""
    known = DATA_CLASSES.index(data_class) if data_class in DATA_CLASSES else len(DATA_CLASSES)
    top = DATA_CLASSES.index(ceiling) if ceiling in DATA_CLASSES else -1
    return known > top


def text_ceiling(max_data_class: str, external: bool) -> str:
    """The highest class whose text a channel sends. A channel that leaves
    the installation never sends a text above ``internal``, whatever its
    ceiling says (ADR 0118)."""
    if external and above(max_data_class, "internal"):
        return "internal"
    return max_data_class


def _plain(value: object, limit: int, *, one_line: bool = False) -> str | None:
    """Plain text within ``limit``; nothing in it is markup to Flow."""
    if not isinstance(value, str):
        return None
    text = _CONTROL.sub("", value)
    if one_line:
        text = " ".join(text.split())
    return text[:limit] or None


def _names(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value] if value else []
    if isinstance(value, list):
        return [v for v in value if isinstance(v, str) and v]
    return []


def recipients_of(spec: Any) -> tuple[list[str], list[str], list[str]]:
    """Person ids, groups and roles named by a ``to`` object; the expression
    is evaluated by the planner to one person id or a list of them."""
    spec = spec if isinstance(spec, Mapping) else {}
    persons = _names(spec.get("persons")) + _names(spec.get("expression"))
    return (
        sorted(set(persons)),
        sorted(set(_names(spec.get("groups")))),
        sorted(set(_names(spec.get("roles")))),
    )


def _task_roles(task: Mapping[str, Any]) -> list[str]:
    """The roles of a stored task; a task stored before roles were kept
    apart has none."""
    try:
        return list(task["roles"] or [])
    except KeyError:
        return []


def _chosen(message: Message, outbound: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], bool]:
    """The outbound channels a message may use, and whether the one it names
    is unavailable. A notice that a task is done goes to webhooks only."""
    unavailable = False
    if message.channel is not None and message.channel != TASKLIST:
        outbound = [c for c in outbound if c["name"] == message.channel]
        unavailable = not outbound
    elif message.channel == TASKLIST:
        outbound = []
    if message.webhook_only:
        outbound = [c for c in outbound if c["kind"] == "webhook"]
    return outbound, unavailable


def core_channels(
    outbound: Iterable[Mapping[str, Any]], conversation_channel: str
) -> dict[str, str]:
    """The channels of ``prefs`` (``mail``, ``chat_window``) and the enabled
    channel of Flow that serves each: the first mail channel by name, the
    channel of the assistant (ADR 0150)."""
    channels = list(outbound)
    available: dict[str, str] = {}
    mail = sorted(c["name"] for c in channels if c["kind"] == "mail")
    if mail:
        available["mail"] = mail[0]
    if conversation_channel and any(c["name"] == conversation_channel for c in channels):
        available["chat_window"] = conversation_channel
    return available


def mail_message(
    row: Mapping[str, Any], locale: str, href: str, *, installation: str, notifications_url: str
) -> dict[str, str]:
    """Subject, text and HTML of a mail from the template of the kit. Title
    and the one sentence are Flow's built-in texts: nothing of the run goes
    out, whatever the channel may carry (FLO-38-A6). Raises
    :class:`papaia_kit.ui.mail.MailInputError` on a value the kit refuses."""
    lang = locale if locale in LOCALES else "en"
    title = MAIL_TITLES[row["kind"]][lang].format(w=row["workflow"])
    if len(title) > kit_mail.MAX_TITLE_CHARS:
        title = title[: kit_mail.MAX_TITLE_CHARS - 1] + "…"
    line = TEXTS[row["kind"]][lang][1].format(w=row["workflow"])
    note = kit_mail.render_notification(
        {
            "lang": lang,
            "kind": "task",
            "title": title,
            "module": MODULE,
            "installation": installation,
            "object_url": href,
            "notifications_url": notifications_url,
            "body": [line] if len(line) <= kit_mail.MAX_BODY_CHARS else [],
        }
    )
    return {"subject": note.subject, "text": note.text, "html": note.html}


def _pointer(message: Message, channel: Mapping[str, Any], veiled: bool) -> bool:
    """The delivery names the workflow and links to it, nothing more."""
    return (
        veiled
        or message.kind not in TEXT_KINDS
        # An external channel never sends a text above internal (ADR 0118).
        or above(message.data_class, text_ceiling(channel["max_data_class"], channel["external"]))
    )


def _claimed(row: Mapping[str, Any]) -> dict[str, Any]:
    """A claimed row in the shape of a delivery: its id, the message's id
    and what the governance entry names (:meth:`Notifications._chain`)."""
    return {
        "id": row["delivery"],
        "notification_id": row["id"],
        "channel": row["channel"],
        "run_id": row["run_id"],
        "attempts": row["attempts"],
    }


def _token_hash(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()


def render(
    row: Mapping[str, Any],
    mode: str,
    locale: str,
    base_url: str = "",
    own_urls: Iterable[str] = (),
) -> tuple[str, str, str]:
    """Subject, text and link of a notification for one delivery.

    ``base_url`` prefixes the link; ``own_urls`` name further addresses of
    the installation for the address filter, also where the link stays
    relative (the task list)."""
    href = (
        f"/tasks/approvals/{row['approval_task']}"
        if row["approval_task"] is not None and row["kind"] != "unreached"
        else f"/notifications/{row['id']}"
    )
    if row["kind"] in ("release", "release_waiting") and row.get("release_id") is not None:
        href = f"/tasks/releases/{row['release_id']}"
    lang = locale if locale in LOCALES else "en"
    texts = TEXTS[row["kind"]][lang]
    subject, text = (t.format(w=row["workflow"]) for t in texts)
    if row["kind"] in TEXT_KINDS and mode == "full" and row["body"] is not None:
        subject, text = row["subject"] or subject, row["body"]
        if row["kind"] == "completed" and not row["subject"]:
            # The reply is what the conversation shows: its one line is the
            # title, the only text an event carries (ADR 0150).
            subject = _plain(row["body"], SUBJECT_MAX, one_line=True) or subject
        # The text may hold a model answer: no address outside the
        # installation leaves as something to follow (PLT-60 (3), ADR 0159).
        hosts = addresses.own_hosts(base_url, *own_urls)
        subject = addresses.neutralise(subject, hosts, addresses.REMOVED[lang])
        text = addresses.neutralise(text, hosts, addresses.REMOVED[lang])
    return subject[:SUBJECT_MAX], text, base_url.rstrip("/") + href


@dataclass(frozen=True)
class Message:
    dedup_key: str
    kind: str
    run_id: int
    step: str
    workflow: str
    folder: str
    started_by: str
    data_class: str
    urgency: str
    persons: list[str]
    groups: list[str]
    subject: str | None = None
    # Roles of the installation (exact names); a role is never a group.
    roles: list[str] = field(default_factory=list)
    body: str | None = None
    approval_task: int | None = None
    channel: str | None = None
    exclude: frozenset[str] = frozenset()
    # First attempt of the chain of a run continued at its failed step.
    origin_run: int | None = None
    # Only to webhook channels and not on the task list: the notice that a
    # task is done updates what a receiver shows (ADR 0150).
    webhook_only: bool = False
    # The submitted version a notice of kind ``release`` leads to.
    release: int | None = None
    # Exactly ``persons``: nobody who stands in for one of them.
    no_deputies: bool = False


@dataclass(frozen=True)
class Recorded:
    id: int
    recipients: int
    undeliverable: bool
    created: bool


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


@dataclass
class Notifications:
    pool: asyncpg.Pool
    # Address of the console, for the link of a message.
    base_url: str = ""
    # Further addresses of the installation (FLOW_PUBLIC_URL): an address on
    # their hosts stays in a text like one on the console's (ADR 0159), so the
    # link of a failure notice reaches the person (ADR 0116).
    own_urls: tuple[str, ...] = ()
    locale: str = "de"
    run_cap: int = RUN_CAP
    recipients_max: int = RECIPIENTS_MAX
    max_attempts: int = MAX_ATTEMPTS
    lease_s: float = LEASE_S
    # Service identity the mail action is called with; empty: the one of the workflow.
    identity: str = ""
    # Working time where a folder has no calendar of its own (ADR 0119).
    calendar: Calendar = field(default_factory=lambda: Calendar.default("Europe/Berlin"))
    # Environment whose deputy records count (ADR 0119); empty: every one.
    environment: str = ""
    # The channel of the assistant: the reply of a run started from a
    # conversation goes there (ADR 0150); empty: to the task list only.
    conversation_channel: str = ""
    # The channel of papaia-work for replies into its conversations (ADR 0193).
    work_channel: str = ""
    # The preference of a person from the core (ADR 0153); None outside the
    # stack: Flow's own preferences apply.
    prefs: core_prefs.PrefsReader | None = None
    # flow-api: the core decides (FLOW_PREFS_URL is set) although this
    # process does not read prefs itself.
    core_preference: bool = False
    # The mail of the kit (PLT-78): the name of the installation and the
    # address of the notifications in My area; empty: Flow's own plain mail.
    installation: str = ""
    notifications_url: str = ""
    clock: Callable[[], dt.datetime] = field(default=_now)

    @property
    def core_decides(self) -> bool:
        """The channel, quiet hours, digest and muting come from the core
        (:data:`CORE_DECIDED`); Flow keeps only the language."""
        return self.core_preference or self.prefs is not None

    # -- installation ----------------------------------------------------------------

    async def configure_channel(  # noqa: PLR0913 - the columns of one channel
        self,
        name: str,
        *,
        kind: str,
        connection: str,
        max_data_class: str = "internal",
        external: bool = True,
        enabled: bool = True,
    ) -> None:
        if max_data_class not in DATA_CLASSES:
            raise NotifyError("FLOW-NOTIFY-CHANNEL-INVALID", f"unknown class {max_data_class!r}")
        try:
            await self.pool.execute(
                "INSERT INTO flow_api.notification_channels"
                " (name, kind, connection, max_data_class, external, enabled)"
                " VALUES ($1, $2, $3, $4, $5, $6) ON CONFLICT (name) DO UPDATE SET kind = $2,"
                " connection = $3, max_data_class = $4, external = $5, enabled = $6,"
                # The channel of the installation never has an internal
                # target: that takes the approval of a second person (ADR 0120).
                " internal_target = NULL, updated_at = clock_timestamp()",
                name,
                kind,
                connection,
                max_data_class,
                external,
                enabled,
            )
        except asyncpg.CheckViolationError as exc:
            raise NotifyError("FLOW-NOTIFY-CHANNEL-INVALID", name) from exc

    async def channels(self) -> list[dict[str, Any]]:
        rows = await self.pool.fetch(
            "SELECT name, kind, max_data_class, external, enabled"
            " FROM flow_api.notification_channels ORDER BY name"
        )
        return [dict(r) for r in rows]

    async def set_address(self, person_id: str, mail: str) -> None:
        """The address the directory reports for a person; anything that is
        not one plain address removes the entry."""
        if not valid_mail(mail):
            await self.pool.execute(
                "DELETE FROM flow_api.notification_addresses WHERE person_id = $1", person_id
            )
            return
        await self.pool.execute(
            "INSERT INTO flow_api.notification_addresses (person_id, mail) VALUES ($1, $2)"
            " ON CONFLICT (person_id) DO UPDATE SET mail = $2, updated_at = clock_timestamp()"
            " WHERE flow_api.notification_addresses.mail <> $2",
            person_id,
            mail,
        )

    # -- recording -------------------------------------------------------------------

    async def execute(
        self,
        call: Call,
        workflow: Workflow,
        *,
        position: int,
        started_by: str,
        origin_run: int | None = None,
    ) -> Result:
        """A ``notify@1`` step: record the message; delivery is not awaited.

        ``origin_run`` is the first attempt of a run continued at its failed
        step (ADR 0116). The message is keyed on that attempt and the step
        path, as the idempotency key of the step is: run again in the
        continued run, the step finds the message recorded before.
        ``position`` is no part of the key, a continued run can plan the
        same step at another position."""
        config = call.config if isinstance(call.config, dict) else {}
        persons, groups, roles = recipients_of(config.get("to"))
        urgency = config.get("urgency", "info")
        channel = config.get("channel") if isinstance(config.get("channel"), str) else None
        reply = conversation.is_reply(call.step_id)
        if reply:
            # The reply step of the planner (ADR 0150); no step of a
            # definition can name this channel (step ids have no dot).
            work = config.get("channel") == conversation.WORK_REPLY_CHANNEL
            channel = (
                self.work_channel or conversation.WORK_REPLY_CHANNEL
                if work
                else self.conversation_channel or conversation.REPLY_CHANNEL
            )
        message = Message(
            dedup_key=f"step:{origin_run or call.run_id}:{call.step_id}"[:1200],
            kind="completed" if reply else "step",
            origin_run=origin_run,
            run_id=call.run_id,
            step=call.step_id,
            workflow=workflow.name,
            folder=workflow.folder,
            started_by=started_by,
            data_class=call.data_class,
            urgency=urgency if urgency in URGENCIES else "info",
            persons=persons,
            groups=groups,
            roles=roles,
            subject=_plain(config.get("subject"), SUBJECT_MAX, one_line=True),
            body=_plain(config.get("text"), TEXT_MAX) or "",
            channel=channel,
        )
        try:
            async with self.pool.acquire() as con, con.transaction():
                recorded = await self._record(con, message, cap=self.run_cap)
        except NotifyError as exc:
            kind = exc.code.removeprefix("FLOW-").lower().replace("-", "_")
            return Result(
                Outcome.PERMANENT, {"class": kind, "code": exc.code, "detail": exc.detail}
            )
        if recorded.undeliverable and config.get("on_undeliverable") == "fail":
            return Result(
                Outcome.PERMANENT,
                {
                    "class": "notify_undeliverable",
                    "code": "FLOW-NOTIFY-UNDELIVERABLE",
                    "notification": recorded.id,
                },
            )
        return Result(
            Outcome.OK,
            {
                "notification": recorded.id,
                "recipients": recorded.recipients,
                "accepted": True,
                "delivered": False,
            },
        )

    async def approval(  # noqa: PLR0913 - the facts of one event of a task
        self,
        con: asyncpg.Connection,
        task: Mapping[str, Any],
        event: str,
        *,
        stage: int | None = None,
        persons: Iterable[str] | None = None,
        groups: Iterable[str] | None = None,
        roles: Iterable[str] | None = None,
        ask_starter: bool = False,
    ) -> Recorded:
        """An event of an approval task: ``new`` and ``reminder`` go to the
        assignees who have not voted, ``added`` to the persons a stage added.
        The starter is asked only with ``ask_starter``: while four eyes are
        on the starter never decides the own run (ADR 0205)."""
        voted = await con.fetch(
            "SELECT person FROM flow_api.approval_votes WHERE task_id = $1", task["id"]
        )
        key = f"approval:{task['id']}:{event}" + ("" if stage is None else f":{stage}")
        message = Message(
            dedup_key=key,
            kind={"new": "approval"}.get(event, event),
            run_id=task["run_id"],
            step=task["step"],
            workflow=task["workflow"],
            folder=task["folder"],
            started_by=task["started_by"],
            # The built-in texts carry no run data; every channel gets a pointer.
            data_class=DATA_CLASSES[-1],
            urgency="action",
            persons=sorted(task["persons"] if persons is None else persons),
            groups=sorted(task["groups"] if groups is None else groups),
            roles=sorted(_task_roles(task) if roles is None else roles),
            approval_task=task["id"],
            exclude=frozenset(
                {v["person"] for v in voted} | ({""} if ask_starter else {task["started_by"]})
            )
            - {""},
        )
        return await self._record(con, message)

    async def unreachable(
        self, con: asyncpg.Connection, task: Mapping[str, Any], persons: Iterable[str]
    ) -> Recorded:
        """A waiting approval that no active person can decide any more
        (every person of its role or group removed or locked later): the
        persons responsible for the workflow are told once per task, with a
        built-in text that names no value of the run (FLO-30)."""
        message = Message(
            dedup_key=f"approval:{task['id']}:unreachable",
            kind="unreachable",
            run_id=task["run_id"],
            step=task["step"],
            workflow=task["workflow"],
            folder=task["folder"],
            started_by=task["started_by"],
            data_class=DATA_CLASSES[-1],
            urgency="action",
            persons=sorted(set(persons) - {""}),
            groups=[],
            approval_task=task["id"],
        )
        return await self._record(con, message)

    async def held(self, con: asyncpg.Connection, run: HeldRun) -> Recorded:
        """A run held after the retries of its step (FL-41, FLO-31-A1): its
        responsible persons are told once per hold, inside the transaction
        of the hold. Responsible are the person who started the run and the
        person who submitted the release it runs on (for a run without a
        person, the only one). The built-in text carries no value of the run."""
        submitter = await con.fetchval(
            "SELECT submitter FROM flow_api.releases WHERE deployment_digest = $1"
            " ORDER BY id DESC LIMIT 1",
            run.deployment_digest,
        )
        message = Message(
            dedup_key=f"held:{run.run_id}:{run.hold}",
            kind="held",
            run_id=run.run_id,
            step=run.step,
            workflow=run.workflow,
            folder=run.folder,
            started_by=run.started_by,
            data_class=DATA_CLASSES[-1],
            urgency="action",
            persons=sorted({run.started_by, submitter or ""} - {""}),
            groups=[],
            origin_run=run.origin_run,
        )
        return await self._record(con, message)

    async def account_locked(  # noqa: PLR0913 - the facts of one halted run
        self,
        con: asyncpg.Connection,
        *,
        run_id: int,
        account: str,
        workflow: str,
        folder: str,
        deployment_digest: str,
    ) -> Recorded:
        """The service account of a run is no longer accepted by the IdP
        (FLO-28-A5): the persons responsible for the account (those who may
        assign it here) and the submitter of the release are told. flow-control
        records the notice in a transaction of its own right after the halt
        (also when the run was already halted); the deduplication key keeps it
        to one notice per run. The built-in text names no value of the run."""
        assigners = await con.fetch(
            "SELECT DISTINCT subject FROM flow_access.service_account_rights"
            " WHERE revoked_at IS NULL AND \"right\" = 'assign' AND kind = 'person'"
            " AND account = $1 AND ($2 = '' OR environment = $2)",
            account,
            self.environment,
        )
        submitter = await con.fetchval(
            "SELECT submitter FROM flow_api.releases WHERE deployment_digest = $1"
            " ORDER BY id DESC LIMIT 1",
            deployment_digest,
        )
        message = Message(
            dedup_key=f"account_locked:{run_id}",
            kind="account_locked",
            run_id=run_id,
            step="",
            workflow=workflow,
            folder=folder,
            started_by="",
            data_class=DATA_CLASSES[-1],
            urgency="action",
            persons=sorted({r["subject"] for r in assigners} | {submitter or ""} - {""}),
            groups=[],
        )
        return await self._record(con, message)

    async def owner_notice(  # noqa: PLR0913 - the facts of one notice
        self,
        con: asyncpg.Connection,
        *,
        kind: str,
        owner: str,
        workflow: str,
        folder: str,
        run_id: int = 0,
        day: str = "",
    ) -> Recorded:
        """A workflow that runs as its owner cannot go on (ADR 0214): the
        owner and the deputy of the workflow are told. ``owner_delegation_missing``
        has no run (``run_id`` 0) and is kept to one notice per workflow and
        ``day``; ``owner_reauth`` to one per run. The text names no value of
        the run."""
        if kind not in OWNER_NOTICES:
            raise ValueError(f"unknown owner notice {kind!r}")
        deputy = await con.fetchval(
            "SELECT deputy FROM flow_api.workflow_deputies WHERE workflow = $1", workflow
        )
        missing = kind == "owner_delegation_missing"
        key = f"{kind}:{workflow}:{day}" if missing else f"{kind}:{run_id}"
        message = Message(
            dedup_key=key,
            kind=kind,
            run_id=run_id,
            step="",
            workflow=workflow,
            folder=folder,
            started_by=owner,
            data_class=DATA_CLASSES[-1],
            urgency="action",
            persons=sorted({owner, deputy or ""} - {""}),
            groups=[],
        )
        return await self._record(con, message)

    async def release_submitted(  # noqa: PLR0913 - the facts of one submission
        self,
        con: asyncpg.Connection,
        *,
        release: int,
        workflow: str,
        folder: str,
        submitter: str,
        persons: Iterable[str],
        groups: Iterable[str],
        exclude: Iterable[str] = (),
    ) -> Recorded:
        """A version was submitted (issue 189): the persons who can decide
        an open decision of it are told, once per release, with the way to
        its page. The text names the workflow and nothing of the version."""
        message = Message(
            dedup_key=f"release:{release}",
            kind="release",
            run_id=0,
            step="",
            workflow=workflow,
            folder=folder,
            started_by=submitter,
            data_class=DATA_CLASSES[-1],
            urgency="action",
            persons=sorted(set(persons)),
            groups=sorted(set(groups)),
            exclude=frozenset(exclude),
            release=release,
        )
        return await self._record(con, message)

    async def release_waiting(  # noqa: PLR0913 - the facts of one escalation
        self,
        con: asyncpg.Connection,
        *,
        release: int,
        slot: str,
        workflow: str,
        folder: str,
        submitter: str,
        persons: Iterable[str],
        groups: Iterable[str],
        roles: Iterable[str],
        exclude: Iterable[str] = (),
    ) -> Recorded:
        """A decision of a submitted version was escalated (ADR 0059, issue
        189): who can decide it and the roles it went to are reminded, once
        per release and slot, with the way to the page of the release."""
        message = Message(
            dedup_key=f"release:{release}:waiting:{slot}",
            kind="release_waiting",
            run_id=0,
            step="",
            workflow=workflow,
            folder=folder,
            started_by=submitter,
            data_class=DATA_CLASSES[-1],
            urgency="action",
            persons=sorted(set(persons)),
            groups=sorted(set(groups)),
            roles=sorted(set(roles)),
            exclude=frozenset(exclude),
            release=release,
        )
        return await self._record(con, message)

    async def trace_debug_waits(
        self,
        con: asyncpg.Connection,
        *,
        request: int,
        workflow: str,
        folder: str,
        persons: set[str],
    ) -> Recorded:
        """Debug of a workflow was asked for (ADR 0246): exactly the ``persons``
        who can release it are told, once per request. Neither the person who
        asked nor the reason is named."""
        message = Message(
            dedup_key=f"trace_debug:{request}",
            kind="trace_debug",
            run_id=0,
            step="",
            workflow=workflow,
            folder=folder,
            started_by="",
            data_class=DATA_CLASSES[-1],
            urgency="action",
            persons=sorted(persons),
            groups=[],
            no_deputies=True,
        )
        return await self._record(con, message)

    async def task_closed(self, con: asyncpg.Connection, task: Mapping[str, Any]) -> Recorded:
        """The notice that a decided task is done, to the persons it was
        assigned to, over webhook channels only (``task.closed``, ADR 0150).
        It carries the way to the task and no decision."""
        message = Message(
            dedup_key=f"approval:{task['id']}:closed",
            kind="closed",
            run_id=task["run_id"],
            step=task["step"],
            workflow=task["workflow"],
            folder=task["folder"],
            started_by=task["started_by"],
            data_class=DATA_CLASSES[-1],
            urgency="info",
            persons=sorted(task["persons"]),
            groups=sorted(task["groups"]),
            roles=sorted(_task_roles(task)),
            approval_task=task["id"],
            exclude=frozenset({task["started_by"]}) - {""},
            webhook_only=True,
        )
        return await self._record(con, message)

    async def _resolve(
        self, con: asyncpg.Connection, message: Message
    ) -> tuple[list[str], int, int]:
        """Active persons of the directory the message names, how many named
        values name nobody, and how many named roles the directory cannot
        expand: where it records no roles of active persons (SCIM, roles
        NULL) only their token says who holds a role, so such a person is
        never told by role (no widening; addendum to ADR 0077)."""
        named = await con.fetch(
            "SELECT person_id FROM flow_directory.persons"
            " WHERE active AND person_id = ANY($1::text[])",
            message.persons,
        )
        members = await con.fetch(
            "SELECT person_id FROM flow_directory.persons p WHERE p.active"
            " AND (EXISTS (SELECT 1 FROM flow_directory.memberships m"
            "  WHERE m.person_id = p.person_id AND (m.group_name = ANY($1::text[])"
            "   OR regexp_replace(m.group_name, '^.*/', '') = ANY($2::text[])))"
            " OR coalesce(p.roles, '{}') && $3::text[])",
            [g for g in message.groups if g.startswith("/")],
            [g for g in message.groups if not g.startswith("/")],
            message.roles,
        )
        known = {r["person_id"] for r in named}
        found = (known | {r["person_id"] for r in members}) - message.exclude
        unchecked = 0
        if message.roles and await con.fetchval(
            "SELECT EXISTS (SELECT 1 FROM flow_directory.persons WHERE active AND roles IS NULL)"
        ):
            unchecked = len(set(message.roles))
        return sorted(found), len(set(message.persons) - known), unchecked

    async def _deputies(
        self, con: asyncpg.Connection, message: Message, persons: list[str]
    ) -> list[str]:
        """The deputies of the persons told (ADR 0058, ADR 0086): who is
        named in a delegation in force that covers the folder of the
        workflow. One hop: the deputy of a deputy is not told, and nobody is
        told twice, so two persons who name each other end here."""
        if not persons or message.no_deputies:
            return []
        folder = "/" + message.folder.strip("/")
        rows = await con.fetch(
            "SELECT DISTINCT g.delegate FROM flow_access.delegations g"
            " JOIN flow_directory.persons p ON p.person_id = g.delegate AND p.active"
            " WHERE g.delegator = ANY($1::text[]) AND g.ended_at IS NULL AND g.until > $2"
            " AND g.valid_from <= $2 AND ($3 = '' OR g.environment = $3)"
            " AND (g.folder = '/' OR g.folder = $4"
            "  OR left($4, length(g.folder) + 1) = g.folder || '/')",
            persons,
            self.clock(),
            self.environment,
            folder,
        )
        return sorted({r["delegate"] for r in rows} - set(persons) - message.exclude)

    async def _record(
        self, con: asyncpg.Connection, message: Message, cap: int | None = None
    ) -> Recorded:
        # One writer per run and its chain: the cap and the dedup key see a
        # consistent state.
        chain = message.origin_run or message.run_id
        await con.execute(
            "SELECT pg_advisory_xact_lock(hashtext('flow-notify:' || ($1::bigint)::text))",
            chain,
        )
        existing = await con.fetchrow(
            "SELECT id, recipients, undeliverable FROM flow_api.notifications WHERE dedup_key = $1",
            message.dedup_key,
        )
        if existing is not None:
            return Recorded(
                existing["id"], existing["recipients"], existing["undeliverable"], False
            )
        if cap is not None:
            # The runs of a chain share one cap: a retry from the failed
            # step is no way around it.
            count = await con.fetchval(
                "SELECT count(*) FROM flow_api.notifications"
                " WHERE (run_id = $1 OR origin_run = $1) AND kind = 'step'",
                chain,
            )
            if count >= cap:
                raise NotifyError("FLOW-NOTIFY-RUN-CAP", f"at most {cap} notifications per run")
        persons, unresolved, unchecked = await self._resolve(con, message)
        if len(persons) > self.recipients_max:
            raise NotifyError(
                "FLOW-NOTIFY-RECIPIENT-LIMIT", f"at most {self.recipients_max} recipients"
            )
        warnings: list[dict[str, Any]] = []
        if unresolved:
            warnings.append({"code": "unresolved", "count": unresolved})
        outbound = [
            dict(r)
            for r in await con.fetch(
                "SELECT name, kind, max_data_class, external FROM flow_api.notification_channels"
                " WHERE enabled ORDER BY name"
            )
        ]
        outbound, unavailable = _chosen(message, outbound)
        if unavailable:
            warnings.append({"code": "channel_unavailable"})
        undeliverable = bool(unresolved) or unavailable
        kind, recipients = message.kind, len(persons)
        deputies = await self._deputies(con, message, persons)
        if deputies:
            warnings.append({"code": "deputy", "count": len(deputies)})
        if unchecked:
            warnings.append({"code": "roles_unchecked", "count": unchecked})
        if not persons and message.webhook_only:
            # Nobody to update: no row at all.
            return Recorded(0, 0, False, False)
        # A task for a role the directory cannot expand is on the task list of
        # every person whose token holds the role: nobody is told by name and
        # that is no task nobody got.
        quiet = bool(unchecked) and message.approval_task is not None
        if not persons and not quiet:
            # Never silent: the starter is told on the task list.
            warnings.append({"code": "no_recipient"})
            undeliverable = True
            persons = [message.started_by] if message.started_by else []
            outbound = []
            # A held run keeps its own text: it is no approval nobody got.
            kind = (
                kind
                if kind
                in (
                    "step",
                    "held",
                    "account_locked",
                    "unreachable",
                    "release",
                    "release_waiting",
                    *OWNER_NOTICES,
                )
                else "unreached"
            )
            log.warning("notification of run %s reached nobody", message.run_id)
        now = self.clock()
        notification: int = await con.fetchval(
            "INSERT INTO flow_api.notifications (dedup_key, kind, run_id, step, workflow, folder,"
            " started_by, data_class, urgency, subject, body, approval_task, recipients,"
            " undeliverable, warnings, created_at, origin_run, release_id)"
            " VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16, $17,"
            " $18)"
            " RETURNING id",
            message.dedup_key,
            kind,
            message.run_id,
            message.step[:1000],
            message.workflow,
            message.folder,
            message.started_by,
            message.data_class,
            message.urgency,
            message.subject,
            message.body,
            message.approval_task,
            recipients,
            False,
            warnings,
            now,
            message.origin_run,
            message.release,
        )
        told = [*((p, False) for p in persons), *((d, True) for d in deputies)]
        gaps = [
            missing
            for person, deputy in told
            if (
                missing := await self._deliveries(
                    con, notification, person, message, outbound, now, deputy=deputy
                )
            )
            # A deputy is told on top; a channel that misses one fails no step.
            and not deputy
        ]
        undeliverable = undeliverable or bool(gaps)
        # Nobody found: the starter is told on the task list only, on purpose.
        why = [{"code": c, "count": gaps.count(c)} for c in (NO_CHANNEL, NO_ADDRESS) if c in gaps]
        if why and recipients:
            await con.execute(
                "UPDATE flow_api.notifications SET warnings = warnings || $2 WHERE id = $1",
                notification,
                why,
            )
        if undeliverable:
            await con.execute(
                "UPDATE flow_api.notifications SET undeliverable = true WHERE id = $1",
                notification,
            )
        return Recorded(notification, recipients, undeliverable, True)

    async def _deliveries(  # noqa: PLR0913, PLR0917 - one person of one message
        self,
        con: asyncpg.Connection,
        notification: int,
        person: str,
        message: Message,
        outbound: list[dict[str, Any]],
        now: dt.datetime,
        *,
        deputy: bool = False,
    ) -> str:
        """The rows of one person; why no outbound channel reaches them
        (:data:`NO_CHANNEL`, :data:`NO_ADDRESS`), else "". Only the message
        of a step misses a channel: a task is on the page of the tasks, and
        a step that names the task list asks for nothing else.

        A deputy gets the message of a step as a pointer on every channel: it
        was written to the person they stand in for (ADR 0119)."""
        veiled = deputy and message.kind == "step"
        insert = (
            "INSERT INTO flow_api.notification_deliveries (notification_id, person_id, channel,"
            " mode, state, not_before, error, created_at, updated_at, digest)"
            " VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $8, $9)"
        )
        mode = "pointer" if veiled else "full"
        if not message.webhook_only:
            await con.execute(
                insert, notification, person, TASKLIST, mode, "sent", now, None, now, False
            )
        if (
            self.prefs is not None
            and message.channel is None
            and not message.webhook_only
            and message.kind != "completed"
        ):
            return await self._preferred(
                con, self.prefs, notification, person, message, outbound, now, veiled
            )
        prefs = await con.fetchrow(
            "SELECT channels, mute_info, quiet_hours, digest"
            " FROM flow_api.notification_preferences WHERE person_id = $1",
            person,
        )
        calendar = None
        if prefs is not None and (prefs["quiet_hours"] or prefs["digest"] != "off"):
            # Quiet hours and the digest follow the calendar of the folder (ADR 0119).
            calendar = await notify_schedule.calendar_of(con, message.folder, self.calendar)
        chosen = outbound
        # A person who turned the channels off for information is no gap; an
        # installation without any, or without the chosen ones, is.
        asks = message.kind == "step" and message.channel is None
        muted = False
        if message.kind == "completed":
            # The answer the person asked for in the conversation: it goes
            # where they asked, whatever the channels for other messages.
            pass
        elif prefs is not None and message.urgency == "info" and prefs["mute_info"]:
            chosen, muted = [], True
        elif prefs is not None and prefs["channels"]:
            by_name = {c["name"]: c for c in outbound}
            chosen = [by_name[n] for n in prefs["channels"] if n in by_name]
        elif prefs is not None and prefs["channels"] is not None and message.urgency == "info":
            chosen, muted = [], True
        # A call for action is never muted: with an empty list every channel is used.
        missing = NO_CHANNEL if asks and not chosen and not (muted and outbound) else ""
        for channel in chosen:
            # Only mail needs an address; a webhook names the person (ADR 0119).
            by_mail = channel["kind"] == "mail"
            reached = not by_mail or bool(
                await con.fetchval(
                    "SELECT mail FROM flow_api.notification_addresses WHERE person_id = $1", person
                )
            )
            due, digest = now, False
            if calendar is not None and prefs is not None and reached:
                due, digest = notify_schedule.due(
                    calendar,
                    now,
                    urgency=message.urgency,
                    quiet=prefs["quiet_hours"],
                    # The digest is one mail; other channels send each message.
                    digest=prefs["digest"] if by_mail else "off",
                )
            pointer = _pointer(message, channel, veiled)
            state, error = ("pending", None) if reached else ("failed", "no_address")
            missing = missing if reached else NO_ADDRESS
            await con.execute(
                insert,
                notification,
                person,
                channel["name"],
                "pointer" if pointer else "full",
                state,
                due,
                error,
                now,
                digest,
            )
        return missing

    async def _preferred(  # noqa: PLR0913, PLR0917 - one person of one message
        self,
        con: asyncpg.Connection,
        reader: core_prefs.PrefsReader,
        notification: int,
        person: str,
        message: Message,
        outbound: list[dict[str, Any]],
        now: dt.datetime,
        veiled: bool,
    ) -> str:
        """The rows of one person after the preference from the core (FL-25):
        the preferred channel when its quiet hours end, the fallback channel
        ``fallback_after`` later. Without an answer of ``prefs`` the defaults
        of a person who never saved apply; the task list has the entry
        either way. Why no outbound channel can reach the person, else "";
        for a message that is no step a missing channel is no gap."""
        available = core_channels(outbound, self.conversation_channel)
        pref = await reader.get(person) or core_prefs.default(
            assistant="chat_window" in available, zone=self.calendar.tz
        )
        plan = core_prefs.routes(pref, available, now, message.urgency)
        if plan.reason is not None:
            warning = [{"code": plan.reason}]
            await con.execute(
                "UPDATE flow_api.notifications SET warnings = warnings || $2"
                " WHERE id = $1 AND NOT warnings @> $2",
                notification,
                warning,
            )
        by_name = {c["name"]: c for c in outbound}
        first: tuple[int, bool, dt.datetime] | None = None
        reached_any = False
        for route in (plan.first, plan.fallback):
            if route is None:
                continue
            channel = by_name[route.channel]
            reached = channel["kind"] != "mail" or bool(
                await con.fetchval(
                    "SELECT mail FROM flow_api.notification_addresses WHERE person_id = $1", person
                )
            )
            due = route.due
            if first is not None and not first[1]:
                # The preferred channel cannot reach the person: no waiting.
                due = first[2]
            delivery: int = await con.fetchval(
                "INSERT INTO flow_api.notification_deliveries (notification_id, person_id,"
                " channel, mode, state, not_before, error, created_at, updated_at, digest,"
                " fallback_of, fallback_reason)"
                " VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $8, false, $9, $10) RETURNING id",
                notification,
                person,
                channel["name"],
                "pointer" if _pointer(message, channel, veiled) else "full",
                "pending" if reached else "failed",
                due,
                None if reached else "no_address",
                now,
                None if first is None else first[0],
                None if first is None else (NO_REACTION if first[1] else "no_address"),
            )
            if not reached:
                await self._chain(
                    con,
                    "notification.failed",
                    {
                        "id": delivery,
                        "notification_id": notification,
                        "channel": channel["name"],
                        "run_id": message.run_id,
                        "attempts": 0,
                    },
                    "no_address",
                )
            reached_any = reached_any or reached
            if first is None:
                first = (delivery, reached, due)
        if plan.first is None:
            return NO_CHANNEL if message.kind == "step" else ""
        return "" if reached_any else NO_ADDRESS

    async def settle(self) -> int:
        """Open deliveries of approval tasks that are decided or closed, of
        persons who voted, and of requests for debug that are released, turned
        down or ended are suppressed: nobody is asked for a decision that is no
        longer theirs."""
        done: int = await self.pool.fetchval(
            "WITH s AS (UPDATE flow_api.notification_deliveries d SET state = 'suppressed',"
            " updated_at = $1 FROM flow_api.notifications n, flow_api.approval_tasks t"
            " WHERE d.notification_id = n.id AND t.id = n.approval_task AND n.kind <> 'unreached'"
            " AND (d.state = 'held' OR (d.state = 'pending' AND d.lease_until IS NULL)"
            "  OR (d.channel = 'tasklist' AND d.state = 'sent'))"
            # The notice that a task is done is about the closed task itself.
            " AND n.kind <> 'closed'"
            " AND (t.state <> 'open' OR EXISTS (SELECT 1 FROM flow_api.approval_votes v"
            "  WHERE v.task_id = t.id AND d.person_id IN (v.person, v.deputy))) RETURNING 1)"
            " SELECT count(*) FROM s",
            self.clock(),
        )
        asked: int = await self.pool.fetchval(
            "WITH s AS (UPDATE flow_api.notification_deliveries d SET state = 'suppressed',"
            " updated_at = $1 FROM flow_api.notifications n, flow_api.trace_debug t"
            " WHERE d.notification_id = n.id AND n.kind = 'trace_debug'"
            " AND n.dedup_key = 'trace_debug:' || t.id"
            " AND (t.approved_at IS NOT NULL OR t.ended_at IS NOT NULL)"
            " AND (d.state = 'held' OR (d.state = 'pending' AND d.lease_until IS NULL)"
            "  OR (d.channel = 'tasklist' AND d.state = 'sent')) RETURNING 1)"
            " SELECT count(*) FROM s",
            self.clock(),
        )
        return done + asked

    # -- delivery through a worker ---------------------------------------------------

    async def claim(self, worker: str, limit: int = CLAIM_MAX) -> list[dict[str, Any]]:
        """Deliveries that are due, leased to ``worker``: the call of the
        channel's provider action, rendered for the person."""
        now = self.clock()
        jobs: list[dict[str, Any]] = []
        async with self.pool.acquire() as con, con.transaction():
            rows = await con.fetch(
                "SELECT d.id AS delivery, d.person_id, d.channel, d.mode, d.attempts, d.round,"
                " d.digest, d.fallback_reason, c.kind AS channel_kind, c.internal_target,"
                " c.connection, c.enabled, a.mail, p.locale, dp.active, n.id, n.kind,"
                " n.run_id, n.workflow, n.subject, n.body, n.approval_task, n.release_id,"
                " n.urgency,"
                " (SELECT t.state FROM flow_api.notification_deliveries t"
                "  WHERE t.notification_id = d.notification_id AND t.person_id = d.person_id"
                "  AND t.channel = 'tasklist') AS seen"
                " FROM flow_api.notification_deliveries d"
                " JOIN flow_api.notifications n ON n.id = d.notification_id"
                " LEFT JOIN flow_api.notification_channels c ON c.name = d.channel"
                " LEFT JOIN flow_api.notification_addresses a ON a.person_id = d.person_id"
                " LEFT JOIN flow_api.notification_preferences p ON p.person_id = d.person_id"
                " LEFT JOIN flow_directory.persons dp ON dp.person_id = d.person_id"
                " WHERE d.state = 'pending' AND d.channel <> 'tasklist' AND d.not_before <= $1"
                " AND d.lease_until IS NULL ORDER BY d.not_before, d.id LIMIT $2"
                " FOR UPDATE OF d SKIP LOCKED",
                now,
                max(1, min(limit, CLAIM_MAX)),
            )
            # A run restricted since (Art. 18): what still waits leaves as a
            # pointer, without the title and the text of the step.
            held = await restricted_runs(con, {r["run_id"] for r in rows})
            joined: set[int] = set()
            for row in rows:
                if row["delivery"] in joined:
                    continue
                if await self._ended(con, row, now):
                    continue
                locale = row["locale"] or self.locale
                mode = "pointer" if row["run_id"] in held else row["mode"]
                subject, text, href = render(row, mode, locale, self.base_url, self.own_urls)
                kit_mail_input: dict[str, str] | None = None
                if row["channel_kind"] == "mail" and self.installation and not row["digest"]:
                    kit_mail_input = await self._kit_mail(con, row, locale, href, now)
                    if kit_mail_input is None:
                        continue
                token = secrets.token_urlsafe(32)
                until = now + dt.timedelta(seconds=self.lease_s)
                await con.execute(
                    "UPDATE flow_api.notification_deliveries SET attempts = attempts + 1,"
                    " lease_until = $2, lease_hash = $3, worker = $4, updated_at = $5"
                    " WHERE id = $1",
                    row["delivery"],
                    until,
                    _token_hash(token),
                    worker[:255],
                    now,
                )
                text = f"{text}\n\n{href}"
                others = (
                    await notify_schedule.join(
                        con,
                        row,
                        now=now,
                        until=until,
                        lease_hash=_token_hash(token),
                        worker=worker,
                    )
                    if row["digest"]
                    else []
                )
                if others:
                    # One message for all of them: titles and links (ADR 0119).
                    joined.update(o["delivery"] for o in others)
                    items = [(subject, href)]
                    held_too = await restricted_runs(con, {o["run_id"] for o in others})
                    for other in others:
                        mode = "pointer" if other["run_id"] in held_too else other["mode"]
                        title, _, link = render(other, mode, locale, self.base_url, self.own_urls)
                        items.append((title, link))
                    subject, text = notify_schedule.digest_message(items, locale)
                job = {
                    "id": row["delivery"],
                    "token": token,
                    "notification": row["id"],
                    "run_id": row["run_id"],
                    "attempt": row["attempts"] + 1,
                    # Names one send: a delivery sent again is a new call.
                    "execution": f"notify:{row['delivery']}.{row['round']}",
                    "channel": row["channel"],
                    "connection": row["connection"],
                }
                if row["channel_kind"] == "mail":
                    job |= {
                        "provider": MAIL_PROVIDER,
                        "action": "send",
                        "input": {"to": [row["mail"]]}
                        | (kit_mail_input or {"subject": subject, "text": text}),
                    }
                else:
                    job |= {
                        "provider": WEBHOOK_PROVIDER,
                        "action": "event",
                        "input": self._event(row, subject, href, now),
                    }
                    if row["internal_target"] is not None:
                        # The address a second person approved for this
                        # channel (ADR 0120); the provider must list it too.
                        job["internal_target"] = row["internal_target"]
                jobs.append(job)
        return jobs

    async def _ended(
        self, con: asyncpg.Connection, row: Mapping[str, Any], now: dt.datetime
    ) -> bool:
        """A due delivery that is not sent; True once it is ended."""
        if row["channel_kind"] is None or not row["enabled"]:
            await self._end(con, row["delivery"], "held", "channel_disabled", now)
            return True
        if row["fallback_reason"] == NO_REACTION and row["seen"] in ("read", "suppressed"):
            # The person opened the task, or it is decided: the fallback
            # channel has nothing to add (PLT-84).
            await self._end(con, row["delivery"], "suppressed", REACTED, now)
            return True
        if not row["active"]:
            # Locked or gone since the message was recorded (SE-26).
            await self._end(con, row["delivery"], "failed", "person_inactive", now)
            return True
        if row["channel_kind"] == "mail" and row["mail"] is None:
            await self._end(con, row["delivery"], "failed", "no_address", now)
            await self._chain(con, "notification.failed", _claimed(row), "no_address")
            await self._release(con, _claimed(row), "no_address", now)
            return True
        return False

    async def _kit_mail(
        self,
        con: asyncpg.Connection,
        row: Mapping[str, Any],
        locale: str,
        href: str,
        now: dt.datetime,
    ) -> dict[str, str] | None:
        """The mail of the kit for a delivery; None once it is ended because
        the kit refuses a value (the fallback channel takes over)."""
        try:
            return mail_message(
                row,
                locale,
                href,
                installation=self.installation,
                notifications_url=self.notifications_url,
            )
        except kit_mail.MailInputError as exc:
            log.warning("mail of delivery %s not built: %s", row["delivery"], exc)
            await self._end(con, row["delivery"], "failed", MAIL_TEMPLATE, now)
            await self._chain(con, "notification.failed", _claimed(row), MAIL_TEMPLATE)
            await self._release(con, _claimed(row), MAIL_TEMPLATE, now)
            return None

    def _event(
        self, row: Mapping[str, Any], title: str, href: str, now: dt.datetime
    ) -> dict[str, Any]:
        """The event of one delivery over a webhook channel: who is told,
        the title and the link that needs sign-in. Never the text of a step;
        the title follows the pointer rule of the channel. The id stays the
        same when the delivery is sent again, so the receiver can tell."""
        data = {
            "notification": row["id"],
            "kind": row["kind"],
            "person": row["person_id"],
            "title": title,
            "urgency": row["urgency"],
            "link": href,
        }
        if row["kind"] in EVENTS:
            # The link leads to the task or the run; nothing in the event
            # decides anything (KE-28).
            data["event"] = EVENTS[row["kind"]]
        if row["approval_task"] is not None and row["kind"] in EVENTS:
            data["task"] = row["approval_task"]
        return {
            "id": f"flow-notification-{row['delivery']}",
            "type": EVENT_TYPE,
            "source": self.base_url.rstrip("/") + "/notifications",
            "time": now.isoformat(),
            "data": data,
        }

    @staticmethod
    async def _end(
        con: asyncpg.Connection, delivery: int, state: str, error: str | None, now: dt.datetime
    ) -> None:
        await con.execute(
            "UPDATE flow_api.notification_deliveries SET state = $2, error = $3, updated_at = $4,"
            " lease_until = NULL, lease_hash = NULL WHERE id = $1",
            delivery,
            state,
            error,
            now,
        )

    async def report(self, delivery: int, token: str, outcome: str, error: str = "") -> bool:
        """The outcome of a claimed delivery; False when the lease is no
        longer the reporter's (expired, suppressed, erased)."""
        now = self.clock()
        async with self.pool.acquire() as con, con.transaction():
            row = await con.fetchrow(
                "SELECT d.id, d.notification_id, d.channel, d.attempts, d.state, d.lease_hash,"
                " n.run_id, (SELECT c.kind FROM flow_api.notification_channels c"
                " WHERE c.name = d.channel) AS channel_kind"
                " FROM flow_api.notification_deliveries d"
                " JOIN flow_api.notifications n ON n.id = d.notification_id"
                " WHERE d.id = $1 FOR UPDATE OF d",
                delivery,
            )
            if (
                row is None
                or row["state"] != "pending"
                or row["lease_hash"] is None
                or not secrets.compare_digest(bytes(row["lease_hash"]), _token_hash(token))
            ):
                return False
            # A digest is one message: its deliveries share the outcome (ADR 0119).
            group = [
                row,
                *await con.fetch(
                    "SELECT d.id, d.notification_id, d.channel, d.attempts, n.run_id"
                    " FROM flow_api.notification_deliveries d"
                    " JOIN flow_api.notifications n ON n.id = d.notification_id"
                    " WHERE d.digest_lead = $1 AND d.state = 'pending' AND d.lease_hash = $2"
                    " ORDER BY d.id FOR UPDATE OF d",
                    delivery,
                    row["lease_hash"],
                ),
            ]
            if outcome == "ok":
                for one in group:
                    await self._end(con, one["id"], "sent", None, now)
                    await self._chain(con, "notification.sent", one, None)
                return True
            reason = error if _ERROR.match(error) else outcome
            reason = reason if _ERROR.match(reason) else "permanent"
            if reason == "auth" and row["channel_kind"] == "webhook":
                reason = SIGNATURE_REFUSED
            # Every delivery of the group hands over to its own fallback;
            # deliveries after the core preference are never in a digest
            # today, but a member is never left waiting for its delay.
            released = [await self._release(con, one, reason, now) for one in group]
            if any(released):
                # The preferred channel is down: the fallback channel takes
                # over now instead of after the retries (FLO-38-A3).
                for one in group:
                    await self._end(con, one["id"], "failed", reason, now)
                    await self._chain(con, "notification.failed", one, reason)
                return True
            if outcome in RETRIED and row["attempts"] < self.max_attempts:
                # Nothing was handed over: again later, with a growing pause.
                pause = min(BACKOFF_S * 2 ** (row["attempts"] - 1), BACKOFF_MAX_S)
                await con.execute(
                    "UPDATE flow_api.notification_deliveries SET not_before = $2, error = $3,"
                    " lease_until = NULL, lease_hash = NULL, digest_lead = NULL, updated_at = $4"
                    " WHERE id = ANY($1::bigint[])",
                    [one["id"] for one in group],
                    now + dt.timedelta(seconds=pause),
                    reason,
                    now,
                )
                return True
            for one in group:
                await self._end(con, one["id"], "failed", reason, now)
                await self._chain(con, "notification.failed", one, reason)
                if reason == UNKNOWN_PERSON and row["channel_kind"] == "webhook":
                    await self._fall_back(con, one["id"], reason, now)
        return True

    async def _release(
        self, con: asyncpg.Connection, row: Mapping[str, Any], reason: str, now: dt.datetime
    ) -> bool:
        """The waiting delivery over the fallback channel of the core
        preference becomes due now and names why (ADR 0153)."""
        released = await con.fetch(
            "UPDATE flow_api.notification_deliveries SET not_before = least(not_before, $3),"
            " fallback_reason = $2, updated_at = $3 WHERE fallback_of = $1 AND state = 'pending'"
            " AND lease_until IS NULL AND fallback_reason = $4"
            " RETURNING id, notification_id, channel, attempts",
            row["id"],
            reason,
            now,
            NO_REACTION,
        )
        for one in released:
            await self._chain(
                con, "notification.fallback", {**dict(one), "run_id": row["run_id"]}, reason
            )
        return bool(released)

    async def _fall_back(
        self, con: asyncpg.Connection, delivery: int, reason: str, now: dt.datetime
    ) -> None:
        """FLO-39-A4: the receiver does not know the person (for example who
        never opened the assistant). No notice is lost: the next enabled mail
        channel of the person that has no delivery of this message yet gets
        one; without such a channel the entry on the task list is what
        reaches them. Either way the delivery log names the reason."""
        failed = await con.fetchrow(
            "SELECT d.id, d.notification_id, d.person_id, d.channel, d.attempts, n.run_id,"
            " n.kind, n.data_class FROM flow_api.notification_deliveries d"
            " JOIN flow_api.notifications n ON n.id = d.notification_id WHERE d.id = $1",
            delivery,
        )
        if failed is None:
            return
        nxt = await con.fetchrow(
            "SELECT c.name, c.max_data_class, c.external FROM flow_api.notification_channels c"
            " WHERE c.enabled AND c.kind = 'mail' AND NOT EXISTS (SELECT 1"
            "  FROM flow_api.notification_deliveries o WHERE o.notification_id = $1"
            "  AND o.person_id = $2 AND o.channel = c.name) ORDER BY c.name LIMIT 1",
            failed["notification_id"],
            failed["person_id"],
        )
        if nxt is None:
            await self._chain(
                con, "notification.fallback", {**dict(failed), "channel": TASKLIST}, reason
            )
            return
        reached = await con.fetchval(
            "SELECT mail FROM flow_api.notification_addresses WHERE person_id = $1",
            failed["person_id"],
        )
        pointer = failed["kind"] not in TEXT_KINDS or above(
            failed["data_class"], text_ceiling(nxt["max_data_class"], nxt["external"])
        )
        new_id = await con.fetchval(
            "INSERT INTO flow_api.notification_deliveries (notification_id, person_id, channel,"
            " mode, state, not_before, error, created_at, updated_at, digest, fallback_of,"
            " fallback_reason) VALUES ($1, $2, $3, $4, $5, $6, $7, $6, $6, false, $8, $9)"
            " RETURNING id",
            failed["notification_id"],
            failed["person_id"],
            nxt["name"],
            "pointer" if pointer else "full",
            "pending" if reached else "failed",
            now,
            None if reached else "no_address",
            delivery,
            reason,
        )
        await self._chain(
            con,
            "notification.fallback",
            {**dict(failed), "id": new_id, "channel": nxt["name"], "attempts": 0},
            reason,
        )

    @staticmethod
    async def _chain(
        con: asyncpg.Connection, action: str, row: Mapping[str, Any], error: str | None
    ) -> None:
        """SE-60: sent and failed deliveries, without text, person or address."""
        detail: dict[str, Any] = {
            "delivery": row["id"],
            "channel": row["channel"],
            "run_id": row["run_id"],
            "attempts": row["attempts"],
        }
        if error:
            detail["error"] = error
        await governance.append(
            con,
            action,
            object_kind="notification",
            object_id=str(row["notification_id"]),
            actor=ACTOR,
            detail=detail,
        )

    async def sweep(self) -> dict[str, int]:
        """Deliveries whose lease ran out without a report: the outcome is
        unknown, and an action that is at most once is not repeated."""
        now = self.clock()
        async with self.pool.acquire() as con, con.transaction():
            rows = await con.fetch(
                "UPDATE flow_api.notification_deliveries d SET state = 'failed',"
                " error = 'unknown_outcome', lease_until = NULL, lease_hash = NULL,"
                " updated_at = $1 FROM flow_api.notifications n WHERE n.id = d.notification_id"
                " AND d.state = 'pending' AND d.lease_until < $1"
                " RETURNING d.id, d.notification_id, d.channel, d.attempts, n.run_id",
                now,
            )
            for row in rows:
                await self._chain(con, "notification.failed", row, "unknown_outcome")
        return {"expired": len(rows)}

    # -- operators -------------------------------------------------------------------

    async def listing(self, state: str = "failed", limit: int = LIST_MAX) -> list[dict[str, Any]]:
        """Deliveries in ``state``, newest first; never subject or text."""
        rows = await self.pool.fetch(
            "SELECT d.id, d.notification_id AS notification,"  # noqa: S608 - constant
            " d.person_id AS person, d.channel,"
            f" {_STATE} AS state, d.mode, d.attempts, d.error, d.fallback_of, d.fallback_reason,"
            " d.updated_at, n.kind, n.urgency, n.run_id,"
            " n.workflow, n.folder, n.started_by FROM flow_api.notification_deliveries d"
            " JOIN flow_api.notifications n ON n.id = d.notification_id"
            f" WHERE {_STATE} = $1 ORDER BY d.id LIMIT $2",
            state,
            max(1, min(limit, LIST_MAX)),
        )
        return [dict(r) for r in rows]

    async def delivery(self, delivery: int) -> dict[str, Any] | None:
        row = await self.pool.fetchrow(
            "SELECT d.id, d.state, d.channel, n.run_id, n.folder, n.started_by"
            " FROM flow_api.notification_deliveries d"
            " JOIN flow_api.notifications n ON n.id = d.notification_id WHERE d.id = $1",
            delivery,
        )
        return None if row is None else dict(row)

    async def redeliver(self, delivery: int, *, actor: str) -> dict[str, Any]:
        """A failed or held delivery is due again, with a fresh count of attempts."""
        now = self.clock()
        async with self.pool.acquire() as con, con.transaction():
            row = await con.fetchrow(
                "UPDATE flow_api.notification_deliveries d SET state = 'pending', attempts = 0,"
                " round = d.round + 1,"
                " error = NULL, not_before = $2, lease_until = NULL, lease_hash = NULL,"
                " updated_at = $2 FROM flow_api.notifications n WHERE n.id = d.notification_id"
                " AND d.id = $1 AND d.state IN ('failed', 'held') AND d.channel <> 'tasklist'"
                " AND n.erased_at IS NULL RETURNING d.id, d.notification_id, d.channel",
                delivery,
                now,
            )
            if row is None:
                raise NotifyError("FLOW-NOTIFY-NOT-REDELIVERABLE", f"delivery {delivery}")
            await governance.append(
                con,
                "notification.redelivered",
                object_kind="notification",
                object_id=str(row["notification_id"]),
                actor=actor,
                detail={"delivery": row["id"], "channel": row["channel"]},
            )
        return {"id": delivery, "state": "pending"}

    # -- the person ------------------------------------------------------------------

    async def channel_exists(self) -> bool:
        """Whether any outbound channel is turned on in this installation."""
        return bool(
            await self.pool.fetchval(
                "SELECT EXISTS (SELECT 1 FROM flow_api.notification_channels WHERE enabled)"
            )
        )

    async def unreached(self, run_id: int) -> list[dict[str, Any]]:
        """The messages of the steps of a run that, when they were recorded,
        had no way to everyone they name: step and reasons as codes, never a
        person, a number or a text. The run page says so in plain words. It
        is no proof of delivery: what a channel does later is not in it."""
        rows = await self.pool.fetch(
            "SELECT step, warnings FROM flow_api.notifications"
            " WHERE run_id = $1 AND kind = 'step' AND undeliverable ORDER BY id",
            run_id,
        )
        return [
            {
                "step": r["step"],
                "reasons": [w["code"] for w in r["warnings"] if w["code"] in UNREACHED],
            }
            for r in rows
        ]

    async def mine(
        self,
        person: str,
        *,
        unread: bool = False,
        limit: int = 50,
        only: int | None = None,
        sees_run: Callable[[int], Awaitable[bool]] | None = None,
        restricted: Callable[[Iterable[int]], Awaitable[frozenset[int]]] | None = None,
        tasks: bool = True,
        before: int | None = None,
    ) -> list[dict[str, Any]]:
        """What the task list holds for the person, newest first; ``only``
        one message of theirs, ``before`` the ones older than a message,
        without ``tasks`` none of :data:`TASK_KINDS`. The starter of a run
        gets a message that reached nobody (``nobody_reached``), with its
        text only where ``sees_run`` says that they see the data of the run.
        The runs ``restricted`` names (Art. 18) show no text to anyone."""
        if not person:
            return []
        rows = await self.pool.fetch(
            "SELECT n.id, n.kind, n.urgency, n.workflow, n.folder, n.run_id, n.subject, n.body,"
            " n.approval_task, n.release_id, n.created_at, n.warnings, n.recipients,"
            " d.state, d.mode,"
            " p.locale,"
            " ARRAY(SELECT o.channel FROM flow_api.notification_deliveries o"
            "  WHERE o.notification_id = n.id AND o.person_id = d.person_id"
            "  AND o.state = 'failed' ORDER BY o.channel) AS failed_channels"
            " FROM flow_api.notification_deliveries d"
            " JOIN flow_api.notifications n ON n.id = d.notification_id"
            " LEFT JOIN flow_api.notification_preferences p ON p.person_id = d.person_id"
            " WHERE d.person_id = $1 AND d.channel = 'tasklist'"
            " AND d.state = ANY($2::text[]) AND ($4::bigint IS NULL OR n.id = $4)"
            " AND ($5::bigint IS NULL OR n.id < $5) AND n.kind <> ALL($6::text[])"
            " ORDER BY n.id DESC LIMIT $3",
            person,
            ["sent"] if unread else ["sent", "read"],
            max(1, min(limit, LIST_MAX)),
            only,
            before,
            [] if tasks else list(TASK_KINDS),
        )
        held = await restricted({r["run_id"] for r in rows}) if restricted is not None else ()
        out = []
        for row in rows:
            nobody = row["recipients"] == 0 and row["kind"] == "step"
            mode = row["mode"]
            hidden = nobody and sees_run is not None and not await sees_run(row["run_id"])
            if hidden or row["run_id"] in held:
                mode = "pointer"
            subject, text, href = render(
                row,
                mode,
                row["locale"] or self.locale,
                own_urls=(self.base_url, *self.own_urls),
            )
            out.append(
                {
                    "id": row["id"],
                    "kind": row["kind"],
                    "urgency": row["urgency"],
                    "title": subject,
                    "text": text,
                    "href": href,
                    "workflow": row["workflow"],
                    "folder": row["folder"],
                    "run_id": row["run_id"],
                    "created_at": row["created_at"].isoformat(),
                    "read": row["state"] == "read",
                    "nobody_reached": nobody,
                    # The title and text are the built-in ones of a pointer.
                    "withheld": mode != "full" and row["kind"] in TEXT_KINDS,
                    "warnings": [w["code"] for w in row["warnings"]],
                    # Never silent: the outbound channels that did not reach
                    # the person; the entry here stays (ADR 0119).
                    "failed_channels": list(row["failed_channels"]),
                }
            )
        return out

    async def unread(self, person: str) -> int:
        """How many messages the person has not opened, tasks left out; at
        most :data:`UNREAD_MAX`, so the count of a full list stays quick."""
        found: int = await self.pool.fetchval(
            "SELECT count(*) FROM (SELECT 1 FROM flow_api.notification_deliveries d"
            " JOIN flow_api.notifications n ON n.id = d.notification_id"
            " WHERE d.person_id = $1 AND d.channel = 'tasklist' AND d.state = 'sent'"
            " AND n.kind <> ALL($2::text[]) LIMIT $3) x",
            person,
            list(TASK_KINDS),
            UNREAD_MAX,
        )
        return found

    async def mark_read(self, person: str, notification: int) -> bool:
        done = await self.pool.fetchval(
            "UPDATE flow_api.notification_deliveries SET state = 'read', updated_at = $3"
            " WHERE notification_id = $1 AND person_id = $2 AND channel = 'tasklist'"
            " AND state IN ('sent', 'read') RETURNING true",
            notification,
            person,
            self.clock(),
        )
        return bool(done)

    async def preferences(self, person: str) -> dict[str, Any]:
        prefs, _etag = await self.tagged_preferences(person)
        return prefs

    async def tagged_preferences(self, person: str) -> tuple[dict[str, Any], str]:
        """The preferences and their entity tag (ADR 0124)."""
        row = await self.pool.fetchrow(_PREFERENCES, person)
        enabled = [c["name"] for c in await self.channels() if c["enabled"]]
        return self._shown(row, enabled), preferences_etag(row)

    def _shown(self, row: Mapping[str, Any] | None, enabled: list[str]) -> dict[str, Any]:
        if self.core_decides:
            # Set in My area of the platform: not shown as Flow's (FLO-38-A5).
            return {
                "locale": (row["locale"] if row is not None else None) or self.locale,
                "always": ["action", "urgent"],
                "set_in_core": list(CORE_DECIDED),
            }
        return {
            "channels": enabled if row is None or row["channels"] is None else row["channels"],
            "mute_info": False if row is None else row["mute_info"],
            "locale": (row["locale"] if row is not None else None) or self.locale,
            "quiet_hours": False if row is None else row["quiet_hours"],
            "digest": "off" if row is None else row["digest"],
            "available": enabled,
            # A call for action is never muted (ADR 0113).
            "always": ["action", "urgent"],
        }

    async def set_preferences(
        self, person: str, prefs: Mapping[str, Any], if_match: str | None = None
    ) -> dict[str, Any]:
        """Replace the preferences. With ``if_match`` only while the stored
        ones still carry that tag (or any, ``*``); the check and the write
        hold one lock per person (ADR 0124). The answer carries the new tag
        under ``etag``. While the core decides (:attr:`core_decides`) only
        the language is Flow's: a value of :data:`CORE_DECIDED` is refused
        and the stored ones stay as they are."""
        if self.core_decides and (named := [k for k in CORE_DECIDED if k in prefs]):
            raise NotifyError(
                "FLOW-API-INVALID-REQUEST",
                f"{', '.join(named)}: set in My area of the platform, not in Flow",
            )
        channels, locale = prefs.get("channels"), prefs.get("locale")
        mute = prefs.get("mute_info", False)
        quiet, digest = prefs.get("quiet_hours", False), prefs.get("digest", "off")
        if not person or not isinstance(mute, bool) or locale not in (None, *LOCALES):
            raise NotifyError("FLOW-API-INVALID-REQUEST", "mute_info is a flag, locale de or en")
        if not isinstance(quiet, bool) or digest not in notify_schedule.DIGESTS:
            raise NotifyError(
                "FLOW-API-INVALID-REQUEST", "quiet_hours is a flag, digest off or daily"
            )
        if channels is not None:
            known = {c["name"] for c in await self.channels()}
            if (
                not isinstance(channels, list)
                or len(channels) != len(set(map(str, channels)))
                or not all(isinstance(c, str) and c in known for c in channels)
            ):
                raise NotifyError("FLOW-NOTIFY-CHANNEL-INVALID", "channels of the installation")
        async with self.pool.acquire() as con, con.transaction():
            await con.execute(
                "SELECT pg_advisory_xact_lock(hashtext('flow.preferences/' || $1))", person
            )
            if if_match is not None and not etag_matches(
                if_match, preferences_etag(await con.fetchrow(_PREFERENCES, person))
            ):
                raise NotifyError("FLOW-ME-SETTINGS-STALE", "changed since it was read")
            if self.core_decides:
                await con.execute(
                    "INSERT INTO flow_api.notification_preferences (person_id, locale)"
                    " VALUES ($1, $2) ON CONFLICT (person_id) DO UPDATE SET locale = $2,"
                    " updated_at = clock_timestamp()",
                    person,
                    locale,
                )
            else:
                await con.execute(
                    "INSERT INTO flow_api.notification_preferences (person_id, channels, mute_info,"
                    " locale, quiet_hours, digest) VALUES ($1, $2, $3, $4, $5, $6)"
                    " ON CONFLICT (person_id) DO UPDATE SET channels = $2, mute_info = $3,"
                    " locale = $4, quiet_hours = $5, digest = $6, updated_at = clock_timestamp()",
                    person,
                    channels,
                    mute,
                    locale,
                    quiet,
                    digest,
                )
        shown, etag = await self.tagged_preferences(person)
        return {**shown, "etag": etag}


_PREFERENCES = (
    "SELECT channels, mute_info, locale, quiet_hours, digest"
    " FROM flow_api.notification_preferences WHERE person_id = $1"
)


def preferences_etag(row: Mapping[str, Any] | None) -> str:
    """Strong entity tag of the stored preferences of a person (ADR 0124):
    a digest of what is stored, so it changes with every change and never
    with the installation's channels."""
    stored = (
        None
        if row is None
        else [
            row["channels"] if row["channels"] is None else list(row["channels"]),
            row["mute_info"],
            row["locale"],
            row["quiet_hours"],
            row["digest"],
        ]
    )
    digest = hashlib.sha256(repr(["preferences/1", stored]).encode()).hexdigest()
    return f'"{digest[:32]}"'


def etag_matches(header: str, current: str) -> bool:
    """``If-Match``: ``*`` or a list of strong tags, one of them current."""
    tags = [t.strip() for t in header.split(",") if t.strip()]
    return "*" in tags or current in tags


# -- lifecycle of the data (ADR 0087, ADR 0088) ------------------------------------------


async def erase_run(con: asyncpg.Connection | asyncpg.Pool, run_id: int) -> None:
    """Subject and text are run data: they go with the payload of the run,
    and nothing of it is sent afterwards."""
    await con.execute(
        "UPDATE flow_api.notifications SET subject = NULL, body = NULL, started_by = '',"
        " erased_at = coalesce(erased_at, clock_timestamp()) WHERE run_id = $1",
        run_id,
    )
    await con.execute(
        "UPDATE flow_api.notification_deliveries d SET state = 'suppressed',"
        " lease_until = NULL, lease_hash = NULL, updated_at = clock_timestamp()"
        " FROM flow_api.notifications n WHERE n.id = d.notification_id AND n.run_id = $1"
        " AND d.state IN ('pending', 'held')",
        run_id,
    )


async def drop_runs(con: asyncpg.Connection | asyncpg.Pool, run_ids: list[int]) -> None:
    await con.execute(
        "DELETE FROM flow_api.notifications WHERE run_id = ANY($1::bigint[])", run_ids
    )


async def of_person(pool: asyncpg.Pool, person: str, limit: int) -> dict[str, list[Any]]:
    """What the notification tables hold about a person (Art. 15)."""
    deliveries = await pool.fetch(
        f"SELECT d.notification_id, d.channel, {_STATE} AS state,"  # noqa: S608 - constant
        " d.mode, d.attempts, d.error,"
        " d.created_at, d.updated_at, n.kind, n.workflow, n.run_id, n.subject, n.body"
        " FROM flow_api.notification_deliveries d"
        " JOIN flow_api.notifications n ON n.id = d.notification_id"
        " WHERE d.person_id = $1 ORDER BY d.id LIMIT $2",
        person,
        limit,
    )
    settings = await pool.fetch(
        "SELECT p.channels, p.mute_info, p.locale, p.quiet_hours, p.digest, a.mail"
        " FROM (SELECT $1::text AS person_id) x"
        " LEFT JOIN flow_api.notification_preferences p USING (person_id)"
        " LEFT JOIN flow_api.notification_addresses a USING (person_id)"
        " WHERE p.person_id IS NOT NULL OR a.person_id IS NOT NULL",
        person,
    )
    return {
        "notifications": [dict(r) for r in deliveries],
        "notification_settings": [dict(r) for r in settings],
    }


async def erase_deliveries(con: asyncpg.Connection | asyncpg.Pool, person: str) -> int:
    """The deliveries to a person, sent or not: what the person deletes in
    the personal area (ADR 0142). The notification belongs to the run."""
    gone: int = await con.fetchval(
        "WITH d AS (DELETE FROM flow_api.notification_deliveries WHERE person_id = $1"
        " RETURNING 1) SELECT count(*) FROM d",
        person,
    )
    return gone


async def erase_person(con: asyncpg.Connection | asyncpg.Pool, person: str) -> int:
    """Deliveries, address and preferences of a person (Art. 17). The
    notification itself belongs to the run and goes with it."""
    gone = await erase_deliveries(con, person)
    await con.execute("DELETE FROM flow_api.notification_addresses WHERE person_id = $1", person)
    await con.execute("DELETE FROM flow_api.notification_preferences WHERE person_id = $1", person)
    return gone
