"""The backup archive: pack, verify, unpack (FLO-22)."""

from __future__ import annotations

import hashlib
import importlib.util
import io
import stat
import sys
import tarfile
from pathlib import Path
from types import ModuleType

import pytest
from harness import DUMP, EDITION, age_key_pair

CHECKSUM, KEY_MATERIAL, IDENTITY, MALFORMED, VERSION, TARGET = 10, 11, 12, 13, 14, 15


def _module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("archive", EDITION / "backup" / "archive.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["archive"] = module
    spec.loader.exec_module(module)
    return module


archive = _module()


def _call(*args: str) -> int:
    return int(archive.main(list(args)))


def _installation(root: Path) -> Path:
    files = {
        "volumes/flow-pki/ca/root-ca.pem": ("certificate", 0o644),
        "volumes/flow-pki/keys/proof.key": ("proof key", 0o600),
        "volumes/flow-pki/control/secret-keys/k1.key": ("master key", 0o600),
        "volumes/flow-files/reports/report.txt": ("x" * 200_000, 0o640),
        "dump.sql": (DUMP, 0o600),
        "install.env": ("FLOW_PROJECT=papaia-flow\n", 0o644),
        "secrets.env": ("FLOW_DB_PASSWORD=value-of-the-test\n", 0o600),
    }
    for name, (text, mode) in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        path.chmod(mode)
    (root / "volumes" / "flow-pki" / "keys").chmod(0o700)
    (root / "out").mkdir()
    return root


def _pack(root: Path, *more: str, name: str = "backup.tar.gz") -> Path:
    code = _call(
        "pack",
        *("--out", str(root / "out"), "--name", name, "--version", "0.1.0"),
        *("--installation", "0123456789abcdef", "--db", str(root / "dump.sql")),
        *("--config", str(root / "install.env"), "--secrets", str(root / "secrets.env")),
        *("--volumes", str(root / "volumes")),
        *more,
    )
    assert code == 0
    return root / "out" / name


def _repack(source: Path, target: Path, drop: str = "", add: tarfile.TarInfo | None = None) -> Path:
    """The archive without the entries below ``drop`` or with one more, checksum fitting."""
    with tarfile.open(source, "r:gz") as old, tarfile.open(target, "w:gz") as new:
        for member in old:
            if drop and member.name.startswith(drop):
                continue
            new.addfile(member, old.extractfile(member) if member.isreg() else None)
        if add is not None:
            new.addfile(add, io.BytesIO(b"x" * add.size) if add.isreg() else None)
    digest = hashlib.sha256(target.read_bytes()).hexdigest()
    target.with_name(target.name + ".sha256").write_text(f"{digest}  {target.name}\n")
    return target


def test_pack_writes_one_archive_with_its_checksum(tmp_path: Path) -> None:
    packed = _pack(_installation(tmp_path))
    side = packed.with_name(packed.name + ".sha256")
    assert side.read_text() == f"{hashlib.sha256(packed.read_bytes()).hexdigest()}  {packed.name}\n"
    assert stat.S_IMODE(packed.stat().st_mode) == 0o600
    assert [p.name for p in (tmp_path / "out").iterdir() if p.name.endswith(".part")] == []
    with tarfile.open(packed, "r:gz") as tar:
        names = tar.getnames()
    for part in (
        "manifest.json",
        "db/dump.sql",
        "config/install.env",
        "secrets/secrets.env",
        "volumes/flow-pki/ca/root-ca.pem",
        "volumes/flow-pki/keys/proof.key",
        "volumes/flow-files/reports/report.txt",
    ):
        assert part in names, part


def test_verify_names_the_version_of_the_archive(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    packed = _pack(_installation(tmp_path))
    assert _call("verify", str(packed), "--version", "0.1.0") == 0
    assert "version=0.1.0" in capsys.readouterr().out
    assert _call("verify", str(packed), "--version", "0.2.0") == VERSION


def test_unpack_gives_back_every_file_with_its_mode(tmp_path: Path) -> None:
    packed = _pack(_installation(tmp_path))
    target = tmp_path / "second"
    target.mkdir()
    assert _call("unpack", str(packed), "--volumes", str(target)) == 0
    for path in sorted((tmp_path / "volumes").rglob("*")):
        twin = target / path.relative_to(tmp_path / "volumes")
        assert stat.S_IMODE(twin.stat().st_mode) == stat.S_IMODE(path.stat().st_mode), twin
        if path.is_file():
            assert twin.read_bytes() == path.read_bytes(), twin


def test_a_changed_archive_or_checksum_is_refused(tmp_path: Path) -> None:
    packed = _pack(_installation(tmp_path))
    side = packed.with_name(packed.name + ".sha256")
    target = tmp_path / "second"
    target.mkdir()
    good = side.read_text()
    side.write_text("0" * 64 + f"  {packed.name}\n")
    assert _call("verify", str(packed)) == CHECKSUM
    assert _call("unpack", str(packed), "--volumes", str(target)) == CHECKSUM
    side.unlink()
    assert _call("verify", str(packed)) == CHECKSUM
    side.write_text(good)
    data = bytearray(packed.read_bytes())
    data[len(data) // 2] ^= 1
    packed.write_bytes(bytes(data))
    assert _call("verify", str(packed)) == CHECKSUM
    assert _call("show", str(packed), "secrets/secrets.env") == CHECKSUM
    assert _call("database", str(packed)) == CHECKSUM
    assert list(target.iterdir()) == []


@pytest.mark.parametrize(
    "dropped",
    [
        "volumes/flow-pki/keys",
        "volumes/flow-pki/ca",
        "volumes/flow-pki/control/secret-keys",
        "secrets/secrets.env",
    ],
)
def test_an_archive_without_key_material_is_refused_and_nothing_is_written(
    tmp_path: Path, dropped: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """FLO-22-A2: the keyring was taken out of the archive, the checksum fits."""
    packed = _pack(_installation(tmp_path))
    stripped = _repack(packed, tmp_path / "out" / "stripped.tar.gz", drop=dropped)
    target = tmp_path / "second"
    target.mkdir()
    assert _call("verify", str(stripped)) == KEY_MATERIAL
    assert "key material is missing" in capsys.readouterr().err
    assert _call("unpack", str(stripped), "--volumes", str(target)) == KEY_MATERIAL
    assert list(target.iterdir()) == []


def test_an_entry_that_leaves_the_volumes_is_refused(tmp_path: Path) -> None:
    packed = _pack(_installation(tmp_path))
    target = tmp_path / "second"
    target.mkdir()
    outside = tarfile.TarInfo("volumes/flow-files/../../outside.txt")
    outside.size = 3
    link = tarfile.TarInfo("volumes/flow-files/link")
    link.type, link.linkname = tarfile.SYMTYPE, "/etc"
    unknown = tarfile.TarInfo("volumes/other/file")
    unknown.size = 3
    for number, entry in enumerate((outside, link, unknown)):
        bad = _repack(packed, tmp_path / "out" / f"bad-{number}.tar.gz", add=entry)
        assert _call("verify", str(bad)) == MALFORMED, entry.name
        assert _call("unpack", str(bad), "--volumes", str(target)) == MALFORMED, entry.name
    assert list(target.iterdir()) == []
    assert not (tmp_path / "outside.txt").exists()


def test_unpack_refuses_a_volume_that_holds_files(tmp_path: Path) -> None:
    packed = _pack(_installation(tmp_path))
    target = tmp_path / "second"
    (target / "flow-pki").mkdir(parents=True)
    (target / "flow-pki" / "present").write_text("data of another installation")
    assert _call("unpack", str(packed), "--volumes", str(target)) == TARGET
    assert [p.name for p in target.rglob("*")] == ["flow-pki", "present"]


def test_pack_refuses_what_is_no_file_and_no_directory(tmp_path: Path) -> None:
    root = _installation(tmp_path)
    (root / "volumes" / "flow-files" / "link").symlink_to("/etc")
    assert (
        _call(
            "pack",
            *("--out", str(root / "out"), "--name", "backup.tar.gz", "--version", "0.1.0"),
            *("--installation", "0123456789abcdef", "--db", str(root / "dump.sql")),
            *("--config", str(root / "install.env"), "--secrets", str(root / "secrets.env")),
            *("--volumes", str(root / "volumes")),
        )
        == MALFORMED
    )
    assert list((root / "out").iterdir()) == []


def test_the_database_script_fits_a_fresh_cluster(
    tmp_path: Path, capsysbinary: pytest.CaptureFixture[bytes]
) -> None:
    packed = _pack(_installation(tmp_path))
    capsysbinary.readouterr()
    assert _call("database", str(packed)) == 0
    script = capsysbinary.readouterr().out.decode()
    lines = script.splitlines()
    assert lines[0] == "DROP DATABASE IF EXISTS flow WITH (FORCE);"
    # The role the cluster was created with exists already; a line of data
    # with the same text further down stays.
    assert lines.count("CREATE ROLE flow_owner;") == 1
    assert lines.index("CREATE ROLE flow_owner;") > lines.index(
        "COPY public.note (text) FROM stdin;"
    )
    assert "ALTER ROLE flow_owner WITH SUPERUSER LOGIN;" in lines
    assert "CREATE ROLE flow_idp;" in lines


def test_show_gives_settings_and_secrets_and_nothing_else(
    tmp_path: Path, capsysbinary: pytest.CaptureFixture[bytes]
) -> None:
    packed = _pack(_installation(tmp_path))
    capsysbinary.readouterr()
    assert _call("show", str(packed), "secrets/secrets.env") == 0
    assert capsysbinary.readouterr().out == b"FLOW_DB_PASSWORD=value-of-the-test\n"
    with pytest.raises(SystemExit):
        _call("show", str(packed), "volumes/flow-pki/keys/proof.key")


def test_an_encrypted_archive_opens_with_its_identity_only(tmp_path: Path) -> None:
    root = _installation(tmp_path)
    identity, recipient = age_key_pair(tmp_path)
    other, _ = age_key_pair(tmp_path, "other.txt")
    packed = _pack(root, "--recipient", recipient, name="backup.tar.gz.age")
    data = packed.read_bytes()
    assert data.startswith(b"age-encryption.org/v1\n-> X25519 ")
    assert b"proof key" not in data and b"value-of-the-test" not in data
    assert _call("verify", str(packed)) == IDENTITY
    assert _call("verify", str(packed), "--identity", str(other)) == IDENTITY
    assert _call("verify", str(packed), "--identity", str(identity)) == 0
    target = tmp_path / "second"
    target.mkdir()
    assert _call("unpack", str(packed), "--volumes", str(target)) == IDENTITY
    assert list(target.iterdir()) == []
    assert _call("unpack", str(packed), "--volumes", str(target), "--identity", str(identity)) == 0
    assert (target / "flow-files" / "reports" / "report.txt").read_text() == "x" * 200_000
    assert (target / "flow-pki" / "keys" / "proof.key").read_text() == "proof key"


def test_a_damaged_encrypted_archive_is_refused_even_with_a_fitting_checksum(
    tmp_path: Path,
) -> None:
    root = _installation(tmp_path)
    identity, recipient = age_key_pair(tmp_path)
    packed = _pack(root, "--recipient", recipient, name="backup.tar.gz.age")
    data = bytearray(packed.read_bytes())
    data[-40] ^= 1
    packed.write_bytes(bytes(data))
    digest = hashlib.sha256(packed.read_bytes()).hexdigest()
    packed.with_name(packed.name + ".sha256").write_text(f"{digest}  {packed.name}\n")
    target = tmp_path / "second"
    target.mkdir()
    assert _call("verify", str(packed), "--identity", str(identity)) == MALFORMED
    code = _call("unpack", str(packed), "--volumes", str(target), "--identity", str(identity))
    assert code == MALFORMED
    assert list(target.iterdir()) == []


def test_two_recipients_open_the_archive_each(tmp_path: Path) -> None:
    root = _installation(tmp_path)
    first, recipient_one = age_key_pair(tmp_path, "one.txt")
    second, recipient_two = age_key_pair(tmp_path, "two.txt")
    packed = _pack(
        root, "--recipient", recipient_one, "--recipient", recipient_two, name="b.tar.gz.age"
    )
    assert _call("verify", str(packed), "--identity", str(first)) == 0
    assert _call("verify", str(packed), "--identity", str(second)) == 0


def test_a_recipient_with_a_wrong_checksum_is_refused(tmp_path: Path) -> None:
    root = _installation(tmp_path)
    _, recipient = age_key_pair(tmp_path)
    wrong = recipient[:-1] + ("q" if recipient[-1] != "q" else "p")
    with pytest.raises(SystemExit) as stopped:
        _pack(root, "--recipient", wrong, name="backup.tar.gz.age")
    assert stopped.value.code == 2  # noqa: PLR2004 - wrong call
    assert list((root / "out").iterdir()) == []


def test_further_files_of_the_installation_are_packed_under_their_names(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _installation(tmp_path)
    for name, text in (("issuer-ca.pem", "ca"), ("tls.crt", "certificate"), ("tls.key", "key")):
        (root / name).write_text(text)
    assert _call("verify", str(_pack(root))) == 0
    assert "trust=no\ntls=no\n" in capsys.readouterr().out
    more = [
        word
        for name in ("issuer-ca.pem", "tls.crt", "tls.key")
        for word in ("--config", str(root / name))
    ]
    packed = _pack(root, *more, name="more.tar.gz")
    assert _call("verify", str(packed)) == 0
    assert "override=no\ntrust=yes\ntls=yes\n" in capsys.readouterr().out
    assert _call("show", str(packed), "config/tls/tls.key") == 0
    assert capsys.readouterr().out == "key"
    # A file of another name is no part of an archive.
    (root / "other.env").write_text("x")
    with pytest.raises(SystemExit):
        _call(
            "pack",
            *("--out", str(root / "out"), "--name", "other.tar.gz", "--version", "0.1.0"),
            *("--installation", "0123456789abcdef", "--db", str(root / "dump.sql")),
            *("--config", str(root / "install.env"), "--config", str(root / "other.env")),
            *("--secrets", str(root / "secrets.env"), "--volumes", str(root / "volumes")),
        )
    assert not (root / "out" / "other.tar.gz").exists()
