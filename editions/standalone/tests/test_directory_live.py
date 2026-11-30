"""The directory of the bundled identity provider on a live installation (FLO-18, FLO-17, FLO-41).

Way a in throw-away containers: install, let the first pass of the
reconciliation run and check

* the directory is not empty and holds the first administrator as active;
* the token of ``flow-directory`` carries no role beyond reading persons, a
  write of the administration API with it is refused, and reading users
  answers 200 on the inner network;
* the administration of the identity provider stays closed at the edge
  (404 for ``/idp/admin/`` and the master realm);
* the release of a writing workflow (``files/write_file@1`` with the
  connection ``files``) passes the deputy check with an active deputy, and
  a person the directory does not know is refused with
  ``FLOW-DEPUTY-REQUIRED`` (``deputy_inactive``);
* the smoke test passes "Verzeichnis gefüllt".

Skipped unless ``FLOW_DIRECTORY_LIVE=1``. It needs a delivery copy prepared
for a shared host, named by ``FLOW_DIRECTORY_LIVE_DELIVERY`` (an absolute
directory with ``flowctl``; ``PAPAIA_FLOW_IMAGE`` in its ``.env.example``
points at the image under test; its networks may be pinned to a free range),
and ``FLOW_DIRECTORY_LIVE_PROJECT``, ``FLOW_DIRECTORY_LIVE_HOST``,
``FLOW_DIRECTORY_LIVE_PORT`` and ``FLOW_DIRECTORY_LIVE_HTTP_PORT``. The
installation is removed at the end (``flowctl uninstall --purge``), also
after a failure. No password or token is printed.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import socket
import ssl
import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

HERE = Path(__file__).resolve().parent
LIVE = os.environ.get("FLOW_DIRECTORY_LIVE") == "1"
pytestmark = pytest.mark.skipif(not LIVE, reason="needs FLOW_DIRECTORY_LIVE=1 and a Docker host")

DOCKER = shutil.which("docker") or "docker"
ADMIN = "erika.muster"
FOLDER = "/abnahme"
_NAME = re.compile(r"^[a-z][a-z0-9-]{0,40}$")
_HOST = re.compile(r"^[a-z0-9]([a-z0-9.-]{0,200}[a-z0-9])?$")
_FIRST = re.compile(r"\): (\S+)\s*$", re.MULTILINE)
DEPUTY_REQUIRED = "FLOW-DEPUTY-REQUIRED"
WRITING = """\
apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata:
  name: abnahme-vertretung
  folder: abnahme
  title: Vertretung der Abnahme
spec:
  data_class: internal
  run_as: {mode: caller}
  triggers:
    - id: call
      type: webhook@1
  steps:
    - id: write
      type: files/write_file@1
      connection: files
      idempotency_key: "${trigger.id}"
      input: {path: "abnahme/vertretung.txt", text: "geprueft"}
    - id: done
      type: end@1
      outcome: succeeded
"""


class Live:
    def __init__(self, prefix: str = "FLOW_DIRECTORY_LIVE") -> None:
        self.delivery = Path(os.environ[f"{prefix}_DELIVERY"])
        self.project = os.environ[f"{prefix}_PROJECT"]
        self.host = os.environ[f"{prefix}_HOST"]
        self.port = int(os.environ[f"{prefix}_PORT"])
        self.http_port = int(os.environ[f"{prefix}_HTTP_PORT"])
        if not (self.delivery.is_absolute() and (self.delivery / "flowctl").is_file()):
            raise ValueError(f"{prefix}_DELIVERY is no delivery")
        if not _NAME.match(self.project) or not _HOST.match(self.host):
            raise ValueError("project or host invalid")
        self.console = f"https://{self.host}:{self.port}"

    def flowctl(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(  # noqa: S603 - fixed program, checked arguments
            [str(self.delivery / "flowctl"), *args],
            cwd=self.delivery, capture_output=True, text=True, timeout=1800, check=False,
        )  # fmt: skip

    def _container(self, service: str) -> str:
        found = subprocess.run(  # noqa: S603 - fixed program, checked project name
            [DOCKER, "ps", "-q", "--filter", f"label=com.docker.compose.project={self.project}",
             "--filter", f"label=com.docker.compose.service={service}"],
            capture_output=True, text=True, timeout=60, check=True,
        ).stdout.split()  # fmt: skip
        assert len(found) == 1, f"{service}: {len(found)} containers"
        return found[0]

    def exec_python(self, service: str, script: Path, given: dict[str, Any]) -> dict[str, Any]:
        """The helper runs in ``service``; its input on stdin, never as an argument."""
        source = script.read_text("utf-8")
        program = "import sys; exec(compile(sys.argv[1], 'helper', 'exec'))"
        done = subprocess.run(  # noqa: S603 - fixed program; the input goes on stdin
            [DOCKER, "exec", "-i", self._container(service), "python3", "-c", program, source],
            input=json.dumps(given), capture_output=True, text=True, timeout=600, check=False,
        )  # fmt: skip
        assert done.returncode == 0, done.stderr[-2000:]
        found: dict[str, Any] = json.loads(done.stdout.strip().splitlines()[-1])
        return found

    def reconcile(self) -> str:
        """One reconciliation now, as the smoke test asks for it."""
        done = subprocess.run(  # noqa: S603 - fixed program, checked project name
            [DOCKER, "exec", self._container("flow-control"), "flow-control",
             "reconcile-directory"],
            capture_output=True, text=True, timeout=300, check=False,
        )  # fmt: skip
        assert done.returncode == 0, done.stdout[-500:]
        return done.stdout.strip()

    def control(self, given: dict[str, Any]) -> dict[str, Any]:
        return self.exec_python("flow-control", HERE / "live_directory.py", given)

    def person(
        self, user: str, password: str, new: str, calls: list[dict[str, Any]]
    ) -> dict[str, Any]:
        given = {
            "console": self.console, "via": "https://flow-edge:8443",
            "trust": ["/run/flow/trust.pem"], "user": user, "password": password,
            "new_password": new, "calls": calls,
        }  # fmt: skip
        return self.exec_python("flow-api", HERE / "live_persons.py", given)

    def edge(self, path: str) -> int:
        """Status of ``path`` at the edge from the host, as a browser asks."""
        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE  # the status is asked, nothing is sent
        with (
            socket.create_connection(("127.0.0.1", self.port), timeout=10) as raw,
            context.wrap_socket(raw, server_hostname=self.host) as tls,
        ):
            request = f"GET {path} HTTP/1.1\r\nHost: {self.host}:{self.port}\r\n"
            tls.sendall((request + "Connection: close\r\n\r\n").encode())
            head = tls.recv(64).decode("latin-1")
        return int(head.split(" ")[1])


@pytest.fixture(scope="module")
def live() -> Iterator[Live]:
    installation = Live()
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


def test_the_directory_holds_the_first_administrator_after_the_first_pass(live: Live) -> None:
    found = live.control({"action": "directory", "admin": ADMIN, "wait_s": 360})
    assert ADMIN in found["active"], found["active"]


def test_the_directory_client_reads_persons_and_nothing_else(live: Live) -> None:
    found = live.control({"action": "rights"})
    assert found["azp"] == "flow-directory"
    assert set(found["management_roles"]) <= {"view-users", "query-users", "query-groups"}
    assert "view-users" in found["management_roles"]
    assert found["other_clients"] == []
    assert not set(found["realm_roles"]) - {"default-roles-flow", "offline_access",
                                            "uma_authorization"}  # fmt: skip
    assert found["read_users"] == 200  # noqa: PLR2004
    assert found["write_user"] == 403  # noqa: PLR2004
    assert found["read_roles"] == 403  # noqa: PLR2004
    assert found["admin_base"].startswith("https://flow-idp:8443/")


@pytest.mark.parametrize(
    "path",
    [
        "/idp/admin/",
        "/idp/admin/master/console/",
        "/idp/admin/realms/flow/users",
        "/idp/realms/master/protocol/openid-connect/token",
        "/idp/realms/master/.well-known/openid-configuration",
    ],
)
def test_the_administration_stays_closed_at_the_edge(live: Live, path: str) -> None:
    assert live.edge(path) == 404  # noqa: PLR2004


def _first_password(done: subprocess.CompletedProcess[str]) -> str:
    assert done.returncode == 0, done.stderr[-2000:]
    found = _FIRST.search(done.stdout)
    assert found is not None, "no first password in the output"
    return found[1]


def test_a_writing_workflow_needs_an_active_deputy(live: Live) -> None:
    deputy = "olaf.vertretung"
    _first_password(live.flowctl("persons", "add", "--user", deputy, "--role", "flow-member"))
    live.reconcile()
    ids = live.control({"action": "directory", "admin": deputy, "wait_s": 360})["ids"]
    live.control({"action": "folder", "path": FOLDER, "owners": [ids[ADMIN], ids[deputy]]})
    first = _first_password(
        live.flowctl("persons", "add", "--user", "anna.autorin", "--role", "flow-author",
                     "--folder", FOLDER, "--binding", "editor")
    )  # fmt: skip
    assert live.reconcile().startswith("directory reconciled: ")
    ids = live.control({"action": "directory", "admin": "anna.autorin", "wait_s": 360})["ids"]
    live.control({"action": "use-right", "connection": "files", "person": ids["anna.autorin"]})
    stranger = "00000000-0000-4000-8000-000000000000"
    calls = [
        {"method": "POST", "path": "/api/v1/workflows",
         "body": {"definition": WRITING, "state": "draft"}},
        {"method": "POST", "path": "/api/v1/releases",
         "body": {"definition": WRITING, "deputy": stranger}},
        {"method": "POST", "path": "/api/v1/releases",
         "body": {"definition": WRITING, "deputy": ids[deputy]}},
    ]  # fmt: skip
    found = live.person("anna.autorin", first, secrets.token_urlsafe(24), calls)
    assert found["result"] == "signed-in", found["result"]
    draft, unknown, named = found["calls"]
    assert draft["status"] == 201, draft  # noqa: PLR2004
    assert unknown["status"] == 422, unknown  # noqa: PLR2004
    # The helper keeps the first 400 characters of an answer.
    assert f'"code":"{DEPUTY_REQUIRED}"' in unknown["body"]
    assert "the deputy is not an active person" in unknown["body"]
    assert named["status"] == 201, named  # noqa: PLR2004
    assert DEPUTY_REQUIRED not in named["body"]


def test_the_smoke_test_passes_the_directory_checkpoint(live: Live) -> None:
    live.flowctl("smoke")
    logs = sorted((live.delivery / "logs").glob("smoke-*.jsonl"))
    lines = [json.loads(line) for line in logs[-1].read_text().splitlines()[1:]]
    results = {line["checkpoint"]: line for line in lines}
    assert results["directory"]["title"] == "Verzeichnis gefüllt"
    assert results["directory"]["result"] == "bestanden", results["directory"]
    assert results["edge"]["result"] == "bestanden", results["edge"]


def test_nothing_of_a_password_reaches_a_log(live: Live) -> None:
    text = "\n".join(p.read_text(errors="replace") for p in (live.delivery / "logs").rglob("*.log"))
    assert "Bearer " not in text
    assert not re.search(r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.", text)
