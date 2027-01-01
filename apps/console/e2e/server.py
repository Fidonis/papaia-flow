"""Console with its sign-in against the test issuer, for the browser tests.

Starts on loopback only: the test issuer of the sign-in tests on port 63131 and
flow-api's console gateway (``papaia_flow_services.console``) on port 63130,
serving the built console from ``dist/``. The API behind the gateway is a
stand-in that checks the bearer token as flow-api does (audience ``flow``, a
``flow-*`` role) and keeps the drafts of the editor tests (RA1, RA2, RA3) in
memory with flow-api's answers to a stale revision and a foreign lock, and
the findings of flow-api's validation of each save; the
database of flow-api is not needed.
For the decisions (FLO-09, FLO-10-A4) it holds one approval of a run Anna
started, assigned to Anna and Ben, and decides it as flow-api does: only with
the decision scope, which no other route accepts, never by the starter, with
the catalogue's words; a comment is optional (the console asks for one
before a rejection), the comment is kept with
the decision and run 42 shows the decisions to the persons who made them
(FLO-09-A1). Approval 8 reached Ben through an escalation stage and is listed
as escalated with its original due date (FLO-09-A4). The draft ``antrag`` has
a form trigger with five fields; the form page of ``antrag`` is described
from the same definition by flow-api's own code, so the editor's preview and
the page can be compared (FLO-10-A1). For the run list (FLOW-052) it holds runs of Anna and
Ben and shows each person only the runs they started, with flow-api's
filters (state, workflow, since, until, before, limit); its one form starts
a run of the person who sends it. For the run view (FLOW-066) it holds run 8
of Anna, held after the retries of its writing step, with the block
structure of its version for the run tree; "Fortsetzen" (``continue``)
continues it once, as flow-api does, and the target counts every write.
The technical details are for ``flow-admin`` (Dana) only, as in flow-api.
For the review of a version (FLO-45-A9) it holds release 21 of Anna, whose
notification and branch read the answer of a model step, and release 22
without a model step; the review is derived by flow-api's own code
(``review_view``), so the steps marked model-dependent are the check's.
For the administration pages (FLOW-063) it keeps connections, their rights
of use and the names of their secrets, answers 403 to everyone without
flow-admin, and reports the connected services as ``flow-doctor --services``
does. For a test run (FLO-06, ADR 0180) the issuer knows ``flow-engine``
too; flow-control's custody, the reads of test runs and one worker are the
stand-ins of ``trial_stand_in``, and the workflow ``antrag-probe`` reads in the
target ``paperless`` as the person while its writing step is only shown.
Tests only: the issuer gives any listed person a token.

    uv run --locked python e2e/server.py
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import os
import re
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import httpx
import uvicorn
from cryptography.hazmat.primitives.asymmetric import ec
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from papaia_flow_contract import link
from papaia_flow_contract_core.context import ContextAssertions
from papaia_flow_definition.strict_yaml import load
from papaia_flow_services import connected_services, review_view, workflows
from papaia_flow_services import forms as flow_forms
from papaia_flow_services import tasks as flow_tasks
from papaia_flow_services.console import Console, ConsoleConfig
from papaia_flow_services.me_settings import display_of
from papaia_flow_services.oidc import Jwks, OidcVerifier, Principal, TokenError
from papaia_flow_services.problems import ApiError, language, problem
from papaia_flow_services.trial_sign_in import CALLBACK_PATH as TRIAL_CALLBACK

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[2] / "packages" / "flow-services" / "tests"))

from console_issuer import ISSUER, ConsoleIssuer  # noqa: E402
from submission_stand_in import Submissions, library_rows, seeded  # noqa: E402
from submission_stand_in import routes as submission_routes  # noqa: E402
from trial_stand_in import TrialStack  # noqa: E402

# FLOW_E2E_CONSOLE_PORT and FLOW_E2E_ISSUER_PORT move both servers, so that
# two checkouts can run their browser tests at the same time.
CONSOLE_PORT = int(os.environ.get("FLOW_E2E_CONSOLE_PORT", "63130"))
ISSUER_PORT = int(os.environ.get("FLOW_E2E_ISSUER_PORT", "63131"))
CONSOLE = f"http://localhost:{CONSOLE_PORT}"
IDP = f"http://127.0.0.1:{ISSUER_PORT}"
CONTACT = "IT-Service, Telefon 100"


# The palette of the editor tests (RA1, RA2, RA3): the catalogue flow-api
# serves with every built-in block, the shipped providers and the links K1
# and K2 (test/fixtures/catalogue.json, kept current by
# `make check-catalogue-fixture`). A save is checked by flow-api's own
# validation against the same manifests; the stand-in returns its issues.
sys.path.insert(0, str(HERE.parents[2] / "scripts"))
import catalogue_fixture  # noqa: E402

CATALOGUE = {"entries": catalogue_fixture.entries()}
REGISTRY = workflows.registry_of(
    [
        *catalogue_fixture.SHIPPED,
        *(link.manifest_of(n, "1.0.0", d) for n, d in catalogue_fixture.LINKS.items()),
    ]
)
_NAME = re.compile(r"[a-z][a-z0-9-]{0,62}")
_TAG = re.compile(r'"([0-9]{1,18})"')


class Drafts:
    """The stored versions and the edit locks of flow-api, in memory, with
    the same answers for a missing or stale revision and a foreign lock. The
    definition itself is checked by flow-api's own tests, not here."""

    def __init__(self) -> None:
        self.versions: dict[str, list[tuple[int, dict[str, Any]]]] = {"antrag": [(1, ANTRAG)]}
        # The drafts of the submission for review (FLOW-092).
        self.versions |= {name: [(1, document)] for name, document in seeded().items()}
        self.locks: dict[str, str] = {}
        self.next = 2

    def read(self, name: str, person: str) -> Response:
        stored = self.versions.get(name)
        if not stored:
            return JSONResponse({"code": "FLOW-API-NOT-FOUND"}, status_code=404)
        revision, document = stored[-1]
        holder = self.locks.get(name)
        lock = None if holder is None else {"holder": holder, "mine": holder == person}
        return JSONResponse(
            {
                "revision": str(revision),
                "definition": json.dumps(document),
                "document": document,
                "lock": lock,
            }
        )

    def save(self, name: str, person: str, headers: Any, body: Any) -> Response:
        holder = self.locks.get(name)
        if holder is not None and holder != person:
            return JSONResponse({"code": "FLOW-DRAFT-LOCKED", "holder": holder}, status_code=409)
        stored = self.versions.get(name, [])
        current = str(stored[-1][0]) if stored else ""
        if headers.get("if-none-match") == "*":
            sent = ""
        else:
            tag = _TAG.fullmatch(headers.get("if-match", ""))
            if tag is None:
                return JSONResponse({"code": "FLOW-DRAFT-PRECONDITION-REQUIRED"}, status_code=428)
            sent = tag.group(1)
        if sent != current:
            return JSONResponse(
                {"code": "FLOW-DRAFT-CONFLICT", "by": "", "revision": current}, status_code=412
            )
        document = json.loads(body["definition"])
        run_as = (document.get("spec") or {}).get("run_as") or {}
        if run_as.get("mode") == "service" and run_as.get("identity") not in USABLE.get(person, ()):
            # flow-api refuses an account outside the person's rights of use.
            return JSONResponse({"code": "FLOW-SERVICE-ACCOUNT-NOT-ALLOWED"}, status_code=403)
        revision = self.next
        self.next += 1
        self.versions[name] = [*stored, (revision, document)]
        self.locks[name] = person
        # Test only: the findings of flow-api's check, for the browser test.
        issues = workflows.validate(body["definition"], REGISTRY)["issues"]
        return JSONResponse(
            {
                "revision": str(revision),
                "saved_at": "2026-11-23T09:15:00Z",
                "test_issues": [i["code"] for i in issues],
            }
        )


# Service accounts a person may name in a workflow (GET /service-accounts).
USABLE = {"u-anna": ("svc-flow-forms", "svc-flow-office")}

# The folders a person may create workflows in (GET /folders, ADR 0210).
FOLDERS = [
    {
        "path": path,
        "title": title,
        "parent": "/",
        "depth": 1,
        "may_create": True,
        "may_manage": False,
        "private": False,
    }
    for path, title in (("/finanzen", "Finanzen"), ("/personal", "Personal"))
]

DECIDE = "flow:approval.decide"
STARTER = "u-anna"
APPROVAL = {
    "task": 7,
    "run_id": 42,
    "workflow": "purchase",
    "folder": "/einkauf",
    "state": "open",
    "title": "Bestellung freigeben",
    "outcomes": ["approved", "rejected"],
    "due_at": "2026-12-02T09:00:00+00:00",
    "parameters": {},
    "parameter_hash": "sha256:" + "a" * 64,
    "escalated": False,
}
# Approval 8 reached Ben through an escalation stage (FLO-09-A4).
ESCALATED = APPROVAL | {"task": 8, "run_id": 43, "title": "Rechnung freigeben", "escalated": True}
# Approval 9 comes from the approval block of the editor, whose outcomes the
# planner writes as approve/reject (FLOW-111); assigned to Ben only.
BLOCK = APPROVAL | {
    "task": 9,
    "run_id": 44,
    "title": "Urlaub freigeben",
    "outcomes": ["approve", "reject"],
}

# Releases waiting for review (FLO-45-A9): 21 reads a model answer in a
# condition and in a notification text, 22 has no model step.
REVIEWED = """\
apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata: {name: invoice-summary, folder: demo, title: Rechnungen zusammenfassen}
spec:
  data_class: internal
  run_as: {mode: service, identity: svc-flow-office}
  triggers:
    - {id: start, type: manual@1}
  steps:
    - id: read
      title: Rechnung lesen
      type: llm@1
      timeout: 30s
      model: papaia-chat
      system: Summarise the invoice in one sentence.
      input: {invoice: "${trigger.data}"}
    - id: check
      title: Ergebnis prüfen
      type: switch@1
      cases:
        - when: "${steps.read.output.text != ''}"
          steps:
            - id: tell
              title: Buchhaltung informieren
              type: notify@1
              to: {persons: [u-ben]}
              subject: Rechnung gelesen
              text: "${steps.read.output.text}"
    - {id: done, title: Abschließen, type: end@1, outcome: succeeded}
"""
PLAIN = (
    REVIEWED.split("    - id: read\n", maxsplit=1)[0]
    + "    - {id: done, title: Abschließen, type: end@1, outcome: succeeded}\n"
)
RELEASES = {"21": REVIEWED, "22": PLAIN}


def release_view(release_id: str, subject: str) -> dict[str, Any]:
    """flow-api's answer to ``GET /releases/{id}`` for a first version."""
    text = RELEASES[release_id]
    return {
        "id": int(release_id),
        "workflow": "invoice-summary",
        "state": "submitted",
        "slots": ["reviewer"],
        "submitter": STARTER,
        "created_at": "2026-11-23T08:00:00+00:00",
        "activated_at": None,
        "change_note": "",
        "decisions": [],
        "review": {
            "changes": review_view.changes(None, load(text).data),
            "compare": review_view.compare(None, text),
            "model_dependent": review_view.model_dependent(text),
            "version_before": None,
        },
        "self_review": subject == STARTER,
    }


# Release 23 (FLOW-108): Anna's first version of the plain workflow, approved
# by Ben. flow-api names each person of a release by the display name of the
# directory, the id where it knows none; Anna has none in the stand-in.
NAMES = {"u-ben": "Ben Berger"}


def decided_view(subject: str) -> dict[str, Any]:
    """flow-api's answer to ``GET /releases/23``: approved by Ben."""
    return release_view("22", subject) | {
        "id": 23,
        "state": "approved",
        "submitter_name": NAMES.get(STARTER, STARTER),
        "decisions": [
            {
                "slot": "reviewer",
                "person": "u-ben",
                "name": NAMES.get("u-ben", "u-ben"),
                "decision": "approve",
                "reason": None,
                "decided_at": "2026-11-23T10:00:00+00:00",
                "selbstfreigabe": False,
            }
        ],
    }


# Runs of the run list (FLOW-052): who started each one decides who sees it,
# as the right "view run metadata" of flow-api does for these persons.
LIST_QUERY = frozenset({"workflow", "state", "before", "limit", "since", "until"})
TITLES = {"leave-request": "Urlaubsantrag", "invoice-check": "Rechnungsprüfung"}
LIBRARY = {
    "workflows": [
        {
            "workflow": name,
            "title": title,
            "description": "",
            "status": "active",
            "triggers": ["form@1"],
            "last_run": None,
            "owner": "u-anna",
            "owner_name": "Anna Albrecht",
            "folder": "personal",
        }
        for name, title in TITLES.items()
    ],
    "folders": ["personal"],
}
# FLO-10-A1: a form trigger with text, number, date, choice and a required field.
ANTRAG = {
    "apiVersion": "flow.papaia/v1beta1",
    "kind": "Workflow",
    "metadata": {"name": "antrag", "title": "Antrag", "folder": "personal"},
    "spec": {
        "triggers": [
            {
                "id": "form",
                "type": "form@1",
                "title": "Antrag stellen",
                "input_schema": {
                    "type": "object",
                    "required": ["subject", "amount"],
                    "additionalProperties": False,
                    "properties": {
                        "subject": {"type": "string", "title": "Betreff", "maxLength": 80},
                        "amount": {
                            "type": "number",
                            "title": "Betrag",
                            "minimum": 1,
                            "maximum": 5000,
                        },
                        "day": {"type": "string", "format": "date", "title": "Datum"},
                        "kind": {"enum": ["travel", "training"], "title": "Art"},
                        "urgent": {"type": "boolean", "title": "Eilig"},
                    },
                },
            }
        ],
        "steps": [{"id": "done", "type": "set@1", "title": "Ablegen"}],
    },
}
FORMS = {
    "forms": [
        {"workflow": "leave-request", "title": "Urlaubsantrag", "fields": []},
        flow_forms.describe(ANTRAG, digest="sha256:" + "1" * 64),
    ]
}


def _run(run_id: int, workflow: str, state: str, started_at: str, starter: str) -> dict[str, Any]:
    """One run as flow-api lists it (``run_list_body``): the fields of the
    run summary, the version and title of the workflow, and who it ran as
    in the shape of the run view. The stand-in knows no directory, so the
    name is the one flow-api gives a person without a display name."""
    return {
        "run_id": run_id,
        "workflow": workflow,
        "folder": "/personal",
        "deployment_digest": "sha256:" + "0" * 64,
        "state": state,
        "wait_reason": None,
        "started_at": started_at,
        "finished": state in {"succeeded", "failed", "cancelled", "timed_out"},
        "started_by": starter,
        "run_mode": "caller",
        "restricted": False,
        "retry_of": None,
        "failed_step": None,
        "error_class": None,
        "stuck_reason": None,
        "identity": {"kind": "person", "subject": starter, "name": display_of(None, starter)},
        "version": "1",
        "workflow_title": TITLES[workflow],
    }


class Runs:
    """The runs of the stand-in, newest first, and the filters of GET /runs."""

    def __init__(self) -> None:
        self.rows = [
            _run(5, "invoice-check", "failed", "2026-11-18T09:00:00+00:00", "u-ben"),
            _run(4, "leave-request", "succeeded", "2026-11-10T09:00:00+00:00", "u-anna"),
            _run(3, "invoice-check", "failed", "2026-11-03T09:00:00+00:00", "u-anna"),
            _run(2, "leave-request", "failed", "2026-10-20T09:00:00+00:00", "u-anna"),
        ]

    def start(self, workflow: str, person: str) -> int:
        run_id = max(r["run_id"] for r in self.rows) + 1
        self.rows.insert(0, _run(run_id, workflow, "running", "2026-11-23T09:00:00+00:00", person))
        return run_id

    def visible(self, person: str) -> list[dict[str, Any]]:
        return [r for r in self.rows if r["started_by"] == person]

    def listed(self, person: str, query: Any) -> dict[str, Any] | None:
        """The page of runs the query asks for as flow-api answers it, or None
        for a query flow-api refuses. Like flow-api, ``next_before`` is the
        last run scanned, also one the person may not see."""
        if set(query) - LIST_QUERY:
            return None
        try:
            since, until = (
                dt.datetime.fromisoformat(query[n]) if n in query else None
                for n in ("since", "until")
            )
            before = int(query["before"]) if "before" in query else None
            limit = int(query.get("limit", "50"))
        except ValueError:
            return None
        if any(t is not None and t.tzinfo is None for t in (since, until)):
            return None
        rows = [
            r
            for r in self.rows
            if all(query.get(n, r[n]) == r[n] for n in ("workflow", "state"))
            and (before is None or r["run_id"] < before)
            and (since is None or dt.datetime.fromisoformat(r["started_at"]) >= since)
            and (until is None or dt.datetime.fromisoformat(r["started_at"]) <= until)
        ][: max(1, min(limit, 500))]
        return {
            "runs": [r for r in rows if r["started_by"] == person],
            "next_before": rows[-1]["run_id"] if rows else None,
        }


# Run 8 (FLOW-066): Anna's invoice run, held at its writing step "ablegen".
HELD_TREE = {
    "triggers": [{"id": "start", "type": "manual@1", "title": "Von Hand"}],
    "steps": [
        {"id": "lesen", "type": "http/get@1", "title": "Rechnung lesen"},
        {
            "id": "sichern",
            "type": "try@1",
            "title": "Ablegen mit Fehlerpfad",
            "steps": [{"id": "ablegen", "type": "archive/put@1", "title": "Im Archiv ablegen"}],
            "catch": [{"id": "melden", "type": "notify@1", "title": "Buchhaltung informieren"}],
        },
    ],
}
UNREACHABLE = {"code": "FLOW-TARGET-UNREACHABLE", "attempts": 3, "next": "resume"}


class HeldRun:
    """Run 8 as flow-api shows and continues it: held after three attempts of
    its writing step; ``continue`` lets the step act once more and the run
    ends. ``written`` counts the entries the step made in its target."""

    def __init__(self) -> None:
        self.held = True
        self.written = 0
        self.audit: list[tuple[str, str]] = []

    def visible(self, person: str, roles: frozenset[str]) -> bool:
        return person == "u-anna" or "flow-admin" in roles

    def _steps(self) -> list[dict[str, Any]]:
        who = {"kind": "person", "subject": "u-anna", "name": display_of(None, "u-anna")}
        done = {"status": "succeeded", "identity": who, "problem": None, "output": None}
        store = (
            {"status": "pending", "attempts": 3, "duration_s": None, "problem": UNREACHABLE}
            if self.held
            else {"status": "succeeded", "attempts": 4, "duration_s": 1.2, "problem": None}
        )
        return [
            done
            | {
                "id": "lesen",
                "attempts": 1,
                "duration_s": 0.4,
                "writes": False,
                "output": {"betrag": 1234},
            },
            done | {"id": "sichern", "attempts": 1, "duration_s": None, "writes": False},
            done | {"id": "ablegen", "writes": True, "provider": "archiv", "output": None} | store,
        ]

    def view(self, roles: frozenset[str]) -> dict[str, Any]:
        return {
            "run_id": 8,
            "workflow": "invoice-check",
            "workflow_title": TITLES["invoice-check"],
            "state": "paused" if self.held else "succeeded",
            "held": self.held,
            "version": "2",
            "started_at": "2026-11-21T09:00:00+00:00",
            "origin": {"trigger": "manual", "module": "flow-console"},
            "payload_view": "full",
            "input": {"rechnung": "R-2026-0815", "betrag": 1234},
            "output": None,
            "identity": {"kind": "person", "subject": "u-anna", "name": "Person u-anna"},
            "steps": self._steps(),
            "problem": UNREACHABLE | {"step": "ablegen"} if self.held else None,
            "actions": ["resume", "cancel"] if self.held else [],
            "tree": HELD_TREE,
            "technical": "flow-admin" in roles,
        }

    def details(self) -> dict[str, Any]:
        """The technical details as flow-api gives them: ids, attempts,
        timings and codes, never the input or an error message."""
        return {
            "run_id": 8,
            "workflow": "invoice-check",
            "folder": "/personal",
            "deployment_digest": "sha256:" + "1" * 64,
            "state": "paused" if self.held else "succeeded",
            "position": 2,
            "wait_reason": None,
            "queue_state": None,
            "leased": False,
            "finished": not self.held,
            "held": self.held,
            "hold_cause": "retries_exhausted" if self.held else None,
            "stuck_reason": None,
            "retry_of": None,
            "origin_run": None,
            "failed_step": "ablegen" if self.held else None,
            "error_class": "retryable" if self.held else None,
            "error_code": "HTTP-503" if self.held else None,
            "correlation_id": "6f1c2d3e-4a5b-4c6d-8e7f-8091a2b3c4d5",
            "trace_id": "4bf92f3577b34da6a3ce929d0e0e4736",
            "started_at": "2026-11-21T09:00:00+00:00",
            "steps": [
                {
                    "id": s["id"],
                    "status": s["status"],
                    "type": t,
                    "provider": "archiv" if s["id"] == "ablegen" else None,
                    "capability": "put" if s["id"] == "ablegen" else None,
                    "attempts": s["attempts"],
                    "not_sent": 0,
                    "started_at": "2026-11-21T09:00:01+00:00",
                    "finished_at": None
                    if s["status"] == "pending"
                    else "2026-11-21T09:00:02+00:00",
                    "duration_s": s["duration_s"],
                    "error_class": "retryable" if s["status"] == "pending" else None,
                    "error_code": "HTTP-503" if s["status"] == "pending" else None,
                }
                for s, t in zip(
                    self._steps(), ("http/get@1", "try@1", "archive/put@1"), strict=True
                )
            ],
        }

    def resume(self, person: str, reason: str) -> str | None:
        """Continue the held run once; the code of a refusal otherwise."""
        if not self.held:
            return "FLOW-API-CONFLICT"
        self.held = False
        self.written += 1  # the step acts on its target once more and succeeds
        self.audit.append((person, reason))
        return None


# Run 9 (debugging, feedback 2026-12-30): Anna's request run failed at its
# second step before that step began, since a value of its settings could
# not be computed. flow-api has no row for the step and names it beside the
# run (`failed_step`, `error_class`); the steps of the tree have no titles.
# Anna sees the values; flow-admin Dana sees only their outline, and the
# outline of the absent notes (`{"type": "null", ...}`).
BEFORE_TREE = {
    "triggers": [{"id": "form", "type": "form@1"}],
    "steps": [{"id": "pruefen", "type": "http/get@1"}, {"id": "done", "type": "set@1"}],
}


def before_run(person: str) -> dict[str, Any]:
    full = person == "u-anna"
    who = {"kind": "person", "subject": "u-anna", "name": display_of(None, "u-anna")}
    return {
        "run_id": 9,
        "workflow": "antrag",
        "workflow_title": "Antrag",
        "state": "failed",
        "version": "1",
        "started_at": "2026-11-22T10:00:00+00:00",
        "origin": {"trigger": "form", "module": "flow-console"},
        "payload_view": "full" if full else "redacted",
        "input": {"subject": "Laptop", "amount": 1200}
        if full
        else {"subject": {"type": "string", "size": 6}, "amount": {"type": "number", "size": 4}},
        "output": None if full else {"type": "null", "size": 4},
        "notes": {} if full else {"type": "null", "size": 4},
        "identity": who,
        "steps": [
            {
                "id": "pruefen",
                "status": "succeeded",
                "attempts": 1,
                "duration_s": 0.3,
                "identity": who,
                "writes": False,
                "problem": None,
                "output": {"ok": True} if full else {"ok": {"type": "boolean", "size": 4}},
            }
        ],
        "failed_step": "done",
        "error_class": "expression",
        "problem": {
            "code": "FLOW-STEP-FAILED",
            "attempts": 0,
            "next": "ask_operator",
            "step": "",
            "reason": None,
        },
        "actions": [],
        "tree": BEFORE_TREE,
        "technical": False,
    }


def refusal(request: Request, code: str) -> JSONResponse:
    error = ApiError(code)
    body = problem(error, language(request.headers.get("accept-language")))
    return JSONResponse(body, status_code=error.status, media_type="application/problem+json")


Person = Callable[[Request], Awaitable[Principal | JSONResponse]]


def notice_route(person: Person) -> Route:
    """``GET /debug-notice`` of an installation without a collector of traces:
    nothing is in debug."""

    async def answer(request: Request) -> Response:
        found = await person(request)
        if isinstance(found, Response):
            return found
        return JSONResponse({"notice": None, "content": None, "again_s": None})

    return Route("/api/v1/debug-notice", answer)


def run_routes(
    person: Person, decided: list[dict[str, Any]], submissions: Submissions
) -> list[Route]:
    """The run list, one run, the library and the form of FLOW-052; the
    held run 8, its details and "Fortsetzen" of FLOW-066; run 42 of
    approval 7 for the persons who decided it (FLO-09-A1)."""
    runs = Runs()
    held = HeldRun()

    async def run_list(request: Request) -> Response:
        found = await person(request)
        if isinstance(found, Response):
            return found
        page = runs.listed(found.subject, request.query_params)
        if page is None:
            return refusal(request, "FLOW-API-INVALID-REQUEST")
        return JSONResponse(page)

    async def one_run(request: Request) -> Response:
        found = await person(request)
        if isinstance(found, Response):
            return found
        wanted = request.path_params["run_id"]
        if wanted in {"8", "9"}:
            # The held run 8 and run 9 (debugging) show to Anna and flow-admin only.
            if not held.visible(found.subject, found.roles):
                return refusal(request, "FLOW-API-NOT-FOUND")
            body = held.view(found.roles) if wanted == "8" else before_run(found.subject)
            return JSONResponse(body)
        if wanted == str(APPROVAL["run_id"]) and any(d["sub"] == found.subject for d in decided):
            return JSONResponse(
                {
                    "run_id": APPROVAL["run_id"],
                    "workflow": APPROVAL["workflow"],
                    "state": "succeeded",
                    "payload_view": "full",
                    "steps": [{"id": "release", "status": "succeeded", "attempts": 1}],
                    "actions": [],
                    "decisions": [
                        {
                            "step": "release",
                            "person": d["sub"],
                            "name": display_of(None, d["sub"]),
                            "deputy": None,
                            "outcome": d["outcome"],
                            "decided_at": "2026-11-23T09:15:00+00:00",
                            "comment": d["comment"],
                            "has_comment": d["comment"] is not None,
                        }
                        for d in decided
                    ],
                }
            )
        shown = [r for r in runs.visible(found.subject) if str(r["run_id"]) == wanted]
        if not shown:
            return refusal(request, "FLOW-API-NOT-FOUND")
        row = shown[0]
        return JSONResponse(
            {
                "run_id": row["run_id"],
                "workflow": row["workflow"],
                "workflow_title": row["workflow_title"],
                "state": row["state"],
                "started_at": row["started_at"],
                "payload_view": "withheld",
                "identity": row["identity"],
                "steps": [],
                "actions": [],
            }
        )

    async def run_details(request: Request) -> Response:
        """A run outside the rights is not found; without flow-admin the
        details are refused (FLO-08-A2), as in flow-api."""
        found = await person(request)
        if isinstance(found, Response):
            return found
        if request.path_params["run_id"] != "8" or not held.visible(found.subject, found.roles):
            return refusal(request, "FLOW-API-NOT-FOUND")
        if "flow-admin" not in found.roles:
            return refusal(request, "FLOW-ACCESS-NO-ROLE")
        return JSONResponse(held.details())

    async def resume(request: Request) -> Response:
        """``POST /runs/8/continue``: the starter continues the held run; a
        body with an unknown field or a reason that is too long is refused."""
        found = await person(request)
        if isinstance(found, Response):
            return found
        if request.path_params["run_id"] != "8" or not held.visible(found.subject, found.roles):
            return refusal(request, "FLOW-API-NOT-FOUND")
        if found.subject != "u-anna":
            return refusal(request, "FLOW-ACCESS-OWN-RUN-ONLY")
        body = await request.json()
        reason = body.get("reason") if isinstance(body, dict) else None
        if set(body) - {"reason"} or not isinstance(reason, str) or not 0 < len(reason) <= 500:  # noqa: PLR2004
            return refusal(request, "FLOW-API-INVALID-REQUEST")
        refused = held.resume(found.subject, reason)
        if refused is not None:
            return refusal(request, refused)
        return JSONResponse({"run_id": 8, "state": "running"})

    async def target(request: Request) -> Response:
        """What the archive of run 8 holds: the number of entries written
        (the test's view of the target system, not a route of flow-api)."""
        found = await person(request)
        return found if isinstance(found, Response) else JSONResponse({"entries": held.written})

    async def library(request: Request) -> Response:
        found = await person(request)
        if isinstance(found, Response):
            return found
        rows = [*LIBRARY["workflows"], *library_rows(submissions, found.subject)]
        return JSONResponse(LIBRARY | {"workflows": rows})

    async def forms(request: Request) -> Response:
        found = await person(request)
        return found if isinstance(found, Response) else JSONResponse(FORMS)

    async def submit(request: Request) -> Response:
        found = await person(request)
        if isinstance(found, Response):
            return found
        if request.path_params["name"] == "antrag" and found.subject == STARTER:
            # The form's run acts as the person, and Anna has granted no
            # delegation of her runs (FLOW-108).
            return refusal(request, "FLOW-DELEGATION-REQUIRED")
        if request.path_params["name"] != "leave-request":
            return refusal(request, "FLOW-API-NOT-FOUND")
        return JSONResponse({"run_id": runs.start("leave-request", found.subject)}, status_code=201)

    return [
        Route("/api/v1/runs", run_list),
        Route("/api/v1/runs/{run_id}", one_run),
        Route("/api/v1/runs/{run_id}/details", run_details),
        notice_route(person),
        Route("/api/v1/runs/{run_id}/continue", resume, methods=["POST"]),
        Route("/api/v1/test/archive", target),
        Route("/api/v1/library", library),
        Route("/api/v1/forms", forms),
        Route("/api/v1/forms/{name}/submissions", submit, methods=["POST"]),
    ]


# The settings of the stand-in's connected services: a model gateway entered
# at a loopback port nobody listens on, so it is "Gestört" (FLO-12-A3). The
# browser test runs ``flow-doctor --services`` with the same settings.
SERVICES_ENV = {
    "PAPAIA_MODE": "standalone",
    "FLOW_LLM_GATEWAY_URL": "http://127.0.0.1:63139/v1",
    "FLOW_LLM_GATEWAY_KEY_FILE": "/run/secrets/gateway-key",
}
ADMIN = "flow-admin"
ADMIN_PAGES = ("/admin/connections", "/admin/settings", "/admin/emergency-stop", "/audit")


class Connections:
    """Connections of the administration page (FLO-12-A1) as flow-api answers
    them, in memory. A new connection is in force at once here; that a second
    administrator approves it is flow-api's, proven by its database tests. A
    secret is kept only as its name: no answer ever carries a value."""

    def __init__(self) -> None:
        self.rows: dict[str, dict[str, Any]] = {}
        self.secrets: dict[str, set[str]] = {}

    def listed(self) -> dict[str, Any]:
        return {"connections": [self.rows[n] for n in sorted(self.rows)]}

    def create(self, body: Any) -> Response:
        name = body.get("name") if isinstance(body, dict) else None
        if not isinstance(name, str) or not _NAME.fullmatch(name):
            return JSONResponse({"code": "FLOW-API-INVALID-REQUEST"}, status_code=400)
        self.rows[name] = {
            "name": name,
            "in_force": 1,
            "latest": 1,
            "state": "approved",
            "folder": str(body.get("folder", "/")),
            "provider": str(body.get("provider", "")),
            "effect": str(body.get("effect", "")),
            "hosts": [str(h) for h in body.get("hosts", [])],
            "data_class": str(body.get("data_class", "")),
            "use_rights": [],
        }
        return JSONResponse({"name": name, "version": 1, "slots": ["admin"]}, status_code=201)

    def share(self, name: str, body: Any) -> Response:
        if name not in self.rows or not isinstance(body, dict):
            return JSONResponse({"code": "FLOW-API-NOT-FOUND"}, status_code=404)
        rights = self.rows[name]["use_rights"]
        right = {"id": len(rights) + 1, "kind": body.get("kind"), "subject": body.get("subject")}
        rights.append(right)
        return JSONResponse({"id": len(rights), "connection": name}, status_code=201)

    def secret(self, name: str, body: Any) -> Response:
        if name not in self.rows or not isinstance(body, dict):
            return JSONResponse({"code": "FLOW-API-NOT-FOUND"}, status_code=404)
        self.secrets.setdefault(name, set()).add(str(body.get("name")))
        return JSONResponse({"connection": name, "name": body.get("name"), "version": 1})

    def usable(self, folder: str, subject: str) -> dict[str, Any]:
        def inside(row: dict[str, Any]) -> bool:
            own = str(row["folder"]).rstrip("/")
            return folder == own or folder.startswith(own + "/") or own == ""

        found = [
            {"name": r["name"], "provider": r["provider"], "effect": r["effect"]}
            for r in self.listed()["connections"]
            if inside(r) and any(u["subject"] == subject for u in r["use_rights"])
        ]
        return {"folder": folder, "connections": found}


def admin_routes(person: Person) -> list[Route]:
    """The administration pages of FLOW-063: only flow-admin; 403 for anyone else."""
    connections = Connections()

    async def admin(request: Request) -> Principal | Response:
        found = await person(request)
        if isinstance(found, Response):
            return found
        return found if ADMIN in found.roles else refusal(request, "FLOW-API-FORBIDDEN")

    async def page(request: Request) -> Response:
        found = await admin(request)
        if isinstance(found, Response):
            return found
        path = request.url.path.removeprefix("/api/v1")
        if path == "/admin/connections":
            return JSONResponse(connections.listed())
        if path == "/admin/settings":
            report = await connected_services.diagnose_env(SERVICES_ENV, stack=False)
            return JSONResponse({"environment": "dev", "connected_services": report})
        if path == "/admin/emergency-stop":
            return JSONResponse({"stopped": False, "by": None, "notice": None, "switches": []})
        return JSONResponse({"audit": []})

    async def create(request: Request) -> Response:
        found = await admin(request)
        return found if isinstance(found, Response) else connections.create(await request.json())

    async def share(request: Request) -> Response:
        found = await admin(request)
        if isinstance(found, Response):
            return found
        return connections.share(request.path_params["name"], await request.json())

    async def secret(request: Request) -> Response:
        found = await admin(request)
        if isinstance(found, Response):
            return found
        return connections.secret(request.path_params["name"], await request.json())

    async def usable(request: Request) -> Response:
        found = await person(request)
        if isinstance(found, Response):
            return found
        folder = request.query_params.get("folder", "")
        return JSONResponse(connections.usable(folder, found.subject))

    async def my_settings(request: Request) -> Response:
        # Mein Bereich of the standalone edition: one channel, no deputies.
        found = await person(request)
        if isinstance(found, Response):
            return found
        channels = [{"value": "mail", "title": {"de": "Mail: mail", "en": "Mail: mail"}}]
        values = {"channels": ["mail"], "mute_info": False, "locale": "de", "quiet_hours": None}
        runtime = {"options": {"channels": channels}}
        group = {"etag": '"0a1b2c3d"', "values": values, "runtime": runtime}
        return JSONResponse({"groups": {"notifications": group, "deputies": {"count": 0}}})

    return [
        Route("/api/v1/me/settings", my_settings),
        *(Route("/api/v1" + p, page) for p in ADMIN_PAGES),
        Route("/api/v1/connections", create, methods=["POST"]),
        Route("/api/v1/connections/{name}/use-rights", share, methods=["POST"]),
        Route("/api/v1/connections/{name}/secrets", secret, methods=["POST"]),
        Route("/api/v1/editor/connections", usable),
    ]


def task_routes(person: Person, submissions: Submissions) -> list[Route]:
    """Ben's list of tasks: approval 8 reached him through an escalation stage
    (FLO-09-A4); the items are flow-api's own (``papaia_flow_services.tasks``)."""

    def own_tasks(subject: str) -> list[dict[str, Any]]:
        if subject == "u-dana":
            # The data owner of the submitted drafts (issue 262).
            return flow_tasks.ordered(submissions.tasks(subject))
        if subject != "u-ben":
            return []
        # The reviewer slots of the submitted drafts (FLOW-092).
        reviews = submissions.tasks(subject)
        task = {"id": 8, "run_id": 43, "workflow": "purchase", "folder": "einkauf",
                "since": dt.datetime(2026, 11, 30, 9, tzinfo=dt.UTC),
                "due_at": dt.datetime.fromisoformat(str(ESCALATED["due_at"]))}  # fmt: skip
        return flow_tasks.ordered([flow_tasks.approval_item(task, escalated=True), *reviews])

    async def my_tasks(request: Request) -> Response:
        found = await person(request)
        if isinstance(found, JSONResponse):
            return found
        return JSONResponse({"format": flow_tasks.FORMAT, "tasks": own_tasks(found.subject)})

    async def my_tasks_summary(request: Request) -> Response:
        found = await person(request)
        if isinstance(found, JSONResponse):
            return found
        now = dt.datetime(2026, 11, 23, 9, tzinfo=dt.UTC)
        return JSONResponse(flow_tasks.summary(own_tasks(found.subject), now))

    return [
        Route("/api/v1/me/tasks", my_tasks),
        Route("/api/v1/me/tasks/summary", my_tasks_summary),
    ]


def release_routes(person: Person, submissions: Submissions) -> list[Route]:
    async def one_release(request: Request) -> Response:
        found = await person(request)
        if isinstance(found, JSONResponse):
            return found
        release_id = request.path_params["release_id"]
        submitted = (
            submissions.view(int(release_id), found.subject) if release_id.isdigit() else None
        )
        if submitted is not None:
            return JSONResponse(submitted)
        if release_id == "23":
            return JSONResponse(decided_view(found.subject))
        if release_id not in RELEASES:
            return JSONResponse({"code": "FLOW-API-NOT-FOUND"}, status_code=404)
        return JSONResponse(release_view(release_id, found.subject))

    return [Route("/api/v1/releases/{release_id}", one_release)]


def stand_in_api(verifier: OidcVerifier, trials: TrialStack) -> Starlette:  # noqa: PLR0915 - one route each
    drafts = Drafts()
    decided: list[dict[str, Any]] = []
    decided_block: list[dict[str, Any]] = []
    submissions = Submissions(REGISTRY)

    async def person(request: Request, *, deciding: bool = False) -> Principal | JSONResponse:
        auth = request.headers.get("authorization", "")
        try:
            principal = await verifier.verify(auth.removeprefix("Bearer "))
        except TokenError:
            return refusal(request, "FLOW-API-UNAUTHENTICATED")
        if not principal.roles:
            return refusal(request, "FLOW-API-FORBIDDEN")
        if DECIDE in principal.scopes and not deciding:
            return refusal(request, "FLOW-APPROVAL-SCOPE-DECISION-ONLY")
        return principal

    async def approval(request: Request) -> Response:
        found = await person(request)
        if isinstance(found, JSONResponse):
            return found
        if request.path_params["task"] == "8" and found.subject == "u-ben":
            return JSONResponse(ESCALATED)
        if request.path_params["task"] == "9" and found.subject == "u-ben":
            return JSONResponse(BLOCK)
        if request.path_params["task"] != "7":
            return refusal(request, "FLOW-APPROVAL-NOT-ASSIGNED")
        return JSONResponse(APPROVAL)

    async def decide(request: Request) -> Response:
        found = await person(request, deciding=True)
        if isinstance(found, JSONResponse):
            return found
        body = await request.json()
        if DECIDE not in found.scopes:
            return refusal(request, "FLOW-APPROVAL-SCOPE-REQUIRED")
        task = {"7": APPROVAL, "9": BLOCK}.get(request.path_params["task"])
        if task is None or (task is BLOCK and found.subject != "u-ben"):
            return refusal(request, "FLOW-APPROVAL-NOT-ASSIGNED")
        votes = decided if task is APPROVAL else decided_block
        checks = (
            (found.subject == STARTER, "FLOW-APPROVAL-SELF"),
            (body.get("parameter_hash") != task["parameter_hash"], "FLOW-APPROVAL-STALE"),
            (body.get("outcome") not in task["outcomes"], "FLOW-API-INVALID-REQUEST"),
            (bool(votes), "FLOW-APPROVAL-ALREADY-DECIDED"),
        )
        refused = next((code for failed, code in checks if failed), None)
        if refused is not None:
            return refusal(request, refused)
        comment = body.get("comment")
        votes.append({"sub": found.subject, "outcome": body.get("outcome"), "comment": comment})
        return JSONResponse({"task": task["task"], "decided": True})

    async def catalogue(request: Request) -> Response:
        found = await person(request)
        return found if isinstance(found, Response) else JSONResponse(CATALOGUE)

    async def draft(request: Request) -> Response:
        found = await person(request)
        name = request.path_params["name"]
        if isinstance(found, Response):
            return found
        if not _NAME.fullmatch(name):
            return JSONResponse({"code": "FLOW-API-NOT-FOUND"}, status_code=404)
        if request.method == "GET":
            return drafts.read(name, found.subject)
        return drafts.save(name, found.subject, request.headers, await request.json())

    async def accounts(request: Request) -> Response:
        # The accounts of the person's rights of use (ADR 0152, ADR 0169).
        found = await person(request)
        if isinstance(found, Response):
            return found
        return JSONResponse({"service_accounts": sorted(USABLE.get(found.subject, ()))})

    async def folders(request: Request) -> Response:
        found = await person(request)
        if isinstance(found, Response):
            return found
        return JSONResponse({"folders": FOLDERS, "default_folder": None, "may_create_top": False})

    async def lock(request: Request) -> Response:
        found = await person(request)
        name = request.path_params["name"]
        if isinstance(found, Response):
            return found
        holder = drafts.locks.setdefault(name, found.subject)
        if holder != found.subject:
            return JSONResponse({"code": "FLOW-DRAFT-LOCKED", "holder": holder}, status_code=409)
        return JSONResponse({"lock": {"holder": holder, "mine": True}})

    async def release(request: Request) -> Response:
        found = await person(request)
        name = request.path_params["name"]
        if isinstance(found, Response):
            return found
        ended = drafts.locks.get(name) == found.subject
        if ended:
            del drafts.locks[name]
        return JSONResponse({"released": ended})

    return Starlette(
        routes=[
            *run_routes(person, decided, submissions),
            *admin_routes(person),
            *task_routes(person, submissions),
            *submission_routes(person, refusal, submissions),
            *trials.routes(person),
            Route("/api/v1/catalogue", catalogue),
            Route("/api/v1/service-accounts", accounts),
            Route("/api/v1/folders", folders),
            Route("/api/v1/workflows/{name}/draft", draft, methods=["GET", "PUT"]),
            Route("/api/v1/workflows/{name}/edit-lock", lock, methods=["POST"]),
            Route("/api/v1/workflows/{name}/edit-lock/release", release, methods=["POST"]),
            Route("/api/v1/approvals/{task}", approval),
            *release_routes(person, submissions),
            Route("/api/v1/approvals/{task}/decision", decide, methods=["POST"]),
        ]
    )


async def main() -> None:
    key = ec.generate_private_key(ec.SECP256R1())
    kid = "flow-console-e2e"
    issuer = ConsoleIssuer(
        ContextAssertions(key, kid, "", "").jwks(),
        CONSOLE + "/auth/callback",
        backchannel_uri=CONSOLE + "/auth/backchannel-logout",
        base_url=IDP,
        engine_jwks=TrialStack.engine_jwks(),
        engine_redirect=CONSOLE + TRIAL_CALLBACK,
    )
    async with httpx.AsyncClient(timeout=10.0) as http:

        async def deliver(uri: str, token: str) -> None:
            await http.post(uri, data={"logout_token": token})

        issuer.deliver = deliver
        config = ConsoleConfig(
            url=CONSOLE,
            issuer=ISSUER,
            authorize_url=IDP + "/authorize",
            token_url=IDP + "/token",
            logout_url=IDP + "/logout",
            jwks_url=IDP + "/jwks",
            key=key,
            kid=kid,
            static_dir=HERE.parent / "dist",
            contact=CONTACT,
        )
        trials = TrialStack(http, IDP, ISSUER)
        bff = Console(config, http, control=trials)
        api = stand_in_api(OidcVerifier(ISSUER, "flow", Jwks(IDP + "/jwks", http)), trials)
        servers = [
            uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
            for app, port in ((issuer.app(), ISSUER_PORT), (bff.gateway(api), CONSOLE_PORT))
        ]
        await asyncio.gather(*(server.serve() for server in servers), trials.work())


if __name__ == "__main__":
    asyncio.run(main())
