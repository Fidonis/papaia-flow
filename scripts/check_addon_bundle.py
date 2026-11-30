"""The add-on bundle is complete (FLO-48, FL-44).

The bundle under ``deploy/papaia-addon`` is installed as a directory: the
platform reads its manifest, the compose file mounts files next to it. A part
that is missing there fails only at the operator, at install time or when a
container starts. This check fails earlier and names every missing part:

* the files of :data:`REQUIRED`;
* every file the manifest hands to the platform (``integration``);
* every file or directory of the bundle a service mounts. A mount that names a
  variable is read with its default; when the installer restricts the variable
  to a list of values (``env_prompts`` with a pattern ``^(a|b)$``), every value
  needs its file. A mount that starts with a variable without a default is the
  operator's place and no part of the bundle, as are the directories of
  :data:`RUNTIME_DIRS`. No mount leaves the bundle;
* every image variable of a component is used by a service, and every image
  of a service belongs to a component;
* every service the manifest names (actions, offers, personal settings, CA
  variables) is a service of the compose file;
* every variable of the compose file and every question of the installer has
  a line in ``.env.example``, and every ``CHANGE_ME`` there has a question;
* the ingress of the core (``integration.nginx``, generation 12, FL-31): each
  host reaches a service of the bundle on the app network, on the port of its
  way in (``*_EDGE_PORT``) - the core's proxy creates the host, nothing is
  copied by hand;
* no service publishes a port (FLO-44-A6), and no service reads a token from
  a file (P33, T58): the stack puts no token on the host;
* no literal address of a private range in the compose file or a file under
  ``integration`` (OPS-22): every fixed subnet, address and proxy address
  derives from :data:`SUBNET_BASE`, the installer asks for it with a default
  its pattern accepts, and every reference to it carries that default.
  Loopback addresses are no network of the bundle and stay allowed.

Usage: uv run python scripts/check_addon_bundle.py [--bundle DIR]
"""

from __future__ import annotations

import argparse
import ipaddress
import itertools
import re
import sys
from collections.abc import Iterator, Mapping
from pathlib import Path, PurePosixPath
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
BUNDLE = REPO_ROOT / "deploy" / "papaia-addon"
MANIFEST = "papaia-app.yaml"
COMPOSE = "docker-compose.yml"
ENV_EXAMPLE = ".env.example"
REQUIRED = (MANIFEST, COMPOSE, ENV_EXAMPLE, "README.md", "CHANGELOG.md")
# Written at run time next to the bundle, never shipped: the certificates of
# the suite when PAPAIA_PKI_DIR is not set.
RUNTIME_DIRS = frozenset({"pki"})

_VARIABLE = re.compile(r"\$\{(?P<name>[A-Za-z_][A-Za-z0-9_]*)(?::?(?P<op>[-?+])(?P<arg>[^}]*))?\}")
_ENUMERATION = re.compile(r"\^\((?P<values>[A-Za-z0-9_.-]+(?:\|[A-Za-z0-9_.-]+)*)\)\$")
_ENV_LINE = re.compile(r"^#?\s*(?P<key>[A-Z][A-Z0-9_]*)=")
_CHANGE_ME_LINE = re.compile(r"^(?P<key>[A-Z][A-Z0-9_]*)=CHANGE_ME\s*$")
_IMAGE_VARIABLE = re.compile(r"^\$\{(?P<name>[A-Z][A-Z0-9_]*):-[^}]+\}$")
APP_NETWORK = "app"
SUBNET_BASE = "PAPAIA_FLOW_SUBNET_BASE"
_IPV4 = re.compile(r"(?<![0-9.])(?:[0-9]{1,3}\.){3}[0-9]{1,3}(?:/[0-9]{1,2})?(?![0-9])")
_TEXT_SUFFIXES = frozenset({".json", ".yml", ".yaml", ".toml", ".conf", ".sh"})


def _mapping(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, dict) else {}


def _load(path: Path, findings: list[str]) -> Mapping[str, Any] | None:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        findings.append(f"{path.name}: cannot be read ({type(exc).__name__})")
        return None
    if not isinstance(data, dict):
        findings.append(f"{path.name}: is no mapping")
        return None
    return data


def enumerations(manifest: Mapping[str, Any]) -> dict[str, list[str]]:
    """Variables the installer restricts to a list of values."""
    found: dict[str, list[str]] = {}
    for name, prompt in _mapping(manifest.get("env_prompts")).items():
        match = _ENUMERATION.fullmatch(str(_mapping(prompt).get("pattern", "")))
        if match:
            found[str(name)] = match.group("values").split("|")
    return found


def expand(text: str, values: Mapping[str, list[str]]) -> list[str] | None:
    """Every text ``text`` can become; ``None`` when it starts with a variable
    that has no default, which is a place the operator names."""
    parts: list[list[str]] = []
    position = 0
    for match in _VARIABLE.finditer(text):
        parts.append([text[position : match.start()]])
        position = match.end()
        name = match.group("name")
        if name in values:
            parts.append(values[name])
        elif match.group("op") == "-":
            parts.append([match.group("arg")])
        elif match.start() == 0:
            return None
        else:
            parts.append([""])
    parts.append([text[position:]])
    return ["".join(choice) for choice in itertools.product(*parts)]


def _sources(compose: Mapping[str, Any]) -> Iterator[tuple[str, str]]:
    """(service, source) of every bind mount; named volumes are left out."""
    for service, definition in _mapping(compose.get("services")).items():
        volumes = _mapping(definition).get("volumes")
        for volume in volumes if isinstance(volumes, list) else []:
            if isinstance(volume, dict):
                if volume.get("type") == "bind" and isinstance(volume.get("source"), str):
                    yield str(service), volume["source"]
            elif isinstance(volume, str):
                # The source ends at the first colon outside a variable.
                source = _VARIABLE.sub(lambda m: m.group(0).replace(":", "\0"), volume)
                source = source.split(":", 1)[0].replace("\0", ":")
                if source.startswith((".", "/", "$", "~")):
                    yield str(service), source


def _mounts(bundle: Path, compose: Mapping[str, Any], values: Mapping[str, list[str]]) -> list[str]:
    findings: list[str] = []
    for service, source in _sources(compose):
        for candidate in expand(source, values) or []:
            path = PurePosixPath(candidate)
            if path.is_absolute() or candidate.startswith("~"):
                continue
            if ".." in path.parts:
                findings.append(f"{COMPOSE}: {service} mounts {candidate}, outside the bundle")
            elif path.parts and path.parts[0] in RUNTIME_DIRS:
                continue
            elif not (bundle / path).exists():
                findings.append(f"{COMPOSE}: {service} mounts {path}, which is missing")
    return findings


def _images(manifest: Mapping[str, Any], compose: Mapping[str, Any]) -> list[str]:
    used: dict[str, str] = {}
    findings: list[str] = []
    for service, definition in _mapping(compose.get("services")).items():
        match = _IMAGE_VARIABLE.fullmatch(str(_mapping(definition).get("image", "")))
        if match:
            used.setdefault(match.group("name"), str(service))
        else:
            findings.append(f"{COMPOSE}: image of {service} is no variable with a default")
    declared: set[str] = set()
    components = manifest.get("components")
    for component in components if isinstance(components, list) else []:
        variable = _mapping(component).get("image_var")
        if not isinstance(variable, str):
            findings.append(
                f"{MANIFEST}: component {_mapping(component).get('id')!r} has no image_var"
            )
            continue
        declared.add(variable)
        if variable not in used:
            findings.append(f"{MANIFEST}: no service uses the image variable {variable}")
    findings += [
        f"{COMPOSE}: {used[variable]} uses {variable}, which no component of the manifest declares"
        for variable in sorted(set(used) - declared)
    ]
    return findings


def _named_services(manifest: Mapping[str, Any]) -> Iterator[tuple[str, object]]:
    for name, action in _mapping(manifest.get("actions")).items():
        yield f"action {name}", _mapping(action).get("service")
    for service in _mapping(manifest.get("local_ca_env")):
        yield "local_ca_env", service
    exposes = manifest.get("exposes")
    for offer in exposes if isinstance(exposes, list) else []:
        address = _mapping(_mapping(offer).get("address"))
        if "service" in address:
            yield f"offer {_mapping(offer).get('id')}", address["service"]
    endpoint = _mapping(_mapping(manifest.get("personal_settings")).get("endpoint"))
    if "service" in endpoint:
        yield "personal_settings", endpoint["service"]


def _networks(definition: Mapping[str, Any]) -> set[str]:
    networks = definition.get("networks")
    if isinstance(networks, list):
        return {str(n) for n in networks}
    return {str(n) for n in _mapping(networks)}


def _ingress(routes: list[Any], services: Mapping[str, Any]) -> list[str]:
    findings = []
    for index, route in enumerate(routes):
        where = f"{MANIFEST}: integration.nginx[{index}]"
        service = str(_mapping(route).get("service"))
        port = _mapping(route).get("port")
        if service not in services:
            findings.append(
                f"{where} names the service {service!r}, which {COMPOSE} does not define"
            )
            continue
        definition = _mapping(services[service])
        if APP_NETWORK not in _networks(definition):
            findings.append(f"{where}: {service} is not on the app network the proxy joins")
        env = _mapping(definition.get("environment"))
        ways_in = {str(v) for k, v in env.items() if str(k).endswith("_EDGE_PORT")}
        if str(port) not in ways_in:
            findings.append(f"{where}: {service} has no way in on port {port} (*_EDGE_PORT)")
    return findings


def _closed_network_mode(mode: str) -> bool:
    """``none`` or the namespace of another service of the bundle; ``host``,
    ``bridge``, ``container:`` and anything interpolated are refused."""
    if mode == "none":
        return True
    return bool(re.fullmatch(r"service:[A-Za-z0-9][A-Za-z0-9_.-]*", mode))


def _host_exposure(services: Mapping[str, Any]) -> list[str]:
    findings = []
    for name, definition in services.items():
        if "ports" in _mapping(definition):
            findings.append(f"{COMPOSE}: {name} publishes a port; only the edge of the core does")
        mode = _mapping(definition).get("network_mode")
        if mode is not None and not _closed_network_mode(str(mode)):
            findings.append(
                f"{COMPOSE}: {name} sets network_mode {mode!r}; only none or service:<name>"
                " keeps its listeners off the host"
            )
        for key in ("command", "entrypoint"):
            value = _mapping(definition).get(key) or []
            parts = value if isinstance(value, list) else [value]
            if any("token-file" in str(part) for part in parts):
                findings.append(f"{COMPOSE}: {name} reads a token from a file of the host")
    return findings


def _documented(bundle: Path, manifest: Mapping[str, Any]) -> list[str]:
    lines = (bundle / ENV_EXAMPLE).read_text(encoding="utf-8").splitlines()
    keys = {match.group("key") for match in map(_ENV_LINE.match, lines) if match}
    compose_text = (bundle / COMPOSE).read_text(encoding="utf-8")
    used = {match.group("name") for match in _VARIABLE.finditer(compose_text)}
    asked = {str(name) for name in _mapping(manifest.get("env_prompts"))}
    # The installer asks for every CHANGE_ME; without a question it shows the
    # bare variable name and no hint.
    unasked = {match.group("key") for match in map(_CHANGE_ME_LINE.match, lines) if match}
    return [
        f"{ENV_EXAMPLE}: no line for {name}"
        + (" (compose file)" if name in used else " (question of the installer)")
        for name in sorted((used | asked) - keys)
    ] + [
        f"{ENV_EXAMPLE}: {name} is CHANGE_ME without a question in env_prompts"
        for name in sorted(unasked - asked)
    ]


def _private(text: str) -> bool:
    try:
        address = ipaddress.ip_interface(text).ip
    except ValueError:
        return False
    return address.is_private and not (address.is_loopback or address.is_unspecified)


def _literal_addresses(bundle: Path) -> list[str]:
    files = [bundle / COMPOSE] + sorted(
        path
        for path in (bundle / "integration").rglob("*")
        if path.is_file() and path.suffix in _TEXT_SUFFIXES
    )
    findings = []
    for path in files:
        text = path.read_text(encoding="utf-8")
        for number, line in enumerate(text.splitlines(), start=1):
            findings += [
                f"{path.relative_to(bundle).as_posix()}:{number}: literal private address"
                f" {match.group(0)}; derive it from {SUBNET_BASE}"
                for match in _IPV4.finditer(line)
                if _private(match.group(0))
            ]
    return findings


def _subnet_base(manifest: Mapping[str, Any], compose_text: str) -> list[str]:
    prompt = _mapping(_mapping(manifest.get("env_prompts")).get(SUBNET_BASE))
    if not prompt:
        return [f"{MANIFEST}: no question of the installer for {SUBNET_BASE}"]
    default, pattern = str(prompt.get("default", "")), str(prompt.get("pattern", ""))
    try:
        accepted = bool(pattern) and re.fullmatch(pattern, default) is not None
    except re.error:
        accepted = False
    if not accepted:
        return [f"{MANIFEST}: the default of {SUBNET_BASE} does not match its pattern"]
    expected = f"${{{SUBNET_BASE}:-{default}}}"
    return [
        f"{COMPOSE}: {match.group(0)} is not {expected}, the default of the installer"
        for match in _VARIABLE.finditer(compose_text)
        if match.group("name") == SUBNET_BASE and match.group(0) != expected
    ]


def scan(bundle: Path) -> list[str]:
    """Every missing or dangling part of the bundle, in a fixed order."""
    findings = [f"{name}: missing" for name in REQUIRED if not (bundle / name).is_file()]
    if any(not (bundle / name).is_file() for name in (MANIFEST, COMPOSE, ENV_EXAMPLE)):
        return findings
    manifest = _load(bundle / MANIFEST, findings)
    compose = _load(bundle / COMPOSE, findings)
    if manifest is None or compose is None:
        return findings
    services = _mapping(compose.get("services"))
    for key, path in _mapping(manifest.get("integration")).items():
        if key == "nginx" and isinstance(path, list):
            findings += _ingress(path, services)
            continue
        relative = PurePosixPath(str(path))
        if relative.is_absolute() or ".." in relative.parts:
            findings.append(f"{MANIFEST}: integration.{key} names {path}, outside the bundle")
        elif not (bundle / relative).is_file():
            findings.append(f"{MANIFEST}: integration.{key} names {path}, which is missing")
    findings += _mounts(bundle, compose, enumerations(manifest))
    findings += _images(manifest, compose)
    findings += _host_exposure(services)
    findings += [
        f"{MANIFEST}: {place} names the service {service!r}, which {COMPOSE} does not define"
        for place, service in _named_services(manifest)
        if service not in services
    ]
    findings += _documented(bundle, manifest)
    findings += _literal_addresses(bundle)
    findings += _subnet_base(manifest, (bundle / COMPOSE).read_text(encoding="utf-8"))
    return findings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Completeness of the add-on bundle")
    parser.add_argument("--bundle", type=Path, default=BUNDLE)
    args = parser.parse_args(argv)
    if not args.bundle.is_dir():
        print(f"check-bundle: {args.bundle} is no directory", file=sys.stderr)
        return 1
    findings = scan(args.bundle)
    if findings:
        print("The add-on bundle is incomplete (FLO-48):", file=sys.stderr)
        print("\n".join(findings), file=sys.stderr)
        return 1
    print(f"check-bundle: {args.bundle.name} is complete.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
