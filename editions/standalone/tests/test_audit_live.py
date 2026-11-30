"""The audit log names the starter and the decider of a run on a live installation (FLO-52-A1).

Way a in throw-away containers: install, then

* ``flowctl persons add`` gives Anna the role ``flow-author``, Ben the role
  ``flow-reviewer`` and Dora the role ``flow-admin``;
* Anna releases a workflow whose form starts it and whose approval step names
  the role ``flow-reviewer``; it is approved and activated;
* Anna sends the form, Ben decides the approval, the run succeeds;
* ``GET /api/v1/audit?run=<id>`` as Dora names Anna's start (way ``form``,
  the deployment digest) and Ben's decision, each with the subject id, the
  display name of the directory and the time, newest first; ``actor`` of Ben
  gives the decision only; Fritz (``flow-author``) gets 403.

Before the fix the answer was an empty list: the start was handed only to
the platform audit of the stack and the decision lives in the governance
chain.

With ``FLOW_AUDIT_LIVE_BROWSER=1`` the same story runs once more in the
browser (``apps/console/e2e-delivery/audit.spec.ts``, Chromium of the local
Playwright): Anna sends the form, Ben decides on the task page, Dora filters
``/admin/audit`` on the run.

Skipped unless ``FLOW_AUDIT_LIVE=1``. It needs a delivery copy prepared for a
shared host, as ``test_directory_live.py`` describes, named by
``FLOW_AUDIT_LIVE_DELIVERY``, and ``FLOW_AUDIT_LIVE_PROJECT``,
``FLOW_AUDIT_LIVE_HOST``, ``FLOW_AUDIT_LIVE_PORT`` and
``FLOW_AUDIT_LIVE_HTTP_PORT``. The installation is removed at the end
(``flowctl uninstall --purge``), also after a failure. No password, token or
secret is printed.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import secrets
import shutil
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from test_directory_live import ADMIN, FOLDER, Live

LIVE = os.environ.get("FLOW_AUDIT_LIVE") == "1"
BROWSER = os.environ.get("FLOW_AUDIT_LIVE_BROWSER") == "1"
pytestmark = pytest.mark.skipif(not LIVE, reason="needs FLOW_AUDIT_LIVE=1 and a Docker host")

PREFIX = "FLOW_AUDIT_LIVE"
CONSOLE_DIR = Path(__file__).resolve().parents[3] / "apps" / "console"
ACCOUNT = "svc-flow-abnahme"
TITLE = "Antrag mit Freigabe"
# The list of forms names a form by the title of its trigger.
FORM = "Antrag"
_FIRST = re.compile(r"\): (\S+)\s*$", re.MULTILINE)
_ID = re.compile(r'"id":\s*"?([A-Za-z0-9-]{1,64})"?')
_RUN = re.compile(r'"run_id":\s*(\d+)')
WORKFLOW = f"""\
apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata:
  name: abnahme-audit
  folder: abnahme
  title: {TITLE}
spec:
  data_class: internal
  run_as: {{mode: service, identity: {ACCOUNT}}}
  triggers:
    - id: request
      type: form@1
      title: {FORM}
      input_schema:
        type: object
        additionalProperties: false
        required: [subject]
        properties:
          subject: {{type: string, minLength: 1, maxLength: 200, title: Betreff}}
  steps:
    - id: decide
      type: approval@1
      assignees: {{roles: [flow-reviewer]}}
      outcomes: [approve, reject]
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
    tasks = (listed.get("fields") or {}).get("tasks") or []
    return [
        str(t["ref"]["task"])
        for t in tasks
        if isinstance(t, dict)
        and isinstance(t.get("ref"), dict)
        and str(t["ref"].get("run_id")) == run_id
        and "task" in t["ref"]
    ]


class Persons:
    """Persons of the installation, each signed in through the console."""

    def __init__(self, live: Live) -> None:
        self.live = live
        self.first: dict[str, str] = {}
        self.changed: dict[str, str] = {}

    def add(self, user: str, role: str, *binding: str) -> None:
        self.first[user] = _first_password(
            self.live.flowctl("persons", "add", "--user", user, "--role", role, *binding)
        )

    def __call__(self, user: str, calls: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if user in self.changed:
            found = self.live.person(user, self.changed[user], "", calls)
        else:
            self.changed[user] = secrets.token_urlsafe(24)
            found = self.live.person(user, self.first[user], self.changed[user], calls)
        assert found["result"] == "signed-in", (user, found["result"])
        return list(found["calls"])


def _release(live: Live, person: Persons, ids: dict[str, str], deputy: str) -> None:
    use, assign = person(
        "dora.verwaltung",
        [
            _call("POST", f"/api/v1/service-accounts/{ACCOUNT}/rights",
                  {"right": "use", "kind": "person", "subject": ids["anna.autorin"]}),
            _call("POST", f"/api/v1/service-accounts/{ACCOUNT}/rights",
                  {"right": "assign", "kind": "person", "subject": ids["dora.verwaltung"]}),
        ],
    )  # fmt: skip
    assert use["status"] == 201, use  # noqa: PLR2004
    assert assign["status"] == 201, assign  # noqa: PLR2004
    live.control({"action": "designation", "kind": "data_owner", "person": ids["dana.pruefung"],
                  "path": FOLDER})  # fmt: skip
    (released,) = person(
        "anna.autorin",
        [_call("POST", "/api/v1/releases", {"definition": WORKFLOW, "deputy": ids[deputy]})],
    )
    assert released["status"] == 201, released  # noqa: PLR2004
    found_id = _ID.search(released["body"])
    assert found_id is not None, released
    release_id = found_id[1]
    (shown,) = person(
        "ben.pruefer",
        [{**_call("GET", f"/api/v1/releases/{release_id}"), "fields": ["slots", "state"]}],
    )
    deciders = {"reviewer": "ben.pruefer", "service_account": "dora.verwaltung",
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
        "dora.verwaltung",
        [_call("POST", "/api/v1/workflows", {"definition": WORKFLOW, "state": "active"})],
    )
    assert activated["status"] == 201, activated  # noqa: PLR2004


def _audit(person: Persons, query: str) -> list[dict[str, Any]]:
    (read,) = person(
        "dora.verwaltung", [{**_call("GET", f"/api/v1/audit{query}"), "fields": ["audit"]}]
    )
    assert read["status"] == 200, read  # noqa: PLR2004
    rows: list[dict[str, Any]] = read["fields"]["audit"]
    return rows


def test_the_audit_log_names_the_starter_and_the_decider(live: Live) -> None:  # noqa: PLR0915 - one story
    person = Persons(live)
    deputy = "olaf.vertretung"
    person.add(deputy, "flow-member")
    person.add("dora.verwaltung", "flow-admin")
    ids = live.control({"action": "directory", "admin": "dora.verwaltung", "wait_s": 360})["ids"]
    live.control({"action": "folder", "path": FOLDER,
                  "owners": [ids[ADMIN], ids[deputy], ids["dora.verwaltung"]]})  # fmt: skip
    for user, role, binding in (
        ("anna.autorin", "flow-author", "editor"),
        ("fritz.autor", "flow-author", "editor"),
        ("ben.pruefer", "flow-reviewer", "reviewer"),
        ("dana.pruefung", "flow-reviewer", "reviewer"),
    ):
        person.add(user, role, "--folder", FOLDER, "--binding", binding)
    ids = live.control({"action": "directory", "admin": "dana.pruefung", "wait_s": 30})["ids"]
    _release(live, person, ids, deputy)
    # The first sign-in gave every person a name; the directory takes it over.
    live.reconcile()

    (sent,) = person(
        "anna.autorin",
        [_call("POST", "/api/v1/forms/abnahme-audit/submissions",
               {"input": {"subject": "Prüfung des Audit-Logs"}})],
    )  # fmt: skip
    assert sent["status"] == 201, sent  # noqa: PLR2004
    found_run = _RUN.search(sent["body"])
    assert found_run is not None, sent
    run_id = found_run[1]
    task: list[str] = []
    for _ in range(45):
        mine = {**_call("GET", "/api/v1/me/tasks"), "fields": ["tasks"]}
        (listed,) = person("ben.pruefer", [mine])
        task = _tasks_of(listed, run_id)
        if task:
            break
        time.sleep(4)
    assert task, f"run {run_id}: no task reached Ben"
    (read,) = person(
        "ben.pruefer",
        [{**_call("GET", f"/api/v1/approvals/{task[0]}"), "fields": ["parameter_hash"]}],
    )
    vote = {"task": int(task[0]), "outcome": "approve",
            "parameter_hash": read["fields"]["parameter_hash"]}  # fmt: skip
    (decided,) = person("ben.pruefer", [{"decide": True, "body": vote}])
    assert decided["status"] == 200, decided  # noqa: PLR2004
    run: dict[str, Any] = {}
    for _ in range(30):
        (got,) = person(
            "anna.autorin", [{**_call("GET", f"/api/v1/runs/{run_id}"), "fields": ["state"]}]
        )
        run = got["fields"]
        if run.get("state") in FINAL:
            break
        time.sleep(4)
    assert run.get("state") == "succeeded", run

    rows = _audit(person, f"?run={run_id}")
    print("audit", json.dumps(rows, ensure_ascii=False))  # noqa: T201 - synthetic persons, no secret
    assert [(r["action"], r["actor"]) for r in rows] == [
        ("approval.decided", ids["ben.pruefer"]),
        ("run.started", ids["anna.autorin"]),
    ]
    decision, start = rows
    assert all(r.get("actor_name") for r in rows), rows
    assert decision["result"] == "done"
    assert decision["object"] == f"approval_task/{task[0]}"
    assert (start["reason"], start["result"]) == ("form", "done")
    assert str(start["version"]).startswith("sha256:")
    assert dt.datetime.fromisoformat(decision["at"]) >= dt.datetime.fromisoformat(start["at"])
    by_ben = _audit(person, f"?run={run_id}&actor={ids['ben.pruefer']}")
    assert [r["action"] for r in by_ben] == ["approval.decided"]
    (refused,) = person("fritz.autor", [_call("GET", f"/api/v1/audit?run={run_id}")])
    assert refused["status"] == 403, refused  # noqa: PLR2004

    if BROWSER:
        names = {}
        for user in ("anna.autorin", "ben.pruefer", "dora.verwaltung"):
            # The name the console's account menu shows.
            (session,) = person(user, [{**_call("GET", "/auth/session"), "fields": ["name"]}])
            names[user] = str(session["fields"]["name"])
        assert names["anna.autorin"] == start["actor_name"], (names, rows)
        assert names["ben.pruefer"] == decision["actor_name"], (names, rows)
        _browser(live, person, names)


def _browser(live: Live, person: Persons, names: dict[str, str]) -> None:
    """The same story in Chromium (``e2e-delivery/audit.spec.ts``)."""
    npx = shutil.which("npx")
    assert npx is not None, "the browser story needs npx"
    env = {
        **os.environ,
        "FLOW_DELIVERY_URL": live.console,
        "FLOW_DELIVERY_SELF_SIGNED": "1",
        "FLOW_AUDIT_FORM": FORM,
    }
    for who, user in (("STARTER", "anna.autorin"), ("REVIEWER", "ben.pruefer"),
                      ("ADMIN", "dora.verwaltung")):  # fmt: skip
        env[f"FLOW_AUDIT_{who}_USER"] = user
        env[f"FLOW_AUDIT_{who}_PASSWORD"] = person.changed[user]
        env[f"FLOW_AUDIT_{who}_NAME"] = names[user]
    done = subprocess.run(  # noqa: S603 - fixed program and arguments; passwords in the environment only
        [npx, "playwright", "test", "--config", "playwright.delivery.config.ts",
         "e2e-delivery/audit.spec.ts"],
        cwd=CONSOLE_DIR, env=env, capture_output=True, text=True, timeout=900, check=False,
    )  # fmt: skip
    print(done.stdout[-3000:])  # noqa: T201 - test report, no password
    assert done.returncode == 0, done.stdout[-3000:]
