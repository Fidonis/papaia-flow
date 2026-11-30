"""A connection made over the API is released and used on a live installation (FLO-33, FLOW-106).

Way a in throw-away containers: install, then

* one administrator proposes the connection ``sa-stock-files`` (``files@1``,
  write, target ``provider-files``, class ``internal``) through the console,
  another administrator approves its slot, and the list shows it in force;
* an author releases a workflow whose step uses it: ``POST /releases``
  answers 201 (before FLOW-106 flow-api answered 422 with
  ``FLOW-REL-UNKNOWN-CONNECTION``); a reviewer approves the release;
* the workflow is activated and one run writes a file through the
  connection; the file is there;
* the connection is shared with the service identity of the run and a
  secret for it is refused with
  ``FLOW-CONNECTION-SECRET-NOT-DECLARED`` and its German text, because the
  contract ``files@1`` declares no secret (FLOW-112: before, the secret was
  stored, the worker passed a secret reference the files provider has no way
  to redeem, and every later run ended ``failed`` with ``auth``); a second
  run still ends ``succeeded`` and no secret reference was issued for it;
* a schedule of the same service identity that writes through the
  connection every minute, shaped like the schedule of the acceptance's
  stock (SA-09, SA-11), fires twice and both runs end ``succeeded``.

The evidence of both runs (per step class, code and reason; issued and
redeemed secret references; the lines of flow-worker and provider-files
about the call) is printed for the record, never a value.

Skipped unless ``FLOW_CONNECTIONS_LIVE=1``. It needs a delivery copy
prepared for a shared host, as ``test_directory_live.py`` describes, named
by ``FLOW_CONNECTIONS_LIVE_DELIVERY``, and ``FLOW_CONNECTIONS_LIVE_PROJECT``,
``FLOW_CONNECTIONS_LIVE_HOST``, ``FLOW_CONNECTIONS_LIVE_PORT`` and
``FLOW_CONNECTIONS_LIVE_HTTP_PORT``. The installation is removed at the end
(``flowctl uninstall --purge``), also after a failure. No password, token or
secret is printed.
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
from test_directory_live import ADMIN, DOCKER, FOLDER, Live

LIVE = os.environ.get("FLOW_CONNECTIONS_LIVE") == "1"
pytestmark = pytest.mark.skipif(not LIVE, reason="needs FLOW_CONNECTIONS_LIVE=1 and a Docker host")

PREFIX = "FLOW_CONNECTIONS_LIVE"
NAME = "sa-stock-files"
# The service account the workflow runs as (ADR 0152).
ACCOUNT = "svc-flow-abnahme"
_FIRST = re.compile(r"\): (\S+)\s*$", re.MULTILINE)
_ID = re.compile(r'"id":\s*"?([A-Za-z0-9-]{1,64})"?')
CONNECTION = {
    "name": NAME,
    "contract": "files@1",
    "provider": "files",
    "effect": "write",
    "hosts": ["provider-files"],
    "data_class": "internal",
}
WORKFLOW = f"""\
apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata:
  name: abnahme-verbindung
  folder: abnahme
  title: Verbindung der Abnahme
spec:
  data_class: internal
  run_as: {{mode: service, identity: {ACCOUNT}}}
  triggers:
    - id: start
      type: manual@1
  steps:
    - id: write
      type: files/write_file@1
      connection: {NAME}
      idempotency_key: "${{trigger.id}}"
      input: {{path: "abnahme/verbindung.txt", text: "geprueft", overwrite: true}}
    - id: done
      type: end@1
      outcome: succeeded
"""
SCHEDULE = (
    WORKFLOW.replace("name: abnahme-verbindung", "name: abnahme-zeitplan")
    .replace("title: Verbindung der Abnahme", "title: Zeitplan der Abnahme")
    .replace(
        "    - id: start\n      type: manual@1\n",
        "    - id: every-minute\n      type: schedule/cron@1\n"
        '      config: {cron: "* * * * *", timezone: Europe/Berlin}\n',
    )
    .replace("abnahme/verbindung.txt", "abnahme/zeitplan.txt")
)
FINAL = {"succeeded", "failed", "cancelled", "halted", "paused"}
NOT_DECLARED = "FLOW-CONNECTION-SECRET-NOT-DECLARED"
WRITTEN = "/data/abnahme/verbindung.txt"
# Lines of flow-worker and provider-files about the call of the step.
_ABOUT_THE_CALL = re.compile(r"write_file|provider-files|refused|redeem", re.IGNORECASE)


def _first_password(done: subprocess.CompletedProcess[str]) -> str:
    assert done.returncode == 0, done.stderr[-2000:]
    found = _FIRST.search(done.stdout)
    assert found is not None, "no first password in the output"
    return found[1]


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


def _call(method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
    item: dict[str, Any] = {"method": method, "path": path}
    if body is not None:
        item["body"] = body
    return item


def _logs(live: Live, service: str) -> list[str]:
    done = subprocess.run(  # noqa: S603 - fixed program, container of the project
        [DOCKER, "logs", live._container(service)],  # noqa: SLF001 - helper of the live tests
        capture_output=True, text=True, timeout=60, check=False,
    )  # fmt: skip
    lines = (done.stdout + done.stderr).splitlines()
    return [line[:300] for line in lines if _ABOUT_THE_CALL.search(line)][-20:]


def _written(live: Live) -> bool:
    done = subprocess.run(  # noqa: S603 - fixed program, container of the project
        [DOCKER, "exec", live._container("provider-files"), "python3", "-c",  # noqa: SLF001
         f"import os, sys; sys.exit(0 if os.path.isfile({WRITTEN!r}) else 1)"],
        capture_output=True, text=True, timeout=60, check=False,
    )  # fmt: skip
    return done.returncode == 0


def test_a_connection_made_over_the_api_is_released_and_used(live: Live) -> None:  # noqa: PLR0915 - one story
    passwords = {
        "cem.anlage": _first_password(
            live.flowctl("persons", "add", "--user", "cem.anlage", "--role", "flow-admin")
        ),
        "dora.freigabe": _first_password(
            live.flowctl("persons", "add", "--user", "dora.freigabe", "--role", "flow-admin")
        ),
    }
    deputy = "olaf.vertretung"
    _first_password(live.flowctl("persons", "add", "--user", deputy, "--role", "flow-member"))
    live.reconcile()
    ids = live.control({"action": "directory", "admin": deputy, "wait_s": 360})["ids"]
    # The second administrator owns the folder: an administrator activates a
    # workflow above level G in a folder it owns.
    live.control({"action": "folder", "path": FOLDER,
                  "owners": [ids[ADMIN], ids[deputy], ids["dora.freigabe"]]})  # fmt: skip
    passwords["anna.autorin"] = _first_password(
        live.flowctl("persons", "add", "--user", "anna.autorin", "--role", "flow-author",
                     "--folder", FOLDER, "--binding", "editor")
    )  # fmt: skip
    passwords["ben.pruefer"] = _first_password(
        live.flowctl("persons", "add", "--user", "ben.pruefer", "--role", "flow-reviewer",
                     "--folder", FOLDER, "--binding", "reviewer")
    )  # fmt: skip
    passwords["dagmar.daten"] = _first_password(
        live.flowctl("persons", "add", "--user", "dagmar.daten", "--role", "flow-reviewer",
                     "--folder", FOLDER, "--binding", "reviewer")
    )  # fmt: skip
    live.reconcile()
    ids = live.control({"action": "directory", "admin": "dagmar.daten", "wait_s": 360})["ids"]

    changed: dict[str, str] = {}

    def person(user: str, calls: list[dict[str, Any]]) -> list[dict[str, Any]]:
        # The first password is changed at the first sign-in; later sign-ins use the new one.
        if user in changed:
            found = live.person(user, changed[user], "", calls)
        else:
            changed[user] = secrets.token_urlsafe(24)
            found = live.person(user, passwords[user], changed[user], calls)
        assert found["result"] == "signed-in", (user, found["result"])
        return list(found["calls"])

    (proposed,) = person("cem.anlage", [_call("POST", "/api/v1/connections", CONNECTION)])
    assert proposed["status"] == 201, proposed  # noqa: PLR2004
    found_version = re.search(r'"version":\s*(\d+)', proposed["body"])
    assert found_version is not None, proposed
    version = found_version[1]
    decided, listed, use, assign = person(
        "dora.freigabe",
        [
            _call("POST", f"/api/v1/connections/{NAME}/versions/{version}/decision",
                  {"slot": "admin", "decision": "approve", "reason": "Abnahme geprueft"}),
            _call("GET", "/api/v1/connections"),
            # The author may choose the account; the second administrator assigns it.
            _call("POST", f"/api/v1/service-accounts/{ACCOUNT}/rights",
                  {"right": "use", "kind": "person", "subject": ids["anna.autorin"]}),
            _call("POST", f"/api/v1/service-accounts/{ACCOUNT}/rights",
                  {"right": "assign", "kind": "person", "subject": ids["dora.freigabe"]}),
        ],
    )  # fmt: skip
    assert use["status"] == 201, use  # noqa: PLR2004
    assert assign["status"] == 201, assign  # noqa: PLR2004
    assert decided["status"] == 200, decided  # noqa: PLR2004
    assert '"state":"approved"' in decided["body"], decided
    assert f'"name":"{NAME}","in_force":1' in listed["body"], listed
    live.control({"action": "use-right", "connection": NAME, "person": ids["anna.autorin"]})
    # The data owner of the folder decides a slot of the release (SE-23).
    live.control({"action": "designation", "kind": "data_owner", "person": ids["dagmar.daten"],
                  "path": FOLDER})  # fmt: skip

    def release(definition: str) -> None:
        (released,) = person(
            "anna.autorin",
            [_call("POST", "/api/v1/releases", {"definition": definition, "deputy": ids[deputy]})],
        )
        assert released["status"] == 201, released  # noqa: PLR2004
        assert "FLOW-REL-UNKNOWN-CONNECTION" not in released["body"]
        # The helper keeps the first 400 characters of an answer.
        found_id = _ID.search(released["body"])
        assert found_id is not None, released
        release_id = found_id[1]
        print(f"release {release_id}")  # noqa: T201
        (shown,) = person(
            "ben.pruefer",
            [{**_call("GET", f"/api/v1/releases/{release_id}"), "fields": ["slots", "state"]}],
        )
        slots = shown["fields"]["slots"]
        print(f"release {release_id} slots {slots}")  # noqa: T201
        assert set(slots) <= {"data_owner", "reviewer", "service_account"}, shown["fields"]
        deciders = {
            "reviewer": "ben.pruefer",
            "data_owner": "dagmar.daten",
            "service_account": "dora.freigabe",
        }
        for slot in slots:
            (approved,) = person(
                deciders[slot],
                [{**_call("POST", f"/api/v1/releases/{release_id}/decision",
                          {"slot": slot, "decision": "approve"}), "fields": ["state"]}],
            )  # fmt: skip
            assert approved["status"] == 200, approved  # noqa: PLR2004
        assert approved["fields"]["state"] == "approved", approved["fields"]
        (activated,) = person(
            "dora.freigabe",
            [_call("POST", "/api/v1/workflows", {"definition": definition, "state": "active"})],
        )
        assert activated["status"] == 201, activated  # noqa: PLR2004

    release(WORKFLOW)

    def one_run() -> tuple[dict[str, Any], dict[str, Any]]:
        (started,) = person(
            "anna.autorin", [_call("POST", "/api/v1/runs", {"workflow": "abnahme-verbindung"})]
        )
        assert started["status"] == 201, started  # noqa: PLR2004
        found_run = re.search(r'"run_id":\s*(\d+)', started["body"])
        assert found_run is not None, started
        run_id = found_run[1]
        run: dict[str, Any] = {}
        for _ in range(30):
            (got,) = person(
                "anna.autorin",
                [{**_call("GET", f"/api/v1/runs/{run_id}"),
                  "fields": ["state", "error_code", "wait_reason"]}],
            )  # fmt: skip
            run = got["fields"]
            if run.get("state") in FINAL:
                break
            time.sleep(4)
        evidence = live.control({"action": "step-evidence", "run": int(run_id)})
        print(f"run {run_id} {run} {evidence}")  # noqa: T201
        return run, evidence

    # (a) The connection without a secret.
    first, first_evidence = one_run()
    assert first.get("state") == "succeeded", first
    assert first_evidence["issued"] == 0, first_evidence
    assert _written(live)
    # (b) A secret for a contract that declares none, shared with the service
    # identity of the run, as the stock of the acceptance sets it (FLOW-090).
    live.control({"action": "use-right", "connection": NAME, "kind": "service",
                  "person": ACCOUNT})  # fmt: skip
    (secret,) = person(
        "dora.freigabe",
        [{**_call("POST", f"/api/v1/connections/{NAME}/secrets",
                  {"name": "token", "value": secrets.token_urlsafe(24)}), "lang": "de"}],
    )  # fmt: skip
    print(f"secret {secret['status']} {secret['body'][:200] if secret['status'] >= 400 else ''}")  # noqa: PLR2004, T201
    second, second_evidence = one_run()
    print("flow-worker", _logs(live, "flow-worker"))  # noqa: T201
    print("provider-files", _logs(live, "provider-files"))  # noqa: T201
    assert secret["status"] == 422, secret  # noqa: PLR2004
    assert f'"code":"{NOT_DECLARED}"' in secret["body"], secret
    assert "Der Vertrag der Verbindung sieht kein Geheimnis" in secret["body"], secret
    assert second.get("state") == "succeeded", second
    assert second_evidence["issued"] == 0, second_evidence
    # A schedule of the service identity through the same connection fires
    # twice; both runs end succeeded (the schedule of the acceptance's stock).
    release(SCHEDULE)
    fired: list[dict[str, Any]] = []
    for _ in range(60):
        fired = live.control({"action": "runs", "workflow": "abnahme-zeitplan"})["runs"]
        if len([r for r in fired if r["state"] in FINAL]) >= 2:  # noqa: PLR2004
            break
        time.sleep(5)
    ended = [r for r in fired if r["state"] in FINAL][:2]
    for found in ended:
        evidence = live.control({"action": "step-evidence", "run": found["run"]})
        print(f"schedule run {found['run']} {found['state']} {evidence}")  # noqa: T201
    assert len(ended) == 2, fired  # noqa: PLR2004
    assert [r["state"] for r in ended] == ["succeeded", "succeeded"], ended
