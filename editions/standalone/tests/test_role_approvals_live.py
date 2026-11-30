"""An approval for a role reaches the persons of the role on a live installation (FLO-30, FLO-18).

Way a in throw-away containers: install, then

* ``flowctl persons add`` gives Ben and Dana the role ``flow-reviewer`` and
  Fritz the role ``flow-author`` only; the directory records the roles at once;
* an author releases a workflow whose approval step names the role
  ``flow-reviewer`` (as the shipped ``waiting.yaml`` of the acceptance does)
  and starts it;
* Ben and Dana find the task in ``GET /me/tasks``; Fritz finds nothing, and
  his decision is refused with 403; Ben decides and the run continues;
* after ``flowctl persons set --user dana.pruefung --role flow-member`` a new
  task of the role no longer reaches Dana.

Before the fix the task lists of Ben and Dana were empty: the role was taken
for a group of the provider, which gives persons roles and no groups.

Skipped unless ``FLOW_ROLE_APPROVALS_LIVE=1``. It needs a delivery copy
prepared for a shared host, as ``test_directory_live.py`` describes, named
by ``FLOW_ROLE_APPROVALS_LIVE_DELIVERY``, and ``FLOW_ROLE_APPROVALS_LIVE_PROJECT``,
``FLOW_ROLE_APPROVALS_LIVE_HOST``, ``FLOW_ROLE_APPROVALS_LIVE_PORT`` and
``FLOW_ROLE_APPROVALS_LIVE_HTTP_PORT``. The installation is removed at the
end (``flowctl uninstall --purge``), also after a failure. No password,
token or secret is printed.
"""

from __future__ import annotations

import os
import re
import secrets
import subprocess
import time
from collections.abc import Iterator
from typing import Any

import pytest
from test_directory_live import ADMIN, FOLDER, Live

LIVE = os.environ.get("FLOW_ROLE_APPROVALS_LIVE") == "1"
pytestmark = pytest.mark.skipif(
    not LIVE, reason="needs FLOW_ROLE_APPROVALS_LIVE=1 and a Docker host"
)

PREFIX = "FLOW_ROLE_APPROVALS_LIVE"
ACCOUNT = "svc-flow-abnahme"
_FIRST = re.compile(r"\): (\S+)\s*$", re.MULTILINE)
_ID = re.compile(r'"id":\s*"?([A-Za-z0-9-]{1,64})"?')
_RUN = re.compile(r'"run_id":\s*(\d+)')
WORKFLOW = f"""\
apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata:
  name: abnahme-rolle
  folder: abnahme
  title: Freigabe durch die Prüfung
spec:
  data_class: internal
  run_as: {{mode: service, identity: {ACCOUNT}}}
  triggers:
    - id: start
      type: manual@1
  steps:
    - id: mark
      type: set@1
      values: {{stock: true}}
    - id: release
      type: approval@1
      assignees: {{roles: [flow-reviewer]}}
      outcomes: [approved, rejected]
    - id: done
      type: end@1
      outcome: succeeded
"""
FINAL = {"succeeded", "failed", "cancelled", "halted", "paused"}


def _first_password(done: subprocess.CompletedProcess[str]) -> str:
    assert done.returncode == 0, done.stderr[-2000:]
    found = _FIRST.search(done.stdout)
    assert found is not None, "no first password in the output"
    return found[1]


def _call(method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
    item: dict[str, Any] = {"method": method, "path": path}
    if body is not None:
        item["body"] = body
    return item


@pytest.fixture(scope="module")
def live() -> Iterator[Live]:
    installation = Live(PREFIX)
    try:
        done = installation.flowctl(
            "install", "--host", installation.host, "--port", str(installation.port),
            "--http-port", str(installation.http_port), "--project", installation.project,
            "--admin", ADMIN,
        )  # fmt: skip
        assert done.returncode == 0, done.stdout[-3000:] + done.stderr[-3000:]
        yield installation
    finally:
        installation.flowctl("uninstall", "--purge")


def _tasks_of(listed: dict[str, Any], run_id: str) -> list[str]:
    """The approval tasks of ``run_id`` in a task list read with ``fields``."""
    tasks = (listed.get("fields") or {}).get("tasks") or []
    return [
        str(t["ref"]["task"])
        for t in tasks
        if isinstance(t, dict)
        and isinstance(t.get("ref"), dict)
        and str(t["ref"].get("run_id")) == run_id
        and "task" in t["ref"]
    ]


def _my_tasks() -> dict[str, Any]:
    return {**_call("GET", "/api/v1/me/tasks"), "fields": ["tasks"]}


def test_an_approval_for_a_role_reaches_the_persons_of_the_role(live: Live) -> None:  # noqa: PLR0915 - one story
    passwords: dict[str, str] = {}
    deputy = "olaf.vertretung"
    _first_password(live.flowctl("persons", "add", "--user", deputy, "--role", "flow-member"))
    passwords["dora.freigabe"] = _first_password(
        live.flowctl("persons", "add", "--user", "dora.freigabe", "--role", "flow-admin")
    )
    ids = live.control({"action": "directory", "admin": "dora.freigabe", "wait_s": 360})["ids"]
    live.control({"action": "folder", "path": FOLDER,
                  "owners": [ids[ADMIN], ids[deputy], ids["dora.freigabe"]]})  # fmt: skip
    for user, role, binding in (
        ("anna.autorin", "flow-author", "editor"),
        ("fritz.autor", "flow-author", "editor"),
        ("ben.pruefer", "flow-reviewer", "reviewer"),
        ("dana.pruefung", "flow-reviewer", "reviewer"),
    ):
        passwords[user] = _first_password(
            live.flowctl("persons", "add", "--user", user, "--role", role,
                         "--folder", FOLDER, "--binding", binding)
        )  # fmt: skip
    # No reconcile here: flowctl persons add made the directory current at once.
    ids = live.control({"action": "directory", "admin": "dana.pruefung", "wait_s": 30})["ids"]

    changed: dict[str, str] = {}

    def person(user: str, calls: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if user in changed:
            found = live.person(user, changed[user], "", calls)
        else:
            changed[user] = secrets.token_urlsafe(24)
            found = live.person(user, passwords[user], changed[user], calls)
        assert found["result"] == "signed-in", (user, found["result"])
        return list(found["calls"])

    use, assign = person(
        "dora.freigabe",
        [
            _call("POST", f"/api/v1/service-accounts/{ACCOUNT}/rights",
                  {"right": "use", "kind": "person", "subject": ids["anna.autorin"]}),
            _call("POST", f"/api/v1/service-accounts/{ACCOUNT}/rights",
                  {"right": "assign", "kind": "person", "subject": ids["dora.freigabe"]}),
        ],
    )  # fmt: skip
    assert use["status"] == 201, use  # noqa: PLR2004
    assert assign["status"] == 201, assign  # noqa: PLR2004
    # The data owner of the folder decides a slot of the release (SE-23).
    live.control({"action": "designation", "kind": "data_owner", "person": ids["dana.pruefung"],
                  "path": FOLDER})  # fmt: skip
    # A group the directory does not know is refused with the finding at the step.
    stray = WORKFLOW.replace("{roles: [flow-reviewer]}", "{groups: [/gibt/es-nicht]}")
    (unknown,) = person(
        "anna.autorin",
        [_call("POST", "/api/v1/releases", {"definition": stray, "deputy": ids[deputy]})],
    )
    assert unknown["status"] == 422, unknown  # noqa: PLR2004
    assert "FLOW-APPROVAL-ASSIGNEE-UNKNOWN" in unknown["body"], unknown
    (released,) = person(
        "anna.autorin",
        [_call("POST", "/api/v1/releases", {"definition": WORKFLOW, "deputy": ids[deputy]})],
    )
    assert released["status"] == 201, released  # noqa: PLR2004
    assert "FLOW-APPROVAL-ASSIGNEE" not in released["body"]
    found_id = _ID.search(released["body"])
    assert found_id is not None, released
    release_id = found_id[1]
    (shown,) = person(
        "ben.pruefer",
        [{**_call("GET", f"/api/v1/releases/{release_id}"), "fields": ["slots", "state"]}],
    )
    deciders = {"reviewer": "ben.pruefer", "service_account": "dora.freigabe",
                "data_owner": "dana.pruefung"}  # fmt: skip
    approved: dict[str, Any] = {}
    for slot in shown["fields"]["slots"]:
        (approved,) = person(
            deciders[slot],
            [{**_call("POST", f"/api/v1/releases/{release_id}/decision",
                      {"slot": slot, "decision": "approve"}), "fields": ["state"]}],
        )  # fmt: skip
        assert approved["status"] == 200, approved  # noqa: PLR2004
    assert approved["fields"]["state"] == "approved", approved["fields"]
    (activated,) = person(
        "dora.freigabe",
        [_call("POST", "/api/v1/workflows", {"definition": WORKFLOW, "state": "active"})],
    )
    assert activated["status"] == 201, activated  # noqa: PLR2004

    def start_and_wait() -> str:
        (started,) = person(
            "anna.autorin", [_call("POST", "/api/v1/runs", {"workflow": "abnahme-rolle"})]
        )
        assert started["status"] == 201, started  # noqa: PLR2004
        found_run = _RUN.search(started["body"])
        assert found_run is not None, started
        run_id = found_run[1]
        for _ in range(45):
            (listed,) = person("ben.pruefer", [_my_tasks()])
            if _tasks_of(listed, run_id):
                return run_id
            time.sleep(4)
        (state,) = person(
            "anna.autorin",
            [{**_call("GET", f"/api/v1/runs/{run_id}"), "fields": ["state", "wait_reason"]}],
        )
        pytest.fail(f"run {run_id} {state.get('fields')}: no task for the role reached Ben")

    run_id = start_and_wait()
    print(f"run {run_id}")  # noqa: T201
    (dana,) = person("dana.pruefung", [_my_tasks()])
    assert _tasks_of(dana, run_id), dana
    (fritz_list,) = person("fritz.autor", [_my_tasks()])
    assert not _tasks_of(fritz_list, run_id), fritz_list
    (ben_list,) = person("ben.pruefer", [_my_tasks()])
    (task,) = _tasks_of(ben_list, run_id)
    (read,) = person(
        "ben.pruefer",
        [{**_call("GET", f"/api/v1/approvals/{task}"), "fields": ["parameter_hash"]}],
    )
    vote = {"task": int(task), "outcome": "approved",
            "parameter_hash": read["fields"]["parameter_hash"]}  # fmt: skip
    # Decided as the console's page decides: with the decision scope (SE-48).
    (shown_fritz, refused) = person(
        "fritz.autor",
        [_call("GET", f"/api/v1/approvals/{task}"), {"decide": True, "body": vote}],
    )
    assert shown_fritz["status"] == 403, shown_fritz  # noqa: PLR2004
    assert "FLOW-APPROVAL-NOT-ASSIGNED" in shown_fritz["body"], shown_fritz
    assert "FLOW-APPROVAL-NOT-ASSIGNED" in refused["body"], refused
    (decided,) = person("ben.pruefer", [{"decide": True, "body": vote}])
    assert decided["status"] == 200, decided  # noqa: PLR2004
    # The page reads flow-api's answer to the decision: 200, decided.
    assert '"status":200' in decided["body"].replace(" ", ""), decided
    assert '"decided":true' in decided["body"].replace(" ", ""), decided
    run: dict[str, Any] = {}
    for _ in range(30):
        (got,) = person(
            "anna.autorin",
            [{**_call("GET", f"/api/v1/runs/{run_id}"), "fields": ["state", "wait_reason"]}],
        )
        run = got["fields"]
        if run.get("state") in FINAL:
            break
        time.sleep(4)
    print(f"run {run_id} {run}")  # noqa: T201
    assert run.get("state") == "succeeded", run

    # The role is taken from Dana at the provider: at once, no new task of the role.
    done = live.flowctl("persons", "set", "--user", "dana.pruefung", "--role", "flow-member")
    assert done.returncode == 0, done.stderr[-2000:]
    second = start_and_wait()
    (dana_after,) = person("dana.pruefung", [_my_tasks()])
    assert not _tasks_of(dana_after, second), dana_after
