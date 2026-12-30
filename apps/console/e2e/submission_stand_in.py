"""The submission of a draft for review in the stand-in API (FLOW-092).

Two stored drafts of Anna in the folder ``personal``: ``meldung`` (level T,
the reviewer slot) and ``ablage`` (level H: it moves files under a service
account, so it needs a deputy and the slot of the account). The preview of
``POST /workflows/plan`` is derived with flow-api's own planning and risk
rules (``workflows.plan``, ``risk.classify``, ``service_accounts.release_slots``,
``inventory.writes``) against the catalogue's manifests; the rights and the
store are the stand-in's: Anna and Dana may edit, Ben may not, one release
at a time per workflow. ``POST /releases`` keeps the release in memory; Ben
finds the reviewer slot in his tasks, and the review page of the release
shows Anna the fixed text of her own version. The database tests of flow-api
prove the real rules (``test_submission_preview.py``).

A third draft of Anna, ``einordnung``, has a model step with a test set
(issue 262). It is not in the library of the stand-in, so the other specs see the
rows they know. Its test-set run goes from queued to running to its result
with each reading of the release: the first run fails one case, the second
passes. What the page shows comes from ``review_view.evaluation``, and a
decision or activation is refused by the release gate's own rule.
"""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from papaia_flow_definition.errors import DefinitionError
from papaia_flow_definition.strict_yaml import load
from papaia_flow_release.environment import ConnectionBinding, Environment
from papaia_flow_release.evaluation import llm_steps
from papaia_flow_release.evaluation import refusal as gate
from papaia_flow_release.risk import classify
from papaia_flow_release.routes import policy_from
from papaia_flow_services import inventory, review_view, service_accounts, workflows
from papaia_flow_services import tasks as flow_tasks
from papaia_flow_services.oidc import Principal

ROOT = Path(__file__).resolve().parents[3]
EDITORS = frozenset({"u-anna", "u-dana"})
ENVIRONMENT = Environment(
    "dev",
    connections={"dev-files": ConnectionBinding("dev-files", "files@1", "provider-files.internal")},
    model_routes=policy_from(
        {
            "models": [
                {"alias": "papaia-chat", "location": "local", "max_class": "professional_secret"}
            ]
        }
    ),
)
MELDUNG = {
    "apiVersion": "flow.papaia/v1beta1",
    "kind": "Workflow",
    "metadata": {"name": "meldung", "folder": "personal", "title": "Meldung"},
    "spec": {
        "data_class": "internal",
        "run_as": {"mode": "caller"},
        "triggers": [{"id": "form", "type": "form@1", "title": "Meldung abgeben"}],
        "steps": [
            {
                "id": "festhalten",
                "title": "Ergebnis festhalten",
                "type": "set@1",
                "values": {"n": 1},
            }
        ],
    },
}
ABLAGE = load(
    (ROOT / "deploy/reference/a5-continuous.yaml")
    .read_text(encoding="utf-8")
    .replace("name: a5-continuous", "name: ablage")
    .replace("folder: reference", "folder: personal")
    .replace('title: "A5 continuous operation"', "title: Ablage")
    .replace("svc-flow-demo", "svc-flow-office")
).data
DRAFTS = {"meldung": MELDUNG, "ablage": ABLAGE}
EINORDNUNG = {
    "apiVersion": "flow.papaia/v1beta1",
    "kind": "Workflow",
    "metadata": {"name": "einordnung", "folder": "personal", "title": "Einordnung"},
    "spec": {
        "data_class": "internal",
        "compliance": {"ai_act": "minimal"},
        "run_as": {"mode": "caller"},
        "triggers": [{"id": "start", "type": "manual@1", "title": "Von Hand"}],
        "steps": [
            {
                "id": "einordnen",
                "title": "Anfrage einordnen",
                "type": "llm@1",
                "model": "papaia-chat",
                "system": "Answer offer or question.",
                "input": {"text": "${trigger.data.text}"},
                "tests": {
                    "cases": [
                        {
                            "name": "angebot",
                            "input": {"text": "Offer for chairs"},
                            "expect": {"contains": ["offer"]},
                        },
                        {
                            "name": "frage",
                            "input": {"text": "When do you open?"},
                            "expect": {"contains": ["question"]},
                        },
                    ]
                },
            }
        ],
    },
}

Person = Callable[[Request], Awaitable[Principal | JSONResponse]]
Refusal = Callable[[Request, str], JSONResponse]


def _empty(reason: str) -> dict[str, Any]:
    return {
        "allowed": False,
        "reason": reason,
        "risk_level": None,
        "risk_reasons": [],
        "slots": [],
        "deputy_required": False,
        "deputy": None,
        "four_eyes": True,
        "change_class": None,
        "changes": None,
        "compare": None,
    }


class Submissions:
    """Releases and deputies of the stand-in, in memory."""

    def __init__(self, registry: Any) -> None:
        self.registry = registry
        self.releases: dict[int, dict[str, Any]] = {}
        self.deputies: dict[str, str] = {}
        self.next = 100
        # The test-set runs of a release, oldest first (issue 262).
        self.runs: dict[int, list[dict[str, Any]]] = {}

    def pending(self, workflow: str) -> bool:
        return any(
            r["workflow"] == workflow and r["state"] == "submitted" for r in self.releases.values()
        )

    def _planned(self, text: str) -> tuple[dict[str, Any], dict[str, Any]] | None:
        try:
            data = load(text).data
        except DefinitionError:
            return None
        planned = workflows.plan(text, self.registry, ENVIRONMENT)
        return (data, planned) if planned["ok"] else None

    def preview(self, text: str, subject: str) -> dict[str, Any]:
        name = workflows.workflow_name(text)
        if not name:
            return _empty("definition_invalid")
        if subject not in EDITORS:
            return _empty("no_edit_right")
        found = self._planned(text)
        if found is None:
            return _empty("definition_invalid")
        data, planned = found
        caps = planned["capabilities"]
        risk = classify(data, caps, private_folder=False)
        writes = inventory.writes(caps)
        deputy = self.deputies.get(name)
        reason = (
            "already_in_review"
            if self.pending(name)
            else "deputy_missing"
            if writes and deputy is None
            else None
        )
        return {
            "allowed": reason is None,
            "reason": reason,
            "risk_level": risk.level,
            "risk_reasons": list(risk.reasons),
            "slots": service_accounts.release_slots(
                risk.slots, service_accounts.declared_account(data)
            ),
            "deputy_required": writes,
            "deputy": deputy,
            "four_eyes": True,
            "change_class": "new",
            "changes": review_view.changes(None, data),
            "compare": review_view.compare(None, text),
        }

    def row(self, workflow: str, subject: str) -> dict[str, Any]:
        if subject not in EDITORS:
            return {"may_submit": False, "reason": "no_edit_right"}
        if self.pending(workflow):
            return {"may_submit": False, "reason": "already_in_review"}
        return {"may_submit": True, "reason": None}

    def submit(self, body: dict[str, Any], subject: str) -> dict[str, Any] | str:
        """The stored release, or the code of the refusal."""
        if set(body) - {"definition", "change_note", "deputy"}:
            return "FLOW-API-INVALID-REQUEST"
        text = body.get("definition")
        preview = self.preview(text if isinstance(text, str) else "", subject)
        if preview["reason"] == "no_edit_right":
            return "FLOW-ACCESS-NO-ROLE"
        if preview["reason"] == "definition_invalid":
            return "FLOW-API-DEFINITION-INVALID"
        if preview["reason"] == "already_in_review":
            return "FLOW-API-CONFLICT"
        deputy = body.get("deputy")
        if preview["deputy_required"] and (
            not isinstance(deputy, str) or not deputy or deputy == subject
        ):
            return "FLOW-DEPUTY-REQUIRED"
        name = str(workflows.workflow_name(str(text)))
        if isinstance(deputy, str) and deputy:
            self.deputies[name] = deputy
        release_id = self.next
        self.next += 1
        release = {
            "id": release_id,
            "workflow": name,
            "folder": "/personal",
            "environment": "dev",
            "state": "submitted",
            "slots": preview["slots"],
            "risk_level": preview["risk_level"],
            "submitter": subject,
            "created_at": dt.datetime.now(dt.UTC).isoformat(),
            "activated_at": None,
            "change_note": str(body.get("change_note") or ""),
            "decisions": [],
            "definition": str(text),
        }
        found = self._planned(str(text))
        release["lock"] = None if found is None else found[1]["lock"]
        self.releases[release_id] = release
        return _shown(release)

    def _finished(self, release_id: int) -> dict[str, Any] | None:
        done = [r for r in self.runs.get(release_id, []) if r["state"] in {"passed", "failed"}]
        return done[-1] if done else None

    def evaluate(self, release_id: int) -> dict[str, Any]:
        """Queue a test-set run; an open one is returned instead of a second."""
        runs = self.runs.setdefault(release_id, [])
        if not runs or runs[-1]["state"] in {"passed", "failed"}:
            runs.append({"state": "queued", "standin": False, "results": None, "finished_at": None})
        return runs[-1]

    def _work(self, release_id: int) -> None:
        """One step of the worker: queued, running, then the result."""
        runs = self.runs.get(release_id, [])
        if not runs or runs[-1]["state"] in {"passed", "failed"}:
            return
        run = runs[-1]
        if run["state"] == "queued":
            run["state"] = "running"
            return
        (pointer,) = llm_steps(self.releases[release_id]["lock"])
        failed = ["", "contains"] if len(runs) == 1 else ["", ""]
        run["state"] = "failed" if any(failed) else "passed"
        run["results"] = [
            {"step": pointer, "case": i, "failed": check} for i, check in enumerate(failed)
        ]
        run["finished_at"] = dt.datetime.now(dt.UTC).isoformat()

    def decide(self, release_id: int, person: str, body: dict[str, Any]) -> dict[str, Any] | str:
        release = self.releases[release_id]
        approve = body.get("decision") == "approve"
        if person == release["submitter"]:
            return "FLOW-REVIEW-SELF"
        code = gate(release["lock"], self._finished(release_id)) if approve else ""
        if code:
            return code
        release["decisions"].append(
            {
                "slot": str(body.get("slot")),
                "person": person,
                "decision": "approve" if approve else "reject",
                "reason": body.get("reason"),
                "decided_at": dt.datetime.now(dt.UTC).isoformat(),
            }
        )
        slots = {d["slot"] for d in release["decisions"]}
        if not approve:
            release["state"] = "rejected"
        elif set(release["slots"]) <= slots:
            release["state"] = "approved"
        return _shown(release)

    def activate(self, release_id: int) -> str:
        """The refusal code, or "" once the version is active."""
        release = self.releases[release_id]
        code = gate(release["lock"], self._finished(release_id))
        if code or release["state"] != "approved":
            return code or "FLOW-API-CONFLICT"
        release |= {"state": "active", "activated_at": dt.datetime.now(dt.UTC).isoformat()}
        return ""

    def view(self, release_id: int, subject: str) -> dict[str, Any] | None:
        release = self.releases.get(release_id)
        if release is None:
            return None
        text = release["definition"]
        runs = self.runs.get(release_id, [])
        evaluation = review_view.evaluation(
            text, release["lock"], runs[-1] if runs else None, self._finished(release_id)
        )
        if evaluation is not None:
            evaluation["may_start"] = subject in EDITORS
        self._work(release_id)
        return _shown(release) | {
            "evaluation": evaluation,
            "review": {
                "changes": review_view.changes(None, load(text).data),
                "compare": review_view.compare(None, text),
                "model_dependent": review_view.model_dependent(text),
                "version_before": None,
            },
            "self_review": subject == release["submitter"],
        }

    def tasks(self, subject: str) -> list[Any]:
        """The open slots for a person who is not the submitter: Dana's as the
        data owner, the reviewer's for everybody else."""
        mine = "data_owner" if subject == "u-dana" else "reviewer"
        return [
            flow_tasks.release_item(r, mine)
            for r in self.releases.values()
            if r["submitter"] != subject
            and mine in flow_tasks.open_slots(r, (d["slot"] for d in r["decisions"]))
        ]


def _shown(release: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in release.items() if k not in {"definition", "lock"}}


def routes(person: Person, refusal: Refusal, submissions: Submissions) -> list[Route]:
    async def plan(request: Request) -> Response:
        found = await person(request)
        if isinstance(found, Response):
            return found
        body = await request.json()
        text = body.get("definition") if isinstance(body, dict) else None
        if not isinstance(text, str):
            return refusal(request, "FLOW-API-INVALID-REQUEST")
        return JSONResponse({"ok": True, "submission": submissions.preview(text, found.subject)})

    async def releases(request: Request) -> Response:
        found = await person(request)
        if isinstance(found, Response):
            return found
        if request.method == "GET":
            workflow = request.query_params.get("workflow")
            listed = sorted(submissions.releases.values(), key=lambda r: -int(r["id"]))
            return JSONResponse(
                {"releases": [_shown(r) for r in listed if r["workflow"] == workflow]}
            )
        body = await request.json()
        done = submissions.submit(body if isinstance(body, dict) else {}, found.subject)
        if isinstance(done, str):
            return refusal(request, done)
        return JSONResponse(done, status_code=201)

    async def evaluate(request: Request) -> Response:
        found = await person(request)
        if isinstance(found, Response):
            return found
        if found.subject not in EDITORS:
            return refusal(request, "FLOW-ACCESS-NO-ROLE")
        return JSONResponse(submissions.evaluate(request.path_params["id"]), status_code=201)

    async def decide(request: Request) -> Response:
        found = await person(request)
        if isinstance(found, Response):
            return found
        done = submissions.decide(request.path_params["id"], found.subject, await request.json())
        return refusal(request, done) if isinstance(done, str) else JSONResponse(done)

    async def activate(request: Request) -> Response:
        found = await person(request)
        if isinstance(found, Response):
            return found
        code = submissions.activate(request.path_params["id"])
        return refusal(request, code) if code else JSONResponse({"version": "1.0"}, status_code=201)

    return [
        Route("/api/v1/releases/{id:int}/evaluation", evaluate, methods=["POST"]),
        Route("/api/v1/releases/{id:int}/decision", decide, methods=["POST"]),
        Route("/api/v1/releases/{id:int}/activate", activate, methods=["POST"]),
        Route("/api/v1/workflows/plan", plan, methods=["POST"]),
        Route("/api/v1/releases", releases, methods=["GET", "POST"]),
    ]


def library_rows(submissions: Submissions, subject: str) -> list[dict[str, Any]]:
    """The two drafts as rows of the library, with ``may_submit``."""
    return [
        {
            "workflow": name,
            "title": str(document["metadata"]["title"]),
            "description": "",
            "status": "in_review" if submissions.pending(name) else "draft",
            "triggers": [str(t["type"]) for t in document["spec"]["triggers"]],
            "last_run": None,
            "owner": "u-anna",
            "owner_name": "Anna Albrecht",
            "folder": "personal",
        }
        | submissions.row(name, subject)
        for name, document in DRAFTS.items()
    ]


def seeded() -> dict[str, Any]:
    """The drafts as the stand-in's store holds them (JSON round trip)."""
    drafts = DRAFTS | {"einordnung": EINORDNUNG}
    return {name: json.loads(json.dumps(doc)) for name, doc in drafts.items()}
