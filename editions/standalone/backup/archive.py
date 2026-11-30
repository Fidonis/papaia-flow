"""Backup archive of a standalone installation: pack, verify, unpack.

Run by ``flowctl backup``, ``restore`` and ``upgrade`` inside a container of
the Flow image without a network; the host needs no tool for it.

One archive holds the database dump, the settings, the secrets and the
volumes with keys, certificate authority and files (``tar`` with gzip). With
recipients it is encrypted in the age format, version 1, to X25519 keys
(https://age-encryption.org/v1), so the age tool opens it as well. Next to
the archive lies its SHA-256 in the form of ``sha256sum``.

Nothing is written on restore before the whole archive was read once:
checksum, every entry, the key material. Exit status: 0 done, 1 failed,
2 wrong call, 10 checksum, 11 key material missing, 12 identity missing or
not fitting, 13 archive not readable, 14 other version, 15 target not empty.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import io
import json
import os
import re
import shutil
import sys
import tarfile
import time
import zlib
from collections.abc import Iterator
from pathlib import Path, PurePosixPath
from typing import IO, Any, BinaryIO, Protocol

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305

FORMAT = "papaia-flow-backup/1"
EX_USAGE, EX_CHECKSUM, EX_KEY_MATERIAL, EX_IDENTITY = 2, 10, 11, 12
EX_MALFORMED, EX_VERSION, EX_TARGET = 13, 14, 15

VOLUMES = ("flow-pki", "flow-files", "flow-siem", "flow-block", "flow-egress", "flow-federation")
# Settings first; the others are in the archive when the installation has
# them: adjustments of the machine, the CA file of an external issuer, the
# certificate and key of the operator for the edge.
CONFIG = (
    "config/install.env",
    "config/compose.override.yml",
    "config/trust/issuer-ca.pem",
    "config/tls/tls.crt",
    "config/tls/tls.key",
)
SECRETS = "secrets/secrets.env"
DUMP = "db/dump.sql"
# What an installation cannot be opened without: entry or directory of the archive.
KEY_MATERIAL = {
    "keyring": "volumes/flow-pki/keys/",
    "certificate authority": "volumes/flow-pki/ca/",
    "key of the secret store": "volumes/flow-pki/control/secret-keys/",
    "secrets": SECRETS,
}
# The role and the database the PostgreSQL of the delivery is created with.
OWNER_ROLE, DATABASE = "flow_owner", "flow"

AGE_INTRO = b"age-encryption.org/v1\n"
AGE_X25519 = b"age-encryption.org/v1/X25519"
AGE_CHUNK, AGE_TAG, AGE_COLUMNS, AGE_LINE = 64 * 1024, 16, 64, 4096
KEY_BYTES = 32
BECH32 = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"
BECH32_CHECK = 6
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,200}")


class RefusedError(Exception):
    """The archive or the target is not accepted; ``code`` is the exit status."""

    def __init__(self, code: int, reason: str) -> None:
        super().__init__(reason)
        self.code = code


class Sink(Protocol):
    def write(self, data: bytes, /) -> int: ...


# --- age format, X25519 recipients ---------------------------------------------


def bech32_decode(text: str, prefix: str) -> bytes:
    """The bytes of a Bech32 text with the given prefix; ValueError when it is not one."""
    lowered = text.lower()
    if text not in (lowered, text.upper()) or not lowered.startswith(prefix + "1"):
        raise ValueError("prefix")
    values = [BECH32.index(char) for char in lowered[len(prefix) + 1 :]]
    check = 1
    for value in [*(ord(c) >> 5 for c in prefix), 0, *(ord(c) & 31 for c in prefix), *values]:
        top = check >> 25
        check = (check & 0x1FFFFFF) << 5 ^ value
        for index, generator in enumerate(
            (0x3B6A57B2, 0x26508E6D, 0x1EA119FA, 0x3D4233DD, 0x2A1462B3)
        ):
            if (top >> index) & 1:
                check ^= generator
    if len(values) < BECH32_CHECK or check != 1:
        raise ValueError("checksum")
    out, acc, bits = bytearray(), 0, 0
    for value in values[:-BECH32_CHECK]:
        acc, bits = (acc << 5) | value, bits + 5
        if bits >= 8:  # noqa: PLR2004 - bits of a byte
            bits -= 8
            out.append((acc >> bits) & 0xFF)
    if bits >= 5 or acc & ((1 << bits) - 1):  # noqa: PLR2004 - bits of a character
        raise ValueError("padding")
    return bytes(out)


def _b64(data: bytes) -> bytes:
    return base64.b64encode(data).rstrip(b"=")


def _unb64(text: bytes) -> bytes:
    if b"=" in text:
        raise ValueError("padding")
    return base64.b64decode(text + b"=" * (-len(text) % 4), validate=True)


def _hkdf(key: bytes, salt: bytes, info: bytes) -> bytes:
    """HKDF with SHA-256 for 32 bytes (RFC 5869, one block)."""
    extracted = hmac.new(salt or bytes(32), key, hashlib.sha256).digest()
    return hmac.new(extracted, info + b"\x01", hashlib.sha256).digest()


def _chunk_nonce(counter: int, last: bool) -> bytes:
    return counter.to_bytes(11, "big") + (b"\x01" if last else b"\x00")


class AgeWriter:
    """Encrypts what is written to the recipients and passes it on."""

    def __init__(self, sink: Sink, recipients: list[bytes]) -> None:
        file_key = os.urandom(16)
        header = AGE_INTRO
        for recipient in recipients:
            ephemeral = X25519PrivateKey.generate()
            share = ephemeral.public_key().public_bytes_raw()
            shared = ephemeral.exchange(X25519PublicKey.from_public_bytes(recipient))
            wrap = ChaCha20Poly1305(_hkdf(shared, share + recipient, AGE_X25519))
            body = wrap.encrypt(bytes(12), file_key, None)
            header += b"-> X25519 " + _b64(share) + b"\n" + _b64(body) + b"\n"
        header += b"---"
        mac = hmac.new(_hkdf(file_key, b"", b"header"), header, hashlib.sha256).digest()
        nonce = os.urandom(16)
        sink.write(header + b" " + _b64(mac) + b"\n" + nonce)
        self._aead = ChaCha20Poly1305(_hkdf(file_key, nonce, b"payload"))
        self._sink, self._buffer, self._counter = sink, bytearray(), 0

    def _emit(self, chunk: bytes, last: bool) -> None:
        self._sink.write(self._aead.encrypt(_chunk_nonce(self._counter, last), chunk, None))
        self._counter += 1

    def write(self, data: bytes, /) -> int:
        self._buffer += data
        while len(self._buffer) > AGE_CHUNK:
            self._emit(bytes(self._buffer[:AGE_CHUNK]), False)
            del self._buffer[:AGE_CHUNK]
        return len(data)

    def close(self) -> None:
        self._emit(bytes(self._buffer), True)


class AgeReader:
    """Reads an encrypted archive with one of the identities."""

    def __init__(self, source: BinaryIO, identities: list[bytes]) -> None:
        try:
            header, stanzas, mac = self._header(source)
            file_key = self._file_key(stanzas, identities)
            expected = hmac.new(_hkdf(file_key, b"", b"header"), header, hashlib.sha256).digest()
            if not hmac.compare_digest(expected, _unb64(mac)):
                raise ValueError("header")
        except ValueError:
            raise RefusedError(
                EX_MALFORMED, "the header of the encrypted archive is damaged"
            ) from None
        self._aead = ChaCha20Poly1305(_hkdf(file_key, source.read(16), b"payload"))
        self._source, self._counter, self._plain, self._done = source, 0, b"", False
        self._ahead = source.read(AGE_CHUNK + AGE_TAG)

    @staticmethod
    def _header(source: BinaryIO) -> tuple[bytes, list[tuple[list[bytes], bytes]], bytes]:
        header = source.readline(AGE_LINE)
        if header != AGE_INTRO:
            raise ValueError("intro")
        stanzas: list[tuple[list[bytes], bytes]] = []
        while True:
            line = source.readline(AGE_LINE)
            if line.startswith(b"--- "):
                return header + b"---", stanzas, line[4:].rstrip(b"\n")
            if not line.startswith(b"-> "):
                raise ValueError("stanza")
            header += line
            body = b""
            while True:
                part = source.readline(AGE_LINE)
                header += part
                body += part.rstrip(b"\n")
                if len(part.rstrip(b"\n")) < AGE_COLUMNS:
                    break
            stanzas.append((line[3:].split(), body))

    @staticmethod
    def _file_key(stanzas: list[tuple[list[bytes], bytes]], identities: list[bytes]) -> bytes:
        for identity in identities:
            private = X25519PrivateKey.from_private_bytes(identity)
            public = private.public_key().public_bytes_raw()
            for words, body in stanzas:
                if len(words) != 2 or words[0] != b"X25519":  # noqa: PLR2004 - type and share
                    continue
                try:
                    share = _unb64(words[1])
                    shared = private.exchange(X25519PublicKey.from_public_bytes(share))
                    wrap = ChaCha20Poly1305(_hkdf(shared, share + public, AGE_X25519))
                    return wrap.decrypt(bytes(12), _unb64(body), None)
                except (ValueError, InvalidTag):
                    continue
        raise RefusedError(EX_IDENTITY, "no identity given opens the encrypted archive")

    def read(self, size: int = -1) -> bytes:
        while not self._done and (size < 0 or len(self._plain) < size):
            current, self._ahead = self._ahead, self._source.read(AGE_CHUNK + AGE_TAG)
            last = not self._ahead
            try:
                self._plain += self._aead.decrypt(_chunk_nonce(self._counter, last), current, None)
            except InvalidTag:
                raise RefusedError(EX_MALFORMED, "the encrypted archive is damaged") from None
            self._counter, self._done = self._counter + 1, last
        if size < 0:
            size = len(self._plain)
        out, self._plain = self._plain[:size], self._plain[size:]
        return out


def _recipient(text: str) -> bytes:
    try:
        key = bech32_decode(text, "age")
    except ValueError:
        key = b""
    if len(key) != KEY_BYTES or text != text.lower():
        print("archive: a recipient is not a public key of the form age1...", file=sys.stderr)
        raise SystemExit(EX_USAGE)
    return key


def _identities(path: Path) -> list[bytes]:
    found = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if line.strip().upper().startswith("AGE-SECRET-KEY-1"):
            try:
                key = bech32_decode(line.strip(), "age-secret-key-")
            except ValueError:
                continue
            if len(key) == KEY_BYTES:
                found.append(key)
    if not found:
        raise RefusedError(EX_IDENTITY, "the identity file holds no key (AGE-SECRET-KEY-1...)")
    return found


# --- reading -------------------------------------------------------------------


def _digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as data:
        while block := data.read(1 << 20):
            digest.update(block)
    return digest.hexdigest()


def _check_sum(archive: Path) -> None:
    side = archive.with_name(archive.name + ".sha256")
    try:
        expected = side.read_text(encoding="ascii").split()[0].lower()
    except (OSError, ValueError, IndexError):
        raise RefusedError(EX_CHECKSUM, f"the checksum file {side.name} is missing") from None
    if not hmac.compare_digest(expected, _digest(archive)):
        raise RefusedError(EX_CHECKSUM, "the checksum of the archive does not fit")


def _known(name: str, directory: bool) -> bool:
    parts = PurePosixPath(name).parts
    if parts[:1] == ("volumes",):
        return len(parts) > 1 and parts[1] in VOLUMES
    return not directory and name in ("manifest.json", DUMP, SECRETS, *CONFIG)


def _entries(archive: Path, identity: Path | None) -> Iterator[tuple[tarfile.TarInfo, IO[bytes]]]:
    """Every entry with its data, each name and kind checked; directories with no data."""
    with archive.open("rb") as raw:
        source: Any = raw
        if raw.peek(len(AGE_INTRO))[: len(AGE_INTRO)] == AGE_INTRO:
            if identity is None:
                raise RefusedError(
                    EX_IDENTITY, "the archive is encrypted and no identity was given"
                )
            source = AgeReader(raw, _identities(identity))
        try:
            with tarfile.open(fileobj=source, mode="r|gz") as tar:
                for member in tar:
                    path = PurePosixPath(member.name)
                    data = tar.extractfile(member) if member.isreg() else None
                    if (
                        member.name != path.as_posix()
                        or path.is_absolute()
                        or ".." in path.parts
                        or not (member.isdir() or data is not None)
                        or not _known(member.name, member.isdir())
                    ):
                        raise RefusedError(EX_MALFORMED, f"unexpected entry {member.name!r}")
                    yield member, data if data is not None else io.BytesIO()
        except (tarfile.TarError, EOFError, zlib.error, OSError) as error:
            raise RefusedError(EX_MALFORMED, f"the archive is not readable ({error})") from None


def inspect(archive: Path, identity: Path | None, version: str | None = None) -> dict[str, Any]:
    """Reads the whole archive once and returns its manifest; raises RefusedError."""
    _check_sum(archive)
    manifest: Any = None
    seen: set[str] = set()
    for member, data in _entries(archive, identity):
        if member.name == "manifest.json":
            try:
                manifest = json.loads(data.read(1 << 16))
            except ValueError:
                manifest = None
        elif member.isreg():
            seen.add(member.name)
    if not isinstance(manifest, dict) or manifest.get("format") != FORMAT:
        raise RefusedError(
            EX_MALFORMED, "not a backup of papaia Flow in a format this version reads"
        )
    missing = [
        label
        for label, part in KEY_MATERIAL.items()
        if not any(name == part or name.startswith(part) for name in seen)
    ]
    if missing:
        raise RefusedError(EX_KEY_MATERIAL, "key material is missing: " + ", ".join(missing))
    for name in (DUMP, CONFIG[0]):
        if name not in seen:
            raise RefusedError(EX_MALFORMED, f"{name} is missing")
    if version is not None and manifest.get("version") != version:
        raise RefusedError(EX_VERSION, f"the archive is of version {manifest.get('version')}")
    manifest["override"] = CONFIG[1] in seen
    manifest["trust"] = CONFIG[2] in seen
    manifest["tls"] = CONFIG[3] in seen and CONFIG[4] in seen
    return manifest


# --- commands ------------------------------------------------------------------


class _Hashing:
    def __init__(self, sink: IO[bytes]) -> None:
        self._sink, self.digest = sink, hashlib.sha256()

    def write(self, data: bytes, /) -> int:
        self.digest.update(data)
        return self._sink.write(data)


def _entry(info: tarfile.TarInfo) -> tarfile.TarInfo:
    if not (info.isreg() or info.isdir()):
        raise RefusedError(
            EX_MALFORMED, f"{info.name}: only files and directories can be backed up"
        )
    info.uname = info.gname = ""
    return info


def pack(args: argparse.Namespace) -> None:
    recipients = [_recipient(text) for text in args.recipient]
    names = {PurePosixPath(name).name: name for name in CONFIG}
    if not all(Path(path).name in names for path in args.config):
        raise SystemExit(EX_USAGE)
    configs = {names[Path(path).name]: path for path in args.config}
    if not NAME.fullmatch(args.name) or CONFIG[0] not in configs:
        raise SystemExit(EX_USAGE)
    target = Path(args.out) / args.name
    part, side = target.with_name(args.name + ".part"), target.with_name(args.name + ".sha256")
    volumes = [name for name in VOLUMES if (Path(args.volumes) / name).is_dir()]
    manifest = {
        "format": FORMAT,
        "version": args.version,
        "installation": args.installation,
        "created": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "encrypted": bool(recipients),
        "volumes": volumes,
    }
    document = json.dumps(manifest, sort_keys=True).encode()
    about = tarfile.TarInfo("manifest.json")
    about.size, about.mtime, about.mode = len(document), int(time.time()), 0o600
    try:
        with open(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as raw:
            hashing = _Hashing(raw)
            age = AgeWriter(hashing, recipients) if recipients else None
            with tarfile.open(
                fileobj=age or hashing, mode="w|gz", format=tarfile.PAX_FORMAT
            ) as tar:  # type: ignore[call-overload]
                tar.addfile(about, io.BytesIO(document))
                tar.add(args.db, DUMP, filter=_entry)
                for name, path in sorted(configs.items()):
                    tar.add(path, name, filter=_entry)
                tar.add(args.secrets, SECRETS, filter=_entry)
                for name in volumes:
                    tar.add(Path(args.volumes) / name, f"volumes/{name}", filter=_entry)
            if age is not None:
                age.close()
        side.write_text(f"{hashing.digest.hexdigest()}  {args.name}\n", encoding="ascii")
        if args.owner:
            uid, gid = (int(number) for number in args.owner.split(":"))
            os.chown(part, uid, gid)
            os.chown(side, uid, gid)
        os.replace(part, target)
    except BaseException:
        part.unlink(missing_ok=True)
        side.unlink(missing_ok=True)
        raise
    print(hashing.digest.hexdigest())


def verify(args: argparse.Namespace) -> None:
    manifest = inspect(Path(args.archive), args.identity, args.version)
    print(f"version={manifest.get('version')}")
    print(f"created={manifest.get('created')}")
    print(f"encrypted={'yes' if manifest.get('encrypted') else 'no'}")
    for part in ("override", "trust", "tls"):
        print(f"{part}={'yes' if manifest[part] else 'no'}")


def show(args: argparse.Namespace) -> None:
    _check_sum(Path(args.archive))
    for member, data in _entries(Path(args.archive), args.identity):
        if member.name == args.member:
            shutil.copyfileobj(data, sys.stdout.buffer)
            sys.stdout.buffer.flush()
            return
    raise RefusedError(EX_MALFORMED, f"{args.member} is missing")


def database(args: argparse.Namespace) -> None:
    """The dump as a script for the fresh PostgreSQL of the delivery.

    That cluster holds the owner role and an empty database already: the
    database goes, and the one line that would create the role again is left
    out (the first, in the part with the roles; the attributes follow in the
    dump as a change of the role).
    """
    _check_sum(Path(args.archive))
    out = sys.stdout.buffer
    create = f"CREATE ROLE {OWNER_ROLE};\n".encode()
    for member, data in _entries(Path(args.archive), args.identity):
        if member.name != DUMP:
            continue
        out.write(f"DROP DATABASE IF EXISTS {DATABASE} WITH (FORCE);\n".encode())
        skipped = False
        for line in data:
            if not skipped and line == create:
                skipped = True
                continue
            out.write(line)
        out.flush()
        return
    raise RefusedError(EX_MALFORMED, f"{DUMP} is missing")


def unpack(args: argparse.Namespace) -> None:
    archive, root = Path(args.archive), Path(args.volumes)
    inspect(archive, args.identity, args.version)  # the whole archive before the first write
    for name in VOLUMES:
        if (root / name).is_dir() and any((root / name).iterdir()):
            raise RefusedError(EX_TARGET, f"the volume {name} is not empty")
    directories: list[tuple[Path, tarfile.TarInfo]] = []
    for member, data in _entries(archive, args.identity):
        parts = PurePosixPath(member.name).parts
        if parts[0] != "volumes":
            continue
        target = root.joinpath(*parts[1:])
        if member.isdir():
            target.mkdir(parents=True, exist_ok=True)
            directories.append((target, member))
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        with open(os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as out:
            shutil.copyfileobj(data, out)
        _own(target, member)
    # Directories last and from the inside out: a directory may forbid writing.
    for target, member in reversed(directories):
        _own(target, member)


def _own(target: Path, member: tarfile.TarInfo) -> None:
    os.chown(target, member.uid, member.gid)
    os.chmod(target, member.mode & 0o1777)
    os.utime(target, (member.mtime, member.mtime))


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="archive.py", description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)

    packing = commands.add_parser("pack")
    for flag in (
        "--out",
        "--name",
        "--version",
        "--installation",
        "--db",
        "--secrets",
        "--volumes",
    ):
        packing.add_argument(flag, required=True)
    packing.add_argument("--config", action="append", required=True)
    packing.add_argument("--recipient", action="append", default=[])
    packing.add_argument("--owner", default="", type=_owner)
    packing.set_defaults(run=pack)

    for name, run in (
        ("verify", verify),
        ("show", show),
        ("database", database),
        ("unpack", unpack),
    ):
        command = commands.add_parser(name)
        command.add_argument("archive")
        command.add_argument("--identity", type=Path, default=None)
        command.set_defaults(run=run, version=None)
        if name == "show":
            command.add_argument("member", choices=(SECRETS, *CONFIG))
        if name in ("verify", "unpack"):
            command.add_argument("--version")
        if name == "unpack":
            command.add_argument("--volumes", required=True)
    return parser


def _owner(text: str) -> str:
    if text and not re.fullmatch(r"[0-9]{1,10}:[0-9]{1,10}", text):
        raise argparse.ArgumentTypeError("uid:gid")
    return text


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        args.run(args)
    except RefusedError as refused:
        print(f"archive: {refused}", file=sys.stderr)
        return refused.code
    except OSError as error:
        print(f"archive: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
