"""Servers keep idle connections longer than their clients reuse them (issue #264)."""

from __future__ import annotations

import ast
from pathlib import Path

import httpx
import uvicorn

from papaia_flow_sdk.serving import KEEP_ALIVE_SECONDS

ROOT = Path(__file__).resolve().parents[3]


def _servers() -> list[tuple[Path, int, bool]]:
    found = []
    for path in sorted(ROOT.glob("packages/*/src/**/*.py")):
        source = path.read_text(encoding="utf-8")
        if "uvicorn" not in source:
            continue
        for node in ast.walk(ast.parse(source)):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "uvicorn"
                and node.func.attr in {"Config", "run"}
            ):
                keeps = any(k.arg == "timeout_keep_alive" for k in node.keywords)
                found.append((path.relative_to(ROOT), node.lineno, keeps))
    return found


def test_servers_keep_idle_connections_longer_than_httpx_reuses_them() -> None:
    reuse = httpx.Limits().keepalive_expiry
    assert reuse is not None
    assert 2 * reuse <= KEEP_ALIVE_SECONDS
    assert uvicorn.Config(app="main:app").timeout_keep_alive < KEEP_ALIVE_SECONDS


def test_every_server_of_flow_sets_the_keep_alive() -> None:
    servers = _servers()
    assert len(servers) > 10, "the scan found no servers; has the layout moved?"
    missing = [f"{path}:{line}" for path, line, keeps in servers if not keeps]
    assert missing == [], f"uvicorn servers without timeout_keep_alive: {missing}"
