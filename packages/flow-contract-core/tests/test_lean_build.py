"""B-02, OP-107, AR-35 (ADR 0102): a provider builds without the Flow side.

* the locked dependencies of ``papaia-flow-sdk`` contain no database driver
  and no Flow package except ``papaia-flow-contract-core``;
* the core package imports only the standard library, its third-party
  libraries and itself;
* the SDK, the conformance tool and a provider generated from the template
  run while every Flow-side package is blocked from import;
* the two wheels build and install without network into an empty
  environment, which then has no ``asyncpg`` and no Flow-side package.
"""

from __future__ import annotations

import ast
import shutil
import subprocess
import sys
import textwrap
import tomllib
from pathlib import Path
from typing import Any

import pytest

import papaia_flow_contract_core

REPO = Path(__file__).resolve().parents[3]
FLOW_SIDE = (
    "asyncpg",
    "papaia_flow_contract",
    "papaia_flow_engine",
    "papaia_flow_services",
    "papaia_flow_providers",
    "papaia_flow_release",
    "papaia_flow_definition",
    "papaia_flow_interpreter",
    "papaia_flow_model",
    "papaia_flow_access",
)
CORE_THIRD_PARTY = {
    "cryptography",
    "httpx",
    "jsonschema",
    "referencing",
    "yaml",
    "starlette",
    "uvicorn",
}


def _closure(lock: dict[str, Any], root: str) -> set[str]:
    packages = {p["name"]: p for p in lock["package"]}
    seen: set[str] = set()
    todo = [root]
    while todo:
        name = todo.pop()
        if name in seen:
            continue
        seen.add(name)
        todo += [d["name"] for d in packages[name].get("dependencies", [])]
    return seen


def test_the_sdk_needs_no_flow_side_package() -> None:
    lock = tomllib.loads((REPO / "uv.lock").read_text("utf-8"))
    closure = _closure(lock, "papaia-flow-sdk")
    assert "asyncpg" not in closure
    flow = {n for n in closure if n.startswith("papaia-flow")}
    assert flow == {"papaia-flow-sdk", "papaia-flow-contract-core"}
    # The Flow side still has everything it had.
    assert {"papaia-flow-contract-core", "asyncpg"} <= _closure(lock, "papaia-flow-contract")


def test_the_core_imports_only_its_libraries() -> None:
    stdlib = set(sys.stdlib_module_names)
    root = Path(papaia_flow_contract_core.__file__).parent
    sources = sorted(root.rglob("*.py"))
    assert len(sources) >= 9  # noqa: PLR2004 - the nine modules
    for path in sources:
        for node in ast.walk(ast.parse(path.read_text("utf-8"))):
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                names = [node.module]
            else:
                continue
            for name in names:
                top = name.split(".")[0]
                assert (
                    top in stdlib
                    or top in CORE_THIRD_PARTY
                    or top in ("__future__", "papaia_flow_contract_core")
                ), f"{path.name} imports {name}"


BLOCKER = """
import importlib.abc
import sys

BLOCKED = {blocked!r}


class Block(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in BLOCKED:
            raise ImportError("blocked Flow-side module " + name)
        return None


sys.meta_path.insert(0, Block())
"""


def test_sdk_and_template_run_with_the_flow_side_blocked(tmp_path: Path) -> None:
    script = BLOCKER.format(blocked=FLOW_SIDE) + textwrap.dedent(
        """
        import importlib
        import pkgutil
        from pathlib import Path

        import papaia_flow_sdk
        from papaia_flow_contract_core import spec
        from papaia_flow_sdk import init

        for mod in pkgutil.walk_packages(papaia_flow_sdk.__path__, "papaia_flow_sdk."):
            importlib.import_module(mod.name)
        target = Path(TARGET)
        init.init(target, "meter", vendor="Example", title="Meter", source="https://x.invalid")
        provider = init._load(target, "meter_provider")
        manifest = provider.provider.manifest()
        assert spec.manifest_errors(manifest) == [], spec.manifest_errors(manifest)
        for name in BLOCKED:
            assert name not in sys.modules, name
        print("ok")
        """
    ).replace("TARGET", repr(str(tmp_path / "meter-provider")))
    done = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "ok"


def test_the_wheels_build_and_install_without_network(tmp_path: Path) -> None:
    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("needs uv")
    wheels = tmp_path / "wheels"
    for package in ("papaia-flow-contract-core", "papaia-flow-sdk"):
        subprocess.run(
            [uv, "build", "--offline", "--quiet", "--package", package, "--wheel", "-o", wheels],
            cwd=REPO,
            check=True,
        )
    env_dir = tmp_path / "venv"
    subprocess.run([uv, "venv", "--quiet", "--python", sys.executable, env_dir], check=True)
    python = env_dir / "bin" / "python"
    installed = subprocess.run(
        [uv, "pip", "install", "--offline", "--quiet", "--python", python, *wheels.glob("*.whl")],
        capture_output=True,
        text=True,
        check=False,
    )
    # uv names a missing cache entry "not found in the cache" and adds that the
    # network was disabled; older wording said "offline". `uv sync --locked`
    # caches wheels by their locked URL, so a fresh cache (CI) has no index
    # entries for the offline resolver.
    stderr = installed.stderr.lower()
    offline_miss = any(
        hint in stderr for hint in ("offline", "network was disabled", "not found in the cache")
    )
    if installed.returncode != 0 and offline_miss:
        pytest.skip("third-party wheels are not in the local cache: " + installed.stderr[-200:])
    assert installed.returncode == 0, installed.stderr
    probe = textwrap.dedent(
        f"""
        import importlib.util
        import papaia_flow_sdk.runtime, papaia_flow_sdk.conformance
        missing = [n for n in {FLOW_SIDE!r} if importlib.util.find_spec(n) is None]
        assert len(missing) == {len(FLOW_SIDE)}, missing
        print("ok")
        """
    )
    done = subprocess.run(
        [python, "-I", "-c", probe], capture_output=True, text=True, check=False, cwd=tmp_path
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "ok"
