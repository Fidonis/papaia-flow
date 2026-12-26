"""The contents of a built image: secrets, shipped code, Debian packages (PLT-65-A4, PLT-63-A1).

The release build leaves one OCI layout per platform (``make image-build``,
``dist/images/papaia-flow.<arch>``). Two checks read it, without a container
runtime and without unpacking anything outside the given output directory:

``secrets LAYOUT``
    searches what ``docker history`` shows (the history of the image), the
    settings of the image (environment, labels, command) and every file of
    every layer - also a file a later layer deletes, which stays in the image
    - for secrets: private keys, tokens of known shapes, credential files and,
    in history and settings, assignments of a secret to a variable. A finding
    names the place and the rule, never the value; any finding fails.

``extract LAYOUT --out DIR``
    lays the Flow code as the image ships it (``papaia_flow*`` packages under
    the site-packages of ``/opt/flow``, after every layer) out under the paths
    of the repository (``packages/<dist>/src/<package>``), so that the kit's
    static suite runs over it with the exception list of the repository
    (``make image-static``). A Flow package the repository does not have is
    refused; code of others is not Flow's and is left out, as in the source run.

``packages LAYOUT NAME=VERSION...``
    reads the Debian package database of the image (``var/lib/dpkg/status``
    after every layer) and holds each named package to at least the given
    version, compared as dpkg compares versions. A package below its floor
    or not installed is a finding; any finding fails. The floors are the
    ``[[package]]`` entries of ``deploy/images/images.toml``
    (``release_images.py packages``, ``make image-packages``).

Standard library only. Usage::

    uv run python scripts/image_contents.py secrets dist/images/papaia-flow.amd64
    uv run python scripts/image_contents.py extract dist/images/papaia-flow.amd64 --out DIR
    uv run python scripts/image_contents.py packages dist/images/papaia-flow.amd64 \\
        libzstd1=1.5.7+dfsg-1+deb13u1
"""

from __future__ import annotations

import argparse
import hashlib
import json
import posixpath
import re
import shutil
import sys
import tarfile
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
MARKER = ".image-contents"
SCAN_BYTES = 8 * 1024 * 1024
_DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
_LAYER_TYPES = (
    "application/vnd.oci.image.layer.v1.tar",
    "application/vnd.oci.image.layer.v1.tar+gzip",
    "application/vnd.docker.image.rootfs.diff.tar.gzip",
)
DPKG_STATUS = "var/lib/dpkg/status"
_PACKAGE_NAME = re.compile(r"^[a-z0-9][a-z0-9+.-]{1,62}$")
# [epoch:]upstream[-revision] as dpkg reads it; the upstream part starts with a digit.
_DEB_VERSION = re.compile(
    r"^(?:(?P<epoch>[0-9]{1,9}):)?(?P<upstream>[0-9][A-Za-z0-9.+~:-]*?)(?:-(?P<revision>[A-Za-z0-9.+~]+))?$"
)
_DEB_VERSION_LENGTH = 100
_SITE = re.compile(
    r"^opt/flow/lib/python3\.[0-9]+/site-packages/(?P<rest>papaia_flow[a-z0-9_]*/.+)$"
)

# Secrets of known shapes in any file or text. The variable part of a token
# that is one repeated character ("xxxx", "0000") is a placeholder of a
# document or test vector, never a key.
CONTENT_RULES: tuple[tuple[str, re.Pattern[bytes], int], ...] = (
    (
        "private-key",
        re.compile(rb"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----\r?\n[A-Za-z0-9+/=\r\n]{40,}"),
        0,
    ),
    ("aws-access-key", re.compile(rb"\b(?:AKIA|ASIA)([0-9A-Z]{16})\b"), 1),
    (
        "github-token",
        re.compile(rb"\b(?:gh[pousr]_([A-Za-z0-9]{36,})|github_pat_([A-Za-z0-9_]{50,}))"),
        1,
    ),
    ("gitlab-token", re.compile(rb"\bglpat-([A-Za-z0-9_-]{20,})"), 1),
    ("slack-token", re.compile(rb"\bxox[abeprs]-([A-Za-z0-9-]{10,})"), 1),
    ("model-api-key", re.compile(rb"\bsk-(?:ant|proj)-([A-Za-z0-9_-]{20,})"), 1),
    ("age-secret-key", re.compile(rb"AGE-SECRET-KEY-1([0-9A-Z]{58})"), 1),
    ("google-api-key", re.compile(rb"\bAIza([0-9A-Za-z_-]{35})\b"), 1),
)
# Private keys the official PostgreSQL image publishes itself, so they are no
# secret of anyone (ADR 0220): the self-test keys compiled into GnuTLS and the
# example key of Debian's ssl-cert, which a later layer of the Flow image
# deletes. Each is one exact file, by path and SHA-256: a changed file, or the
# same key anywhere else, is a finding again.
PUBLIC_KEYS = frozenset(
    {
        (
            "usr/lib/x86_64-linux-gnu/libgnutls.so.30.40.3",
            "4b14edde42e7cbeefd8a6d88d035e096f2e6412a535388bb1d073a1c196e2822",
        ),
        (
            "usr/lib/aarch64-linux-gnu/libgnutls.so.30.40.3",
            "560c04722d04d0331b0eeda8a249491139ba46bf0e294897ebceb04993380596",
        ),
        (
            "etc/ssl/private/ssl-cert-snakeoil.key",
            "60518ee4861a13120bb95a3a3b3e627befc4eb6b72fe58bfd45128a01903ccdb",
        ),
        (
            "etc/ssl/private/ssl-cert-snakeoil.key",
            "e6db97b7b5fcd00cef1cc81ff0a0c3266f54356e53ef959efc330a200c90c63e",
        ),
    }
)
# Files that hold credentials by their name.
_CREDENTIAL_FILES = re.compile(r"^(\.git-credentials|\.netrc|\.pgpass|id_rsa|id_ecdsa|id_ed25519)$")
_ENV_FILE = re.compile(r"^\.env(\..+)?$")
# NAME=value in the history and the settings: a variable that names a secret
# with a value that is no placeholder, reference or path.
_ASSIGNMENT = re.compile(
    r"\b[A-Z0-9_]*(?:PASSWORD|PASSWD|SECRET|TOKEN|API_KEY|PRIVATE_KEY|ACCESS_KEY)\s*=\s*(?P<value>[^\s;&|]*)"
)
_PLACEHOLDER = re.compile(r"^(|CHANGE_ME.*|GENERATE_.*|\$.*|/.*|<.*>|\"\"|'')$")


class ImageError(Exception):
    """The layout is no image this check can read, or an output cannot be written."""


@dataclass(frozen=True)
class Finding:
    where: str
    rule: str

    def __str__(self) -> str:
        return f"{self.where}: {self.rule}"


# --- the layout ---------------------------------------------------------------


def _blob_path(layout: Path, digest: object) -> Path:
    if not isinstance(digest, str) or not _DIGEST.match(digest):
        raise ImageError(f"{layout}: {digest!r} is not a sha256 digest")
    return layout / "blobs" / "sha256" / digest[7:]


def _json_blob(layout: Path, digest: object) -> Any:
    try:
        return json.loads(_blob_path(layout, digest).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ImageError(f"{layout}: blob {digest} unreadable ({exc})") from exc


def image_parts(layout: Path) -> tuple[dict[str, Any], list[Path]]:
    """The configuration and the layer blobs of the one image of ``layout``."""
    try:
        index = json.loads((layout / "index.json").read_text(encoding="utf-8"))
        (entry,) = index["manifests"]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ImageError(f"{layout}: no layout of one image ({exc})") from exc
    manifest = _json_blob(layout, entry.get("digest"))
    if "manifests" in manifest:
        raise ImageError(f"{layout}: an index of several images; name the layout of one platform")
    config = _json_blob(layout, (manifest.get("config") or {}).get("digest"))
    layers = []
    for layer in manifest.get("layers") or []:
        if layer.get("mediaType") not in _LAYER_TYPES:
            raise ImageError(f"{layout}: layer type {layer.get('mediaType')!r} is not read")
        layers.append(_blob_path(layout, layer.get("digest")))
    if not isinstance(config, dict):
        raise ImageError(f"{layout}: the configuration is no object")
    return config, layers


def _member_path(name: str) -> str:
    """The path of a layer entry inside the image; refuses one that leaves it."""
    text = name.removeprefix("./")
    parts = text.split("/")
    if text.startswith("/") or ".." in parts or not text:
        raise ImageError(f"layer entry {name!r} leaves the image")
    return posixpath.normpath(text)


def _entries(layer: Path) -> Iterator[tuple[str, tarfile.TarFile, tarfile.TarInfo]]:
    try:
        with tarfile.open(layer, mode="r:*") as tar:
            for member in tar:
                yield _member_path(member.name), tar, member
    except tarfile.TarError as exc:
        raise ImageError(f"{layer.name}: no readable layer ({exc})") from exc


def _read(tar: tarfile.TarFile, member: tarfile.TarInfo) -> bytes:
    handle = tar.extractfile(member)
    return b"" if handle is None else handle.read(SCAN_BYTES)


# --- secrets ------------------------------------------------------------------


def _token_found(rule: re.Pattern[bytes], group: int, data: bytes) -> bool:
    for match in rule.finditer(data):
        body = next((g for g in match.groups() if g), b"") if group else match.group(0)
        if len(set(body)) > 1:
            return True
    return False


def content_rules(data: bytes) -> list[str]:
    return [name for name, rule, group in CONTENT_RULES if _token_found(rule, group, data)]


def _assigned(text: str) -> bool:
    return any(not _PLACEHOLDER.match(m["value"]) for m in _ASSIGNMENT.finditer(text))


def _text_findings(where: str, text: str) -> list[Finding]:
    found = [Finding(where, rule) for rule in content_rules(text.encode("utf-8", "replace"))]
    if _assigned(text):
        found.append(Finding(where, "secret-assignment"))
    return found


def _file_findings(where: str, path: str, data: bytes) -> list[Finding]:
    base = posixpath.basename(path)
    found = []
    if _ENV_FILE.match(base) and base != ".env.example":
        found.append(Finding(where, "env-file"))
    elif _CREDENTIAL_FILES.match(base):
        found.append(Finding(where, "credential-file"))
    rules = content_rules(data)
    if "private-key" in rules and (path, hashlib.sha256(data).hexdigest()) in PUBLIC_KEYS:
        rules.remove("private-key")
    return found + [Finding(where, rule) for rule in rules]


def secret_findings(layout: Path) -> list[Finding]:
    """Every secret in history, settings and layers of the image of ``layout``."""
    config, layers = image_parts(layout)
    found: list[Finding] = []
    for number, step in enumerate(config.get("history") or [], start=1):
        text = " ".join(str(step.get(k) or "") for k in ("created_by", "comment"))
        found += _text_findings(f"history {number}", text)
    settings = config.get("config") or {}
    for key in ("Env", "Cmd", "Entrypoint"):
        for value in settings.get(key) or []:
            found += _text_findings(f"settings: {key}", str(value))
    for name, value in (settings.get("Labels") or {}).items():
        found += _text_findings(f"settings: label {name}", f"{name}={value}")
    for number, layer in enumerate(layers, start=1):
        for path, tar, member in _entries(layer):
            if member.isfile():
                found += _file_findings(f"layer {number}: {path}", path, _read(tar, member))
    return list(dict.fromkeys(found))


# --- the shipped Flow code ----------------------------------------------------


def repository_packages(root: Path) -> dict[str, str]:
    """Package name -> its source directory in the repository (``packages/*/src``)."""
    out = {}
    for init in sorted(root.glob("packages/*/src/*/__init__.py")):
        out[init.parent.name] = init.parent.relative_to(root).as_posix()
    return out


def _apply_whiteout(files: dict[str, bytes], path: str) -> None:
    directory, base = posixpath.split(path)
    if base == ".wh..wh..opq":
        prefix = directory + "/"
        for name in [n for n in files if n.startswith(prefix)]:
            del files[name]
        return
    gone = posixpath.join(directory, base[len(".wh.") :])
    for name in [n for n in files if n == gone or n.startswith(gone + "/")]:
        del files[name]


def shipped_code(layout: Path) -> dict[str, bytes]:
    """``package/relative/path`` -> content of every file of a Flow package
    under the site-packages of /opt/flow, after every layer of the image."""
    _, layers = image_parts(layout)
    files: dict[str, bytes] = {}
    for layer in layers:
        added: dict[str, bytes] = {}
        for path, tar, member in _entries(layer):
            if posixpath.basename(path).startswith(".wh."):
                # Applies to the layers below; a whiteout of a directory above
                # the packages removes them as well.
                _apply_whiteout(files, path)
            elif member.isfile() and _SITE.match(path):
                added[path] = _read(tar, member)
        files.update(added)
    out = {}
    for path, data in files.items():
        match = _SITE.match(path)
        if match is not None:
            out[match["rest"]] = data
    return out


def extract(layout: Path, out: Path, root: Path = ROOT) -> list[str]:
    """Write the shipped Flow code under ``out`` at the paths of the repository;
    the directories of the packages written (``packages/<dist>/src``)."""
    known = repository_packages(root)
    files = shipped_code(layout)
    if out.exists():
        if (out / MARKER).is_file():
            shutil.rmtree(out)
        elif any(out.iterdir()):
            raise ImageError(f"{out} is not an output of this check and not empty")
    written: set[str] = set()
    for rel, data in sorted(files.items()):
        package, _, inner = rel.partition("/")
        if package.endswith(".dist-info") or not inner:
            continue
        if package not in known:
            raise ImageError(f"the image ships {package}, which the repository does not have")
        target = out / known[package] / inner
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        written.add(str(Path(known[package]).parent))
    out.mkdir(parents=True, exist_ok=True)
    (out / MARKER).write_text(f"{layout}\n", encoding="utf-8")
    return sorted(written)


# --- Debian packages ------------------------------------------------------------


@dataclass(frozen=True)
class Floor:
    package: str
    version: str


def _split_version(version: str) -> tuple[int, str, str]:
    match = _DEB_VERSION.match(version) if len(version) <= _DEB_VERSION_LENGTH else None
    if (
        match is None
        or (match["revision"] is None and "-" in match["upstream"])
        or (match["epoch"] is None and ":" in match["upstream"])
    ):
        raise ImageError(f"{version!r} is no Debian version")
    return int(match["epoch"] or 0), match["upstream"], match["revision"] or ""


def _order(char: str) -> int:
    """The weight dpkg gives one character outside a number."""
    if char == "~":
        return -1
    if char.isalpha():
        return ord(char)
    return ord(char) + 256


def _compare_part(left: str, right: str) -> int:
    """dpkg's comparison of an upstream version or a revision."""
    i = j = 0
    while i < len(left) or j < len(right):
        while (i < len(left) and not left[i].isdigit()) or (
            j < len(right) and not right[j].isdigit()
        ):
            a = _order(left[i]) if i < len(left) and not left[i].isdigit() else 0
            b = _order(right[j]) if j < len(right) and not right[j].isdigit() else 0
            if a != b:
                return -1 if a < b else 1
            i += i < len(left) and not left[i].isdigit()
            j += j < len(right) and not right[j].isdigit()
        start_i, start_j = i, j
        while i < len(left) and left[i].isdigit():
            i += 1
        while j < len(right) and right[j].isdigit():
            j += 1
        a, b = int(left[start_i:i] or 0), int(right[start_j:j] or 0)
        if a != b:
            return -1 if a < b else 1
    return 0


def compare_versions(left: str, right: str) -> int:
    """Negative, zero or positive as ``left`` is older than, equal to or newer
    than ``right``; both are Debian versions (``[epoch:]upstream[-revision]``)."""
    epoch_l, upstream_l, revision_l = _split_version(left)
    epoch_r, upstream_r, revision_r = _split_version(right)
    if epoch_l != epoch_r:
        return -1 if epoch_l < epoch_r else 1
    return _compare_part(upstream_l, upstream_r) or _compare_part(revision_l, revision_r)


def parse_floors(texts: list[str]) -> list[Floor]:
    """``NAME=VERSION`` each; a malformed name or version is refused."""
    floors = []
    for text in texts:
        name, sep, version = text.partition("=")
        if not sep or not _PACKAGE_NAME.match(name):
            raise ImageError(f"{text!r}: a floor is NAME=VERSION with a Debian package name")
        _split_version(version)
        floors.append(Floor(name, version))
    return floors


def installed_packages(layout: Path) -> dict[str, str]:
    """Package name -> version of every installed package of the image."""
    _, layers = image_parts(layout)
    files: dict[str, bytes] = {}
    for layer in layers:
        added: dict[str, bytes] = {}
        for path, tar, member in _entries(layer):
            if posixpath.basename(path).startswith(".wh."):
                _apply_whiteout(files, path)
            elif member.isfile() and path == DPKG_STATUS:
                handle = tar.extractfile(member)
                added[path] = b"" if handle is None else handle.read()
        files.update(added)
    if DPKG_STATUS not in files:
        raise ImageError(f"{layout}: no dpkg database ({DPKG_STATUS})")
    out: dict[str, str] = {}
    for paragraph in files[DPKG_STATUS].decode("utf-8", "replace").split("\n\n"):
        fields = dict(
            line.split(":", 1) for line in paragraph.splitlines() if ":" in line and line[:1] != " "
        )
        fields = {k.strip(): v.strip() for k, v in fields.items()}
        if fields.get("Status", "").split()[-1:] == ["installed"] and "Package" in fields:
            out[fields["Package"]] = fields.get("Version", "")
    return out


def package_findings(layout: Path, floors: list[Floor]) -> list[Finding]:
    """Every package of ``floors`` that is missing or older than its floor."""
    installed = installed_packages(layout)
    found = []
    for floor in floors:
        version = installed.get(floor.package)
        if version is None:
            found.append(Finding(floor.package, "not installed"))
        elif compare_versions(version, floor.version) < 0:
            found.append(Finding(floor.package, f"{version} is older than {floor.version}"))
    return found


# --- command line -------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    sub = parser.add_subparsers(dest="command", required=True)
    scan = sub.add_parser("secrets", help="secrets in history, settings and layers")
    scan.add_argument("layout", type=Path)
    lay = sub.add_parser("extract", help="the shipped Flow code under the paths of the repository")
    lay.add_argument("layout", type=Path)
    lay.add_argument("--out", type=Path, required=True)
    deb = sub.add_parser("packages", help="Debian packages at least at the given versions")
    deb.add_argument("layout", type=Path)
    deb.add_argument("floors", nargs="+", metavar="NAME=VERSION")
    ns = parser.parse_args(argv)
    try:
        if ns.command == "packages":
            floors = parse_floors(ns.floors)
            installed = installed_packages(ns.layout)
            for floor in floors:
                version = installed.get(floor.package, "-")
                print(f"{floor.package} {version} (at least {floor.version})")
            found = package_findings(ns.layout, floors)
            for finding in found:
                print(finding)
            print(f"image-packages: {ns.layout}: {len(found)} findings")
            return 1 if found else 0
        if ns.command == "secrets":
            found = secret_findings(ns.layout)
            for finding in found:
                print(finding)
            print(f"image-secrets: {ns.layout}: {len(found)} findings")
            return 1 if found else 0
        for directory in extract(ns.layout, ns.out):
            print(ns.out / directory)
        return 0
    except ImageError as exc:
        print(f"image-contents: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
