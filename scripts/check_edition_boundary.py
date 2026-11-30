"""The core does not depend on an edition (ADR 0109).

Everything outside ``editions/`` is the MIT core. It must build and run with
``editions/`` removed, so this check fails when, outside ``editions/``:

* a Python file imports an edition package (``import``, ``from ... import``,
  ``importlib.import_module`` or ``__import__`` with a constant name);
* a Python file loads an entry point by an edition name: ``entry_points`` or
  ``select`` with ``name=`` naming an edition, or an ``EntryPoint`` whose value
  points into an edition package. The core selects adapters by kind only;
* a ``pyproject.toml`` names an edition distribution as a dependency, a
  source, an entry point or a workspace member;
* a file copies or reads from ``editions/``: a Dockerfile that copies or
  adds a source under ``editions/`` (a copy from another stage aside), a
  ``.dockerignore`` that takes edition files into the build context, a
  ``docker build`` of a Makefile with a path under ``editions/``, or a
  Python file (a core test, a script) that builds a path into ``editions/``
  (``/`` with a constant, ``Path(...)``, ``joinpath(...)``, ``open(...)``).

The edition names come from the directories under ``editions/`` and from
:data:`KNOWN_EDITIONS`, so the check also guards a tree that has no
``editions/`` directory (``make core-isolated``). Standard library only.

Usage: uv run python scripts/check_edition_boundary.py [--root DIR]
"""

from __future__ import annotations

import argparse
import ast
import re
import subprocess
import sys
import tomllib
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
EDITIONS_DIR = "editions"
KNOWN_EDITIONS = ("standalone",)
_ENTRY_POINT_CALLS = {"entry_points", "select"}
_IMPORT_CALLS = {"import_module", "__import__"}
_REQUIREMENT_NAME = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)")
_PATH_CALLS = {"Path", "PurePath", "PurePosixPath", "joinpath", "open"}
_DOCKER_COPY = re.compile(r"^\s*(COPY|ADD)\s+(.*)$", re.IGNORECASE)
_DOCKER_BUILD = re.compile(r"\bdocker\s+(?:buildx\s+)?build\b")


@dataclass(frozen=True)
class Editions:
    """Names of the editions: ``standalone`` gives the package
    ``papaia_flow_standalone`` and the distribution ``papaia-flow-standalone``."""

    names: frozenset[str]

    @property
    def packages(self) -> frozenset[str]:
        return frozenset("papaia_flow_" + n.replace("-", "_") for n in self.names)

    @property
    def distributions(self) -> frozenset[str]:
        return frozenset(_norm("papaia-flow-" + n) for n in self.names)

    def is_package(self, module: str) -> bool:
        return any(module == p or module.startswith(p + ".") for p in self.packages)

    def names_edition(self, value: str) -> bool:
        """An entry-point name or value that points to an edition."""
        target = value.split(":", 1)[0].strip()
        return value in self.names or _norm(value) in self.distributions or self.is_package(target)


def _norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def editions_of(root: Path) -> Editions:
    found = set(KNOWN_EDITIONS)
    base = root / EDITIONS_DIR
    if base.is_dir():
        found |= {p.name for p in base.iterdir() if p.is_dir() and not p.name.startswith(".")}
    return Editions(frozenset(found))


def tracked_files(root: Path) -> list[PurePosixPath]:
    out = subprocess.run(
        ["git", "ls-files", "-co", "--exclude-standard", "-z"],
        cwd=root,
        check=True,
        capture_output=True,
    ).stdout.decode("utf-8")
    return [PurePosixPath(p) for p in out.split("\0") if p]


def _in_edition(path: PurePosixPath) -> bool:
    return bool(path.parts) and path.parts[0] == EDITIONS_DIR


def _constant(node: ast.AST) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _call_name(call: ast.Call) -> str:
    func = call.func
    if isinstance(func, ast.Attribute):
        return func.attr
    if isinstance(func, ast.Name):
        return func.id
    return ""


def _into_editions(value: str, beyond: bool = False) -> bool:
    """Whether a path (relative, ``./`` allowed) starts at ``editions/``;
    with ``beyond``, only a path to something inside it."""
    parts = [p for p in PurePosixPath(value.strip()).parts if p != "."]
    return bool(parts) and parts[0] == EDITIONS_DIR and (not beyond or len(parts) > 1)


def _segments(node: ast.expr) -> list[ast.expr]:
    """The operands of a chain ``a / b / c``, left to right."""
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        return _segments(node.left) + [node.right]
    return [node]


def _parameters(tree: ast.AST) -> dict[ast.AST, frozenset[str]]:
    """Every node inside a function with the names of the parameters in scope."""
    scope: dict[ast.AST, frozenset[str]] = {}

    def visit(node: ast.AST, names: frozenset[str]) -> None:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda):
            args = node.args
            every = args.posonlyargs + args.args + args.kwonlyargs
            every += [a for a in (args.vararg, args.kwarg) if a is not None]
            names = names | {a.arg for a in every}
        scope[node] = names
        for child in ast.iter_child_nodes(node):
            visit(child, names)

    visit(tree, frozenset())
    return scope


def _path_findings(node: ast.AST, parameters: frozenset[str]) -> Iterator[str]:
    """A path built into ``editions/``: a chain with a constant that starts
    there and goes on (``root / "editions" / "standalone"``), or a constant
    path to something inside it in ``Path``, ``joinpath`` or ``open``. A
    chain rooted in a parameter is a tree the caller hands in (pytest's
    ``tmp_path``, a fixture), not the repository."""
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        chain = _segments(node)
        if isinstance(chain[0], ast.Name) and chain[0].id in parameters:
            return
        values = [_constant(part) for part in chain]
        for i, value in enumerate(values):
            if value is not None and _into_editions(value, beyond=i == len(values) - 1):
                yield f"builds a path into {EDITIONS_DIR}/ (line {node.lineno})"
                return
    elif isinstance(node, ast.Call) and _call_name(node) in _PATH_CALLS:
        for arg in node.args:
            value = _constant(arg)
            if value is not None and _into_editions(value, beyond=True):
                yield f"reads from {value} (line {node.lineno})"
                return


def _python_findings(tree: ast.AST, editions: Editions) -> Iterator[str]:
    scope = _parameters(tree)
    for node in ast.walk(tree):
        yield from _path_findings(node, scope.get(node, frozenset()))
        if isinstance(node, ast.Import):
            for alias in node.names:
                if editions.is_package(alias.name):
                    yield f"imports {alias.name} (line {node.lineno})"
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0 and node.module and editions.is_package(node.module):
                yield f"imports from {node.module} (line {node.lineno})"
        elif isinstance(node, ast.Call):
            yield from _call_findings(node, editions)


def _call_findings(call: ast.Call, editions: Editions) -> Iterator[str]:
    name = _call_name(call)
    if name in _IMPORT_CALLS and call.args:
        module = _constant(call.args[0])
        if module is not None and editions.is_package(module):
            yield f"imports {module} by name (line {call.lineno})"
    if name in _ENTRY_POINT_CALLS:
        for kw in call.keywords:
            value = _constant(kw.value)
            if kw.arg in {"name", "value"} and value is not None and editions.names_edition(value):
                yield f"loads entry point {value!r} by an edition name (line {call.lineno})"
    if name == "EntryPoint":
        values = [_constant(a) for a in call.args] + [_constant(k.value) for k in call.keywords]
        for value in values:
            if value is not None and editions.is_package(value.split(":", 1)[0].strip()):
                yield f"entry point into {value!r} (line {call.lineno})"


def check_python(text: str, editions: Editions) -> list[str]:
    try:
        tree = ast.parse(text)
    except SyntaxError as exc:
        return [f"not parseable, cannot be checked (line {exc.lineno})"]
    return list(dict.fromkeys(_python_findings(tree, editions)))


def _requirements(data: dict[str, Any]) -> Iterator[str]:
    project = data.get("project", {})
    yield from project.get("dependencies", [])
    for group in project.get("optional-dependencies", {}).values():
        yield from group
    for group in data.get("dependency-groups", {}).values():
        yield from (r for r in group if isinstance(r, str))


def check_manifest(text: str, editions: Editions) -> list[str]:
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        return [f"not parseable, cannot be checked ({exc})"]
    findings = []
    for requirement in _requirements(data):
        match = _REQUIREMENT_NAME.match(requirement)
        if match and _norm(match.group(1)) in editions.distributions:
            findings.append(f"depends on the edition {match.group(1)}")
    tool_uv = data.get("tool", {}).get("uv", {})
    for source in tool_uv.get("sources", {}):
        if _norm(source) in editions.distributions:
            findings.append(f"names the edition {source} as a source")
    for member in tool_uv.get("workspace", {}).get("members", []):
        if PurePosixPath(member).parts[:1] == (EDITIONS_DIR,):
            findings.append(f"makes {member} a workspace member")
    project = data.get("project", {})
    groups = [project.get("scripts", {}), project.get("gui-scripts", {})]
    groups += list(project.get("entry-points", {}).values())
    for group in groups:
        for value in group.values():
            if editions.is_package(str(value).split(":", 1)[0].strip()):
                findings.append(f"entry point into the edition ({value})")
    return findings


def _instructions(text: str) -> Iterator[tuple[int, str]]:
    """The instructions of a Dockerfile with their first line, continuation
    lines joined, comments left out."""
    start = 0
    parts: list[str] = []
    for number, line in enumerate(text.splitlines(), 1):
        if not parts and (not line.strip() or line.lstrip().startswith("#")):
            continue
        if not parts:
            start = number
        parts.append(line.rstrip().removesuffix("\\"))
        if not line.rstrip().endswith("\\"):
            yield start, " ".join(parts)
            parts = []
    if parts:
        yield start, " ".join(parts)


def _copy_sources(arguments: str) -> list[str]:
    """The sources of ``COPY``/``ADD`` arguments; none for a copy from another
    stage or image (``--from``)."""
    text = arguments.strip()
    exec_form = text.startswith("[")
    words = re.findall(r'"((?:[^"\\]|\\.)*)"', text) if exec_form else text.split()
    if any(w.startswith("--from") for w in words):
        return []
    files = [w for w in words if not w.startswith("--")]
    return files[:-1]


def check_dockerfile(text: str) -> list[str]:
    findings = []
    for number, instruction in _instructions(text):
        match = _DOCKER_COPY.match(instruction)
        if match is None:
            continue
        for source in _copy_sources(match.group(2)):
            if _into_editions(source):
                findings.append(f"copies {source} into the image (line {number})")
    return findings


def check_dockerignore(text: str) -> list[str]:
    findings = []
    for number, line in enumerate(text.splitlines(), 1):
        entry = line.strip()
        if entry.startswith("!") and _into_editions(entry[1:].lstrip("/")):
            findings.append(f"takes {entry[1:]} into the build context (line {number})")
    return findings


def check_makefile(text: str) -> list[str]:
    findings = []
    for number, line in enumerate(text.splitlines(), 1):
        if not line.startswith("\t") or not _DOCKER_BUILD.search(line):
            continue
        if any(_into_editions(word.strip("'\"")) for word in line.split()):
            findings.append(f"builds an image from {EDITIONS_DIR}/ (line {number})")
    return findings


def _is_dockerfile(path: PurePosixPath) -> bool:
    name = path.name
    return name == "Dockerfile" or name.startswith("Dockerfile.") or path.suffix == ".Dockerfile"


def _is_makefile(path: PurePosixPath) -> bool:
    return path.name in ("Makefile", "GNUmakefile") or path.suffix == ".mk"


def _is_core_manifest(path: PurePosixPath) -> bool:
    if path == PurePosixPath("pyproject.toml"):
        return True
    return len(path.parts) == 3 and path.parts[0] == "packages" and path.name == "pyproject.toml"  # noqa: PLR2004


def scan(root: Path) -> list[str]:
    editions = editions_of(root)
    report = []
    for rel in tracked_files(root):
        if _in_edition(rel):
            continue
        file = root / rel
        if not file.is_file():
            continue
        findings: list[str] = []
        if rel.suffix == ".py":
            findings = check_python(file.read_text(encoding="utf-8"), editions)
        elif _is_core_manifest(rel):
            findings = check_manifest(file.read_text(encoding="utf-8"), editions)
        elif _is_dockerfile(rel):
            findings = check_dockerfile(file.read_text(encoding="utf-8"))
        elif rel.name == ".dockerignore":
            findings = check_dockerignore(file.read_text(encoding="utf-8"))
        elif _is_makefile(rel):
            findings = check_makefile(file.read_text(encoding="utf-8"))
        report += [f"  {rel}: {f}" for f in findings]
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="ADR 0109 edition boundary check")
    parser.add_argument("--root", type=Path, default=REPO_ROOT)
    args = parser.parse_args(argv)
    report = scan(args.root)
    if report:
        print("Edition boundary check failed (ADR 0109):", file=sys.stderr)
        print("\n".join(report), file=sys.stderr)
        return 1
    print("check-edition-boundary: the core does not depend on an edition.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
