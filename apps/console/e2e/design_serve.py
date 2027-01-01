"""Console with synthetic data for the kit's browser checks (design check, screenshots).

`pk-conform --design` and the screenshots of a pull request need the pages of
the console in a browser with a signed-in person and something on them. This
starts, on loopback only, the test issuer of the sign-in tests and flow-api's
console gateway (``papaia_flow_services.console``) serving the built console
from ``dist/``, with a stand-in API behind it that checks the bearer token as
flow-api does (audience ``flow``, a ``flow-*`` role) and answers the read
routes of the pages with fixed synthetic data. It signs Dana (``flow-admin``,
so the administration pages show; ``--person carla`` for the page without
access) in once through the code flow and writes the session cookie as a
Playwright storage state. Tests only: the issuer gives
any listed person a token, the keys are generated per start.

``--data`` chooses what the stand-in API answers, so every page can be looked
at in each of its states: ``full`` (default; the design job) the synthetic
workflows, runs, tasks and forms below, ``empty`` the same routes with nothing
in them (and no run or approval with the sample ids), ``failing`` 503 on every
route but the probe ``/api/v1/me/tasks/summary`` (Flow cannot be reached).

    uv run --locked python apps/console/e2e/design_serve.py --port PORT \
        --storage-state FILE [--data full|empty|failing]
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlsplit

import httpx
import uvicorn
from cryptography.hazmat.primitives.asymmetric import ec
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from papaia_flow_contract_core.context import ContextAssertions
from papaia_flow_services import block_catalogue
from papaia_flow_services.console import SESSION_COOKIE, Console, ConsoleConfig
from papaia_flow_services.oidc import Jwks, OidcVerifier, TokenError

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[2] / "packages" / "flow-services" / "tests"))

import console_issuer  # noqa: E402
from console_issuer import ISSUER, ConsoleIssuer, Person  # noqa: E402

HOST = "127.0.0.1"
PERSONS = ("dana", "carla")
DATA = ("full", "empty", "failing")
CONTACT = "IT-Service, Telefon 100"
INSTALLATION = "Musterfirma"
SUFFIX = "Testinstallation"
# A route of flow-api every person with a flow role may read: the warm-up call
# after the sign-in, and the one route the data set ``failing`` still answers.
PROBE = "/api/v1/me/tasks/summary"


def _both(de: str, en: str) -> dict[str, str]:
    return {"de": de, "en": en}


# Synthetic data of the read routes, in the shapes the console reads.
LIBRARY = {
    "workflows": [
        {
            "workflow": "leave-request",
            "title": "Urlaubsantrag",
            "description": "Antrag stellen, Vorgesetzte geben frei, Personal erhält Kopie.",
            "status": "active",
            "triggers": ["form@1"],
            "last_run": {"run_id": 7, "state": "completed", "started_at": "2026-11-20T08:00:00Z"},
            "owner": "u-dana",
            "owner_name": "Dana Dietrich",
            "folder": "Personal",
        },
        {
            "workflow": "invoice-check",
            "title": "Rechnungsprüfung",
            "description": "Eingehende Rechnungen prüfen und zur Zahlung freigeben.",
            "status": "in_review",
            "triggers": ["schedule/cron@1"],
            "last_run": None,
            "owner": "u-dana",
            "owner_name": "Dana Dietrich",
            "folder": "Finanzen",
        },
        {
            "workflow": "weekly-overview",
            "title": "Wochenübersicht",
            "description": "Jeden Montag eine Übersicht der offenen Aufgaben senden.",
            "status": "active",
            "triggers": ["schedule/cron@1"],
            "last_run": None,
            "owner": "u-anna",
            "owner_name": "Anna Albrecht",
            "folder": "",
        },
    ],
    "folders": ["Finanzen", "Personal"],
}
TEMPLATES = {
    "templates": [
        {
            "template": "leave-request",
            "title": _both("Urlaubsantrag", "Leave request"),
            "description": _both(
                "Ein Formular, eine Freigabe, eine Nachricht.", "A form, an approval, a message."
            ),
        },
        {
            "template": "invoice-check",
            "title": _both("Rechnungsprüfung", "Invoice check"),
            "description": _both(
                "Rechnungen prüfen und freigeben lassen.", "Check invoices and have them approved."
            ),
            "locked": {
                "reason": _both(
                    "Braucht eine Verbindung zur Buchhaltung.",
                    "Needs a connection to accounting.",
                )
            },
        },
    ]
}
FORMS = {
    "forms": [
        {
            "workflow": "leave-request",
            "title": "Urlaubsantrag",
            "description": "Urlaub beantragen; die Freigabe kommt per Nachricht.",
            "fields": [
                {"name": "from", "label": "Erster Urlaubstag", "kind": "date", "required": True},
                {"name": "to", "label": "Letzter Urlaubstag", "kind": "date", "required": True},
            ],
        }
    ]
}
ACCOUNTS = {
    "service_accounts": [
        {
            "account": "svc-flow-accounting",
            "purpose": "Liest Rechnungen aus der Buchhaltung.",
            "responsible": ["Dana Dietrich"],
            "targets": ["accounting"],
            "workflows": [{"workflow": "invoice-check"}],
        }
    ]
}
SETTINGS = {
    "connected_services": {
        "mode": "standalone",
        "services": [
            {
                "id": "mail",
                "text": _both("Mail: verbunden", "Mail: connected"),
            }
        ],
    },
    # The settings of a release in force (FLO-58-A2).
    "approvals": {"four_eyes": "off", "release_at_install": "on"},
}
# A version the author reviewed while four eyes were off ("selbst geprüft").
RELEASE = {
    "id": 12,
    "workflow": "leave-request",
    "state": "approved",
    "slots": ["reviewer"],
    "submitter": "P-anna",
    "created_at": "2026-11-20T08:00:00+00:00",
    "activated_at": None,
    "change_note": "",
    "decisions": [
        {
            "slot": "reviewer",
            "person": "P-anna",
            "decision": "approve",
            "reason": None,
            "decided_at": "2026-11-20T09:00:00+00:00",
            "selbstfreigabe": True,
        }
    ],
    "review": {
        "changes": [{"kind": "step_added", "name": "Ablegen"}],
        "compare": {
            "lines": [
                {"op": "=", "text": "kind: Workflow"},
                {"op": "+", "text": "  - id: file"},
            ],
            "cut": False,
        },
        # Steps that read a model answer (FLO-45-A9): the notice of the review.
        "model_dependent": [
            {"step": "Ergebnis prüfen", "models": ["Antrag lesen"]},
            {"step": "Team informieren", "models": ["Antrag lesen"]},
        ],
        "version_before": "1.0",
    },
    "self_review": False,
}
TASKS = [
    {
        "format": "papaia.task-item/1",
        "id": "flow:approval:1",
        "source": "flow",
        "kind": "run_approval",
        "title": _both("Urlaubsantrag von Ben freigeben", "Approve Ben's leave request"),
        "href": "/tasks/approvals/1",
        "due_at": "2026-12-02T09:00:00+00:00",
        "created_at": "2026-11-20T08:00:00+00:00",
    }
]
# The run of the sample id 7 (check_design.SAMPLE_IDS): it failed at a writing
# step after three attempts, so the view shows the error block and the actions.
RUN = {
    "run_id": 7,
    "workflow": "leave-request",
    "workflow_title": "Urlaubsantrag",
    "state": "failed",
    # The active version of the versions page below.
    "version": "1.2",
    "started_at": "2026-11-20T08:00:00Z",
    "origin": {"trigger": "form", "module": None},
    "identity": {"kind": "service", "subject": "svc-flow-hr", "name": "svc-flow-hr"},
    "payload_view": "redacted",
    "input": {"from": "2026-12-21", "to": "2026-12-31"},
    "output": None,
    "steps": [
        {
            "id": "antrag-lesen",
            "status": "succeeded",
            "attempts": 1,
            "duration_s": 0.4,
            "identity": {"kind": "service", "subject": "svc-flow-hr", "name": "svc-flow-hr"},
        },
        {
            "id": "freigabe",
            "status": "succeeded",
            "attempts": 1,
            "duration_s": 3600,
            "identity": {"kind": "person", "subject": "u-dana", "name": "Dana Dietrich"},
        },
        {
            "id": "kalender-eintragen",
            "status": "failed",
            "attempts": 3,
            "duration_s": 12.5,
            "identity": {"kind": "service", "subject": "svc-flow-hr", "name": "svc-flow-hr"},
            "writes": True,
            "provider": "Kalender",
        },
    ],
    "problem": {
        "code": "FLOW-TARGET-UNREACHABLE",
        "attempts": 3,
        "next": "resume",
        "step": "kalender-eintragen",
    },
    "actions": ["resume", "cancel"],
    # The block structure of its version for the run tree (FLOW-066).
    "tree": {
        "triggers": [{"id": "antrag", "type": "form@1", "title": "Antrag"}],
        "steps": [
            {"id": "antrag-lesen", "type": "set@1", "title": "Antrag lesen"},
            {"id": "freigabe", "type": "approval@1", "title": "Freigabe der Leitung"},
            {
                "id": "eintragen",
                "type": "try@1",
                "title": "Eintragen mit Fehlerpfad",
                "steps": [
                    {
                        "id": "kalender-eintragen",
                        "type": "calendar/add_event@1",
                        "title": "Kalender",
                    }
                ],
                "catch": [
                    {
                        "id": "personal-informieren",
                        "type": "notify@1",
                        "title": "Personalabteilung informieren",
                    }
                ],
            },
        ],
    },
    # Dana holds flow-admin: flow-api has technical details of the run for her.
    "technical": True,
}
# The technical details of run 7 (GET /runs/7/details, flow-admin only): ids,
# attempts, timings and codes, never payload.
RUN_DETAILS = {
    "run_id": 7,
    "workflow": "leave-request",
    "folder": "/personal",
    "deployment_digest": "sha256:" + "3" * 64,
    "state": "failed",
    "position": 2,
    "wait_reason": None,
    "queue_state": None,
    "leased": False,
    "finished": True,
    "held": False,
    "hold_cause": None,
    "stuck_reason": None,
    "retry_of": None,
    "origin_run": None,
    "failed_step": "kalender-eintragen",
    "error_class": "retryable",
    "error_code": "HTTP-503",
    "correlation_id": "6f1c2d3e-4a5b-4c6d-8e7f-8091a2b3c4d5",
    "trace_id": "4bf92f3577b34da6a3ce929d0e0e4736",
    "started_at": "2026-11-20T08:00:00+00:00",
    "steps": [
        {
            "id": sid,
            "status": status,
            "type": kind,
            "provider": provider,
            "capability": capability,
            "attempts": attempts,
            "not_sent": 0,
            "started_at": start,
            "finished_at": end,
            "duration_s": duration,
            "error_class": "retryable" if status == "failed" else None,
            "error_code": "HTTP-503" if status == "failed" else None,
        }
        for sid, status, kind, provider, capability, attempts, start, end, duration in (
            (
                "antrag-lesen",
                "succeeded",
                "set@1",
                None,
                None,
                1,
                "2026-11-20T08:00:00+00:00",
                "2026-11-20T08:00:00+00:00",
                0.4,
            ),
            (
                "freigabe",
                "succeeded",
                "approval@1",
                None,
                None,
                1,
                "2026-11-20T08:00:01+00:00",
                "2026-11-20T09:00:01+00:00",
                3600,
            ),
            (
                "kalender-eintragen",
                "failed",
                "calendar/add_event@1",
                "calendar",
                "add_event",
                3,
                "2026-11-20T09:00:02+00:00",
                "2026-11-20T09:00:14+00:00",
                12.5,
            ),
        )
    ],
}
# The approval of the sample id 1, with a form step: one required field and
# one with a rule of its format (PLT-61-A9).
APPROVAL = {
    "task": 1,
    "run_id": 7,
    "workflow": "leave-request",
    "workflow_title": "Urlaubsantrag",
    "title": "Urlaubsantrag von Ben freigeben",
    "outcomes": ["approved", "rejected"],
    "due_at": "2026-12-02T09:00:00+00:00",
    "parameter_hash": "sha256:" + "0" * 64,
    # What Ben asks for: the values the step carries besides its own settings.
    "parameters": {
        "assignees": {"persons": ["u-dana"]},
        "outcomes": ["approved", "rejected"],
        "Zeitraum": "21.12.2026 bis 31.12.2026",
        "Arbeitstage": 7,
        "Grund": "Familienbesuch",
        "form": {
            "schema": {
                "type": "object",
                "required": ["substitute"],
                "properties": {
                    "substitute": {"type": "string", "title": "Vertretung", "maxLength": 80},
                    "note": {"type": "string", "title": "Hinweis an Ben", "maxLength": 200},
                },
            }
        },
    },
}


def _field(de: str, en: str, kind: str = "string", **more: Any) -> dict[str, Any]:
    return {"type": kind, "x-title": _both(de, en), **more}


def _source(
    name: str, triggers: list[dict[str, Any]], actions: list[dict[str, Any]]
) -> dict[str, Any]:
    """A provider manifest as an add-on declares it through the kit contract."""
    return {
        "name": name,
        "state": "accepted",
        "manifest": {
            "metadata": {"name": name},
            "spec": {
                "triggers": [{"version": 1, "config_schema": {}, **t} for t in triggers],
                "actions": [
                    {"version": 1, "effect": "write", "retry": "at_most_once", **a} for a in actions
                ],
            },
        },
    }


# The catalogue as this installation's flow-control answers it: every built-in
# block, a calendar provider and two add-ons connected through their links.
# Blocks that would not run here (no MCP server registered) come locked.
SOURCES = [
    _source(
        "calendar",
        [],
        [
            {
                "name": "add_event",
                "title": _both("Termin eintragen", "Add an event"),
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "calendar": _field("Kalender", "Calendar"),
                        "title": _field("Betreff", "Subject"),
                        "start": _field("Beginn", "Start", format="date"),
                        "end": _field("Ende", "End", format="date"),
                        "busy": _field("Als abwesend zeigen", "Show as away", "boolean"),
                    },
                    "required": ["calendar", "title", "start"],
                },
            }
        ],
    ),
    _source(
        "paperless",
        [
            {
                "name": "document_added",
                "title": _both("Dokument eingegangen", "Document received"),
                "events": [{"data_schema": {"type": "object"}}],
            }
        ],
        [
            {
                "name": "file_document",
                "title": _both("Dokument ablegen", "File a document"),
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "document": _field("Dokument", "Document"),
                        "correspondent": _field("Korrespondent", "Correspondent"),
                        "tags": _field("Schlagworte", "Tags"),
                    },
                    "required": ["document"],
                },
            },
            {
                "name": "find_documents",
                "title": _both("Dokumente suchen", "Find documents"),
                "input_schema": {
                    "type": "object",
                    "properties": {"query": _field("Suchbegriff", "Search term")},
                    "required": ["query"],
                },
            },
        ],
    ),
    _source(
        "crm",
        [
            {
                "name": "contact_created",
                "title": _both("Kontakt angelegt", "Contact created"),
                "events": [{"data_schema": {"type": "object"}}],
            },
            {
                "name": "deal_won",
                "title": _both("Auftrag gewonnen", "Deal won"),
                "events": [{"data_schema": {"type": "object"}}],
            },
        ],
        [
            {
                "name": "add_note",
                "title": _both("Notiz anlegen", "Add a note"),
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "record": _field("Datensatz", "Record"),
                        "text": _field("Text", "Text", **{"x-multiline": True}),
                    },
                    "required": ["record", "text"],
                },
            },
            {
                "name": "find_contact",
                "title": _both("Kontakt suchen", "Find a contact"),
                "effect": "read",
                "input_schema": {
                    "type": "object",
                    "properties": {"email": _field("E-Mail-Adresse", "Email address")},
                    "required": ["email"],
                },
            },
        ],
    ),
]
LINKS = [
    {"provider": name, "addon": addon, "state": "active", "approved_declaration": None, "held": []}
    for name, addon in (("paperless", "Paperless"), ("crm", "CRM"))
]
CATALOGUE = {"entries": block_catalogue.entries(SOURCES, LINKS)}
# The draft of the sample workflow in the editor, its lock held by Dana.
DRAFT = {
    "workflow": "leave-request",
    "folder": "personal",
    "state": "draft",
    "revision": "12",
    "etag": '"12"',
    "document": {
        "apiVersion": "flow.papaia/v1beta1",
        "kind": "Workflow",
        "metadata": {"name": "leave-request", "folder": "personal", "title": "Urlaubsantrag"},
        "spec": {
            "data_class": "internal",
            "run_as": {"mode": "caller"},
            "triggers": [{"id": "antrag", "type": "form@1", "title": "Antrag"}],
            "steps": [
                {
                    "id": "freigabe",
                    "type": "approval@1",
                    "title": "Freigabe der Leitung",
                    "assignees": {"roles": ["team-lead"]},
                    "outcomes": ["approve", "reject"],
                    "due": "3bd",
                },
                {
                    "id": "entscheidung",
                    "type": "switch@1",
                    "title": "Genehmigt?",
                    "cases": [
                        {
                            "when": "${steps.freigabe.output.decision == 'approve'}",
                            "steps": [
                                {
                                    "id": "kalender",
                                    "type": "calendar/add_event@1",
                                    "title": "Kalender",
                                    "input": {
                                        "calendar": "Team",
                                        "title": "Urlaub ${trigger.data.name}",
                                        "start": "${trigger.data.from}",
                                        "end": "${trigger.data.to}",
                                        "busy": True,
                                    },
                                    "timeout": "30s",
                                    "retry": {"max_attempts": 3, "backoff": "exponential"},
                                    "idempotency_key": "${run.id}",
                                },
                                {
                                    "id": "bescheid",
                                    "type": "llm@1",
                                    "title": "Bescheid formulieren",
                                    "model": "papaia-chat",
                                    "prompt": "Schreibe einen kurzen Bescheid.",
                                },
                                {
                                    "id": "ablage",
                                    "type": "paperless/file_document@1",
                                    "title": "Bescheid ablegen",
                                    "input": {"document": "${steps.bescheid.output.text}"},
                                },
                            ],
                        }
                    ],
                    "default": [
                        {
                            "id": "absage",
                            "type": "llm@1",
                            "title": "Absage formulieren",
                            "model": "papaia-chat",
                            "prompt": "Schreibe eine freundliche Absage.",
                        },
                    ],
                },
                {
                    "id": "tage",
                    "type": "for@1",
                    "title": "Für jeden Urlaubstag",
                    "items": "${trigger.data.days}",
                    "steps": [
                        {
                            "id": "uebersicht",
                            "type": "subflow@1",
                            "title": "Wochenübersicht aktualisieren",
                            "workflow": "weekly-overview",
                            "channel": "stable",
                        },
                    ],
                },
                {
                    "id": "fertig",
                    "type": "set@1",
                    "title": "Ergebnis festhalten",
                    "values": {"entscheidung": "${steps.freigabe.output.decision}"},
                },
            ],
        },
    },
    "lock": None,
}
LOCK = {
    "workflow": "leave-request",
    "lock": {"holder": "Dana Dietrich", "mine": True, "expires_at": "2026-11-20T08:02:00Z"},
}
# Runs of the list (GET /api/v1/runs, the run list of FLOW-052): the answer
# flow-api gives, from the fixture that flow-services' test_run_list.py builds
# with the endpoint's own function; one page, so no further page is offered.
LIST_FIXTURE = Path(__file__).resolve().parents[1] / "test/fixtures/run-list.json"
LISTED = json.loads(LIST_FIXTURE.read_text("utf-8"))
RUNS: list[dict[str, Any]] = LISTED["runs"]


def _listed_view(entry: dict[str, Any]) -> dict[str, Any]:
    """The run view of a listed run other than 7, so every link of the list
    opens a run: its header from the list entry, no steps of its own."""
    held = entry["state"] == "paused"
    return {
        "run_id": entry["run_id"],
        "workflow": entry["workflow"],
        "workflow_title": entry.get("workflow_title"),
        "state": entry["state"],
        "held": held,
        "wait_reason": entry.get("wait_reason"),
        "version": entry.get("version"),
        "started_at": entry["started_at"],
        "origin": {"trigger": "manual", "module": "flow-console"},
        "identity": entry.get("identity"),
        "payload_view": "redacted",
        "input": {},
        "output": None,
        "steps": [],
        "problem": None,
        "actions": ["cancel"] if not entry.get("finished") else [],
        "tree": None,
        "technical": False,
    }


LISTED_VIEWS: dict[str, Any] = {
    f"/api/v1/runs/{entry['run_id']}": _listed_view(entry)
    for entry in RUNS
    if entry["run_id"] != RUN["run_id"]
}
# Versions of the leave request with a restored number waiting for its review,
# one whose review rejected it (FLO-07-A3, ADR 0170) and the prefilled input
# of its test run (FL-05).
VERSIONS = {
    "workflow": "leave-request",
    "versions": [
        {
            "version": "1.4",
            "active": False,
            "draft": True,
            "rejected": False,
            "restored_from": "1.1",
            "change_note": "restored from version 1.1",
            "created_at": "2026-11-21T09:00:00+00:00",
        },
        {
            "version": "1.3",
            "active": False,
            "draft": False,
            "rejected": True,
            "restored_from": "1.0",
            "change_note": "restored from version 1.0",
            "created_at": "2026-11-18T09:00:00+00:00",
        },
        {
            "version": "1.2",
            "active": True,
            "draft": False,
            "restored_from": None,
            "change_note": "Kalender ergänzt",
            "created_at": "2026-11-10T09:00:00+00:00",
        },
        {
            "version": "1.1",
            "active": False,
            "draft": False,
            "restored_from": None,
            "change_note": "",
            "created_at": "2026-06-01T09:00:00+00:00",
        },
        {
            "version": "1.0",
            "active": False,
            "draft": False,
            "restored_from": None,
            "change_note": "",
            "created_at": "2025-01-01T09:00:00+00:00",
        },
    ],
}
# Figures of the leave request (#63) and of every workflow Dana may edit,
# for the versions page and the overview: 30 days, one of them failed.
FIGURES = {
    "workflow": "leave-request",
    "days": 30,
    "runs": 46,
    "succeeded": 41,
    "failed": 3,
    "open": 2,
    "failure_rate": 0.065,
    "median_seconds": 5400.0,
    "p90_seconds": 86400.0,
    "minutes_saved": 20,
    "hours_saved": 13.7,
    "enough": True,
    "steps": [
        {
            "step": "antrag-pruefen",
            "type": "llm/chat@1",
            "runs": 46,
            "median_seconds": 4.2,
            "p90_seconds": 9.8,
        },
        {
            "step": "freigabe",
            "type": "approval@1",
            "runs": 44,
            "median_seconds": 5100.0,
            "p90_seconds": 82000.0,
        },
        {
            "step": "personal-informieren",
            "type": "mail/send@1",
            "runs": 41,
            "median_seconds": 1.1,
            "p90_seconds": 2.0,
        },
    ],
    "versions": [
        {
            "version": "1.2",
            "runs": 30,
            "failed": 1,
            "failure_rate": 0.033,
            "median_seconds": 4800.0,
        },
        {
            "version": "1.1",
            "runs": 16,
            "failed": 2,
            "failure_rate": 0.125,
            "median_seconds": 6900.0,
        },
    ],
    "weeks": [
        {"week": "2026-10-26", "runs": 9, "failed": 1, "failure_rate": 0.111},
        {"week": "2026-11-02", "runs": 12, "failed": 1, "failure_rate": 0.083},
        {"week": "2026-11-09", "runs": 14, "failed": 1, "failure_rate": 0.071},
        {"week": "2026-11-16", "runs": 11, "failed": 0, "failure_rate": 0.0},
    ],
    "usage": {
        "runs_with_calls": 46,
        "tokens": 82800,
        "cost": 1.38,
        "tokens_per_run": 1800.0,
        "cost_per_run": 0.03,
    },
}
OVERALL = {
    **{
        k: v
        for k, v in FIGURES.items()
        if k not in ("workflow", "minutes_saved", "steps", "versions", "weeks", "usage")
    },
    "runs": 128,
    "succeeded": 117,
    "failed": 6,
    "open": 5,
    "failure_rate": 0.047,
    "median_seconds": None,
    "p90_seconds": None,
    "hours_saved": 31.5,
    "workflows": 4,
    # The columns of the library (#66 study); a share only from five runs.
    "each": [
        {"workflow": "invoice-check", "runs": 3, "failure_rate": None},
        {"workflow": "leave-request", "runs": 118, "failure_rate": 0.042},
        {"workflow": "weekly-overview", "runs": 7, "failure_rate": 0.143},
    ],
}
VERSION_1_0 = {
    "workflow": "leave-request",
    "version": "1.0",
    "restore_as": "1.5",
    "definition": "kind: Workflow\n",
    "restored_from": None,
}
SAMPLE = {
    "workflow": "leave-request",
    "trigger": "antrag",
    "input": {"von": "2026-05-12", "bis": "2026-05-12", "grund": "Urlaub"},
    "placeholders": ["bis", "von"],
}
# The administration pages of FLOW-063 with synthetic data: one connection
# shared with a group, one switch on a folder, two audit rows, and the
# notification settings of Mein Bereich in the standalone edition.
CONNECTIONS = {
    "connections": [
        {
            "name": "crm-read",
            "in_force": 2,
            "latest": 2,
            "state": "approved",
            "folder": "/sales",
            "provider": "http",
            "effect": "read",
            "hosts": ["crm.example.org:443"],
            "data_class": "internal",
            "use_rights": [{"id": 1, "kind": "group", "subject": "sales"}],
        }
    ]
}
HALT = {"stopped": False, "by": None, "notice": None, "switches": ["folder:sales"]}
AUDIT = {
    "retention": {"evidence_years": 10, "evidence_plain_years": 0},
    "audit": [
        {
            "at": "2026-11-20T08:05:00Z",
            "actor": "u-dana",
            "actor_name": "Dana Demir",
            "action": "kill_on",
            "scope": "folder:sales",
            "run": None,
            "result": "done",
            "reason": "Wartung",
        },
        {
            "at": "2026-11-20T08:03:00Z",
            "actor": "u-ben",
            "actor_name": "Ben Berger",
            "action": "approval.decided",
            "run": 7,
            "object": "approval_task/3",
            "result": "done",
        },
        {
            "at": "2026-11-20T08:00:00Z",
            "actor": "u-anna",
            "actor_name": "Anna Albrecht",
            "action": "run.started",
            "run": 7,
            "result": "done",
            "version": "sha256:" + "4" * 64,
            "version_number": "1.2",
            "reason": "form",
        },
    ],
}
MY_SETTINGS = {
    "groups": {
        "notifications": {
            "etag": '"0a1b2c3d"',
            "values": {
                "channels": ["mail"],
                "mute_info": False,
                "locale": "de",
                "quiet_hours": None,
            },
            "runtime": {
                "options": {"channels": [{"value": "mail", "title": {"de": "Mail", "en": "Mail"}}]}
            },
        },
        "deputies": {"count": 1},
    }
}
NOTICE = {
    "id": 5,
    "kind": "step",
    "urgency": "action",
    "title": "Zähler 12 hat einen neuen Stand",
    "text": "Der neue Stand ist 4711.\nBitte prüfen Sie ihn bis Freitag.",
    "href": "/notifications/5",
    "workflow": "meter-readings",
    "folder": "sales",
    "run_id": 7,
    "created_at": "2026-11-20T08:00:00+00:00",
    "read": True,
    "warnings": [],
    "failed_channels": [],
}
# Requests for workflows (ADR 0235): one open from Studio, one declined.
REQUEST = {
    "id": 3,
    "title": "Eingangsrechnungen prüfen",
    "description": "Jede Rechnung von Lieferanten vor der Zahlung.",
    "app_ref": "purchase-app",
    "origin": "Studio / Einkauf",
    "state": "open",
    "reason": None,
    "workflow": None,
    "created_at": "2026-12-30T08:00:00+00:00",
    "decided_at": None,
}
DECLINED = {
    **REQUEST,
    "id": 2,
    "title": "Urlaub eintragen",
    "description": "",
    "app_ref": None,
    "state": "declined",
    "reason": "Der Ablauf Urlaubsantrag tut das schon.",
    "decided_at": "2026-12-30T09:00:00+00:00",
}
REQUESTS = {
    "requests": [
        {
            **REQUEST,
            "requested_by": "P-anna",
            "requested_by_name": "Anna Berger",
            "decided_by_name": "",
        }
    ],
    "open": 1,
}
MY_REQUESTS = {"requests": [DECLINED], "open_max": 20}
ROUTES: dict[str, Any] = {
    "/api/v1/library": LIBRARY,
    "/api/v1/workflow-requests": REQUESTS,
    "/api/v1/me/workflow-requests": MY_REQUESTS,
    "/api/v1/catalogue": CATALOGUE,
    "/api/v1/workflows/leave-request/draft": DRAFT,
    "/api/v1/start/templates": TEMPLATES,
    "/api/v1/service-accounts": {"service_accounts": ["svc-flow-accounting"]},
    "/api/v1/forms": FORMS,
    "/api/v1/admin/settings": SETTINGS,
    "/api/v1/admin/service-accounts": ACCOUNTS,
    "/api/v1/admin/connections": CONNECTIONS,
    "/api/v1/admin/emergency-stop": HALT,
    "/api/v1/audit": AUDIT,
    "/api/v1/me/settings": MY_SETTINGS,
    "/api/v1/me/tasks": {"format": "papaia.task-item/1", "tasks": TASKS},
    "/api/v1/me/tasks/summary": {"open": len(TASKS), "overdue": 0, "revision": "r1"},
    "/api/v1/me/notifications/5": NOTICE,
    "/api/v1/me/notifications": {
        "notifications": [
            {**NOTICE, "id": 6, "title": "Zähler 14 meldet keinen Stand", "read": False},
            NOTICE,
        ]
    },
    "/api/v1/me/notifications/summary": {"unread": 1},
    "/api/v1/runs": {"runs": RUNS, "next_before": None},
    "/api/v1/runs/7": RUN,
    "/api/v1/runs/7/details": RUN_DETAILS,
    **LISTED_VIEWS,
    "/api/v1/approvals/1": APPROVAL,
    "/api/v1/workflows/leave-request/versions": VERSIONS,
    "/api/v1/workflows/leave-request/versions/1.0": VERSION_1_0,
    "/api/v1/workflows/leave-request/test-run/sample": SAMPLE,
    "/api/v1/workflows/leave-request/figures": FIGURES,
    "/api/v1/figures": OVERALL,
    "/api/v1/releases/12": RELEASE,
}
# The same routes with nothing in them; None answers 404 (no such run or approval).
EMPTY: dict[str, Any] = {
    "/api/v1/library": {"workflows": [], "folders": []},
    "/api/v1/workflow-requests": {"requests": [], "open": 0},
    "/api/v1/me/workflow-requests": {"requests": [], "open_max": 20},
    "/api/v1/catalogue": {"entries": []},
    "/api/v1/workflows/leave-request/draft": None,
    "/api/v1/start/templates": {"templates": []},
    "/api/v1/service-accounts": {"service_accounts": []},
    "/api/v1/forms": {"forms": []},
    "/api/v1/admin/settings": {"connected_services": {"mode": "standalone", "services": []}},
    "/api/v1/admin/service-accounts": {"service_accounts": []},
    "/api/v1/admin/connections": {"connections": []},
    "/api/v1/admin/emergency-stop": {"stopped": False, "by": None, "notice": None, "switches": []},
    "/api/v1/audit": {"audit": []},
    "/api/v1/me/settings": MY_SETTINGS,
    "/api/v1/me/tasks": {"format": "papaia.task-item/1", "tasks": []},
    "/api/v1/me/tasks/summary": {"open": 0, "overdue": 0, "revision": "r1"},
    "/api/v1/me/notifications/5": None,
    "/api/v1/me/notifications": {"notifications": []},
    "/api/v1/me/notifications/summary": {"unread": 0},
    "/api/v1/runs": {"runs": [], "next_before": None},
    "/api/v1/runs/7": None,
    "/api/v1/runs/7/details": None,
    "/api/v1/approvals/1": None,
    "/api/v1/workflows/leave-request/versions": {"workflow": "leave-request", "versions": []},
    "/api/v1/workflows/leave-request/versions/1.0": None,
    "/api/v1/workflows/leave-request/test-run/sample": None,
    "/api/v1/workflows/leave-request/figures": None,
    "/api/v1/figures": {
        **OVERALL,
        **dict.fromkeys(("runs", "succeeded", "failed", "open", "workflows"), 0),
        "failure_rate": None,
        "hours_saved": None,
        "enough": False,
        "each": [],
    },
    "/api/v1/releases/12": None,
    # The other listed runs are not there either.
    **dict.fromkeys(LISTED_VIEWS),
}


def _filtered(request: Request, body: Any) -> Any:
    """The run list keeps the runs of the state and the workflow the query
    names, as flow-api does."""
    if request.url.path != "/api/v1/runs":
        return body
    wanted = {n: request.query_params.get(n) for n in ("state", "workflow")}
    runs = [r for r in body["runs"] if all(not v or r[n] == v for n, v in wanted.items())]
    return {**body, "runs": runs}


def stand_in_api(verifier: OidcVerifier, data: str = "full") -> Starlette:
    """Read routes of flow-api with synthetic data; every call needs a valid token."""
    if data not in DATA:
        raise ValueError(f"data must be one of {DATA}")

    def route(body: Any) -> Callable[[Request], Awaitable[Response]]:
        async def answer(request: Request) -> Response:
            auth = request.headers.get("authorization", "")
            try:
                principal = await verifier.verify(auth.removeprefix("Bearer "))
            except TokenError:
                return JSONResponse({"code": "FLOW-API-UNAUTHENTICATED"}, status_code=401)
            path = request.url.path
            admin_only = path.startswith("/api/v1/admin/") or path.endswith("/details")
            if not principal.roles or (admin_only and "flow-admin" not in principal.roles):
                return JSONResponse({"code": "FLOW-API-FORBIDDEN"}, status_code=403)
            if data == "failing" and path != PROBE:
                return JSONResponse({"code": "FLOW-API-UNAVAILABLE"}, status_code=503)
            if body is None:
                return JSONResponse({"code": "FLOW-API-NOT-FOUND"}, status_code=404)
            return JSONResponse(_filtered(request, body))

        return answer

    shown = EMPTY if data == "empty" else ROUTES
    routes = [Route(path, route(shown[path]), methods=["GET"]) for path in ROUTES]
    # The editor takes the lock when it opens and ends it when it is left.
    lock_path = "/api/v1/workflows/leave-request/edit-lock"
    routes.append(Route(lock_path, route(LOCK), methods=["POST"]))
    released = {"workflow": "leave-request", "released": True}
    routes.append(Route(lock_path + "/release", route(released), methods=["POST"]))
    return Starlette(routes=routes)


def _set_cookies(answer: httpx.Response) -> dict[str, str]:
    """Name and value of every cookie an answer sets.

    The console's cookies are ``Secure``; the cookie jar of the client would not
    send them back over plain http on loopback, a browser does.
    """
    out: dict[str, str] = {}
    for header in answer.headers.get_list("set-cookie"):
        name, _, rest = header.partition("=")
        out[name.strip()] = rest.split(";", 1)[0]
    return out


async def sign_in(base_url: str, idp_url: str, person: str) -> dict[str, Any]:
    """Run the code flow as a browser would; returns Playwright's storage state."""
    async with (
        httpx.AsyncClient(base_url=base_url, timeout=10.0) as browser,
        httpx.AsyncClient(base_url=idp_url, timeout=10.0) as idp,
    ):
        start = await browser.get("/auth/login", params={"return_to": "/"})
        if start.status_code != 302:  # noqa: PLR2004
            raise RuntimeError(f"login answered {start.status_code}")
        jar = _set_cookies(start)
        params = dict(parse_qsl(urlsplit(start.headers["location"]).query))
        code = await idp.post("/authorize", data=params | {"person": person})
        if code.status_code != 302:  # noqa: PLR2004
            raise RuntimeError(f"issuer answered {code.status_code}")
        cookie = "; ".join(f"{k}={v}" for k, v in jar.items())
        done = await browser.get(code.headers["location"], headers={"cookie": cookie})
        if done.status_code not in (302, 303):  # noqa: PLR2004
            raise RuntimeError(f"callback answered {done.status_code}")
        value = _set_cookies(done).get(SESSION_COOKIE)
        if not value:
            raise RuntimeError("no session cookie")
    return {
        "cookies": [
            {
                "name": SESSION_COOKIE,
                "value": value,
                "domain": "localhost",
                "path": "/",
                "expires": -1,
                "httpOnly": True,
                "secure": True,
                "sameSite": "Lax",
            }
        ],
        "origins": [],
    }


async def serve(port: int, state: Path, person: str, data: str = "full") -> None:
    if not 1024 <= port <= 65534:  # noqa: PLR2004
        raise ValueError("port must be between 1024 and 65534")
    if person not in PERSONS:
        raise ValueError(f"person must be one of {PERSONS}")
    console_issuer.PERSONS["dana"] = Person(
        "u-dana", "Dana Dietrich", ("flow-member", "flow-author", "flow-admin")
    )
    console_url = f"http://localhost:{port}"
    idp_url = f"http://{HOST}:{port + 1}"
    key = ec.generate_private_key(ec.SECP256R1())
    kid = "flow-console-design"
    issuer = ConsoleIssuer(
        ContextAssertions(key, kid, "", "").jwks(),
        console_url + "/auth/callback",
        backchannel_uri=console_url + "/auth/backchannel-logout",
        base_url=idp_url,
    )
    async with httpx.AsyncClient(timeout=10.0) as http:
        config = ConsoleConfig(
            url=console_url,
            issuer=ISSUER,
            authorize_url=idp_url + "/authorize",
            token_url=idp_url + "/token",
            logout_url=idp_url + "/logout",
            jwks_url=idp_url + "/jwks",
            key=key,
            kid=kid,
            static_dir=HERE.parent / "dist",
            contact=CONTACT,
            installation=INSTALLATION,
            installation_suffix=SUFFIX,
        )
        bff = Console(config, http)
        api = stand_in_api(OidcVerifier(ISSUER, "flow", Jwks(idp_url + "/jwks", http)), data)
        servers = [
            uvicorn.Server(uvicorn.Config(app, host=HOST, port=p, log_level="warning"))
            for app, p in ((issuer.app(), port + 1), (bff.gateway(api), port))
        ]

        async def login() -> None:
            for _ in range(100):
                if all(s.started for s in servers):
                    break
                await asyncio.sleep(0.1)
            signed_in = await sign_in(console_url, idp_url, person)
            # One call through the gateway loads the issuer's keys into the stand-in's
            # verifier; otherwise the first two calls of a page race for them and one
            # of them is refused.
            cookie = signed_in["cookies"][0]
            await http.get(
                console_url + PROBE,
                headers={"cookie": f"{cookie['name']}={cookie['value']}"},
            )
            text = json.dumps(signed_in)
            await asyncio.to_thread(state.write_text, text, encoding="utf-8")
            print(f"design-serve: {console_url} ready, {person} signed in", flush=True)

        await asyncio.gather(*(s.serve() for s in servers), login())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    parser.add_argument("--port", type=int, required=True, help="console port; issuer on port + 1")
    parser.add_argument("--storage-state", type=Path, required=True)
    parser.add_argument("--person", choices=PERSONS, default="dana")
    parser.add_argument(
        "--data", choices=DATA, default="full", help="what the stand-in API answers"
    )
    args = parser.parse_args(argv)
    asyncio.run(serve(args.port, args.storage_state, args.person, args.data))
    return 0


if __name__ == "__main__":
    sys.exit(main())
