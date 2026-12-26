"""Files provider without Flow: trigger pages, ids, marker; action rules (FA-36)."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import time
import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest

from papaia_flow_contract import limits
from papaia_flow_providers import docs, files
from papaia_flow_sdk import ActionFailure
from papaia_flow_providers.files import KEYS_DIR, FilesProvider
from papaia_flow_sdk import ActionFailure

SRC = "urn:files:s"


def _touch(path: Path, text: str, age_s: float) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    t = time.time() - age_s
    os.utime(path, (t, t))


def _later(seconds: float = 100.0) -> float:
    """Clock of the provider: ``seconds`` after now, so every file is settled."""
    return time.time() + seconds


def _order(root: Path, *rels: str) -> list[str]:
    """Expected delivery order: (change time, path) as the provider sees it."""
    return sorted(rels, key=lambda r: ((root / r).stat().st_ctime_ns, r))


def _id(root: Path, rel: str) -> str:
    st = (root / rel).stat()
    return f"{rel}@{st.st_mtime_ns}:{st.st_size}:{st.st_ino}"


def _past(root: Path, position: str) -> None:
    """Wait until the file system clock has moved past the marker's time.

    The kernel sets ctime from a clock that moves in ticks of a few
    milliseconds. The tests run with no settle time and a clock far ahead, so a
    change right after a poll could carry the marker's own time, which the
    settle time rules out outside the tests.
    """
    ctime_ns = json.loads(position)[0]
    probe = root / "tick.probe"
    deadline = time.monotonic() + 5
    while True:
        probe.write_text("x")
        if probe.stat().st_ctime_ns > ctime_ns:
            break
        assert time.monotonic() < deadline, "the file system clock does not move"
        time.sleep(0.001)
    probe.unlink()


def test_pages_ids_and_marker(tmp_path: Path) -> None:
    for i, name in enumerate(["c.txt", "a.txt", "b.txt"]):
        _touch(tmp_path / "in" / name, name, age_s=100 - i)
    _touch(tmp_path / "in" / "skip.log", "x", age_s=100)
    p = FilesProvider(tmp_path, clock=_later)
    cfg = {"directory": "in", "pattern": "*.txt", "settle_s": 5}
    order = _order(tmp_path, "in/c.txt", "in/a.txt", "in/b.txt")
    first = p.poll("s", SRC, cfg, None, 2)
    assert [e["data"]["path"] for e in first["events"]] == order[:2]
    assert first["more"] is True
    rest = p.poll("s", SRC, cfg, first["position"], 2)
    assert [e["data"]["path"] for e in rest["events"]] == order[2:]
    assert rest["more"] is False
    # Same marker, same ids (AR-64).
    assert p.poll("s", SRC, cfg, first["position"], 2) == rest
    done = p.poll("s", SRC, cfg, rest["position"], 2)
    assert done == {"events": [], "position": rest["position"], "more": False}
    event = first["events"][0]
    assert event["id"] == _id(tmp_path, order[0])
    assert event["source"] == SRC
    # A changed file is a new event.
    _past(tmp_path, rest["position"])
    _touch(tmp_path / "in" / "a.txt", "changed", age_s=10)
    again = p.poll("s", SRC, cfg, rest["position"], 10)
    assert [e["data"]["path"] for e in again["events"]] == ["in/a.txt"]
    assert again["events"][0]["id"] == _id(tmp_path, "in/a.txt")


def test_subfolders_are_seen_only_when_asked_and_lock_files_never(tmp_path: Path) -> None:
    for rel in (
        "in/a.docx",
        "in/2026/12/b.docx",
        "in/~$a.docx",
        "in/.~lock.a.docx#",
        "in/.hidden.docx",
        "in/.cache/c.docx",
        "in/draft.tmp",
    ):
        _touch(tmp_path / rel, rel, age_s=100)
    p = FilesProvider(tmp_path, clock=_later)

    def paths(**cfg: Any) -> list[str]:
        events = p.poll("s", SRC, {"directory": "in", **cfg}, None, 100)["events"]
        return sorted(e["data"]["path"] for e in events)

    assert paths() == ["in/a.docx", "in/draft.tmp"]
    assert paths(subfolders=True) == ["in/2026/12/b.docx", "in/a.docx", "in/draft.tmp"]
    assert paths(subfolders=True, exclude=["*.tmp"]) == ["in/2026/12/b.docx", "in/a.docx"]
    assert paths(subfolders=True, pattern="b*") == ["in/2026/12/b.docx"]


def test_patterns_match_without_regard_to_case(tmp_path: Path) -> None:
    # Scanners and Windows name files RECHNUNG.PDF; *.pdf finds them.
    for rel in ("in/a.pdf", "in/RECHNUNG.PDF", "in/b.Pdf", "in/c.txt", "in/TEMP.TMP"):
        _touch(tmp_path / rel, rel, age_s=100)
    p = FilesProvider(tmp_path, clock=_later)

    def paths(**cfg: Any) -> list[str]:
        events = p.poll("s", SRC, {"directory": "in", **cfg}, None, 100)["events"]
        return sorted(e["data"]["path"] for e in events)

    assert paths(pattern="*.pdf") == ["in/RECHNUNG.PDF", "in/a.pdf", "in/b.Pdf"]
    assert paths(pattern="*.PDF") == ["in/RECHNUNG.PDF", "in/a.pdf", "in/b.Pdf"]
    assert paths(exclude=["*.tmp", "*.pdf"]) == ["in/c.txt"]


def test_a_folder_entry_leaves_out_a_subfolder_and_its_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for rel in (
        "in/a.txt",
        "in/archiv/old.txt",
        "in/tief/archiv/d.txt",
        "in/tief/e.txt",
        "in/2025/archiv/f.txt",
        "in/2025/g.txt",
        "in/archiv.txt",
    ):
        _touch(tmp_path / rel, rel, age_s=100)
    p = FilesProvider(tmp_path, clock=_later)

    def paths(*exclude: str) -> list[str]:
        cfg = {"directory": "in", "subfolders": True, "exclude": list(exclude)}
        return sorted(e["data"]["path"] for e in p.poll("s", SRC, cfg, None, 100)["events"])

    # A name ending in "/" is a folder at any depth; the file archiv.txt stays.
    assert paths("archiv/") == ["in/2025/g.txt", "in/a.txt", "in/archiv.txt", "in/tief/e.txt"]
    # With a "/" inside, the entry is a path below the directory.
    assert paths("2025/archiv/") == [
        "in/2025/g.txt",
        "in/a.txt",
        "in/archiv.txt",
        "in/archiv/old.txt",
        "in/tief/archiv/d.txt",
        "in/tief/e.txt",
    ]
    # A left-out folder is not even entered.
    entered: list[str] = []
    real = os.scandir

    def spy(path: Any) -> Any:
        entered.append(Path(path).name)
        return real(path)

    monkeypatch.setattr(os, "scandir", spy)
    paths("arch*/")
    assert "archiv" not in entered


def test_subfolders_stop_at_the_depth_limit_and_do_not_follow_links(tmp_path: Path) -> None:
    deep = tmp_path / "in"
    for i in range(files.DEPTH_MAX + 2):
        deep = deep / f"d{i}"
    _touch(deep / "far.txt", "x", age_s=100)
    _touch(tmp_path / "in" / "d0" / "near.txt", "x", age_s=100)
    outside = tmp_path.parent / f"{tmp_path.name}-out"
    _touch(outside / "secret.txt", "x", age_s=100)
    (tmp_path / "in" / "link").symlink_to(outside, target_is_directory=True)
    p = FilesProvider(tmp_path, clock=_later)
    events = p.poll("s", SRC, {"directory": "in", "subfolders": True}, None, 100)["events"]
    assert [e["data"]["path"] for e in events] == ["in/d0/near.txt"]


def test_a_tree_beyond_the_scan_limit_fails_instead_of_skipping(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for i in range(6):
        _touch(tmp_path / "in" / f"d{i}" / "f.txt", "x", age_s=100)
    monkeypatch.setattr(files, "SCAN_MAX", 8)
    p = FilesProvider(tmp_path, clock=_later)
    with pytest.raises(ActionFailure) as info:
        p.poll("s", SRC, {"directory": "in", "subfolders": True}, None, 100)
    assert info.value.error_class == "invalid_input"
    assert "8" in str(info.value)
    # Without subfolders the limit does not apply: a flat folder works as before.
    assert p.poll("s", SRC, {"directory": "in"}, None, 100)["events"] == []


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads every folder")
def test_an_unreadable_subfolder_is_passed_over_and_an_unreadable_base_fails(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    _touch(tmp_path / "in" / "open" / "a.txt", "x", age_s=100)
    _touch(tmp_path / "in" / "locked" / "b.txt", "x", age_s=100)
    (tmp_path / "in" / "locked").chmod(0)
    p = FilesProvider(tmp_path, clock=_later)
    try:
        events = p.poll("s", SRC, {"directory": "in", "subfolders": True}, None, 100)["events"]
        assert [e["data"]["path"] for e in events] == ["in/open/a.txt"]
        assert "locked" in caplog.text
        (tmp_path / "in").chmod(0o300)
        with pytest.raises(ActionFailure) as info:
            p.poll("s", SRC, {"directory": "in", "subfolders": True}, None, 100)
        assert info.value.error_class == "forbidden"
    finally:
        (tmp_path / "in").chmod(0o700)
        (tmp_path / "in" / "locked").chmod(0o700)


@pytest.mark.parametrize(
    "cfg",
    [
        {"subfolders": "yes"},
        {"exclude": "*.tmp"},
        {"exclude": [""]},
        {"exclude": ["x"] * 21},
        {"exclude": ["a/b.txt"]},
        {"exclude": ["/"]},
        {"exclude": ["/archiv/"]},
    ],
)
def test_wrong_folder_settings_are_invalid_input(tmp_path: Path, cfg: dict[str, Any]) -> None:
    (tmp_path / "in").mkdir()
    with pytest.raises(ActionFailure) as info:
        FilesProvider(tmp_path, clock=_later).poll("s", SRC, {"directory": "in", **cfg}, None, 10)
    assert info.value.error_class == "invalid_input"


def test_unsettled_file_waits(tmp_path: Path) -> None:
    _touch(tmp_path / "in" / "fresh.txt", "x", age_s=10_000)  # old mtime, just written
    cfg = {"directory": "in", "settle_s": 5}
    now = FilesProvider(tmp_path, clock=time.time)
    assert now.poll("s", SRC, cfg, None, 10)["events"] == []
    later = FilesProvider(tmp_path, clock=lambda: _later(10))
    assert [e["data"]["path"] for e in later.poll("s", SRC, cfg, None, 10)["events"]] == [
        "in/fresh.txt"
    ]


def test_file_copied_with_an_old_time_is_seen(tmp_path: Path) -> None:
    """A file that arrives with a modification time older than the marker (for
    example copied with its original time) is a new event (WP8 decision)."""
    _touch(tmp_path / "in" / "new.txt", "new", age_s=1)
    p = FilesProvider(tmp_path, clock=_later)
    cfg = {"directory": "in", "settle_s": 0}
    first = p.poll("s", SRC, cfg, None, 10)
    assert [e["data"]["path"] for e in first["events"]] == ["in/new.txt"]
    _past(tmp_path, first["position"])
    _touch(tmp_path / "in" / "old.txt", "old", age_s=365 * 86400)
    second = p.poll("s", SRC, cfg, first["position"], 10)
    assert [e["data"]["path"] for e in second["events"]] == ["in/old.txt"]
    assert second["events"][0]["id"] == _id(tmp_path, "in/old.txt")
    # Metadata change only (same path, content, time, inode): same id, so the
    # duplicate is dropped by Flow's deduplication (GW-26).
    _past(tmp_path, second["position"])
    st = (tmp_path / "in" / "new.txt").stat()
    os.utime(tmp_path / "in" / "new.txt", ns=(st.st_atime_ns, st.st_mtime_ns))
    third = p.poll("s", SRC, cfg, second["position"], 10)
    assert [e["id"] for e in third["events"]] == [_id(tmp_path, "in/new.txt")]
    assert third["events"][0]["id"] == first["events"][0]["id"]


def test_replaced_file_with_same_name_size_and_time_is_new(tmp_path: Path) -> None:
    _touch(tmp_path / "in" / "x.txt", "aaa", age_s=500)
    p = FilesProvider(tmp_path, clock=_later)
    cfg = {"directory": "in", "settle_s": 0}
    first = p.poll("s", SRC, cfg, None, 10)
    _past(tmp_path, first["position"])
    st = (tmp_path / "in" / "x.txt").stat()
    keep = tmp_path / "keep.txt"  # holds the old inode so it is not reused
    os.link(tmp_path / "in" / "x.txt", keep)
    (tmp_path / "in" / "x.txt").unlink()
    (tmp_path / "in" / "x.txt").write_text("bbb")
    os.utime(tmp_path / "in" / "x.txt", ns=(st.st_atime_ns, st.st_mtime_ns))
    second = p.poll("s", SRC, cfg, first["position"], 10)
    assert len(second["events"]) == 1
    assert second["events"][0]["id"] != first["events"][0]["id"]


def test_poll_errors(tmp_path: Path) -> None:
    p = FilesProvider(tmp_path)
    with pytest.raises(ActionFailure):
        p.poll("s", SRC, {"directory": "../.."}, None, 10)
    with pytest.raises(ActionFailure):
        p.poll("s", SRC, {"directory": "missing"}, None, 10)
    with pytest.raises(ValueError, match="position"):
        p.poll("s", SRC, {}, "not json", 10)


def _sha(b: bytes) -> str:
    return "sha256:" + hashlib.sha256(b).hexdigest()


def test_write_file_is_idempotent_across_restarts(tmp_path: Path) -> None:
    out = FilesProvider(tmp_path).write_file({"path": "out/a.txt", "text": "hello"}, "k1")
    assert out == {"path": "out/a.txt", "size": 5, "sha256": _sha(b"hello")}
    # A new process (new object) with the same key: same answer, no new effect.
    (tmp_path / "out" / "a.txt").write_text("changed by someone")
    again = FilesProvider(tmp_path).write_file({"path": "out/a.txt", "text": "hello"}, "k1")
    assert again == out
    assert (tmp_path / "out" / "a.txt").read_text() == "changed by someone"


def test_a_csv_for_excel_lands_with_its_byte_order_mark(tmp_path: Path) -> None:
    """docs/csv_write with utf-8-sig hands text that begins with U+FEFF; the
    file starts with the bytes EF BB BF, not with an escaped character."""
    csv = docs.csv_write({"rows": [{"Name": "Müller"}], "encoding": "utf-8-sig"})
    FilesProvider(tmp_path).write_file({"path": "liste.csv", "text": csv["text"]}, "k1")
    assert (tmp_path / "liste.csv").read_bytes() == b"\xef\xbb\xbfName\r\nM\xc3\xbcller\r\n"


def test_crash_between_rename_and_key_record(tmp_path: Path) -> None:
    p = FilesProvider(tmp_path)
    p.write_file({"path": "a.txt", "text": "same"}, "k1")
    for record in (tmp_path / KEYS_DIR).iterdir():
        record.unlink()  # as if the process died before writing the record
    assert p.write_file({"path": "a.txt", "text": "same"}, "k1")["size"] == 4
    with pytest.raises(ActionFailure) as caught:
        p.write_file({"path": "a.txt", "text": "other"}, "k2")
    assert caught.value.error_class == "conflict"
    over = p.write_file({"path": "a.txt", "text": "other", "overwrite": True}, "k3")
    assert over["sha256"] == _sha(b"other")


def test_write_file_base64_and_input_errors(tmp_path: Path) -> None:
    p = FilesProvider(tmp_path)
    raw = bytes(range(256))
    out = p.write_file({"path": "bin/x", "content_base64": base64.b64encode(raw).decode()}, "b")
    assert (tmp_path / "bin" / "x").read_bytes() == raw
    assert out["size"] == 256
    cases = [
        ({"path": 5}, "invalid_input"),
        ({"path": ""}, "invalid_input"),
        ({"path": "x", "text": "a", "content_base64": "YQ=="}, "invalid_input"),
        ({"path": "x", "content_base64": "%%%"}, "invalid_input"),
        ({"path": "/etc/passwd", "text": "x"}, "forbidden"),
        ({"path": "../x", "text": "x"}, "forbidden"),
        ({"path": "a/../../x", "text": "x"}, "forbidden"),
        ({"path": KEYS_DIR + "/x", "text": "x"}, "forbidden"),
    ]
    for i, (data, cls) in enumerate(cases):
        with pytest.raises(ActionFailure) as caught:
            p.write_file(data, f"e{i}")
        assert caught.value.error_class == cls, data


def test_symlink_out_of_the_root_is_refused(tmp_path: Path) -> None:
    root = tmp_path / "root"
    outside = tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    (root / "link").symlink_to(outside)
    with pytest.raises(ActionFailure) as caught:
        FilesProvider(root).write_file({"path": "link/x.txt", "text": "x"}, "k")
    assert caught.value.error_class == "forbidden"
    assert not (outside / "x.txt").exists()


def test_write_size_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(files, "WRITE_MAX_BYTES", 3)
    with pytest.raises(ActionFailure, match="MiB"):
        FilesProvider(tmp_path).write_file({"path": "x", "text": "four"}, "k")


def test_write_file_without_content_is_refused_and_empty_text_is_written(
    tmp_path: Path,
) -> None:
    # A step whose content did not arrive does not write an empty file.
    p = FilesProvider(tmp_path)
    with pytest.raises(ActionFailure, match="content_missing") as caught:
        p.write_file({"path": "out/report.csv"}, "k1")
    assert caught.value.error_class == "invalid_input"
    assert not (tmp_path / "out" / "report.csv").exists()
    out = p.write_file({"path": "out/empty.txt", "text": ""}, "k2")
    assert out["size"] == 0
    assert (tmp_path / "out" / "empty.txt").read_bytes() == b""


# -- move_file ------------------------------------------------------------------


def test_move_file_moves_and_is_idempotent_across_restarts(tmp_path: Path) -> None:
    _touch(tmp_path / "in" / "a.pdf", "%PDF", 10)
    data = {"from": "in/a.pdf", "to": "done/a.pdf"}
    out = FilesProvider(tmp_path).move_file(data, "m1")
    assert out == {
        "from": "in/a.pdf",
        "path": "done/a.pdf",
        "size": 4,
        "sha256": "sha256:" + hashlib.sha256(b"%PDF").hexdigest(),
    }
    assert not (tmp_path / "in" / "a.pdf").exists()
    assert (tmp_path / "done" / "a.pdf").read_text() == "%PDF"
    assert FilesProvider(tmp_path).move_file(data, "m1") == out


def test_move_file_already_moved_without_key_record(tmp_path: Path) -> None:
    """Crash after the rename and before the key record: the repeat finds the target."""
    _touch(tmp_path / "done" / "a.pdf", "%PDF", 10)
    out = FilesProvider(tmp_path).move_file({"from": "in/a.pdf", "to": "done/a.pdf"}, "m2")
    assert out["path"] == "done/a.pdf"
    assert out["size"] == 4


def test_move_file_errors(tmp_path: Path) -> None:
    p = FilesProvider(tmp_path)
    with pytest.raises(ActionFailure) as missing:
        p.move_file({"from": "in/x.pdf", "to": "done/x.pdf"}, "e1")
    assert missing.value.error_class == "not_found"
    _touch(tmp_path / "in" / "b.pdf", "new", 10)
    _touch(tmp_path / "done" / "b.pdf", "old", 10)
    with pytest.raises(ActionFailure) as clash:
        p.move_file({"from": "in/b.pdf", "to": "done/b.pdf"}, "e2")
    assert clash.value.error_class == "conflict"
    assert (tmp_path / "in" / "b.pdf").exists()
    over = p.move_file({"from": "in/b.pdf", "to": "done/b.pdf", "overwrite": True}, "e3")
    assert over["size"] == 3
    for i, bad in enumerate([{"from": "a"}, {"from": 1, "to": "b"}, {"from": "../x", "to": "y"}]):
        with pytest.raises(ActionFailure) as err:
            p.move_file(bad, f"bad{i}")
        assert err.value.error_class in {"invalid_input", "forbidden"}


def test_move_file_same_content_at_target_completes_the_move(tmp_path: Path) -> None:
    _touch(tmp_path / "in" / "c.pdf", "same", 10)
    _touch(tmp_path / "done" / "c.pdf", "same", 10)
    out = FilesProvider(tmp_path).move_file({"from": "in/c.pdf", "to": "done/c.pdf"}, "s1")
    assert out["path"] == "done/c.pdf"
    assert not (tmp_path / "in" / "c.pdf").exists()


def test_manifest_lists_move_file() -> None:
    names = {a["name"] for a in files.MANIFEST["spec"]["actions"]}
    assert names == {"write_file", "move_file", "read_file"}


class _Flow:
    """Flow's artifact channel: records what the provider hands over."""

    def __init__(self) -> None:
        self.uploads: list[tuple[bytes, str, str | None]] = []

    async def upload_artifact(
        self,
        data: bytes,
        media_type: str,
        *,
        subscription: str | None = None,
        execution: str | None = None,
    ) -> dict[str, Any]:
        self.uploads.append((data, media_type, execution))
        return {
            "ref": "art_" + "b" * 32,
            "sha256": "sha256:" + hashlib.sha256(data).hexdigest(),
            "size": len(data),
            "media_type": media_type,
            "expires_at": "later",
        }

    async def fetch_artifact(self, ref: str, token: str) -> tuple[bytes, str]:
        assert (ref, token) == ("art_" + "c" * 32, "t")
        return b"PK filled", "application/octet-stream"


def _read(app: Any, data: dict[str, Any], execution: str = "7:read:1") -> dict[str, Any]:
    # Every call its own key: the toolkit answers a repeated key from its record.
    key = f"k-{uuid.uuid4().hex}"
    body = {
        "idempotency_key": key,
        "execution_id": execution,
        "deadline": "2099-01-01T00:00:00+00:00",
        "input": data,
    }

    async def call() -> dict[str, Any]:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://f") as http:
            r = await http.post(
                "/v1/actions/read_file", json=body, headers={"Idempotency-Key": key}
            )
        answer: dict[str, Any] = r.json()
        return answer

    return asyncio.run(call())


def test_read_file_hands_the_file_to_flow_as_an_artifact(tmp_path: Path) -> None:
    # The folder trigger names a path; read_file turns it into an artifact of
    # the execution that docs/pdf_text@1 takes by artifact (ADR 0096).
    (tmp_path / "in").mkdir()
    (tmp_path / "in" / "offer.pdf").write_bytes(b"%PDF-1.4 x")
    flow = _Flow()
    answer = _read(files.create_app(tmp_path, artifacts=flow), {"path": "in/offer.pdf"})
    assert answer["status"] == "succeeded", answer
    assert answer["output"] == {
        "artifact": {
            "ref": "art_" + "b" * 32,
            "sha256": "sha256:" + hashlib.sha256(b"%PDF-1.4 x").hexdigest(),
            "size": 10,
            "media_type": "application/pdf",
        },
        "path": "in/offer.pdf",
        "link": "in/offer.pdf",
        "size": 10,
        "media_type": "application/pdf",
    }
    assert flow.uploads == [(b"%PDF-1.4 x", "application/pdf", "7:read:1")]


def test_read_file_gives_small_text_inline_on_request(tmp_path: Path) -> None:
    (tmp_path / "note.txt").write_text("Grüße", "utf-8")
    (tmp_path / "data.bin").write_bytes(b"\xff\xfe\x00")
    app = files.create_app(tmp_path, artifacts=_Flow())
    answer = _read(app, {"path": "note.txt", "as_text": True})
    assert answer["output"]["text"] == "Grüße"
    assert answer["output"]["media_type"] == "text/plain"
    assert "text" not in _read(app, {"path": "note.txt"})["output"]
    binary = _read(app, {"path": "data.bin", "as_text": True})
    assert binary["error"]["class"] == "invalid_input", binary


def test_read_file_names_size_and_limit_of_a_file_too_large(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "big.pdf").write_bytes(b"x" * 64)
    monkeypatch.setattr(limits, "ARTIFACT_MAX_BYTES", 10)
    answer = _read(files.create_app(tmp_path, artifacts=_Flow()), {"path": "big.pdf"})
    assert answer["error"]["class"] == "permanent"
    assert "MiB" in answer["error"]["message"]


def test_read_file_refusals(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    outside = tmp_path.parent / f"{tmp_path.name}-outside.txt"
    outside.write_text("secret")
    (tmp_path / "link.txt").symlink_to(outside)
    (tmp_path / "big.txt").write_text("x" * 64)
    (tmp_path / "dir").mkdir()
    app = files.create_app(tmp_path, artifacts=_Flow())
    cases = {
        "../x.txt": "forbidden",
        "/etc/passwd": "forbidden",
        "link.txt": "forbidden",
        f"{KEYS_DIR}/k": "forbidden",
        "missing.txt": "not_found",
        "dir": "not_found",
    }
    for path, kind in cases.items():
        assert _read(app, {"path": path})["error"]["class"] == kind, path
    assert _read(app, {"path": "big.txt", "as_text": "yes"})["error"]["class"] == "invalid_input"
    monkeypatch.setattr(limits, "ARTIFACT_MAX_BYTES", 10)
    assert _read(app, {"path": "big.txt"})["error"]["class"] == "permanent"
    # Without Flow's artifact channel or execution nothing is read.
    no_channel = _read(files.create_app(tmp_path), {"path": "big.txt"})
    assert no_channel["error"]["class"] == "permanent"


def test_write_file_stores_an_artifact_of_the_run(tmp_path: Path) -> None:
    # A document that docs/docx_fill@1 made reaches the shared directory.
    app = files.create_app(tmp_path, artifacts=_Flow())
    artifact = {
        "ref": "art_" + "c" * 32,
        "token": "t",
        "size": 9,
        "sha256": "sha256:" + hashlib.sha256(b"PK filled").hexdigest(),
    }

    def write(data: dict[str, Any], app: Any = app) -> dict[str, Any]:
        key = f"k-{uuid.uuid4().hex}"
        body = {
            "idempotency_key": key,
            "execution_id": "7:write:1",
            "deadline": "2099-01-01T00:00:00+00:00",
            "input": data,
        }

        async def call() -> dict[str, Any]:
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://f") as http:
                r = await http.post(
                    "/v1/actions/write_file", json=body, headers={"Idempotency-Key": key}
                )
            answer: dict[str, Any] = r.json()
            return answer

        return asyncio.run(call())

    answer = write({"path": "out/offer.docx", "artifact": artifact})
    assert answer["status"] == "succeeded", answer
    assert (tmp_path / "out" / "offer.docx").read_bytes() == b"PK filled"

    both = write({"path": "x", "artifact": artifact, "text": "y"})
    assert both["error"]["class"] == "invalid_input"
    changed = write({"path": "y.docx", "artifact": {**artifact, "sha256": "sha256:0"}})
    assert changed["error"]["class"] == "permanent" and not (tmp_path / "y.docx").exists()
    no_channel = write({"path": "z", "artifact": artifact}, files.create_app(tmp_path))
    assert no_channel["error"]["class"] == "permanent"


def _act(
    app: Any, action: str, data: dict[str, Any], config: dict[str, Any] | None = None
) -> dict[str, Any]:
    key = f"k-{uuid.uuid4().hex}"
    body: dict[str, Any] = {
        "idempotency_key": key,
        "execution_id": "7:link:1",
        "deadline": "2099-01-01T00:00:00+00:00",
        "input": data,
    }
    if config is not None:
        body["connection"] = {"name": "ablage", "config": config}

    async def call() -> dict[str, Any]:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://f") as http:
            r = await http.post(
                f"/v1/actions/{action}", json=body, headers={"Idempotency-Key": key}
            )
        answer: dict[str, Any] = r.json()
        return answer

    return asyncio.run(call())


def test_every_action_answers_a_link_to_the_file_itself(tmp_path: Path) -> None:
    """Issue 167: with the web address of the folder at the connection, a
    workflow can hand a person the address of the file, each part encoded."""
    app = files.create_app(tmp_path, artifacts=_Flow())
    config = {"root": ".", "web_address": "https://cloud.firma.example/dav/Angebote/"}
    wrote = _act(app, "write_file", {"path": "entwürfe/Angebot 7 #2.txt", "text": "x"}, config)
    assert wrote["status"] == "succeeded", wrote
    assert wrote["output"]["path"] == "entwürfe/Angebot 7 #2.txt"
    assert wrote["output"]["link"] == (
        "https://cloud.firma.example/dav/Angebote/entw%C3%BCrfe/Angebot%207%20%232.txt"
    )
    moved = _act(
        app, "move_file", {"from": "entwürfe/Angebot 7 #2.txt", "to": "fertig/a.txt"}, config
    )
    assert moved["output"]["link"] == "https://cloud.firma.example/dav/Angebote/fertig/a.txt"
    read = _act(app, "read_file", {"path": "fertig/a.txt"}, config)
    assert read["output"]["link"] == "https://cloud.firma.example/dav/Angebote/fertig/a.txt"


def test_without_a_web_address_the_link_is_the_path(tmp_path: Path) -> None:
    app = files.create_app(tmp_path, artifacts=_Flow())
    for config in (None, {"root": "."}, {"root": ".", "web_address": ""}):
        wrote = _act(app, "write_file", {"path": f"a/{uuid.uuid4().hex}.txt", "text": "x"}, config)
        assert wrote["status"] == "succeeded", wrote
        assert wrote["output"]["link"] == wrote["output"]["path"]


@pytest.mark.parametrize(
    "address",
    [
        "http://cloud.firma.example/dav",
        "https://user:pw@cloud.firma.example/dav",
        "https://cloud.firma.example/dav?dir=/x",
        "https://cloud.firma.example/dav#x",
        "https://cloud.firma.example/dav x",
        "javascript:alert(1)",
        "https://",
        7,
    ],
)
def test_a_web_address_that_could_lead_elsewhere_is_refused(tmp_path: Path, address: Any) -> None:
    app = files.create_app(tmp_path, artifacts=_Flow())
    config = {"root": ".", "web_address": address}
    wrote = _act(app, "write_file", {"path": "a.txt", "text": "x"}, config)
    assert wrote["status"] == "failed", wrote
    assert wrote["error"]["class"] == "invalid_input"
    with pytest.raises(ActionFailure):
        files.web_address({"config": config})


def test_the_connection_setting_is_an_https_address_in_the_schema() -> None:
    setting = files.MANIFEST["spec"]["connection"]["schema"]["properties"]["web_address"]
    assert setting["pattern"] == "^https://[^\\s?#@]+$"
    assert set(setting["title"]) == {"de", "en"}
    assert files.MANIFEST["spec"]["connection"]["schema"]["required"] == ["root"]
