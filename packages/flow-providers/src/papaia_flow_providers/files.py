"""Shipped provider ``files``: a directory trigger and one action (FA-36).

Trigger ``new_file`` (delivery mode ``pull``): Flow polls; the provider lists
files of the configured directory whose status has not changed for
``settle_s`` seconds, ordered by (status change time, path), after the
position marker. The status change time (``st_ctime``) is set by the file
system on every write, rename and time change and cannot be set by a user, so
a file copied with an old modification time is still seen (WP8). The event
``id`` is the file identity ``<path>@<mtime_ns>:<size>:<inode>`` (AR-64 rank
1 plus the inode), so a changed or replaced file is a new event, a repeated
poll from the same marker gives the same ids, and a pure metadata change
(permissions, times set to the same values) gives the same id again, which
Flow drops as a duplicate (GW-26). The marker is the last (ctime_ns, path)
delivered. The provider keeps no state: after a hard kill the next poll
continues at Flow's marker.

With ``subfolders`` the trigger also sees files in folders below the
directory (at most :data:`DEPTH_MAX` levels, symbolic links not followed).
A walk through subfolders visits at most :data:`SCAN_MAX` entries; a larger tree fails the
poll (``invalid_input``) instead of skipping files for good. A subfolder the
provider may not read is passed over with a warning; an unreadable
directory itself fails the poll. ``pattern`` and ``exclude`` match the file
name without regard to case, so ``*.pdf`` also finds ``SCAN.PDF`` as scanners
and Windows name it; an ``exclude`` entry ending in ``/`` matches a subfolder instead (its
name, or its path below the directory when the entry holds a ``/`` before
the end), and the walk does not enter it. Hidden files and folders
(``.name``) and the lock files of office programs (``~$name``,
``.~lock.name#``) are never delivered: they appear while a document is open
and are no document of their own.

Action ``write_file`` (``idempotent``): writes a text or base64 file below the
configured root, or an artifact of the run (``artifact``, ADR 0096), at most
:data:`WRITE_MAX_BYTES`. A call without any of the three is refused (``invalid_input``, reason
``content_missing``) instead of writing an empty file; an empty file takes
``text: ""``. The file is written to a temporary name and renamed; the
answer is recorded under the idempotency key before the call returns, so a
repeated call, also after a restart, has the same answer and no second
effect. Paths are confined to the root (no absolute paths, no ``..``, no
symbolic links leading out).

Action ``move_file`` (``idempotent``): renames a file below the root to a new
path below the root (same file system, atomic ``rename``). The answer is
recorded under the idempotency key. A repeat without a key record (crash
after the rename) finds the source gone and the target present and answers
with the target. A target with different content is a ``conflict`` unless
``overwrite`` is set; a target with the same content completes the move.

Action ``read_file`` (``safe``): hands a regular file below the root to Flow
as an artifact of the call's execution (ADR 0096), so a reader such as
``docs/pdf_text@1`` takes it by ``artifact``. The media type follows the
file ending. With ``as_text`` a small UTF-8 file comes inline as ``text``
too. Paths are confined to the root as above.
"""

from __future__ import annotations

import base64
import binascii
import fnmatch
import hashlib
import json
import logging
import mimetypes
import os
import time
from collections.abc import Iterator
from pathlib import Path, PurePosixPath
from typing import Any, Protocol
from urllib.parse import quote, urlsplit

import httpx
import uvicorn
from starlette.applications import Starlette

from papaia_flow_contract import limits
from papaia_flow_providers.form_texts import with_texts
from papaia_flow_sdk import ActionFailure, provider_app
from papaia_flow_sdk.artifacts import Fetcher, Uploader, fetch_input
from papaia_flow_sdk.serving import KEEP_ALIVE_SECONDS

log = logging.getLogger(__name__)

EVENT_TYPE = "papaia.flow.files.created.v1"
KEYS_DIR = ".flow-keys"
DEFAULT_SETTLE_S = 2.0
WRITE_MAX_BYTES = 10 * 1024 * 1024
DEPTH_MAX = 10
SCAN_MAX = 50_000
EXCLUDE_MAX = 20
# Lock files of office programs: Microsoft Office and LibreOffice.
_LOCK_PATTERNS = ("~$*", ".~lock.*#")
# Inline text of read_file stays well inside an answer envelope (GW-01).
TEXT_MAX_BYTES = 32 * 1024
WEB_ADDRESS_MAX = 500

MANIFEST: dict[str, Any] = {
    "apiVersion": "provider.flow.papaia/v1alpha",
    "kind": "Provider",
    "metadata": {
        "name": "files",
        "vendor": "fidonis",
        "version": "0.1.0",
        "license": "MIT",
        "contract": "v1alpha",
    },
    "spec": {
        "endpoint": {"base_path": "/v1", "auth": ["mtls"]},
        "connection": {
            "schema": {
                "type": "object",
                "required": ["root"],
                "properties": {
                    "root": {"type": "string"},
                    # Where a person opens the files of ``root`` in a browser,
                    # for example the folder in the file share. With it every
                    # action answers a ``link`` to the file itself; Flow never
                    # calls this address.
                    "web_address": {
                        "type": "string",
                        "maxLength": WEB_ADDRESS_MAX,
                        "pattern": "^https://[^\\s?#@]+$",
                        "title": {
                            "de": "Web-Adresse des Ordners",
                            "en": "Web address of the folder",
                        },
                        "description": {
                            "de": (
                                "Adresse, unter der Personen diesen Ordner im Browser öffnen, "
                                "zum Beispiel in der Dateiablage. Eine Freigabe verlinkt dann "
                                "direkt auf die Datei."
                            ),
                            "en": (
                                "Address at which persons open this folder in a browser, for "
                                "example in the file share. An approval then links to the "
                                "file itself."
                            ),
                        },
                    },
                },
            }
        },
        "triggers": [
            {
                "name": "new_file",
                "version": 1,
                "title": {"en": "New or changed file", "de": "Neue oder geänderte Datei"},
                "delivery": "pull",
                "guarantee": "at_least_once",
                "replay": "source",
                "ordering": "none",
                "instances": "multiple",
                "config_schema": {
                    "type": "object",
                    "properties": {
                        "directory": {"type": "string"},
                        "pattern": {"type": "string"},
                        "settle_s": {"type": "number", "minimum": 0},
                        "subfolders": {"type": "boolean"},
                        "exclude": {
                            "type": "array",
                            "maxItems": EXCLUDE_MAX,
                            "items": {"type": "string", "minLength": 1, "maxLength": 200},
                        },
                    },
                },
                "events": [
                    {
                        "type": EVENT_TYPE,
                        "data_schema": {
                            "type": "object",
                            "required": ["path", "size", "mtime_ns"],
                            "properties": {
                                "path": {"type": "string"},
                                "size": {"type": "integer"},
                                "mtime_ns": {"type": "integer"},
                            },
                        },
                    }
                ],
                "trust": "untrusted",
                "data_class_hint": "internal",
            }
        ],
        "actions": [
            {
                "name": "write_file",
                "version": 1,
                "title": {"en": "Write file", "de": "Datei schreiben"},
                "effect": "write",
                "retry": "idempotent",
                "timeout": "30s",
                "input_schema": {
                    "type": "object",
                    "required": ["path"],
                    # One of them; ``text: ""`` writes an empty file.
                    "anyOf": [
                        {"required": ["text"]},
                        {"required": ["artifact"]},
                        {"required": ["content_base64"]},
                    ],
                    "properties": {
                        "path": {"type": "string"},
                        "text": {"type": "string"},
                        # An artifact of the run, such as a filled document (ADR 0096).
                        "artifact": {
                            "type": "object",
                            "required": ["ref"],
                            "properties": {"ref": {"type": "string"}},
                        },
                        "content_base64": {"type": "string"},
                        "overwrite": {"type": "boolean"},
                    },
                },
                "output_schema": {
                    "type": "object",
                    "properties": {
                        "path": {"type": "string"},
                        "link": {"type": "string"},
                        "size": {"type": "integer"},
                        "sha256": {"type": "string"},
                    },
                },
                "errors": ["invalid_input", "conflict", "forbidden", "retryable"],
            },
            {
                "name": "move_file",
                "version": 1,
                "title": {"en": "Move file", "de": "Datei verschieben"},
                "effect": "write",
                "retry": "idempotent",
                "timeout": "30s",
                "input_schema": {
                    "type": "object",
                    "required": ["from", "to"],
                    "properties": {
                        "from": {"type": "string"},
                        "to": {"type": "string"},
                        "overwrite": {"type": "boolean"},
                    },
                },
                "output_schema": {
                    "type": "object",
                    "properties": {
                        "from": {"type": "string"},
                        "path": {"type": "string"},
                        "link": {"type": "string"},
                        "size": {"type": "integer"},
                        "sha256": {"type": "string"},
                    },
                },
                "errors": ["invalid_input", "not_found", "conflict", "forbidden", "retryable"],
            },
            {
                "name": "read_file",
                "version": 1,
                "title": {"en": "Read a file from a folder", "de": "Datei aus Ordner lesen"},
                "effect": "read",
                "retry": "safe",
                "timeout": "60s",
                "input_schema": {
                    "type": "object",
                    "required": ["path"],
                    "properties": {
                        "path": {"type": "string"},
                        "as_text": {"type": "boolean"},
                    },
                },
                "output_schema": {
                    "type": "object",
                    "properties": {
                        "artifact": {
                            "type": "object",
                            "required": ["ref", "sha256", "size", "media_type"],
                            "properties": {
                                "ref": {"type": "string"},
                                "sha256": {"type": "string"},
                                "size": {"type": "integer"},
                                "media_type": {"type": "string"},
                            },
                        },
                        "path": {"type": "string"},
                        "link": {"type": "string"},
                        "size": {"type": "integer"},
                        "media_type": {"type": "string"},
                        "text": {"type": "string"},
                    },
                },
                "errors": ["invalid_input", "not_found", "forbidden", "permanent", "retryable"],
            },
        ],
    },
}
MANIFEST = with_texts(MANIFEST)


def _confine(root: Path, relative: str) -> Path:
    """Resolve ``relative`` below ``root``; refuse anything that leaves it."""
    if not relative or "\x00" in relative:
        raise ActionFailure("invalid_input", "empty path")
    pure = PurePosixPath(relative)
    if pure.is_absolute() or ".." in pure.parts or pure.parts[0] == KEYS_DIR:
        raise ActionFailure("forbidden", "path outside the root")
    root = root.resolve()
    target = (root / Path(*pure.parts)).resolve()
    if not target.is_relative_to(root) or target == root:
        raise ActionFailure("forbidden", "path outside the root")
    return target


def web_address(connection: Any) -> str | None:
    """The checked ``web_address`` of a connection, without a slash at its
    end; None when it has none. Refused (``invalid_input``): another scheme
    than https, credentials, a query, a fragment or white space, so that a
    link built from it leads where the setting says."""
    config = connection.get("config") if isinstance(connection, dict) else None
    value = config.get("web_address") if isinstance(config, dict) else None
    if value is None or value == "":
        return None
    if (
        not isinstance(value, str)
        or len(value) > WEB_ADDRESS_MAX
        or any(c.isspace() for c in value)
    ):
        raise ActionFailure("invalid_input", "web_address: an https address")
    try:
        parts = urlsplit(value)
        host = parts.hostname
    except ValueError as exc:
        raise ActionFailure("invalid_input", "web_address: an https address") from exc
    if (
        parts.scheme != "https"
        or not host
        or parts.username is not None
        or parts.password is not None
        or parts.query
        or parts.fragment
    ):
        raise ActionFailure("invalid_input", "web_address: an https address without credentials")
    return value.rstrip("/")


def linked(answer: dict[str, Any], call: dict[str, Any]) -> dict[str, Any]:
    """``answer`` with ``link``: the address of the file under the
    connection's ``web_address``, each part of the path encoded; without
    that setting the path itself, so a workflow can always name ``link``."""
    base = web_address(call.get("connection"))
    path = str(answer["path"])
    if base is None:
        return {**answer, "link": path}
    return {**answer, "link": base + "/" + "/".join(quote(p, safe="") for p in path.split("/"))}


def _mib(size: int) -> str:
    return f"{size / (1024 * 1024):.1f} MiB"


def _too_large(size: int) -> str:
    return (
        f"the file of {_mib(size)} is larger than the {_mib(limits.ARTIFACT_MAX_BYTES)}"
        " a step hands over (GW-04)"
    )


def _matches(name: str, pattern: str) -> bool:
    """A name pattern without regard to case: ``*.pdf`` takes ``A.PDF``."""
    return fnmatch.fnmatchcase(name.casefold(), pattern.casefold())


def _exclude(config: dict[str, Any]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """File name patterns and folder patterns (entries ending in ``/``)."""
    value = config.get("exclude", [])
    if (
        not isinstance(value, list)
        or len(value) > EXCLUDE_MAX
        or not all(isinstance(x, str) and 0 < len(x) <= 200 for x in value)  # noqa: PLR2004
    ):
        raise ActionFailure("invalid_input", f"exclude is a list of at most {EXCLUDE_MAX} patterns")
    folders = tuple(x.rstrip("/") for x in value if x.endswith("/"))
    names = tuple(x for x in value if not x.endswith("/"))
    if any("/" in x for x in names) or not all(folders) or any(x.startswith("/") for x in folders):
        raise ActionFailure(
            "invalid_input",
            "exclude: no '/' in a file name pattern; a folder ends in '/', not starts",
        )
    return (*_LOCK_PATTERNS, *names), folders


class _Walk:
    """Regular files below a directory to ``depth`` folders down; hidden
    entries and symbolic links are passed over, at most ``SCAN_MAX`` entries
    are visited."""

    def __init__(self, root: Path, depth: int, skip: tuple[str, ...] = ()) -> None:
        self.root = root
        self.depth = depth
        self.skip = skip
        self.visited = 0

    def _skipped(self, folder: os.DirEntry[str]) -> bool:
        rel = Path(folder.path).relative_to(self.root).as_posix()
        return any(_matches(rel if "/" in x else folder.name, x) for x in self.skip)

    def files(self) -> Iterator[os.DirEntry[str]]:
        yield from self._below(self.root, self.depth)

    def _below(self, folder: Path, depth: int) -> Iterator[os.DirEntry[str]]:
        try:
            entries = os.scandir(folder)
        except PermissionError:
            if folder == self.root:
                raise ActionFailure("forbidden", "the directory is not readable") from None
            # One locked subfolder does not stop the deliveries of the others.
            log.warning(
                "files: subfolder not readable, passed over: %s",
                folder.relative_to(self.root).as_posix(),
            )
            return
        with entries as it:
            for entry in it:
                self.visited += 1
                if self.depth and self.visited > SCAN_MAX:
                    raise ActionFailure(
                        "invalid_input",
                        f"folder too large for subfolders (more than {SCAN_MAX} entries);"
                        " narrow the directory or the pattern",
                    )
                if entry.name.startswith("."):
                    continue
                if entry.is_file(follow_symlinks=False):
                    yield entry
                elif depth > 0 and entry.is_dir(follow_symlinks=False) and not self._skipped(entry):
                    yield from self._below(Path(entry.path), depth - 1)


def _position(text: str | None) -> tuple[int, str] | None:
    if text is None:
        return None
    try:
        ctime_ns, path = json.loads(text)
        return int(ctime_ns), str(path)
    except (ValueError, TypeError) as exc:
        raise ValueError(f"invalid position {text!r}") from exc


class FilesProvider:
    """Trigger and action against one root directory."""

    def __init__(self, root: Path, *, clock: Any = time.time) -> None:
        self.root = root.resolve()
        self.clock = clock

    # -- trigger ----------------------------------------------------------------

    def poll(
        self,
        subscription: str,
        source: str,
        config: dict[str, Any],
        position: str | None,
        limit: int,
    ) -> dict[str, Any]:
        base = self.root / str(config.get("directory", "."))
        base = base.resolve()
        if not base.is_relative_to(self.root) or not base.is_dir():
            raise ActionFailure("invalid_input", "directory missing or outside the root")
        pattern = str(config.get("pattern", "*"))
        exclude, folders = _exclude(config)
        subfolders = config.get("subfolders", False)
        if not isinstance(subfolders, bool):
            raise ActionFailure("invalid_input", "subfolders is true or false")
        settle_ns = int(float(config.get("settle_s", DEFAULT_SETTLE_S)) * 1e9)
        horizon = int(self.clock() * 1e9) - settle_ns
        after = _position(position)
        found: list[tuple[int, str, os.stat_result]] = []
        for entry in _Walk(base, DEPTH_MAX if subfolders else 0, folders).files():
            if not _matches(entry.name, pattern) or any(_matches(entry.name, x) for x in exclude):
                continue
            st = entry.stat(follow_symlinks=False)
            rel = Path(entry.path).relative_to(self.root).as_posix()
            changed = max(st.st_ctime_ns, st.st_mtime_ns)
            if changed > horizon or (after is not None and (changed, rel) <= after):
                continue
            found.append((changed, rel, st))
        found.sort(key=lambda f: (f[0], f[1]))
        page = found[:limit]
        events = [
            {
                "specversion": "1.0",
                "id": f"{rel}@{st.st_mtime_ns}:{st.st_size}:{st.st_ino}",
                "source": source,
                "type": EVENT_TYPE,
                "subject": rel,
                "data": {"path": rel, "size": st.st_size, "mtime_ns": st.st_mtime_ns},
            }
            for _, rel, st in page
        ]
        marker = position
        if page:
            marker = json.dumps([page[-1][0], page[-1][1]])
        return {"events": events, "position": marker, "more": len(found) > limit}

    # -- action -------------------------------------------------------------------

    def write_file(self, data: Any, key: str) -> dict[str, Any]:
        if not isinstance(data, dict) or not isinstance(data.get("path"), str):
            raise ActionFailure("invalid_input", "path is required")
        record = self.root / KEYS_DIR / hashlib.sha256(key.encode("utf-8")).hexdigest()
        if record.exists():
            stored: dict[str, Any] = json.loads(record.read_text("utf-8"))
            return stored
        target = _confine(self.root, data["path"])
        if "text" in data and "content_base64" in data:
            raise ActionFailure("invalid_input", "give text or content_base64, not both")
        if "text" not in data and "content_base64" not in data:
            # A missing value is a mistake in the flow, not an empty file.
            raise ActionFailure(
                "invalid_input",
                "content_missing: give text, artifact or content_base64;"
                ' text "" writes an empty file',
            )
        try:
            if "content_base64" in data:
                content = base64.b64decode(str(data["content_base64"]), validate=True)
            else:
                content = str(data["text"]).encode("utf-8")
        except binascii.Error as exc:
            raise ActionFailure("invalid_input", "content_base64 is not base64") from exc
        if len(content) > WRITE_MAX_BYTES:
            raise ActionFailure(
                "invalid_input",
                f"content of {_mib(len(content))} is larger than the {_mib(WRITE_MAX_BYTES)}"
                " a file step writes",
            )
        digest = hashlib.sha256(content).digest()
        same = target.is_file() and hashlib.sha256(target.read_bytes()).digest() == digest
        if target.exists() and not same and not data.get("overwrite", False):
            raise ActionFailure("conflict", "file exists")
        if not same:
            # A crash after the rename but before the key record leaves the same
            # content in place; the repeated call then finds it and writes nothing.
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_name(f".{target.name}.{os.getpid()}.tmp")
            with open(tmp, "wb") as fh:
                fh.write(content)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, target)
        answer = {
            "path": target.relative_to(self.root).as_posix(),
            "size": len(content),
            "sha256": "sha256:" + hashlib.sha256(content).hexdigest(),
        }
        record.parent.mkdir(exist_ok=True)
        tmp_record = record.with_suffix(".tmp")
        tmp_record.write_text(json.dumps(answer), "utf-8")
        os.replace(tmp_record, record)
        return answer

    def move_file(self, data: Any, key: str) -> dict[str, Any]:
        if not (
            isinstance(data, dict)
            and isinstance(data.get("from"), str)
            and isinstance(data.get("to"), str)
        ):
            raise ActionFailure("invalid_input", "from and to are required")
        record = self.root / KEYS_DIR / hashlib.sha256(key.encode("utf-8")).hexdigest()
        if record.exists():
            stored: dict[str, Any] = json.loads(record.read_text("utf-8"))
            return stored
        source = _confine(self.root, data["from"])
        target = _confine(self.root, data["to"])
        if source.is_file():
            if target.exists():
                same = target.is_file() and _sha(target) == _sha(source)
                if not same and not data.get("overwrite", False):
                    raise ActionFailure("conflict", "target exists")
            target.parent.mkdir(parents=True, exist_ok=True)
            os.replace(source, target)
        elif not target.is_file():
            raise ActionFailure("not_found", "source does not exist")
        content = target.read_bytes()
        answer = {
            "from": source.relative_to(self.root.resolve()).as_posix(),
            "path": target.relative_to(self.root.resolve()).as_posix(),
            "size": len(content),
            "sha256": "sha256:" + hashlib.sha256(content).hexdigest(),
        }
        record.parent.mkdir(exist_ok=True)
        tmp_record = record.with_suffix(".tmp")
        tmp_record.write_text(json.dumps(answer), "utf-8")
        os.replace(tmp_record, record)
        return answer

    def read_file(self, data: Any) -> tuple[bytes, dict[str, Any]]:
        """The content and the answer without the artifact."""
        if not isinstance(data, dict) or not isinstance(data.get("path"), str):
            raise ActionFailure("invalid_input", "path is required")
        as_text = data.get("as_text", False)
        if not isinstance(as_text, bool):
            raise ActionFailure("invalid_input", "as_text is true or false")
        target = _confine(self.root, data["path"])
        if not target.is_file():
            raise ActionFailure("not_found", "no such file")
        if target.stat().st_size > limits.ARTIFACT_MAX_BYTES:
            raise ActionFailure("permanent", _too_large(target.stat().st_size))
        content = target.read_bytes()
        if len(content) > limits.ARTIFACT_MAX_BYTES:
            raise ActionFailure("permanent", _too_large(len(content)))
        media = mimetypes.guess_type(target.name, strict=True)[0] or "application/octet-stream"
        answer: dict[str, Any] = {
            "path": target.relative_to(self.root).as_posix(),
            "size": len(content),
            "media_type": media,
        }
        if as_text:
            if len(content) > TEXT_MAX_BYTES:
                raise ActionFailure(
                    "invalid_input", f"as_text takes a file of at most {TEXT_MAX_BYTES} bytes"
                )
            try:
                answer["text"] = content.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise ActionFailure("invalid_input", "the file is not UTF-8 text") from exc
        return content, answer


def _sha(path: Path) -> bytes:
    return hashlib.sha256(path.read_bytes()).digest()


class _Channel(Uploader, Fetcher, Protocol):
    """The Flow client: takes read files, hands over artifacts to write."""


def create_app(root: Path, artifacts: _Channel | None = None) -> Starlette:
    """``artifacts``: the Flow client that takes read files and hands over the
    artifacts of the run (ADR 0096)."""
    provider = FilesProvider(root)

    async def write(data: Any, call: dict[str, Any]) -> Any:
        if isinstance(data, dict) and "artifact" in data:
            if "text" in data or "content_base64" in data:
                raise ActionFailure("invalid_input", "give artifact, text or content_base64")
            content, _ = await fetch_input(artifacts, data["artifact"], WRITE_MAX_BYTES)
            rest = {k: v for k, v in data.items() if k != "artifact"}
            data = {**rest, "content_base64": base64.b64encode(content).decode("ascii")}
        return linked(provider.write_file(data, str(call["idempotency_key"])), call)

    async def move(data: Any, call: dict[str, Any]) -> Any:
        return linked(provider.move_file(data, str(call["idempotency_key"])), call)

    async def read(data: Any, call: dict[str, Any]) -> Any:
        if artifacts is None:
            raise ActionFailure("permanent", "no artifact channel to Flow is configured")
        execution = str(call.get("execution_id") or "")
        if not execution:
            raise ActionFailure("invalid_input", "reading a file needs the call's execution id")
        content, answer = provider.read_file(data)
        try:
            ref = await artifacts.upload_artifact(
                content, answer["media_type"], execution=execution
            )
        except httpx.HTTPError as exc:
            raise ActionFailure(
                "retryable", f"artifact upload failed: {type(exc).__name__}"
            ) from exc
        return linked(
            {"artifact": {k: ref[k] for k in ("ref", "sha256", "size", "media_type")}, **answer},
            call,
        )

    async def poll(body: dict[str, Any]) -> dict[str, Any]:
        sub = str(body.get("subscription", ""))
        config = body.get("config")
        source = str(body.get("source") or f"urn:papaia:files:{sub}")
        return provider.poll(
            sub,
            source,
            config if isinstance(config, dict) else {},
            body.get("position"),
            int(body["limit"]),
        )

    async def check(connection: dict[str, Any]) -> None:
        web_address(connection)
        if not provider.root.is_dir():
            raise ActionFailure("not_found", "root directory missing")

    return provider_app(
        MANIFEST,
        actions={"write_file": write, "move_file": move, "read_file": read},
        polls={"new_file": poll},
        check=check,
    )


def main() -> None:  # pragma: no cover - process entry point
    root = Path(os.environ.get("FLOW_FILES_ROOT", "."))
    port = int(os.environ.get("FLOW_FILES_PORT", "8080"))
    uvicorn.run(
        create_app(root),
        host="127.0.0.1",
        port=port,
        log_level="warning",
        timeout_keep_alive=KEEP_ALIVE_SECONDS,
    )


if __name__ == "__main__":  # pragma: no cover
    main()
