"""Image rules of the deliveries and the release build (FLO-47, PLT-36, PLT-37).

``check``  holds every compose file of a delivery (the add-on bundle and, once
           it ships one, the standalone edition) and the Dockerfile to the
           rules: each image is named ``name:version@sha256:digest`` (never
           ``latest``, ``dev`` or a branch), the example environment names the
           same pins, the manifest names the same versions, nothing is built
           at install time, and every container runs read only, without
           capabilities and not as root. A service that needs root or a
           capability is listed with its reason in ``deploy/images/images.toml``.
``build``  builds the image for both platforms with fixed times and without
           attestations inside the index, so the same tree gives the same
           digest; into an OCI archive. With ``--push`` the archive build must
           give the pinned digest first; only then the image goes to a registry.
           A ``RUN`` of the Dockerfile changes Debian packages only with
           ``apt-get install --only-upgrade NAME=VERSION`` of the packages
           declared under ``[[package]]``, at exactly that version, with the
           signature checks of apt on.
``packages`` prints the declared packages as ``NAME=VERSION``: the floors
           ``image_contents.py packages`` holds the built image to.
``pin``    writes the built digest into the compose files and the example
           environment. ``built`` names the last build (``name:version@digest``,
           the image the scan gate reports). ``refs`` prints every pinned image, ``version`` the
           release version, ``tag`` checks a git tag against it, ``sign-ref``
           prints the checked reference ``prefix/name@digest`` to sign.
``signed`` refuses the version tag while an entry of
           ``security/exceptions.yaml`` is not countersigned, naming id,
           package and image; a milestone branch accepts pending entries.
``upstream`` resolves the tag of every image with an exception entry in its
           registry (the index only, an anonymous pull token) and fails when
           the tag points to another digest than the pin: the weekly check.

Standard library and PyYAML only.
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import posixpath
import re
import shutil
import subprocess
import sys
import tarfile
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from image_contents import ImageError as _ContentError
from image_contents import parse_floors

REPO_ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = "deploy/images/images.toml"
DELIVERY_GLOBS = ("deploy/papaia-addon/**/docker-compose*.yml", "editions/**/docker-compose*.yml")
MOVING = {"latest", "dev", "main", "master", "edge", "nightly", "stable", "head", "snapshot"}
RULES = ("root", "capabilities")
EXCEPTIONS_PATH = "security/exceptions.yaml"
EXCEPTION_DAYS = 90
# A third-party image whose distribution ships the fix: at most 14 days.
THIRD_PARTY_DAYS = 14
# The registry prefix of a release reaches the script through the environment.
PREFIX_VARIABLE = "IMAGE_PUSH_PREFIX"
# Namespaces of the host a delivery never joins, and options that switch a
# confinement off; no deviation can allow them.
HOST_NAMESPACES = ("network_mode", "pid", "ipc", "userns_mode", "uts", "cgroup")
# Host directories no delivery mounts: the root, and the directories that hold
# the socket of the container runtime (and everything below the run directories).
HOST_DIRECTORIES = ("/", "/var", "/run", "/var/run")
_SOCKET_PARENTS = ("/run/", "/var/run/")
_VARIABLE_DEFAULT = re.compile(r"\$\{[A-Za-z_][A-Za-z0-9_]*:?-([^}]*)\}")
_UNCONFINED = re.compile(r"^(seccomp|apparmor|systempaths)[:=]unconfined$")
_LABEL_OFF = re.compile(r"^label[:=]disable$")
_CAPABILITY = re.compile(r"^[A-Z][A-Z0-9_]{1,40}$")
_USER = re.compile(r"^[0-9]{1,10}(?::[0-9]{1,10})?$")
# The account that owns the core's configuration, as the core's contract of the
# erasure journals asks of a writer service (ADR 0182): the add-on's copy of the
# core's UID with a numeric default, and a numeric group.
_CORE_ACCOUNT = re.compile(r"^\$\{PAPAIA_FLOW_JOURNAL_UID:-([0-9]{1,10})\}:([0-9]{1,10})$")
_EXCEPTION_ID = re.compile(r"^(CVE|GHSA|DSA|DLA|TEMP)-[A-Za-z0-9-]+$")
_FIX_ID = re.compile(r"^(CVE-[0-9]{4}-[0-9]{4,7}|DSA-[0-9]{4,5}-[0-9]{1,2})$")
# Settings that switch a signature or validity check of apt off.
_APT_UNSIGNED = re.compile(
    r"allow-unauthenticated|allow-insecure-repositories|allow-downgrade-to-insecure"
    r"|AllowInsecureRepositories|AllowDowngradeToInsecureRepositories|AllowUnauthenticated"
    r"|trusted=yes|force-yes|check-valid-until|Check-Valid-Until|allow-releaseinfo-change",
    re.IGNORECASE,
)
# Commands that change packages in another way than an upgrade to an exact version.
_OTHER_INSTALLERS = re.compile(
    r"\bapt-get\s+(?:upgrade|dist-upgrade|full-upgrade|reinstall)\b"
    r"|(?<![-\w])apt\s+(?:install|upgrade|full-upgrade|dist-upgrade|reinstall)\b"
    r"|\bdpkg\s+(?:-i|--install|--unpack|-x|--extract)\b"
    r"|\baptitude\b"
)
_SHELL_SEPARATORS = re.compile(r"&&|\|\||;|\|")
_APT_OPTION_WITH_VALUE = {"-o", "--option", "-c", "--config-file", "-t", "--target-release"}

_NAME = re.compile(
    r"^[a-z0-9]+(?:[._-][a-z0-9]+)*(?::[0-9]{1,5})?(?:/[a-z0-9]+(?:[._-]+[a-z0-9]+)*)*$"
)
_TAG = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$")
_VERSION_TAG = re.compile(r"^v?[0-9]+\.[0-9]+(?:\.[0-9]+){0,2}(?:[.-][0-9A-Za-z]+)*$")
_DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
_VARIABLE = re.compile(r"^\$\{(?P<var>[A-Z][A-Z0-9_]*)(?::-(?P<default>[^}\s]*))?[^}]*\}$")
_PREFIX = re.compile(
    r"^[a-z0-9]+(?:[.-][a-z0-9]+)*(?::[0-9]{1,5})?(?:/[a-z0-9]+(?:[._-][a-z0-9]+)*)*$"
)
_SEMVER = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+$")


class ImageError(Exception):
    """A configuration, build or pin that cannot be used."""


@dataclass(frozen=True)
class OwnImage:
    name: str
    variable: str
    dockerfile: str
    target: str
    nonroot: bool = True

    @property
    def short(self) -> str:
        return self.name.rsplit("/", 1)[-1]


@dataclass(frozen=True)
class Deviation:
    compose: str
    service: str
    rule: str
    reason: str
    capabilities: tuple[str, ...] = ()


@dataclass(frozen=True)
class DebPackage:
    """A Debian package the final stage upgrades: its exact version and what it fixes."""

    name: str
    version: str
    fixes: tuple[str, ...]


@dataclass(frozen=True)
class Deliveries:
    """The images each compose file of a delivery pins, by repository-relative path.

    ``editions_absent`` marks the core tree without editions/ (ADR 0109,
    make core-isolated): an entry an edition owns has no file to hold then.
    """

    pins: Mapping[str, frozenset[str]]
    editions_absent: bool = False

    @property
    def refs(self) -> frozenset[str]:
        return frozenset(ref for refs in self.pins.values() for ref in refs)


@dataclass(frozen=True)
class Config:
    platforms: tuple[str, ...]
    images: tuple[OwnImage, ...]
    deviations: tuple[Deviation, ...]
    packages: tuple[DebPackage, ...] = ()


# --- configuration -----------------------------------------------------------


def _fields(entry: object, allowed: set[str], where: str) -> dict[str, str]:
    if not isinstance(entry, dict):
        raise ImageError(f"{where}: a table is expected")
    unknown = sorted(set(entry) - allowed)
    missing = sorted(allowed - set(entry))
    if unknown or missing:
        raise ImageError(f"{where}: unknown fields {unknown}, missing fields {missing}")
    for key, value in entry.items():
        if not isinstance(value, str) or not value.strip() or len(value) > 500:  # noqa: PLR2004
            raise ImageError(f"{where}.{key}: a non-empty text of at most 500 characters")
    return entry


def _edition_absent(root: Path, rel: str) -> bool:
    """True for a path under editions/ in a tree that has no editions/ at all."""
    parts = Path(rel).parts
    return bool(parts) and parts[0] == "editions" and not (root / "editions").exists()


def _inside(root: Path, rel: str, where: str) -> str:
    path = Path(rel)
    if path.is_absolute() or ".." in path.parts or not (root / path).is_file():
        raise ImageError(f"{where}: {rel!r} is not a file inside the repository")
    return path.as_posix()


def _capabilities(listed: object, rule: str, where: str) -> tuple[str, ...]:
    """The capability names of a deviation: required for ``capabilities``, refused else."""
    if rule != "capabilities":
        if listed is not None:
            raise ImageError(f"{where}: capabilities belongs to the rule 'capabilities' only")
        return ()
    if (
        not isinstance(listed, list)
        or not listed
        or len(listed) > 20  # noqa: PLR2004
        or not all(isinstance(c, str) and _CAPABILITY.match(c) for c in listed)
        or len(set(listed)) != len(listed)
    ):
        raise ImageError(
            f"{where}: capabilities must list each added capability once, like ['CHOWN']"
        )
    return tuple(sorted(listed))


def _package(raw: object, where: str) -> DebPackage:
    """One ``[[package]]``: a Debian name, an exact version, the ids it fixes."""
    fixes = raw.get("fixes") if isinstance(raw, dict) else None
    plain = {k: v for k, v in raw.items() if k != "fixes"} if isinstance(raw, dict) else raw
    if isinstance(raw, dict) and "fixes" not in raw:
        raise ImageError(f"{where}: missing fields ['fixes']")
    entry = _fields(plain, {"name", "version"}, where)
    try:
        parse_floors([f"{entry['name']}={entry['version']}"])
    except _ContentError as exc:
        raise ImageError(f"{where}: name or version: {exc}") from exc
    if (
        not isinstance(fixes, list)
        or not fixes
        or len(fixes) > 20  # noqa: PLR2004
        or not all(isinstance(f, str) and _FIX_ID.match(f) for f in fixes)
        or len(set(fixes)) != len(fixes)
    ):
        raise ImageError(f"{where}: fixes must list each fixed id once, like ['CVE-2026-0001']")
    return DebPackage(entry["name"], entry["version"], tuple(fixes))


def load_config(root: Path) -> Config:
    """Read and validate ``deploy/images/images.toml``; unknown fields are refused."""
    try:
        data = tomllib.loads((root / CONFIG_PATH).read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ImageError(f"{CONFIG_PATH}: {exc}") from exc
    unknown = sorted(set(data) - {"version", "platforms", "image", "deviation", "package"})
    if unknown:
        raise ImageError(f"{CONFIG_PATH}: unknown fields {unknown}")
    if data.get("version") != 1:
        raise ImageError(f"{CONFIG_PATH}: version must be 1")
    platforms = data.get("platforms")
    if (
        not isinstance(platforms, list)
        or not platforms
        or not all(isinstance(p, str) and re.fullmatch(r"linux/[a-z0-9]+", p) for p in platforms)
    ):
        raise ImageError(f"{CONFIG_PATH}: platforms must be a list like ['linux/amd64']")
    images = []
    for index, raw in enumerate(data.get("image") or []):
        where = f"{CONFIG_PATH}: image[{index}]"
        entry = _fields(raw, {"name", "variable", "dockerfile", "target"}, where)
        if not _NAME.match(entry["name"]) or not re.fullmatch(
            r"[A-Z][A-Z0-9_]*", entry["variable"]
        ):
            raise ImageError(f"{where}: name or variable is not well formed")
        if not re.fullmatch(r"[a-z][a-z0-9-]*", entry["target"]):
            raise ImageError(f"{where}: target is not a stage name")
        dockerfile = _inside(root, entry["dockerfile"], where)
        images.append(OwnImage(entry["name"], entry["variable"], dockerfile, entry["target"]))
    if not images:
        raise ImageError(f"{CONFIG_PATH}: no image declared")
    deviations = []
    for index, raw in enumerate(data.get("deviation") or []):
        where = f"{CONFIG_PATH}: deviation[{index}]"
        listed = raw.get("capabilities") if isinstance(raw, dict) else None
        plain = (
            {k: v for k, v in raw.items() if k != "capabilities"} if isinstance(raw, dict) else raw
        )
        entry = _fields(plain, {"compose", "service", "rule", "reason"}, where)
        if entry["rule"] not in RULES:
            raise ImageError(f"{where}: rule must be one of {list(RULES)}")
        capabilities = _capabilities(listed, entry["rule"], where)
        if _edition_absent(root, entry["compose"]):
            # The core is built and checked without editions/ as well (ADR 0109,
            # make core-isolated); an edition's deviation has no file to hold then.
            continue
        compose = _inside(root, entry["compose"], where)
        deviations.append(
            Deviation(compose, entry["service"], entry["rule"], entry["reason"], capabilities)
        )
    packages = [
        _package(raw, f"{CONFIG_PATH}: package[{index}]")
        for index, raw in enumerate(data.get("package") or [])
    ]
    if len({p.name for p in packages}) != len(packages):
        raise ImageError(f"{CONFIG_PATH}: a package is declared twice")
    return Config(tuple(platforms), tuple(images), tuple(deviations), tuple(packages))


# --- references --------------------------------------------------------------


def split_ref(ref: str) -> tuple[str, str | None, str | None]:
    """``name[:tag][@digest]`` as (name, tag, digest)."""
    rest, _, digest = ref.partition("@")
    name, tag = rest, None
    colon = rest.rfind(":")
    if colon > rest.rfind("/"):
        name, tag = rest[:colon], rest[colon + 1 :]
    return name, tag, digest or None


def pin_problems(ref: str) -> list[str]:
    """Why ``ref`` is not ``name:version@sha256:digest``; empty when it is."""
    name, tag, digest = split_ref(ref)
    problems = []
    if not _NAME.match(name):
        problems.append("the name is not a lowercase image name")
    if tag is None:
        problems.append("no tag")
    elif not _TAG.match(tag) or set(re.split(r"[._-]", tag.lower())) & MOVING:
        problems.append(f"the tag {tag!r} moves (latest, dev or a branch are refused)")
    elif not _VERSION_TAG.match(tag):
        problems.append(f"the tag {tag!r} names no fixed version")
    if digest is None:
        problems.append("no digest (name:version@sha256:...)")
    elif not _DIGEST.match(digest):
        problems.append("the digest is not sha256 with 64 hex digits")
    return problems


# --- compose files -----------------------------------------------------------


def delivery_files(root: Path) -> list[Path]:
    """Compose files of the deliveries (bundle and editions)."""
    return sorted({path for glob in DELIVERY_GLOBS for path in root.glob(glob) if path.is_file()})


def _image_of(service: dict[str, Any]) -> tuple[str | None, str | None]:
    """(variable, reference) of a service's ``image``."""
    raw = str(service.get("image") or "").strip()
    found = _VARIABLE.match(raw)
    if found:
        return found["var"], found["default"]
    return None, raw or None


def _example(path: Path) -> dict[str, str]:
    if not path.is_file():
        return {}
    pairs = (
        re.match(r"^#?\s*([A-Z][A-Z0-9_]*)=(.*)$", line) for line in path.read_text().splitlines()
    )
    return {m[1]: m[2].strip() for m in pairs if m}


def _manifest(path: Path) -> tuple[str | None, dict[str, str]]:
    if not path.is_file():
        return None, {}
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    components = {
        str(c["image_var"]): str(c.get("version"))
        for c in data.get("components") or []
        if isinstance(c, dict) and c.get("image_var")
    }
    return (str(data["version"]) if data.get("version") is not None else None), components


def _nonroot_user(user: object) -> bool | None:
    """True for a numeric user that is not 0, False for root, None when not numeric.

    Only ``uid[:gid]`` in decimal digits counts as numeric; the uid is compared
    as a number, so ``00`` or ``0000:1`` are root as well.
    ``${PAPAIA_FLOW_JOURNAL_UID:-uid}:gid``, the account of the core's
    configuration, counts with its default.
    """
    text = str(user)
    if not isinstance(user, bool) and (account := _CORE_ACCOUNT.match(text)):
        # The default decides; the core's setup writes the UID of its account.
        text = f"{account[1]}:{account[2]}"
    if isinstance(user, bool) or not _USER.match(text):
        return False if text.split(":", 1)[0] == "root" else None
    return int(text.split(":", 1)[0]) != 0


def _mount_sources(service: dict[str, Any]) -> list[str]:
    """The source of every mount, with the default of a variable filled in."""
    sources = []
    for volume in service.get("volumes") or []:
        if isinstance(volume, dict):
            source = str(volume.get("source") or "")
        else:
            source = _VARIABLE_DEFAULT.sub(r"\1", str(volume)).split(":", 1)[0]
        sources.append(_VARIABLE_DEFAULT.sub(r"\1", source).strip())
    return sources


def _mount_problems(service: dict[str, Any]) -> list[str]:
    """The runtime socket, the host root and the directories that hold the socket."""
    problems = []
    for source in _mount_sources(service):
        if "docker.sock" in source or "containerd.sock" in source:
            problems.append("mounting the container runtime socket is refused")
        if not source.startswith("/"):
            continue
        path = posixpath.normpath(source)
        # normpath keeps a leading "//"; the kernel reads it as "/".
        path = "/" + path.lstrip("/")
        if path in HOST_DIRECTORIES or path.startswith(_SOCKET_PARENTS):
            problems.append(
                f"mounting the host directory {source} is refused"
                " (the host root or a directory with the runtime socket)"
            )
    return problems


def _escape_problems(service: dict[str, Any]) -> list[str]:
    """Settings that leave the container's confinement; none can be listed as a deviation."""
    problems = []
    for key in HOST_NAMESPACES:
        value = str(service.get(key) or "").strip().lower()
        if value == "host":
            problems.append(f"{key}: the host namespace is refused")
        elif value.startswith(("container:", "service:")):
            problems.append(f"{key}: the namespace of another container is refused")
    for option in service.get("security_opt") or []:
        text = str(option).strip().lower()
        if _UNCONFINED.match(text):
            problems.append(f"security_opt {option}: an unconfined profile is refused")
        elif _LABEL_OFF.match(text):
            problems.append(f"security_opt {option}: switching the label off is refused")
        elif text.startswith("no-new-privileges") and text != "no-new-privileges:true":
            problems.append(f"security_opt {option}: contradicts no-new-privileges:true")
    if service.get("devices") or service.get("device_cgroup_rules"):
        problems.append("devices are refused")
    if service.get("group_add"):
        problems.append("group_add: additional groups are refused")
    if service.get("sysctls"):
        problems.append("sysctls: kernel settings are refused")
    return problems + _mount_problems(service)


def _service_problems(
    name: str, service: dict[str, Any], own: dict[str, OwnImage]
) -> tuple[list[str], set[str]]:
    """Problems of one service and the rules it deviates from."""
    problems, deviates = [], set()
    if "build" in service:
        problems.append("build: a delivery runs released images only")
    if service.get("read_only") is not True:
        problems.append("read_only must be true")
    if service.get("cap_drop") != ["ALL"]:
        problems.append("cap_drop must be [ALL]")
    if "no-new-privileges:true" not in (service.get("security_opt") or []):
        problems.append("security_opt lacks no-new-privileges:true")
    if service.get("privileged"):
        problems.append("privileged is refused")
    problems += _escape_problems(service)
    if service.get("cap_add"):
        deviates.add("capabilities")
    _, ref = _image_of(service)
    image = own.get(split_ref(ref)[0]) if ref else None
    if "user" in service:
        nonroot = _nonroot_user(service["user"])
        if nonroot is None:
            problems.append("user must be numeric (uid[:gid])")
        elif not nonroot:
            deviates.add("root")
    elif image is None or not image.nonroot:
        # Without `user` the image decides; only the images built here are known.
        deviates.add("root")
    return [f"{name}: {p}" for p in problems], deviates


def compose_problems(root: Path, compose: Path, config: Config) -> list[str]:
    """Rule findings of one compose file with its manifest and example environment."""
    rel = compose.relative_to(root).as_posix()
    data = yaml.safe_load(compose.read_text(encoding="utf-8")) or {}
    services = data.get("services") or {}
    own = {image.name: image for image in config.images}
    version, components = _manifest(compose.parent / "papaia-app.yaml")
    example = _example(compose.parent / ".env.example")
    allowed = {(d.service, d.rule) for d in config.deviations if d.compose == rel}
    listed = {
        d.service: d.capabilities
        for d in config.deviations
        if d.compose == rel and d.rule == "capabilities"
    }
    problems: list[str] = []
    found: set[tuple[str, str]] = set()
    for name, service in services.items():
        if not isinstance(service, dict):
            continue
        variable, ref = _image_of(service)
        if not ref:
            problems.append(f"{name}: image has no default (${{VAR:-name:version@sha256:...}})")
        else:
            problems += [f"{name}: image {ref}: {p}" for p in pin_problems(ref)]
            ref_name, tag, _ = split_ref(ref)
            image = own.get(ref_name)
            if image and variable != image.variable:
                problems.append(f"{name}: {ref_name} must be set through {image.variable}")
            if image and version and tag != version:
                problems.append(f"{name}: image tag {tag} is not the manifest version {version}")
            if variable in components and tag != components[variable]:
                problems.append(
                    f"{name}: image tag {tag} is not the component version {components[variable]}"
                )
            if variable and example.get(variable) != ref:
                problems.append(f"{name}: .env.example does not name {variable}={ref}")
        service_problems, deviates = _service_problems(name, service, own)
        problems += service_problems
        found |= {(name, rule) for rule in deviates}
        added = sorted(str(c) for c in service.get("cap_add") or [])
        if name in listed and added and tuple(added) != tuple(sorted(listed[name])):
            problems.append(
                f"{name}: capabilities {added} are not the listed {sorted(listed[name])}"
                f" in {CONFIG_PATH}"
            )
    problems += [
        f"{service}: {rule} without a reason in {CONFIG_PATH}"
        for service, rule in sorted(found - allowed)
    ]
    problems += [
        f"{service}: stale deviation {rule} in {CONFIG_PATH}"
        for service, rule in sorted(allowed - found)
    ]
    return [f"{rel}: {p}" for p in problems]


# --- Dockerfile --------------------------------------------------------------


def _instructions(text: str) -> list[tuple[str, str]]:
    joined = re.sub(r"\\\n", " ", text)
    lines = (line.strip() for line in joined.splitlines())
    parts = (line.split(None, 1) for line in lines if line and not line.startswith("#"))
    return [(p[0].upper(), p[1] if len(p) > 1 else "") for p in parts]


def _install_problems(command: list[str], declared: dict[str, str]) -> list[str]:
    """``apt-get install`` upgrades declared packages to exactly their version."""
    options: set[str] = set()
    packages: list[str] = []
    rest = command[command.index("install") + 1 :]
    skip = False
    for token in rest:
        if skip:
            skip = False
        elif token in _APT_OPTION_WITH_VALUE:
            skip = True
        elif token.startswith("-"):
            options.add(token)
        else:
            packages.append(token)
    problems = [
        f"apt-get install without {flag}"
        for flag in ("--only-upgrade", "--no-install-recommends")
        if flag not in options
    ]
    if not packages:
        problems.append("apt-get install names no package")
    for token in packages:
        name, sep, version = token.partition("=")
        if not sep:
            problems.append(f"apt-get install {token}: an exact version (NAME=VERSION) is needed")
        elif name not in declared:
            problems.append(
                f"apt-get install {name}: not declared under [[package]] of {CONFIG_PATH}"
            )
        elif version != declared[name]:
            problems.append(
                f"apt-get install {name}={version}: {CONFIG_PATH} declares {name}={declared[name]}"
            )
    return problems


def _run_problems(args: str, declared: dict[str, str]) -> list[str]:
    """A ``RUN`` changes packages only by an exact upgrade, with apt's checks on."""
    problems = []
    if _APT_UNSIGNED.search(args):
        problems.append("RUN switches a signature check of apt off")
    for found in _OTHER_INSTALLERS.finditer(args):
        problems.append(
            f"RUN {found[0]}: packages change only by apt-get install --only-upgrade NAME=VERSION"
        )
    installs = 0
    for part in _SHELL_SEPARATORS.split(args):
        tokens = part.split()
        if "apt-get" in tokens and "install" in tokens[tokens.index("apt-get") :]:
            installs += 1
            problems += _install_problems(tokens[tokens.index("apt-get") :], declared)
    if installs and "rm -rf /var/lib/apt/lists/*" not in args:
        problems.append("RUN apt-get install: /var/lib/apt/lists is not removed in the same step")
    return problems


def dockerfile_problems(
    root: Path, image: OwnImage, packages: tuple[DebPackage, ...] = ()
) -> list[str]:
    """Every base is pinned; the target stage is labelled and does not run as root;
    Debian packages change only by an upgrade to a declared exact version."""
    declared = {p.name: p.version for p in packages}
    instructions = _instructions((root / image.dockerfile).read_text(encoding="utf-8"))
    problems = [
        p for word, args in instructions if word == "RUN" for p in _run_problems(args, declared)
    ]
    stages: list[str] = []
    users: dict[str, str] = {}
    labelled: set[str] = set()
    current = ""
    for word, args in instructions:
        tokens = [t for t in args.split() if not t.startswith("--platform=")]
        if word == "FROM" and tokens:
            if tokens[0] not in stages:
                problems += [f"FROM {tokens[0]}: {p}" for p in pin_problems(tokens[0])]
            named = len(tokens) == 3 and tokens[1].upper() == "AS"  # noqa: PLR2004
            current = tokens[2] if named else str(len(stages))
            stages.append(current)
        elif word == "COPY":
            for token in tokens:
                source = token.removeprefix("--from=")
                if token != source and source not in stages and not source.isdigit():
                    problems += [f"COPY --from={source}: {p}" for p in pin_problems(source)]
        elif word == "USER":
            users[current] = args.strip()
        elif word == "LABEL" and 'org.opencontainers.image.version="${VERSION}"' in args:
            labelled.add(current)
    if image.target not in stages:
        problems.append(f"no stage named {image.target}")
    else:
        if not _nonroot_user(users.get(image.target, "root")):
            problems.append(f"stage {image.target}: USER must be a numeric user other than 0")
        if image.target not in labelled:
            problems.append(
                f"stage {image.target}: no label org.opencontainers.image.version from VERSION"
            )
    return [f"{image.dockerfile}: {p}" for p in problems]


def _as_date(value: object) -> datetime.date | None:
    if isinstance(value, datetime.datetime):
        return None
    if isinstance(value, datetime.date):
        return value
    if isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        try:
            return datetime.date.fromisoformat(value)
        except ValueError:
            return None
    return None


def _scope(entry: dict[str, Any]) -> bool:
    """At least one of ``paths`` and ``purls``, each a list of non-empty texts."""
    scopes = [entry[key] for key in ("paths", "purls") if key in entry]
    return bool(scopes) and all(
        isinstance(scope, list)
        and scope
        and all(isinstance(item, str) and item.strip() for item in scope)
        for scope in scopes
    )


_OWN_FIELDS = frozenset({"id", "paths", "purls", "statement", "expired_at"})
_THIRD_PARTY_FIELDS = frozenset(
    {"id", "image", "package", "statement", "added", "expires", "countersignature", "compose"}
)
# The form of a delivery compose file (DELIVERY_GLOBS): repository-relative,
# plain segments only, never absolute or with "." or "..".
_DELIVERY_PATH = re.compile(
    r"^(?:deploy/papaia-addon|editions)/(?:[A-Za-z0-9_][A-Za-z0-9_.-]*/)*"
    r"docker-compose[A-Za-z0-9_.-]*\.yml$"
)
_PACKAGE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.+_:@/-]{0,127}$")
_COUNTERSIGNATURE = re.compile(r"^(pending|signed [0-9]{4}-[0-9]{2}-[0-9]{2})$")


def _own_problems(entry: dict[str, Any], today: datetime.date, where: str) -> list[str]:
    """The form of the own image and the lock files: a scope and at most 90 days."""
    problems = []
    if not _scope(entry):
        problems.append(f"{where}: paths or purls must name where the finding is accepted")
    end = _as_date(entry.get("expired_at"))
    if end is None:
        problems.append(f"{where}: expired_at must be a date YYYY-MM-DD")
    elif end > today + datetime.timedelta(days=EXCEPTION_DAYS):
        problems.append(
            f"{where}: expired_at {end} is more than {EXCEPTION_DAYS} days ahead of {today}"
        )
    return problems


def third_party_term(entry: dict[str, Any]) -> tuple[datetime.date, datetime.date] | None:
    """``added`` and ``expires`` of a third-party entry, or None when either is no date."""
    added, expires = _as_date(entry.get("added")), _as_date(entry.get("expires"))
    return (added, expires) if added and expires else None


_CHECKED = re.compile(r"\b(?:checked|scanned) ([0-9]{4}-[0-9]{2}-[0-9]{2})\b")
_PLATFORMS = ("linux/amd64", "linux/arm64")


def _statement_problems(entry: dict[str, Any], today: datetime.date, where: str) -> list[str]:
    """The statement names the checked tag, its digest, the date of the check and the platforms.

    The date lies between ``added`` and today: a statement never claims a
    check that has not happened yet or that predates the entry.
    """
    statement, image = entry.get("statement"), entry.get("image")
    if not isinstance(statement, str) or not isinstance(image, str):
        return []
    name, tag, digest = split_ref(image)
    if not tag or not digest:
        return []
    text = " ".join(statement.split())
    problems = []
    if f"{name}:{tag}" not in text:
        problems.append(f"{where}: statement must name the checked tag {name}:{tag}")
    if digest not in text:
        problems.append(f"{where}: statement must name the digest {digest} of the tag")
    added = _as_date(entry.get("added")) or datetime.date.min
    dates = [_as_date(found) for found in _CHECKED.findall(text)]
    if not dates or any(d is None or not added <= d <= today for d in dates):
        problems.append(
            f"{where}: statement must name the date of the check (checked YYYY-MM-DD),"
            f" between added and {today}"
        )
    missing = [platform for platform in _PLATFORMS if platform not in text]
    if missing:
        problems.append(f"{where}: statement must name the platforms checked: {missing}")
    return problems


def _owner_problems(
    entry: dict[str, Any], image: str, deliveries: Deliveries | None, where: str
) -> tuple[list[str], bool]:
    """The ``compose`` of an entry: the delivery file that pins exactly its image.

    Returns the problems and whether the entry is exempt from the foreign-pin
    rule. Only an entry an edition owns, checked in a tree without editions/,
    is exempt: the core tree pins none of the edition's images (ADR 0109); its
    form still counts. Every other entry stays held to that rule as well, so
    an owner never turns an image built here into a third-party image. An
    entry whose image only edition files pin must name its ``compose``, so
    the core tree never carries an entry without an owner.
    """
    if "compose" not in entry:
        return _unowned_problems(image, deliveries, where), False
    compose = entry["compose"]
    if not _delivery_path(compose, deliveries):
        shown = str(compose)[:300]
        return [f"{where}: compose {shown!r} is not a compose file of a delivery"], False
    if deliveries is None:
        return [], False
    if deliveries.editions_absent and _under_editions(compose):
        # The core tree ships none of the edition's images (ADR 0109).
        return [], True
    if image not in deliveries.pins[compose]:
        return [f"{where}: {compose} does not pin image {image}"], False
    return [], False


def _unowned_problems(image: str, deliveries: Deliveries | None, where: str) -> list[str]:
    """An entry without ``compose`` for an image only edition files pin is refused."""
    if deliveries is None:
        return []
    owners = sorted(rel for rel, refs in deliveries.pins.items() if image in refs)
    if owners and all(_under_editions(rel) for rel in owners):
        return [
            f"{where}: image {image} is pinned by an edition only ({', '.join(owners)});"
            " the entry must name compose"
        ]
    return []


def _delivery_path(compose: object, deliveries: Deliveries | None) -> bool:
    """A delivery compose file in plain form; in the tree unless editions/ is absent."""
    if (
        not isinstance(compose, str)
        or len(compose) > 300  # noqa: PLR2004
        or not _DELIVERY_PATH.fullmatch(compose)
        or any(part in {".", ".."} for part in compose.split("/"))
    ):
        return False
    return deliveries is None or _owned_path_known(compose, deliveries)


def _under_editions(rel: str) -> bool:
    """True for a path under editions/."""
    return rel.split("/", 1)[0] == "editions"


def _owned_path_known(compose: str, deliveries: Deliveries) -> bool:
    """A delivery file of the tree, or an edition file of a tree without editions/."""
    return compose in deliveries.pins or (deliveries.editions_absent and _under_editions(compose))


def _third_party_problems(
    entry: dict[str, Any],
    today: datetime.date,
    pinned: Collection[str] | None,
    deliveries: Deliveries | None,
    where: str,
) -> list[str]:
    """One pinned digest, one package, at most 14 days, countersignature recorded."""
    problems = []
    image = entry.get("image")
    if not isinstance(image, str) or len(image) > 300 or not split_ref(image)[2]:  # noqa: PLR2004
        problems.append(f"{where}: image must name the digest (repository[:tag]@sha256:...)")
    else:
        owned, exempt = _owner_problems(entry, image, deliveries, where)
        problems += owned
        if not exempt and pinned is not None and image not in pinned:
            problems.append(f"{where}: image {image} is not pinned by a delivery")
    package = entry.get("package")
    if not isinstance(package, str) or not _PACKAGE.fullmatch(package):
        problems.append(f"{where}: package must name one package")
    countersignature = entry.get("countersignature")
    if not isinstance(countersignature, str) or not _COUNTERSIGNATURE.fullmatch(countersignature):
        problems.append(f"{where}: countersignature must be 'pending' or 'signed YYYY-MM-DD'")
    for key in ("added", "expires"):
        if _as_date(entry.get(key)) is None:
            problems.append(f"{where}: {key} must be a date YYYY-MM-DD")
    term = third_party_term(entry)
    problems += _statement_problems(entry, today, where)
    if term:
        added, expires = term
        if added > today:
            problems.append(f"{where}: added {added} lies in the future")
        if expires < added:
            problems.append(f"{where}: expires {expires} is before added {added}")
        elif expires > added + datetime.timedelta(days=THIRD_PARTY_DAYS):
            problems.append(
                f"{where}: expires {expires} is more than {THIRD_PARTY_DAYS} days after {added}"
            )
    return problems


def exception_problems(
    data: object,
    today: datetime.date,
    pinned: Collection[str] | None = None,
    deliveries: Deliveries | None = None,
) -> list[str]:
    """Why an accepted finding is not narrow enough.

    An entry with ``image`` is a third-party entry: one pinned digest, one
    package, at most 14 days from ``added``, with the countersignature, and
    optionally ``compose``, the delivery file that pins its image. Any other
    entry is of the own form: ``paths`` or ``purls``, at most 90 days.
    ``pinned`` are the third-party images the deliveries pin; None skips that
    check. ``deliveries`` are the pins per compose file; None checks the form
    of ``compose`` only.
    """
    if data is None:
        return []
    if not isinstance(data, dict) or set(data) - {"vulnerabilities"}:
        return [f"{EXCEPTIONS_PATH}: only the list 'vulnerabilities' is allowed"]
    entries = data.get("vulnerabilities") or []
    if not isinstance(entries, list):
        return [f"{EXCEPTIONS_PATH}: 'vulnerabilities' must be a list"]
    problems = []
    for index, entry in enumerate(entries):
        where = f"{EXCEPTIONS_PATH}: vulnerabilities[{index}]"
        if not isinstance(entry, dict):
            problems.append(f"{where}: a table is expected")
            continue
        third_party = "image" in entry
        allowed = _THIRD_PARTY_FIELDS if third_party else _OWN_FIELDS
        unknown = sorted(set(entry) - allowed)
        if unknown:
            problems.append(f"{where}: unknown fields {unknown}")
        if not _EXCEPTION_ID.match(str(entry.get("id"))):
            problems.append(f"{where}: id names no finding")
        statement = entry.get("statement")
        if not isinstance(statement, str) or len(statement.strip()) <= 20:  # noqa: PLR2004
            problems.append(f"{where}: statement must give the reason")
        if third_party:
            problems += _third_party_problems(entry, today, pinned, deliveries, where)
        else:
            problems += _own_problems(entry, today, where)
    return problems


def check(root: Path, today: datetime.date | None = None) -> list[str]:
    """Every finding of the tree."""
    config = load_config(root)
    problems: list[str] = []
    for image in config.images:
        problems += dockerfile_problems(root, image, config.packages)
    for compose in delivery_files(root):
        problems += compose_problems(root, compose, config)
    exceptions = root / EXCEPTIONS_PATH
    if exceptions.is_file():
        try:
            data = yaml.safe_load(exceptions.read_text(encoding="utf-8"))
        except yaml.YAMLError as exc:
            return [*problems, f"{EXCEPTIONS_PATH}: {exc}"]
        today = today or datetime.datetime.now(tz=datetime.UTC).date()
        try:
            pinned = foreign_refs(root, config)
        except ImageError as exc:
            return [*problems, str(exc)]
        problems += exception_problems(data, today, pinned, delivery_pins(root))
    return problems


def delivery_refs(root: Path) -> list[str]:
    """Every image reference the deliveries name, once."""
    return sorted(delivery_pins(root).refs)


def delivery_pins(root: Path) -> Deliveries:
    """The images each delivery compose file names, by repository-relative path."""
    pins = {}
    for compose in delivery_files(root):
        services = (yaml.safe_load(compose.read_text(encoding="utf-8")) or {}).get("services") or {}
        refs = frozenset(ref for _, ref in map(_image_of, services.values()) if ref)
        pins[compose.relative_to(root).as_posix()] = refs
    return Deliveries(pins, editions_absent=not (root / "editions").exists())


def foreign_refs(root: Path, config: Config) -> list[str]:
    """The pinned images not built here; an empty list is an error, never an empty scan."""
    own = {image.name for image in config.images}
    refs = [ref for ref in delivery_refs(root) if split_ref(ref)[0] not in own]
    if not refs:
        raise ImageError("the deliveries name no image besides the ones built here")
    return refs


# --- countersignature at the release, upstream digests ----------------------


def _third_party_entries(data: object) -> list[object]:
    if not isinstance(data, dict):
        return [data] if data is not None else []
    entries = data.get("vulnerabilities") or []
    return entries if isinstance(entries, list) else [entries]


def pending_exceptions(data: object) -> list[str]:
    """``id package image`` of every entry not countersigned; the version tag refuses them.

    An entry the file cannot name as signed (no table, a missing or malformed
    countersignature) counts as pending: the release fails closed.
    """
    pending = []
    for entry in _third_party_entries(data):
        if not isinstance(entry, dict):
            pending.append(f"{entry!r:.80} (not a table)")
            continue
        signature = entry.get("countersignature")
        signed = isinstance(signature, str) and signature != "pending"
        if signed and _COUNTERSIGNATURE.fullmatch(str(signature)):
            continue
        fields = (entry.get(key, "?") for key in ("id", "package", "image"))
        pending.append(" ".join(str(field)[:300] for field in fields))
    return pending


_INDEX_TYPES = (
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
    "application/vnd.oci.image.manifest.v1+json",
    "application/vnd.docker.distribution.manifest.v2+json",
)
_DOCKER_HUB = ("docker.io", "index.docker.io", "registry-1.docker.io")
_CHALLENGE_PART = re.compile(r'([a-z]+)="([^"]*)"')
_MAX_INDEX = 4 * 1024 * 1024
HTTP_OK = 200
HTTP_UNAUTHORIZED = 401

Fetch = Callable[[str, str, dict[str, str]], tuple[int, dict[str, str], bytes]]


def registry_location(name: str) -> tuple[str, str]:
    """(registry host, repository) of an image name; the default registry is Docker Hub."""
    first, _, rest = name.partition("/")
    if rest and ("." in first or ":" in first or first == "localhost"):
        host, repository = first, rest
    else:
        host, repository = "docker.io", name
    if host in _DOCKER_HUB:
        host = "registry-1.docker.io"
        if "/" not in repository:
            repository = f"library/{repository}"
    if not _NAME.match(repository):
        raise ImageError(f"{name!r} names no repository")
    return host, repository


def http_fetch(method: str, url: str, headers: dict[str, str]) -> tuple[int, dict[str, str], bytes]:
    """One HTTPS request without stored credentials; header names in lowercase."""
    if not url.startswith("https://"):
        raise ImageError(f"refusing a request that is not HTTPS: {url.split('?', 1)[0]}")
    request = urllib.request.Request(url, method=method, headers=headers)  # noqa: S310
    try:
        with urllib.request.urlopen(request, timeout=30) as response:  # noqa: S310
            body = response.read(_MAX_INDEX + 1)
            return response.status, {k.lower(): v for k, v in response.headers.items()}, body
    except urllib.error.HTTPError as exc:
        return exc.code, {k.lower(): v for k, v in exc.headers.items()}, b""
    except (urllib.error.URLError, TimeoutError) as exc:
        raise ImageError(f"{url.split('?', 1)[0]}: {exc}") from exc


def _anonymous_token(challenge: str, repository: str, fetch: Fetch) -> str:
    """A pull token for ``repository`` from the realm the registry names, without credentials."""
    scheme, _, params = challenge.strip().partition(" ")
    if scheme.lower() != "bearer":
        raise ImageError("the registry asks for no bearer token")
    fields = dict(_CHALLENGE_PART.findall(params))
    realm = fields.get("realm")
    if not realm:
        raise ImageError("the challenge of the registry names no realm")
    if not realm.startswith("https://") or any(c in realm for c in "?#@ "):
        raise ImageError("the token realm of the registry is not a plain https URL")
    query = {"scope": f"repository:{repository}:pull"}
    if fields.get("service"):
        query["service"] = fields["service"]
    url = f"{realm}?{urllib.parse.urlencode(sorted(query.items()))}"
    status, _, body = fetch("GET", url, {"Accept": "application/json"})
    if status != HTTP_OK:
        raise ImageError(f"the token realm answered {status}")
    try:
        answer = json.loads(body)
    except ValueError as exc:
        raise ImageError("the token realm answered no JSON") from exc
    token = answer.get("token") or answer.get("access_token") if isinstance(answer, dict) else None
    if not isinstance(token, str) or not token or len(token) > 16384:  # noqa: PLR2004
        raise ImageError("the token realm answered no token")
    return token


def resolve_digest(ref: str, fetch: Fetch) -> str:
    """The digest the tag of ``ref`` names in its registry now (the index, never a pull)."""
    name, tag, _ = split_ref(ref)
    if not tag or not _TAG.match(tag):
        raise ImageError(f"{ref!r} names no tag to resolve")
    host, repository = registry_location(name)
    url = f"https://{host}/v2/{repository}/manifests/{tag}"
    headers = {"Accept": ", ".join(_INDEX_TYPES)}
    status, answer, body = fetch("GET", url, headers)
    if status == HTTP_UNAUTHORIZED:
        token = _anonymous_token(answer.get("www-authenticate", ""), repository, fetch)
        status, answer, body = fetch("GET", url, headers | {"Authorization": f"Bearer {token}"})
    if status != HTTP_OK:
        raise ImageError(f"{name}:{tag}: the registry answered {status}")
    if len(body) > _MAX_INDEX:
        raise ImageError(f"{name}:{tag}: the index is larger than {_MAX_INDEX} bytes")
    digest = "sha256:" + hashlib.sha256(body).hexdigest()
    stated = answer.get("docker-content-digest")
    if stated is not None and stated != digest:
        raise ImageError(f"{name}:{tag}: the registry states a digest its index does not have")
    return digest


def upstream_check(data: object, fetch: Fetch) -> tuple[list[str], list[str]]:
    """Every image with an exception entry against its tag: (unchanged, moved) lines."""
    images = sorted(
        {
            entry["image"]
            for entry in _third_party_entries(data)
            if isinstance(entry, dict) and isinstance(entry.get("image"), str)
        }
    )
    unchanged, moved = [], []
    for image in images:
        name, tag, pinned = split_ref(image)
        if not tag or not pinned:
            raise ImageError(f"{image!r} is not pinned with tag and digest")
        current = resolve_digest(image, fetch)
        if current == pinned:
            unchanged.append(f"{name}:{tag} {pinned}")
        else:
            moved.append(f"{name}:{tag} pinned {pinned} now {current}")
    return unchanged, moved


def _load_exceptions(path: Path) -> object:
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise ImageError(f"{path}: {exc}") from exc


# --- version, build and pin --------------------------------------------------


def release_version(root: Path) -> str:
    """The version of the release: the add-on manifest, equal to the services package."""
    version, _ = _manifest(root / "deploy" / "papaia-addon" / "papaia-app.yaml")
    package = tomllib.loads(
        (root / "packages/flow-services/pyproject.toml").read_text(encoding="utf-8")
    )
    if not version or not _SEMVER.match(version) or package["project"]["version"] != version:
        raise ImageError("the manifest and papaia-flow-services must name one version X.Y.Z")
    return version


def checked_prefix(prefix: object) -> str:
    """``host[:port][/path]`` in lowercase and nothing else, or an error."""
    if not isinstance(prefix, str) or not _PREFIX.fullmatch(prefix) or len(prefix) > 200:  # noqa: PLR2004
        raise ImageError(f"registry prefix {prefix!r} is not host[:port][/path] in lowercase")
    return prefix


def sign_ref(root: Path, config: Config, image: OwnImage, prefix: object) -> str:
    """``prefix/name@digest`` of the pinned image: the one reference that is signed."""
    return f"{checked_prefix(prefix)}/{image.short}@{pinned_digest(root, config, image)}"


def build_command(
    root: Path,
    config: Config,
    image: OwnImage,
    *,
    version: str,
    metadata: Path,
    dest: Path | None = None,
    push: str | None = None,
) -> list[str]:
    """The buildx call; every setting that shapes the bytes is named."""
    if not _SEMVER.match(version):
        raise ImageError(f"version {version!r} is not X.Y.Z")
    output = ["rewrite-timestamp=true", "oci-mediatypes=true", "compression=gzip"]
    if push is not None:
        prefix = checked_prefix(push)
        output = ["type=image", f"name={prefix}/{image.short}:{version}", "push=true", *output]
    elif dest is not None:
        output = ["type=oci", f"dest={dest}", *output]
    else:
        raise ImageError("either an archive or a registry prefix is needed")
    return [
        "docker", "buildx", "build",
        "--file", str(root / image.dockerfile),
        "--target", image.target,
        "--platform", ",".join(config.platforms),
        "--provenance=false", "--sbom=false",
        "--build-arg", f"VERSION={version}",
        "--build-arg", "SOURCE_DATE_EPOCH=0",
        "--metadata-file", str(metadata),
        "--output", ",".join(output),
        str(root),
    ]  # fmt: skip


def read_digest(metadata: Path) -> str:
    """The digest of the built index from the build record of buildx."""
    try:
        digest = json.loads(metadata.read_text(encoding="utf-8")).get("containerimage.digest")
    except (OSError, ValueError, AttributeError) as exc:
        raise ImageError(f"{metadata}: no build record ({exc})") from exc
    if not isinstance(digest, str) or not _DIGEST.match(digest):
        raise ImageError(f"{metadata}: the build recorded no sha256 digest")
    return digest


def built_ref(root: Path, image: OwnImage, out: Path) -> str:
    """``name:version@digest`` of the last ``build`` into ``out``."""
    digest = read_digest(out / f"{image.short}.build.json")
    return f"{image.name}:{release_version(root)}@{digest}"


def unpack(archive: Path, out: Path, short: str) -> dict[str, Path]:
    """One OCI layout per platform from the archive of a build, for the scanner.

    The blobs are unpacked once (``<short>.oci``); ``<short>.<arch>`` holds an
    index that names the image of that platform only.
    """
    layout = out / f"{short}.oci"
    shutil.rmtree(layout, ignore_errors=True)
    allowed = re.compile(r"(blobs(/sha256(/[0-9a-f]{64})?)?|index\.json|oci-layout)/?")
    with tarfile.open(archive) as tar:
        for member in tar.getmembers():
            if not (member.isdir() or member.isfile()) or not allowed.fullmatch(member.name):
                raise ImageError(f"{archive}: unexpected entry {member.name!r}")
        tar.extractall(layout, filter="data")

    def blob(digest: str) -> Any:
        if not _DIGEST.match(digest):
            raise ImageError(f"{archive}: {digest!r} is not a sha256 digest")
        return json.loads((layout / "blobs" / "sha256" / digest[7:]).read_text(encoding="utf-8"))

    result = {}
    try:
        top = json.loads((layout / "index.json").read_text(encoding="utf-8"))["manifests"][0]
        for image in blob(top["digest"])["manifests"]:
            platform = image.get("platform") or {}
            arch = str(platform.get("architecture"))
            if platform.get("os") != "linux" or not re.fullmatch(r"[a-z0-9]+", arch):
                continue
            target = out / f"{short}.{arch}"
            shutil.rmtree(target, ignore_errors=True)
            target.mkdir(parents=True)
            (target / "blobs").symlink_to(Path("..") / layout.name / "blobs")
            shutil.copy(layout / "oci-layout", target / "oci-layout")
            index = {"schemaVersion": 2, "manifests": [image]}
            (target / "index.json").write_text(json.dumps(index), encoding="utf-8")
            result[arch] = target
    except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError) as exc:
        raise ImageError(f"{archive}: not the archive of a multi-platform build ({exc})") from exc
    return result


def build(
    root: Path, config: Config, image: OwnImage, *, out: Path, push: str | None, no_cache: bool
) -> str:
    version = release_version(root)
    out.mkdir(parents=True, exist_ok=True)
    metadata = out / f"{image.short}.build.json"
    dest = None if push is not None else out / f"{image.short}.oci.tar"
    command = build_command(
        root, config, image, version=version, metadata=metadata, dest=dest, push=push
    )
    if no_cache:
        command.insert(3, "--no-cache")
    done = subprocess.run(command, check=False, env={**os.environ, "SOURCE_DATE_EPOCH": "0"})
    if done.returncode != 0:
        raise ImageError(f"{image.name}: build failed (exit {done.returncode})")
    if dest is not None:
        unpack(dest, out, image.short)
    return read_digest(metadata)


def repin_hint(built: str, short: str) -> str:
    """How to bring the pin up to date with the tree; part of every pin mismatch."""
    return (
        "re-pin after the last code change: `make image-build image-pin` with the BuildKit"
        " named in .github/workflows/images.yml, or pin the digest of this build:"
        f" `uv run python scripts/release_images.py pin --digest {built} --image {short}`;"
        " then commit the compose files and .env.example (docs/operations/images.md)"
    )


def verify_pin(root: Path, config: Config, image: OwnImage, built: str) -> None:
    """The built digest is the one the deliveries pin, or an error naming how to re-pin."""
    pinned = pinned_digest(root, config, image)
    if built != pinned:
        raise ImageError(
            f"{image.name}: built {built}, the deliveries pin {pinned};"
            f" {repin_hint(built, image.short)}"
        )


def publish(
    root: Path, config: Config, image: OwnImage, *, out: Path, push: str, no_cache: bool
) -> str:
    """Push the image, and only the pinned one.

    The archive build runs first and must give the digest the deliveries pin;
    until then no command names a registry. The registry build then reuses
    that build and is compared again.
    """
    checked_prefix(push)
    pinned = pinned_digest(root, config, image)
    built = build(root, config, image, out=out, push=None, no_cache=no_cache)
    if built != pinned:
        raise ImageError(
            f"{image.name}: built {built}, the deliveries pin {pinned}; nothing was pushed;"
            f" {repin_hint(built, image.short)}"
        )
    pushed = build(root, config, image, out=out, push=push, no_cache=False)
    if pushed != pinned:
        raise ImageError(
            f"{image.name}: the registry build gave {pushed}, the deliveries pin {pinned};"
            f" the tag {release_version(root)} in {push} names an image that must not be"
            " signed: remove it from the registry"
        )
    return pushed


def _pin_pattern(image: OwnImage) -> re.Pattern[str]:
    return re.compile(
        rf"(?<![A-Za-z0-9._/]){re.escape(image.name)}:[A-Za-z0-9_.-]+(?:@sha256:[0-9a-f]+)?"
    )


def _pin_targets(root: Path) -> list[Path]:
    composes = delivery_files(root)
    examples = [
        c.parent / ".env.example" for c in composes if (c.parent / ".env.example").is_file()
    ]
    return [*composes, *examples]


def pinned_digest(root: Path, config: Config, image: OwnImage) -> str:
    """The one digest the deliveries pin for ``image``."""
    digests = {split_ref(ref)[2] for ref in delivery_refs(root) if split_ref(ref)[0] == image.name}
    if len(digests) != 1 or None in digests:
        raise ImageError(f"{image.name}: the deliveries pin {len(digests)} digests, expected one")
    return str(digests.pop())


def pin(root: Path, config: Config, image: OwnImage, version: str, digest: str) -> list[Path]:
    """Write ``name:version@digest`` wherever a delivery names the image."""
    if not _DIGEST.match(digest) or not _SEMVER.match(version):
        raise ImageError("pin needs a version X.Y.Z and a sha256 digest")
    changed = []
    for path in _pin_targets(root):
        text = path.read_text(encoding="utf-8")
        new = _pin_pattern(image).sub(f"{image.name}:{version}@{digest}", text)
        if new != text:
            path.write_text(new, encoding="utf-8")
            changed.append(path)
    return changed


# --- command line ------------------------------------------------------------


def _one_image(config: Config, name: str | None) -> OwnImage:
    for image in config.images:
        if name in (None, image.name, image.short):
            return image
    raise ImageError(f"no image named {name!r} in {CONFIG_PATH}")


def _run(args: argparse.Namespace, root: Path) -> int:  # noqa: PLR0911, PLR0912
    if args.command == "check":
        problems = check(root)
        for problem in problems:
            print(problem, file=sys.stderr)
        print(f"check-images: {len(delivery_refs(root))} pinned images, {len(problems)} findings")
        return 1 if problems else 0
    if args.command == "refs":
        refs = foreign_refs(root, load_config(root)) if args.foreign else delivery_refs(root)
        print("\n".join(refs))
        return 0
    if args.command == "packages":
        for package in load_config(root).packages:
            print(f"{package.name}={package.version}")
        return 0
    if args.command == "names":
        print("\n".join(image.short for image in load_config(root).images))
        return 0
    if args.command == "version":
        print(release_version(root))
        return 0
    if args.command == "signed":
        data = _load_exceptions(Path(args.file) if args.file else root / EXCEPTIONS_PATH)
        pending = pending_exceptions(data)
        for line in pending:
            print(f"release-images: exception pending countersignature: {line}", file=sys.stderr)
        if pending:
            print(f"release-images: {len(pending)} pending; no release tag", file=sys.stderr)
            return 1
        print(f"signed: {len(_third_party_entries(data))} entries, all countersigned")
        return 0
    if args.command == "upstream":
        data = _load_exceptions(Path(args.file) if args.file else root / EXCEPTIONS_PATH)
        unchanged, moved = upstream_check(data, http_fetch)
        for line in unchanged:
            print(f"upstream: unchanged {line}")
        for line in moved:
            print(f"release-images: tag moved: {line}; re-pin", file=sys.stderr)
        return 1 if moved else 0
    if args.command == "tag":
        if args.tag != f"v{release_version(root)}":
            raise ImageError(f"tag {args.tag!r} is not v{release_version(root)}")
        return 0
    config = load_config(root)
    image = _one_image(config, args.image)
    if args.command == "pinned":
        print(pinned_digest(root, config, image))
        return 0
    if args.command == "built":
        print(built_ref(root, image, Path(args.out)))
        return 0
    if args.command == "sign-ref":
        prefix = args.prefix if args.prefix is not None else os.environ.get(PREFIX_VARIABLE, "")
        print(sign_ref(root, config, image, prefix))
        return 0
    if args.command == "pin":
        for path in pin(root, config, image, release_version(root), args.digest):
            print(f"pinned {path.relative_to(root)}")
        return 0
    if args.push is not None:
        digest = publish(
            root, config, image, out=Path(args.out), push=args.push, no_cache=args.no_cache
        )
        print(f"pushed {args.push}/{image.short}:{release_version(root)}@{digest}")
        return 0
    digest = build(root, config, image, out=Path(args.out), push=None, no_cache=args.no_cache)
    print(f"{image.name}:{release_version(root)}@{digest}")
    if args.verify_pin:
        verify_pin(root, config, image, digest)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("check", "version", "packages", "names"):
        sub.add_parser(name)
    sub.add_parser("refs").add_argument(
        "--foreign", action="store_true", help="only the images not built here; never empty"
    )
    for name, text in (
        ("signed", "refuse an exception entry without countersignature (the version tag)"),
        ("upstream", "fail when the tag of an excepted image points to another digest"),
    ):
        sub.add_parser(name, help=text).add_argument(
            "--file", default=None, help=f"exception file; default {EXCEPTIONS_PATH}"
        )
    sub.add_parser("tag").add_argument("tag")
    sub.add_parser("pinned").add_argument("--image")
    p_built = sub.add_parser("built")
    p_built.add_argument("--image")
    p_built.add_argument("--out", default=str(REPO_ROOT / "dist" / "images"))
    p_sign = sub.add_parser("sign-ref")
    p_sign.add_argument("--image")
    p_sign.add_argument(
        "--prefix",
        default=None,
        help=f"registry prefix host[:port][/path]; default: the environment ({PREFIX_VARIABLE})",
    )
    p_pin = sub.add_parser("pin")
    p_pin.add_argument("--image")
    p_pin.add_argument("--digest", required=True)
    p_build = sub.add_parser("build")
    p_build.add_argument("--image")
    p_build.add_argument("--out", default=str(REPO_ROOT / "dist" / "images"))
    p_build.add_argument(
        "--push",
        default=None,
        help="registry prefix host[:port][/path]; pushes only the pinned digest",
    )
    p_build.add_argument("--no-cache", action="store_true")
    p_build.add_argument("--verify-pin", action="store_true")
    try:
        return _run(parser.parse_args(argv), REPO_ROOT)
    except ImageError as exc:
        print(f"release-images: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
