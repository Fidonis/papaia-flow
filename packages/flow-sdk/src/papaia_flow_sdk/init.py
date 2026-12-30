"""``flow provider init``: a provider repository from the template (OP-107).

The repository has the SDK as its only dependency, the provider as decorated
functions, the conformance job, the registration file, a Dockerfile that
builds without internet, the add-on bundle and the signing step. The
template unchanged passes the conformance level ``core`` (B-12).
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import re
import sys
from importlib import metadata, resources
from pathlib import Path
from types import ModuleType

NAME = re.compile(r"^[a-z][a-z0-9_]{0,40}$")  # manifest name rule, room for suffixes
TEXT = re.compile(r"^[^\n\"\\@]{1,80}$")
LICENSE = re.compile(r"^[A-Za-z0-9.+-]{1,40}( (AND|OR) [A-Za-z0-9.+-]{1,40})*$")
SOURCE = re.compile(r"^https://[^\s\"]{1,200}$")

# Template path -> path in the new repository.
LAYOUT = {
    "pyproject.toml.tmpl": "pyproject.toml",
    "README.md.tmpl": "README.md",
    "Makefile.tmpl": "Makefile",
    "Dockerfile.tmpl": "Dockerfile",
    "gitignore.tmpl": ".gitignore",
    "src/__package__/__init__.py.tmpl": "src/{package}/__init__.py",
    "src/__package__/__main__.py.tmpl": "src/{package}/__main__.py",
    "src/__package__/provider.py.tmpl": "src/{package}/provider.py",
    "tests/test_conformance.py.tmpl": "tests/test_conformance.py",
    "ci/provider.yml.tmpl": ".github/workflows/provider.yml",
    "addon/papaia-app.yaml.tmpl": "deploy/papaia-addon/papaia-app.yaml",
    "addon/docker-compose.yml.tmpl": "deploy/papaia-addon/docker-compose.yml",
    "addon/env.example.tmpl": "deploy/papaia-addon/.env.example",
}


class InitError(ValueError):
    pass


def sdk_version() -> str:
    try:
        return metadata.version("papaia-flow-sdk")
    except metadata.PackageNotFoundError:  # pragma: no cover - source tree only
        return "0.1.0"


def values(
    name: str, *, vendor: str, title: str | None, license_id: str, source: str
) -> dict[str, str]:
    if not NAME.match(name):
        raise InitError("name: a lowercase letter, then letters, digits or _ (at most 41)")
    title = title or name.replace("_", " ").capitalize()
    for label, text in (("vendor", vendor), ("title", title)):
        if not TEXT.match(text):
            raise InitError(f"{label}: 1 to 80 characters without quotes, backslash, @ or newline")
    if not LICENSE.match(license_id):
        raise InitError("license: an SPDX expression")
    if not SOURCE.match(source):
        raise InitError("source: an https:// URL of the repository")
    return {
        "NAME": name,
        "PACKAGE": f"{name}_provider",
        "DIST": f"{name.replace('_', '-')}-provider",
        "ENV": name.upper(),
        "HOST": f"provider-{name.replace('_', '-')}",
        "VENDOR": vendor,
        "TITLE": title,
        "LICENSE": license_id,
        "SOURCE": source,
        "SDK_VERSION": sdk_version(),
    }


def render(text: str, subst: dict[str, str]) -> str:
    for key, value in subst.items():
        text = text.replace(f"@@{key}@@", value)
    if "@@" in text:
        raise InitError("the template has a placeholder without a value")
    return text


def _load(target: Path, package: str) -> ModuleType:
    path = target / "src" / package / "provider.py"
    spec = importlib.util.spec_from_file_location(f"_flow_init_{package}", path)
    if spec is None or spec.loader is None:  # pragma: no cover - file was just written
        raise InitError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses resolve annotations through it
    try:
        spec.loader.exec_module(module)
    finally:
        del sys.modules[spec.name]
    return module


def init(  # noqa: PLR0913 - the template's values
    target: Path,
    name: str,
    *,
    vendor: str,
    title: str | None = None,
    license_id: str = "MIT",
    source: str = "https://example.invalid/provider",
) -> list[Path]:
    """Write the repository into ``target`` (new or empty); returns the files."""
    if target.exists() and any(target.iterdir()):
        raise InitError(f"{target} is not empty")
    subst = values(name, vendor=vendor, title=title, license_id=license_id, source=source)
    root = resources.files("papaia_flow_sdk") / "template"
    written: list[Path] = []
    for src, dest in LAYOUT.items():
        out = target / dest.format(package=subst["PACKAGE"])
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(render(root.joinpath(src).read_text("utf-8"), subst), "utf-8")
        written.append(out)
    # The registration file from the provider just written (OP-108); JSON is YAML.
    manifest = _load(target, subst["PACKAGE"]).provider.manifest()
    reg = target / "integration" / "flow" / "providers" / f"{name}.yaml"
    reg.parent.mkdir(parents=True, exist_ok=True)
    reg.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", "utf-8")
    written.append(reg)
    return written


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="flow provider init", description="a provider repository from the template"
    )
    parser.add_argument("name", help="provider name: lowercase letters, digits, _")
    parser.add_argument("--dir", type=Path, help="target directory (default: ./<name>-provider)")
    parser.add_argument("--vendor", required=True)
    parser.add_argument("--title")
    parser.add_argument("--license", default="MIT", help="SPDX expression of your provider")
    parser.add_argument("--source", default="https://example.invalid/provider")
    args = parser.parse_args(argv)
    target = args.dir or Path(f"{args.name.replace('_', '-')}-provider")
    try:
        files = init(
            target,
            args.name,
            vendor=args.vendor,
            title=args.title,
            license_id=args.license,
            source=args.source,
        )
    except InitError as exc:
        sys.stderr.write(f"flow provider init: {exc}\n")
        return 2
    sys.stdout.write(f"wrote {len(files)} files to {target}\n")
    return 0
