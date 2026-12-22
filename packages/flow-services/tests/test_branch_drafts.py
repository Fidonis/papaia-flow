"""An if/else as the console's editor stores it passes flow-api's draft check.

The save of a draft (``PUT /workflows/{name}/draft``) plans the definition
with ``workflows.plan`` and refuses it when the plan is not ok. The editor
keeps an empty "Sonst" while the person works and leaves it out when it
stores the draft, because a step list has at least one step; these are the
drafts of the browser test ``apps/console/e2e/editor-branches.spec.ts`` as
they are stored.
"""

from __future__ import annotations

import copy
import json
from typing import Any

from papaia_flow_providers import docs
from papaia_flow_release.environment import Environment
from papaia_flow_services import workflows

PDF = "${trigger.data.content_type == 'application/pdf'}"
READ = {"id": "pdf_text", "type": "docs/pdf_text@1"}
STOP = {"id": "end", "type": "end@1", "outcome": "failed"}
FILED = {"id": "artifact_put", "type": "artifact.put@1", "content": "PDF gelesen"}


def _draft(branch: dict[str, Any], *after: dict[str, Any]) -> str:
    return json.dumps(
        {
            "apiVersion": "flow.papaia/v1beta1",
            "kind": "Workflow",
            "metadata": {"name": "pdf-eingang", "folder": "finanzen", "title": "PDF-Eingang"},
            "spec": {
                "data_class": "internal",
                # As in the browser test: under a service account, so the steps
                # are not bound to the one section of a person's token (P-05).
                "run_as": {"mode": "service", "identity": "svc-flow-office"},
                "triggers": [{"id": "manual", "type": "manual@1"}],
                "steps": [branch, *after],
            },
        }
    )


def _branch(otherwise: list[dict[str, Any]] | None) -> dict[str, Any]:
    step: dict[str, Any] = {
        "id": "switch",
        "type": "switch@1",
        "cases": [{"when": PDF, "steps": [READ]}],
    }
    if otherwise is not None:
        step["default"] = otherwise
    return copy.deepcopy(step)


def _plan(text: str) -> dict[str, Any]:
    return workflows.plan(text, workflows.registry_of([docs.MANIFEST]), Environment("dev"))


def _issues(plan: dict[str, Any]) -> list[tuple[str, str]]:
    return [(i["code"], i["path"]) for i in plan["issues"]]


def test_the_literal_if_else_is_stored() -> None:
    """Wenn PDF: read it, Sonst: end with a failure; then on in the main line."""
    plan = _plan(_draft(_branch([STOP]), FILED))
    assert _issues(plan) == []
    assert plan["ok"]


def test_an_if_else_without_sonst_is_stored() -> None:
    """An empty "Sonst" as the editor stores it: left out."""
    plan = _plan(_draft(_branch(None), FILED))
    assert _issues(plan) == []
    assert plan["ok"]


def test_a_lane_that_rejoins_later_is_stored() -> None:
    """The PDF lane rejoins after "Benachrichtigen", which runs only in "Sonst"."""
    notify = {
        "id": "notify",
        "type": "notify@1",
        "to": {"groups": ["office"]},
        "text": "Ein PDF ist da.",
    }
    plan = _plan(_draft(_branch([notify, STOP]), FILED))
    assert _issues(plan) == []
    assert plan["ok"]


def test_an_empty_sonst_is_refused() -> None:
    """Why the editor leaves it out: a step list has at least one step."""
    plan = _plan(_draft(_branch([]), FILED))
    assert not plan["ok"]
    assert ("FLOW-SCHEMA-RANGE", "/spec/steps/0/default") in _issues(plan)
