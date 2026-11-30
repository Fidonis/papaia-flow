"""Files provider without Flow: trigger pages, ids, marker; action rules (FA-36)."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import time
from pathlib import Path

import pytest

from papaia_flow_providers import files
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
    with pytest.raises(ActionFailure):
        FilesProvider(tmp_path).write_file({"path": "x", "text": "four"}, "k")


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
    assert names == {"write_file", "move_file"}
