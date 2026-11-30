"""``docker inspect`` of a running delivery shows no secret (FLO-53-A1, PLT-65-A1).

Runs against an installed delivery, the add-on or the standalone edition::

    PAPAIA_FLOW_INSPECT_PROJECT=papaia-flow \\
    PAPAIA_FLOW_INSPECT_SECRETS=/path/to/secrets.env \\
        uv run --locked pytest deploy/tests/test_secrets_inspect_live.py

``PAPAIA_FLOW_INSPECT_SECRETS`` is the secrets file of the installation (the
edition's ``secrets/secrets.env``, the add-on's ``.env``); every value of a
secret in it is searched for in the inspection of every container of the
project, running or exited. The values are never printed: a finding names
the container and the secret's name.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path

import pytest

PROJECT = os.environ.get("PAPAIA_FLOW_INSPECT_PROJECT", "")
SECRETS = os.environ.get("PAPAIA_FLOW_INSPECT_SECRETS", "")
_NAME = re.compile(r"(PASSWORD|SECRET|TOKEN|_KEY)$")
# Placeholders and short values are no secrets of an installation.
_MIN_LENGTH = 12


def secret_values(text: str) -> dict[str, str]:
    """name -> value of every secret in a KEY=value file."""
    out = {}
    for line in text.splitlines():
        name, sep, value = line.partition("=")
        value = value.strip().strip("'\"")
        if not sep or name.startswith("#") or not _NAME.search(name.strip()):
            continue
        if len(value) >= _MIN_LENGTH and not value.startswith(("CHANGE_ME", "GENERATE_")):
            out[name.strip()] = value
    return out


def findings(inspection: Sequence[Mapping[str, object]], secrets: dict[str, str]) -> list[str]:
    """``container: NAME`` for every secret found in the inspection of a container."""
    out = []
    for container in inspection:
        text = json.dumps(container)
        where = str(container.get("Name", "?")).lstrip("/")
        out += [f"{where}: {name}" for name, value in sorted(secrets.items()) if value in text]
    return out


def test_findings_name_the_container_and_the_secret_never_the_value() -> None:
    value = "x" * 8 + "-planted-" + "y" * 8
    secrets = secret_values(f"# note\nFLOW_DB_PASSWORD={value}\nFLOW_HOST=h\nX_TOKEN=CHANGE_ME\n")
    assert secrets == {"FLOW_DB_PASSWORD": value}
    hit = [{"Name": "/flow-db", "Config": {"Env": [f"POSTGRES_PASSWORD={value}"]}}]
    clean = [{"Name": "/flow-db", "Config": {"Env": ["POSTGRES_PASSWORD_FILE=/run/x"]}}]
    assert findings(hit, secrets) == ["flow-db: FLOW_DB_PASSWORD"]
    assert findings(clean, secrets) == []


@pytest.mark.skipif(not (PROJECT and SECRETS), reason="no delivery (PAPAIA_FLOW_INSPECT_*)")
def test_no_container_of_the_delivery_shows_a_secret() -> None:  # pragma: no cover - live
    docker = shutil.which("docker")
    assert docker is not None
    secrets = secret_values(Path(SECRETS).read_text(encoding="utf-8"))
    assert secrets, "the secrets file names no secret"
    listed = subprocess.run(  # noqa: S603 - fixed program, checked label value
        [docker, "ps", "-aq", "--filter", f"label=com.docker.compose.project={PROJECT}"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.split()
    assert listed, f"no container of the project {PROJECT}"
    inspected = subprocess.run(  # noqa: S603 - fixed program, ids from docker itself
        [docker, "inspect", *listed], check=True, capture_output=True, text=True
    ).stdout
    assert findings(json.loads(inspected), secrets) == []
