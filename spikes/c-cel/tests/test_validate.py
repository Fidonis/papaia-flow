"""FA-14: CLI and endpoint return identical codes at identical positions;
AR-07: the API returns the referenced paths of every expression."""

from __future__ import annotations

import subprocess
import sys
import threading
import urllib.request
from collections.abc import Iterator
from pathlib import Path

import pytest
from celspike.server import serve
from celspike.validator import validate_text

HERE = Path(__file__).resolve().parents[1]
# bad-yaml.txt is deliberately invalid YAML; the .txt suffix keeps it out of yamllint.
DEFS = sorted((HERE / "cases/defs").glob("*.*"))


@pytest.fixture(scope="module")
def url() -> Iterator[str]:
    server = serve(0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}/v1/validate"
    server.shutdown()


@pytest.mark.parametrize("path", DEFS, ids=lambda p: p.name)
def test_cli_and_endpoint_identical(path: Path, url: str) -> None:
    cli = subprocess.run(
        [sys.executable, "-m", "celspike.cli", "validate", str(path)],
        cwd=HERE,
        capture_output=True,
        text=True,
        check=False,
    ).stdout
    req = urllib.request.Request(url, data=path.read_bytes(), method="POST")  # noqa: S310
    with urllib.request.urlopen(req, timeout=10) as resp:  # noqa: S310
        http = resp.read().decode()
    assert cli
    assert cli == http


def test_broken_definition_codes_and_positions() -> None:
    result = validate_text((HERE / "cases/defs/broken.yaml").read_text())
    got = [(e["path"], e["code"], e["line"], e["offset"]) for e in result["errors"]]
    assert got == [
        ("spec.steps[0].when", "FLOW-EXPR-SYNTAX", 5, 38),
        ("spec.steps[1].when", "FLOW-EXPR-TYPE", 7, 25),
        ("spec.steps[2].when", "FLOW-EXPR-UNDECLARED", 9, 5),
        ("spec.steps[3].title", "FLOW-EXPR-UNTERMINATED", 11, 6),
        ("spec.steps[4].title", "FLOW-EXPR-EMPTY", 13, 6),
        ("spec.steps[5].when", "FLOW-EXPR-SYNTAX", 15, 23),
    ]


def test_yaml_error() -> None:
    result = validate_text((HERE / "cases/defs/bad-yaml.txt").read_text())
    assert [e["code"] for e in result["errors"]] == ["FLOW-YAML-PARSE"]


def test_r1_paths_from_api() -> None:
    result = validate_text((HERE / "cases/defs/r1.yaml").read_text())
    assert result["ok"]
    reads = {e["expr"]: e["reads"] for e in result["expressions"]}
    assert reads["size(steps.locate.output.sources) > 0"] == ["steps.locate.output.sources"]
    assert reads["trigger.data.from"] == ["trigger.data.from"]
    assert reads["env.default_model"] == []
