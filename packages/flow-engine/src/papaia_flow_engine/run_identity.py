"""Named identity of a run (FL-14, D-06; FLO-28, PLT-15).

Every run acts either as a named person or as a declared service account of
Flow; a start without one of them creates no run. The record names

* ``trigger``: how the run was started;
* ``identity_kind``: ``person`` or ``service``;
* ``subject``: the person's ``sub``, or the service account
  ``svc-flow-<purpose>``; never empty and never a collective value such as
  ``system``;
* ``initiator``: who caused the start (``module_azp`` and ``sub``), for
  example ``papaia-studio-gateway`` acting for a person. It is a fact about
  the start, never an identity the run acts as.

A document owner named in an event is data of the event and never becomes
the identity (FLO-28-A6). A refused identity never falls back to another
one: the caller sees a plain message and no run exists.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

TRIGGERS = ("manual", "form", "webhook", "schedule", "event", "module", "assistant")
IDENTITY_KINDS = ("person", "service")
# Triggers that never carry a person: such runs need a service account.
SERVICE_ONLY_TRIGGERS = frozenset({"schedule", "event"})

# Service accounts of Flow follow the naming register: one account per
# purpose, ``svc-flow-<purpose>`` (V-12, ISB-B18).
SERVICE_ACCOUNT_PREFIX = "svc-flow-"
SERVICE_ACCOUNT = re.compile(r"^svc-flow-[a-z][a-z0-9-]{0,53}$")
# The account of runs started by events of add-ons (ADR 0123, ADR 0133).
EVENTS_ACCOUNT = "svc-flow-events"

# Values that name nobody in particular; a run never acts as one of them.
COLLECTIVE = frozenset(
    {
        "system",
        "flow",
        "service",
        "services",
        "admin",
        "administrator",
        "root",
        "anonymous",
        "unknown",
        "nobody",
        "everyone",
        "all",
        "default",
        "none",
        "null",
    }
)
SUBJECT_MAX = 255
AZP_MAX = 255
_PRINTABLE = re.compile(r"^[\x21-\x7e]+$")
_FIELDS = frozenset({"trigger", "identity_kind", "subject", "initiator_azp", "initiator_sub"})

MISSING = "FLOW-RUN-IDENTITY-MISSING"
SCHEDULE_NO_SA = "FLOW-SCHEDULE-NO-SA"
EVENT_NO_SA = "FLOW-EVENT-NO-SA"
# A run as the owner (ADR 0214): started by hand only by the owner; started
# by itself only while the owner holds an active delegation.
OWNER_ONLY = "FLOW-OWNER-ONLY"
OWNER_DELEGATION_MISSING = "FLOW-OWNER-DELEGATION-MISSING"

# Plain text of the refusals (FLO-28-A2); the error catalogue holds cause and
# next step in German and English.
TEXT = {
    MISSING: (
        "Dieser Lauf hat keine benannte Identität und wird nicht gestartet.",
        "This run has no named identity and is not started.",
    ),
    SCHEDULE_NO_SA: (
        "Zeitgesteuerte Abläufe brauchen ein Dienstkonto.",
        "Scheduled workflows need a service account.",
    ),
    EVENT_NO_SA: (
        "Abläufe, die von selbst starten, laufen unter einem Dienstkonto.",
        "Workflows that start by themselves run under a service account.",
    ),
    OWNER_ONLY: (
        "Dieser Ablauf läuft unter dem Konto seiner Eigentümerin oder seines Eigentümers;"
        " nur diese Person startet ihn von Hand.",
        "This workflow runs under its owner's account; only the owner starts it by hand.",
    ),
    OWNER_DELEGATION_MISSING: (
        "Der Ablauf startet nicht: seine Eigentümerin oder sein Eigentümer hat keine gültige"
        " Vollmacht für Abläufe.",
        "The workflow does not start: its owner holds no valid delegation for workflows.",
    ),
}


class RunIdentityError(ValueError):
    """A start without a named identity; no run is created."""

    def __init__(self, code: str, reason: str) -> None:
        self.code = code
        self.reason = reason
        self.text_de, self.text_en = TEXT[code]
        super().__init__(f"{code}: {self.text_en} ({reason})")


def missing_code(trigger: str) -> str:
    """The code of a start without a service account for ``trigger``."""
    if trigger == "schedule":
        return SCHEDULE_NO_SA
    if trigger == "event":
        return EVENT_NO_SA
    return MISSING


def is_service_account(name: object) -> bool:
    return isinstance(name, str) and SERVICE_ACCOUNT.match(name) is not None


def _named(value: object) -> bool:
    return (
        isinstance(value, str)
        and 0 < len(value) <= SUBJECT_MAX
        and _PRINTABLE.match(value) is not None
        and value.casefold() not in COLLECTIVE
    )


@dataclass(frozen=True)
class RunIdentity:
    trigger: str
    identity_kind: str
    subject: str
    initiator_azp: str = ""
    initiator_sub: str = ""

    def __post_init__(self) -> None:
        if self.trigger not in TRIGGERS:
            raise RunIdentityError(MISSING, "unknown trigger")
        code = missing_code(self.trigger)
        if self.identity_kind not in IDENTITY_KINDS:
            raise RunIdentityError(code, "identity_kind is person or service")
        if not _named(self.subject):
            raise RunIdentityError(code, "subject is empty or names nobody")
        if self.identity_kind == "service":
            if not is_service_account(self.subject):
                raise RunIdentityError(code, "a service account is named svc-flow-<purpose>")
        # A schedule or an event acts as a person only as the owner of the
        # workflow (ADR 0214); for_run and the table check the mode.
        elif self.subject.startswith(SERVICE_ACCOUNT_PREFIX):
            raise RunIdentityError(code, "a person is not a service account")
        for name in ("initiator_azp", "initiator_sub"):
            value = getattr(self, name)
            if not isinstance(value, str) or len(value) > AZP_MAX:
                raise RunIdentityError(code, f"{name} is text of at most {AZP_MAX} characters")
            if value and _PRINTABLE.match(value) is None:
                raise RunIdentityError(code, f"{name} holds printable characters only")

    @classmethod
    def of(cls, value: object, trigger: str = "manual") -> RunIdentity:
        """The identity of a start from its record or its plain form (the
        command socket carries it as an object); unknown fields are refused."""
        if isinstance(value, RunIdentity):
            return value
        if not isinstance(value, dict):
            raise RunIdentityError(missing_code(trigger), "no run identity")
        unknown = set(value) - _FIELDS
        if unknown:
            raise RunIdentityError(MISSING, f"unknown fields {sorted(unknown)}")
        try:
            return cls(**value)
        except TypeError as exc:
            raise RunIdentityError(MISSING, "trigger, identity_kind and subject") from exc

    @classmethod
    def from_record(cls, record: object) -> RunIdentity:
        """The identity a run shows (:meth:`as_record`) as a record again; a
        run without one gives none."""
        if not isinstance(record, dict):
            raise RunIdentityError(MISSING, "the run names no identity")
        initiator = record.get("initiator")
        initiator = initiator if isinstance(initiator, dict) else {}
        return cls.of(
            {
                "trigger": record.get("trigger"),
                "identity_kind": record.get("identity_kind"),
                "subject": record.get("subject"),
                "initiator_azp": initiator.get("module_azp", ""),
                "initiator_sub": initiator.get("sub", ""),
            }
        )

    def as_record(self) -> dict[str, Any]:
        """The identity as the run shows it (D-06)."""
        return {
            "trigger": self.trigger,
            "identity_kind": self.identity_kind,
            "subject": self.subject,
            "initiator": {"module_azp": self.initiator_azp, "sub": self.initiator_sub},
        }


def for_run(
    trigger: str,
    run_mode: str,
    *,
    service_account: object = None,
    person: str = "",
    owner: str = "",
    initiator_azp: str = "",
    initiator_sub: str = "",
) -> RunIdentity:
    """The identity of a run of mode ``run_mode`` (``run_as.mode``) started
    by ``trigger``: the declared service account of a ``service`` run, the
    starting person of a ``caller`` run, the owner of the active release of
    an ``owner`` run (ADR 0214), who alone may also start it by hand.
    Anything else is refused; there is no fallback to another identity."""
    code = missing_code(trigger)
    if run_mode == "service":
        if not is_service_account(service_account):
            raise RunIdentityError(code, "no declared service account")
        kind, subject = "service", str(service_account)
    elif run_mode == "caller":
        if trigger in SERVICE_ONLY_TRIGGERS:
            raise RunIdentityError(code, f"a {trigger} run never acts as a person")
        if not person:
            raise RunIdentityError(code, "no person started the run")
        kind, subject = "person", person
    elif run_mode == "owner":
        if not owner or owner.startswith(SERVICE_ACCOUNT_PREFIX):
            raise RunIdentityError(code, "the workflow names no owner")
        if trigger not in SERVICE_ONLY_TRIGGERS and person != owner:
            raise RunIdentityError(OWNER_ONLY, "only the owner starts a run as the owner")
        kind, subject = "person", owner
    else:
        raise RunIdentityError(code, f"run mode {run_mode!r} names no identity")
    return RunIdentity(
        trigger=trigger,
        identity_kind=kind,
        subject=subject,
        initiator_azp=initiator_azp,
        initiator_sub=initiator_sub,
    )
