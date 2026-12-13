"""The module network of a default install, with containers (ADR 0173, FLO-39, FLO-44).

Starts the add-on bundle without ``COMPOSE_PROFILES`` up to the relay
``flow-module-relay`` (with what it depends on) and probes the network
``<project>-papaia-flow-modules`` from a container on it, the way a module
that joined it sees it: the relay answers on port 8080 under its service name
and its alias, ``/healthz`` in the kit form, a path outside the relay routes
gets ``404``, and flow-api is neither resolvable nor reachable. Everything
the run creates is removed afterwards (``down -v``)::

    make image-build   # or: docker build -f deploy/images/flow/Dockerfile --target services ...
    PAPAIA_FLOW_TEST_IMAGE=papaia-flow:local \\
    PAPAIA_FLOW_TEST_PROJECT=flow-relay-test PAPAIA_FLOW_TEST_SUBNET_BASE=10.231 \\
        uv run --locked pytest deploy/tests/test_module_relay_network_live.py

No port is published; the probe runs read-only and without capabilities.
"""

from __future__ import annotations

import json
import os
import secrets
import shutil
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest

ADDON = Path(__file__).resolve().parents[1] / "papaia-addon"
IMAGE = os.environ.get("PAPAIA_FLOW_TEST_IMAGE", "")
PROJECT = os.environ.get("PAPAIA_FLOW_TEST_PROJECT", "flow-relay-test")
SUBNET_BASE = os.environ.get("PAPAIA_FLOW_TEST_SUBNET_BASE", "")
RELAY = "flow-module-relay"

# Runs inside the probe container; prints one JSON line of what it saw.
PROBE = r"""
import json, socket, sys, time, urllib.error, urllib.request

def status(url, data=None):
    req = urllib.request.Request(url, data=data, method="POST" if data is not None else "GET")
    if data is not None:
        req.add_header("content-type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=5) as answer:
            return answer.status
    except urllib.error.HTTPError as err:
        return err.code

def reachable(host, port):
    try:
        with socket.create_connection((host, port), timeout=3):
            return True
    except OSError:
        return False

seen = {}
deadline = time.monotonic() + 120
while time.monotonic() < deadline:
    try:
        seen["outside"] = status("http://flow-module-relay:8080/metrics")
        break
    except OSError:
        time.sleep(2)
seen["outside_alias"] = status("http://papaia-flow-api:8080/api/v1/admin/kill-switch")
seen["start_without_token"] = status("http://papaia-flow-api:8080/api/v1/runs", b"{}")
seen["healthz"] = status("http://flow-module-relay:8080/healthz")
try:
    socket.getaddrinfo("flow-api", 8444)
    seen["flow_api_resolves"] = True
except OSError:
    seen["flow_api_resolves"] = False
seen["flow_api_by_address"] = reachable(sys.argv[1], 8444)
print(json.dumps(seen))
"""


def _docker() -> str:
    docker = shutil.which("docker")
    assert docker is not None
    return docker


def _run(args: list[str], env: dict[str, str] | None = None, timeout: int = 600) -> str:
    done = subprocess.run(  # noqa: S603 - fixed program, arguments built here
        [_docker(), *args], env=env, capture_output=True, text=True, timeout=timeout, check=False
    )
    assert done.returncode == 0, done.stderr
    return done.stdout


@pytest.fixture
def stack(tmp_path: Path) -> Iterator[tuple[list[str], dict[str, str]]]:
    (tmp_path / "config").mkdir()
    (tmp_path / "backup").mkdir()
    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": os.environ.get("HOME", "/nonexistent"),
        "DOCKER_HOST": os.environ.get("DOCKER_HOST", ""),
        "PAPAIA_PROJECT": PROJECT,
        "PAPAIA_FLOW_IMAGE": IMAGE,
        "FLOW_HOST": "flow.example.org",
        "OIDC_ISSUER": "https://idp.example.org/realms/papaia",
        "PAPAIA_CONFIG_DIR": str(tmp_path / "config"),
        "PAPAIA_BACKUP_DIR": str(tmp_path / "backup"),
        "PAPAIA_FLOW_INSTALLATION_ID": f"test-{secrets.token_hex(4)}",
        "PAPAIA_FLOW_TENANT": "test",
        # Generated per run; never written anywhere but the containers' environment.
        "PAPAIA_FLOW_API_DB_PASSWORD": secrets.token_urlsafe(24),
        "PAPAIA_FLOW_DB_PASSWORD": secrets.token_urlsafe(24),
        "PAPAIA_FLOW_INGRESS_DB_PASSWORD": secrets.token_urlsafe(24),
        "PAPAIA_MODEL_KEY": secrets.token_urlsafe(24),
    }
    if SUBNET_BASE:
        env["PAPAIA_FLOW_SUBNET_BASE"] = SUBNET_BASE
    compose = [
        "compose",
        "-p",
        PROJECT,
        "--project-directory",
        str(ADDON),
        "--env-file",
        os.devnull,
        "-f",
        str(ADDON / "docker-compose.yml"),
    ]
    try:
        yield compose, env
    finally:
        _run([*compose, "down", "-v", "--remove-orphans"], env=env, timeout=300)


@pytest.mark.skipif(not IMAGE, reason="no image (PAPAIA_FLOW_TEST_IMAGE)")
def test_a_module_on_the_network_reaches_the_relay_and_never_flow_api(
    stack: tuple[list[str], dict[str, str]],
) -> None:
    compose, env = stack
    _run([*compose, "up", "-d", RELAY], env=env)
    network = f"{PROJECT}-papaia-flow-modules"
    shape = json.loads(_run(["network", "inspect", network]))[0]
    assert shape["Internal"] is True
    members = {c["Name"] for c in shape["Containers"].values()}
    assert len(members) == 1
    (member,) = members
    assert RELAY in member
    api = _run([*compose, "ps", "-q", "flow-api"], env=env).strip()
    addresses = json.loads(_run(["inspect", "--format", "{{json .NetworkSettings.Networks}}", api]))
    api_address = next(n["IPAddress"] for n in addresses.values() if n["IPAddress"])
    seen = json.loads(
        _run(
            [
                "run",
                "--rm",
                "--network",
                network,
                "--read-only",
                "--cap-drop",
                "ALL",
                "--security-opt",
                "no-new-privileges",
                "--entrypoint",
                "python",
                IMAGE,
                "-c",
                PROBE,
                api_address,
            ],
            timeout=300,
        )
    )
    assert seen["outside"] == 404  # noqa: PLR2004 - outside the relay routes
    assert seen["outside_alias"] == 404  # noqa: PLR2004
    assert seen["start_without_token"] == 401  # noqa: PLR2004 - a relay route, no person token
    assert seen["healthz"] == 200  # noqa: PLR2004 - the relay's own, for doctor (ADR 0184)
    assert seen["flow_api_resolves"] is False
    assert seen["flow_api_by_address"] is False
