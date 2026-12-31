"""AR-51: shipped providers use only the contract.

A provider may import the standard library, its HTTP libraries, the provider
SDK (``papaia_flow_sdk``, which itself imports only the contract, see its own
architecture test) and the contract documents (``papaia_flow_contract.spec``
and ``.limits``). It never imports the engine, the ingress, the registry or any
other Flow service.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

import papaia_flow_providers

# signing: the signature profile of the contract (Standard Webhooks, SE-91);
# sealing: the secret redemption profile of the contract (SE-93, ADR 0053);
# context: the verifier of the context assertion (SE-06, ADR 0056).
# metrics, tracing: one metric schema for every provider and the trace context
# of the contract (OP-27, OP-29, OP-87; ADR 0081).
# link: the declaration of an add-on the link bridge serves (ADR 0115); a
# contract document like spec, without any Flow service.
# answer: the bounds of an answer to the caller of a webhook (ADR 0121).
# key_set: when the public keys of an issuer are read and how long they hold
# (ADR 0090, addendum); only httpx, without any Flow service.
ALLOWED_FLOW = {
    "papaia_flow_contract.answer",
    "papaia_flow_contract.key_set",
    "papaia_flow_contract.link",
    "papaia_flow_contract.context",
    "papaia_flow_contract.metrics",
    "papaia_flow_contract.tracing",
    "papaia_flow_contract.spec",
    "papaia_flow_contract.limits",
    "papaia_flow_contract.signing",
    "papaia_flow_contract.sealing",
}
# pypdf: PDF text of the docs provider (spec 4.7, BSD-3-Clause).
# asyncpg: driver of the sql provider (spec 4.7, Apache-2.0, ADR 0027).
# pymodbus: Modbus TCP of the modbus provider (spec 4.7, FA-36, BSD-3-Clause).
# paho: MQTT of the mqtt provider (spec 4.7, FA-36, EPL-2.0 OR BSD-3-Clause).
# cryptography: JWS signatures of the webhook profile oidc (already a dependency
# of the contract, ADR 0034; Apache-2.0).
ALLOWED_THIRD_PARTY = {
    "httpx",
    "starlette",
    "uvicorn",
    "pypdf",
    "asyncpg",
    "pymodbus",
    "cryptography",
    "paho",
}


def _imports(path: Path) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text("utf-8"))):
        if isinstance(node, ast.Import):
            found.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            found.add(node.module)
            found.update(f"{node.module}.{a.name}" for a in node.names)
    return found


def _sources() -> list[Path]:
    root = Path(papaia_flow_providers.__file__).parent
    return sorted(root.rglob("*.py"))


def test_providers_import_only_the_contract() -> None:
    stdlib = set(sys.stdlib_module_names)
    sources = _sources()
    assert len(sources) >= 4  # schedule, files, sql, package
    for path in sources:
        for name in _imports(path):
            top = name.split(".")[0]
            if top in ("papaia_flow_providers", "papaia_flow_sdk", "__future__") or top in stdlib:
                continue
            if top in ALLOWED_THIRD_PARTY:
                continue
            if top == "papaia_flow_contract":
                assert any(name == a or name.startswith(a + ".") for a in ALLOWED_FLOW) or (
                    name == "papaia_flow_contract"
                ), f"{path.name} imports {name}"
                continue
            raise AssertionError(f"{path.name} imports {name}")


def test_the_check_catches_a_forbidden_import(tmp_path: Path) -> None:
    bad = tmp_path / "bad.py"
    bad.write_text("from papaia_flow_engine.pg import PgExecutionLayer\n", "utf-8")
    assert "papaia_flow_engine.pg" in _imports(bad)
