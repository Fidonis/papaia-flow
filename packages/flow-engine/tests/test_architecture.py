"""Nothing outside the execution layer touches its tables (AR-03).

Other packages talk to :class:`papaia_flow_engine.interface.ExecutionLayer`;
the schema ``flow_exec`` appears only in ``packages/flow-engine``.
"""

from __future__ import annotations

import re
from pathlib import Path

from papaia_flow_engine.interface import ExecutionLayer
from papaia_flow_engine.pg import PgExecutionLayer

ROOT = Path(__file__).resolve().parents[3]
ENGINE = ROOT / "packages" / "flow-engine"
SCHEMA = re.compile(r"\bflow_exec\.")
SOURCES = {".py", ".sql", ".ts", ".js", ".go", ".sh"}
SKIP = {".git", ".venv", "node_modules", "__pycache__", ".mypy_cache", ".ruff_cache"}


def _files() -> list[Path]:
    """Sources of this checkout; other checkouts below it (a git worktree in
    an ignored directory) are not part of it."""
    out = []
    for path in ROOT.rglob("*"):
        parts = path.relative_to(ROOT).parts
        if any(part in SKIP for part in parts) or not path.is_file():
            continue
        if any((ROOT.joinpath(*parts[:i]) / ".git").exists() for i in range(1, len(parts))):
            continue
        if path.suffix in SOURCES and ENGINE not in path.parents:
            out.append(path)
    return out


def test_queue_tables_are_private_to_the_execution_layer() -> None:
    offenders = [
        str(p.relative_to(ROOT)) for p in _files() if SCHEMA.search(p.read_text(errors="ignore"))
    ]
    assert offenders == []


def test_the_postgres_layer_implements_the_interface() -> None:
    protocol = {
        name
        for name in vars(ExecutionLayer)
        if not name.startswith("_") and callable(getattr(ExecutionLayer, name))
    }
    assert protocol
    assert protocol <= set(dir(PgExecutionLayer))
