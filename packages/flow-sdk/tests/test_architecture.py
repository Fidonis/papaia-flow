"""AR-35, AR-51: the SDK uses only the contract.

The SDK is what a provider of a customer builds on. It may import the
standard library, its HTTP and crypto libraries and the contract documents
of ``papaia_flow_contract_core`` (``spec``, ``limits``, ``signing``, ``sealing``,
``context``) and its transport (``tls`` for mTLS, which uses ``pki`` for the
certificate rules). It never imports the engine, the ingress, the registry, any
Flow service or a shipped provider.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

import papaia_flow_sdk

ALLOWED_FLOW = {
    "papaia_flow_contract_core.context",
    "papaia_flow_contract_core.spec",
    "papaia_flow_contract_core.limits",
    "papaia_flow_contract_core.signing",
    "papaia_flow_contract_core.sealing",
    "papaia_flow_contract_core.tls",
    "papaia_flow_contract_core.metrics",
    "papaia_flow_contract_core.tracing",
    "papaia_flow_contract_core.pki",
}
ALLOWED_THIRD_PARTY = {"httpx", "starlette", "uvicorn", "cryptography"}


def _imports(path: Path) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text("utf-8"))):
        if isinstance(node, ast.Import):
            found.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            found.add(node.module)
            found.update(f"{node.module}.{a.name}" for a in node.names)
    return found


def test_sdk_imports_only_the_contract() -> None:
    stdlib = set(sys.stdlib_module_names)
    root = Path(papaia_flow_sdk.__file__).parent
    sources = sorted(root.rglob("*.py"))
    assert len(sources) >= 4
    for path in sources:
        for name in _imports(path):
            top = name.split(".")[0]
            if top in ("papaia_flow_sdk", "__future__") or top in stdlib:
                continue
            if top in ALLOWED_THIRD_PARTY:
                continue
            if top == "papaia_flow_contract_core":
                assert name == top or any(
                    name == a or name.startswith(a + ".") for a in ALLOWED_FLOW
                ), f"{path.name} imports {name}"
                continue
            raise AssertionError(f"{path.name} imports {name}")


def test_the_check_catches_a_shipped_provider(tmp_path: Path) -> None:
    bad = tmp_path / "bad.py"
    bad.write_text("from papaia_flow_providers import sql\n", "utf-8")
    assert "papaia_flow_providers" in _imports(bad)
