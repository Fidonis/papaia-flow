"""Vendor the client of the connection registry (papaia-connect) as a wheel.

The registry ships its client inside the registry package, whose server
dependencies Flow does not need. This script takes the client modules of one
commit of the registry unchanged (``client``, ``sealing``, ``model``, the
package marker and ``py.typed``) and writes a reproducible wheel
``papaia-connect-client`` under ``vendor/papaia-connect/<version>/``,
with the SHA-256 of every source file and of the wheel in
``vendor/papaia-connect/connect.lock``. Flow carries no code of its
own for the sealed hand-over (PLT-53-A2); a new client is a new run of this
script, a new lock entry and ``uv lock``.

Usage:
    python scripts/vendor_connect_client.py <registry checkout> <commit>
    python scripts/vendor_connect_client.py --check
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import io
import subprocess
import sys
import tomllib
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VENDOR = ROOT / "vendor" / "papaia-connect"
LOCK = VENDOR / "connect.lock"
NAME = "papaia_connect_client"
VERSION = "0.1.0"
MODULES = ("__init__.py", "client.py", "model.py", "py.typed", "sealing.py")
REQUIRES = ("cryptography>=45", "httpx>=0.28", "papaia-kit>=0.1.0")
# Fixed time of every member, so the same sources give the same wheel.
STAMP = (2026, 1, 1, 0, 0, 0)


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _record_hash(data: bytes) -> str:
    return "sha256=" + base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()


def _source(checkout: Path, commit: str, path: str) -> bytes:
    return subprocess.run(  # noqa: S603 - fixed git call on a path the operator names
        ["git", "-C", str(checkout), "show", f"{commit}:{path}"],  # noqa: S607
        check=True,
        capture_output=True,
    ).stdout


def build(sources: dict[str, bytes], license_text: bytes) -> bytes:
    """The wheel of ``sources`` (module name to content), reproducible."""
    info = f"{NAME}-{VERSION}.dist-info"
    metadata = "\n".join(
        [
            "Metadata-Version: 2.4",
            "Name: papaia-connect-client",
            f"Version: {VERSION}",
            "Summary: Client of the papaia connection registry, taken unchanged from it",
            "License-Expression: MIT",
            "License-File: LICENSE",
            "Requires-Python: >=3.12",
            *(f"Requires-Dist: {r}" for r in REQUIRES),
            "",
        ]
    ).encode()
    wheel = b"Wheel-Version: 1.0\nGenerator: vendor_connect_client\nRoot-Is-Purelib: true\n"
    wheel += b"Tag: py3-none-any\n"
    members = {f"papaia_connect/{m}": sources[m] for m in MODULES}
    members[f"{info}/METADATA"] = metadata
    members[f"{info}/WHEEL"] = wheel
    members[f"{info}/licenses/LICENSE"] = license_text
    record = "".join(f"{p},{_record_hash(d)},{len(d)}\n" for p, d in members.items())
    members[f"{info}/RECORD"] = (record + f"{info}/RECORD,,\n").encode()
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for path, data in members.items():
            entry = zipfile.ZipInfo(path, STAMP)
            entry.external_attr = 0o644 << 16
            entry.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(entry, data)
    return out.getvalue()


def wheel_path() -> Path:
    return VENDOR / VERSION / f"{NAME}-{VERSION}-py3-none-any.whl"


def on_release_branch(checkout: Path, commit: str) -> bool:
    """Whether a release branch of the registry (``releases/*``, local or
    remote) holds ``commit``; a commit no branch holds can be collected and
    the wheel could no longer be built from the lock."""
    found = subprocess.run(  # noqa: S603 - fixed git call on a path the operator names
        [  # noqa: S607
            "git",
            "-C",
            str(checkout),
            "for-each-ref",
            "--format=%(refname)",
            f"--contains={commit}",
            "refs/heads/releases/",
            "refs/remotes/origin/releases/",
        ],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return bool(found.strip())


def vendor(checkout: Path, commit: str) -> None:
    if not on_release_branch(checkout, commit):
        raise SystemExit(f"{commit} is on no release branch of the registry")
    sources = {m: _source(checkout, commit, f"src/papaia_connect/{m}") for m in MODULES}
    data = build(sources, _source(checkout, commit, "LICENSE"))
    path = wheel_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    lines = [
        "# Client of the connection registry (papaia-connect), taken unchanged",
        "# from the commit below (on a release branch of the registry); written by",
        "# scripts/vendor_connect_client.py.",
        "",
        f'version = "{VERSION}"',
        f'commit = "{commit}"',
        "",
        "[[files]]",
        f'name = "{path.name}"',
        f'path = "{path.relative_to(ROOT)}"',
        f'sha256 = "{_digest(data)}"',
    ]
    for m in MODULES:
        lines += ["", "[[sources]]", f'path = "src/papaia_connect/{m}"']
        lines.append(f'sha256 = "{_digest(sources[m])}"')
    LOCK.write_text("\n".join(lines) + "\n", "utf-8")


def check() -> list[str]:
    """Problems of the vendored wheel against the lock; empty when it holds."""
    lock = tomllib.loads(LOCK.read_text("utf-8"))
    problems = []
    for entry in lock["files"]:
        data = (ROOT / entry["path"]).read_bytes()
        if _digest(data) != entry["sha256"]:
            problems.append(f"{entry['path']}: SHA-256 differs from the lock")
            continue
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            for source in lock["sources"]:
                member = "papaia_connect/" + source["path"].rsplit("/", 1)[1]
                if _digest(z.read(member)) != source["sha256"]:
                    problems.append(f"{member}: differs from the registry source in the lock")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("checkout", nargs="?", type=Path)
    parser.add_argument("commit", nargs="?")
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args(argv)
    if args.check:
        problems = check()
        for p in problems:
            print(p, file=sys.stderr)
        return 1 if problems else 0
    if args.checkout is None or not args.commit:
        parser.error("name the registry checkout and the commit")
    vendor(args.checkout, args.commit)
    return 0


if __name__ == "__main__":
    sys.exit(main())
