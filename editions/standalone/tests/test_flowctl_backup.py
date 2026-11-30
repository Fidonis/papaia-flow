"""``flowctl backup`` and ``flowctl restore`` (FLO-22, SA-09, SA-11)."""

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import signal
import socket
import stat
import tarfile
from pathlib import Path

from harness import Delivery, age_key_pair, make_delivery

OK, FAILED, USAGE, REFUSED = 0, 1, 2, 3


def _backup(delivery: Delivery, *args: str) -> Path:
    done = delivery.run("backup", *(args or ("--unencrypted",)))
    assert done.code == OK, done.out + done.err
    found = sorted((delivery.home / "backups").glob("flow-backup-*.tar.gz*"))
    archives = [path for path in found if not path.name.endswith(".sha256")]
    assert len(archives) == 1
    return archives[0]


def _source(tmp_path: Path) -> Delivery:
    delivery = make_delivery(tmp_path / "first")
    delivery.install()
    delivery.fill_volumes()
    return delivery


def _second_machine(tmp_path: Path, archive: Path) -> tuple[Delivery, Path]:
    """A clean machine with the delivery unpacked and the archive copied to it."""
    second = make_delivery(tmp_path / "second")
    copied = second.home.parent / archive.name
    shutil.copy2(archive, copied)
    shutil.copy2(
        archive.with_name(archive.name + ".sha256"), copied.with_name(copied.name + ".sha256")
    )
    return second, copied


def _check_accounts(delivery: Delivery, tmp_path: Path) -> None:
    """The check accounts of the operator on a machine with an external issuer (FLO-20)."""
    secret = tmp_path / "check.password"
    secret.write_text("password of the check account, made for the test\n")
    secret.chmod(0o600)
    accounts = delivery.home / "config" / "check-accounts"
    accounts.parent.mkdir(exist_ok=True)
    accounts.write_text(f"ops-check-1:{secret}\nops-check-2:{secret}\nops-check-3:{secret}\n")
    accounts.chmod(0o600)


def _nothing_restored(delivery: Delivery) -> None:
    assert not (delivery.home / "secrets").exists()
    assert not (delivery.home / "config" / "install.env").exists()
    assert not (delivery.home / "config" / "installed").exists()
    assert not delivery.volumes.exists() or not any(delivery.volumes.rglob("*"))
    assert "up" not in delivery.verbs()


def _operations(delivery: Delivery) -> list[dict[str, str]]:
    path = delivery.home / "logs" / "operations.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()]


def test_backup_writes_one_archive_with_checksum(tmp_path: Path) -> None:
    delivery = _source(tmp_path)
    done = delivery.run("backup", "--unencrypted")
    assert done.code == OK, done.out + done.err
    directory = delivery.home / "backups"
    assert stat.S_IMODE(directory.stat().st_mode) == 0o700
    names = sorted(path.name for path in directory.iterdir())
    assert len(names) == 2 and names[1] == names[0] + ".sha256"
    archive = directory / names[0]
    assert names[0].startswith("flow-backup-0.1.0-") and names[0].endswith(".tar.gz")
    assert stat.S_IMODE(archive.stat().st_mode) == 0o600
    checksum = hashlib.sha256(archive.read_bytes()).hexdigest()
    assert names[0] in done.out and checksum in done.out
    with tarfile.open(archive, "r:gz") as tar:
        members = tar.getnames()
        dump = tar.extractfile("db/dump.sql")
        assert dump is not None and b"PostgreSQL database cluster dump" in dump.read()
    for part in ("config/install.env", "secrets/secrets.env", "volumes/flow-pki/keys/proof.key"):
        assert part in members
    # No secret in the output or in a log; the operation is recorded.
    secrets = (delivery.home / "secrets" / "secrets.env").read_text().split()
    logs = "".join(p.read_text() for p in (delivery.home / "logs").iterdir())
    for line in secrets:
        assert line.split("=", 1)[1] not in done.out + done.err + logs
    last = _operations(delivery)[-1]
    assert (last["operation"], last["result"]) == ("backup", "done")
    assert checksum in last["detail"]


def test_backup_is_refused_without_a_recipient_unless_asked_for(delivery: Delivery) -> None:
    delivery.install()
    before = delivery.verbs()
    done = delivery.run("backup")
    assert done.code == REFUSED
    assert "--recipient" in done.err and "--unencrypted" in done.err
    assert not (delivery.home / "backups").exists()
    assert delivery.verbs() == before


def test_backup_encrypts_to_the_recipients_of_the_settings(tmp_path: Path) -> None:
    delivery = _source(tmp_path)
    identity, recipient = age_key_pair(tmp_path)
    settings = delivery.home / "config" / "install.env"
    settings.write_text(settings.read_text() + f"FLOW_BACKUP_RECIPIENTS={recipient}\n")
    done = delivery.run("backup", "--output", str(tmp_path / "target"))
    assert done.code == OK, done.out + done.err
    assert not (delivery.home / "backups").exists()
    archive = next((tmp_path / "target").glob("*.tar.gz.age"))
    assert stat.S_IMODE((tmp_path / "target").stat().st_mode) == 0o700
    assert archive.read_bytes().startswith(b"age-encryption.org/v1\n")
    assert identity.read_text() not in archive.read_text(errors="replace")


def test_backup_checks_its_arguments(delivery: Delivery) -> None:
    delivery.install()
    for args in (
        ("--recipient", "age1tooshort"),
        ("--recipient", "ssh-ed25519 AAAA"),
        ("--unencrypted", "--recipient", "age1" + "q" * 58),
        ("--output",),
        ("--output", "with:colon"),
        ("--everything",),
    ):
        done = delivery.run("backup", *args)
        assert done.code == USAGE, args
    assert not (delivery.home / "backups").exists()


def test_backup_needs_an_installation(delivery: Delivery) -> None:
    done = delivery.run("backup", "--unencrypted")
    assert done.code == REFUSED
    assert delivery.verbs() == []


def test_a_failed_dump_leaves_no_archive(tmp_path: Path) -> None:
    delivery = _source(tmp_path)
    delivery.scenario(exec={"flow-db": 1})
    done = delivery.run("backup", "--unencrypted")
    assert done.code == FAILED
    assert list((delivery.home / "backups").iterdir()) == []
    assert _operations(delivery)[-1]["result"] == "failed"


def test_restore_on_a_second_machine_gives_back_the_installation(tmp_path: Path) -> None:
    """SA-11 as far as the command goes: keys, files, settings, secrets, database."""
    first = _source(tmp_path)
    second, archive = _second_machine(tmp_path, _backup(first))
    done = second.run("restore", str(archive))
    assert done.code == OK, done.out + done.err
    assert second.tree() == first.tree()
    for name in ("secrets/secrets.env", "config/install.env"):
        assert (second.home / name).read_bytes() == (first.home / name).read_bytes(), name
    assert stat.S_IMODE((second.home / "secrets").stat().st_mode) == 0o700
    assert stat.S_IMODE((second.home / "secrets" / "secrets.env").stat().st_mode) == 0o600
    assert "state=installed" in (second.home / "config" / "installed").read_text()
    # Keys and files first, then the database alone, its content, the end of
    # every delegation of the backup (ADR 0172), then the services.
    assert second.verbs() == ["run", "up", "exec", "run", "up", "run", "up"]
    (post_restore,) = [c for c in second.calls() if "flow-lifecycle" in c]
    assert post_restore[-2:] == ["flow-lifecycle", "post-restore"]
    assert "PAPAIA_ERASURE_TRIGGER=restore" in post_restore
    script = (second.bin / "restored.sql").read_text()
    assert script.startswith("DROP DATABASE IF EXISTS flow WITH (FORCE);\n")
    assert "CREATE DATABASE flow" in script
    assert "flow.example.com" in done.out
    assert _operations(second)[-1]["operation"] == "restore"
    assert _operations(second)[-1]["result"] == "done"


def test_restore_without_the_keyring_stops_with_the_plain_sentence(tmp_path: Path) -> None:
    """FLO-22-A2: nothing of the archive reaches the machine."""
    first = _source(tmp_path)
    packed = _backup(first)
    stripped = packed.with_name("flow-backup-stripped.tar.gz")
    with tarfile.open(packed, "r:gz") as old, tarfile.open(stripped, "w:gz") as new:
        for member in old:
            if not member.name.startswith("volumes/flow-pki/keys"):
                data = old.extractfile(member) if member.isreg() else None
                new.addfile(member, io.BytesIO(data.read()) if data else None)
    digest = hashlib.sha256(stripped.read_bytes()).hexdigest()
    stripped.with_name(stripped.name + ".sha256").write_text(f"{digest}  {stripped.name}\n")
    second, archive = _second_machine(tmp_path, stripped)
    done = second.run("restore", str(archive))
    assert done.code == REFUSED
    assert "Schlüsselmaterial fehlt" in done.err
    _nothing_restored(second)
    english = second.run("restore", str(archive), env={"FLOWCTL_LANG": "en"})
    assert "Key material is missing" in english.err


def test_restore_refuses_an_archive_with_a_changed_checksum(tmp_path: Path) -> None:
    """FLO-22-A3."""
    first = _source(tmp_path)
    second, archive = _second_machine(tmp_path, _backup(first))
    side = archive.with_name(archive.name + ".sha256")
    side.write_text("f" * 64 + f"  {archive.name}\n")
    done = second.run("restore", str(archive))
    assert done.code == REFUSED
    assert "Prüfsumme" in done.err
    _nothing_restored(second)
    side.unlink()
    assert second.run("restore", str(archive)).code == REFUSED
    _nothing_restored(second)


def test_restore_is_refused_where_an_installation_exists(tmp_path: Path) -> None:
    first = _source(tmp_path)
    archive = _backup(first)
    before = first.verbs()
    done = first.run("restore", str(archive))
    assert done.code == REFUSED
    assert "uninstall --purge" in done.err
    assert first.verbs() == before


def test_a_failed_restore_leaves_no_half_restored_state(tmp_path: Path) -> None:
    first = _source(tmp_path)
    second, archive = _second_machine(tmp_path, _backup(first))
    second.scenario(psql=3)
    done = second.run("restore", str(archive))
    assert done.code == FAILED
    assert "down" in second.verbs()
    assert not (second.home / "secrets").exists()
    assert not (second.home / "config" / "install.env").exists()
    assert not (second.home / "config" / "installed").exists()
    assert not second.volumes.exists()
    assert _operations(second)[-1]["result"] == "failed"
    # The same archive restores once the cause is gone.
    second.scenario(psql=0)
    assert second.run("restore", str(archive)).code == OK
    assert second.tree() == first.tree()


def test_a_failed_restore_takes_the_override_file_of_the_archive_away_again(
    tmp_path: Path,
) -> None:
    first = _source(tmp_path)
    (first.home / "config" / "compose.override.yml").write_text("services: {}  # first\n")
    second, archive = _second_machine(tmp_path, _backup(first))
    override = second.home / "config" / "compose.override.yml"
    second.scenario(psql=3)
    assert second.run("restore", str(archive)).code == FAILED
    assert not override.exists()
    # An adjustment of this machine is not of the archive: it stays.
    override.parent.mkdir(exist_ok=True)
    override.write_text("services: {}  # second\n")
    assert second.run("restore", str(archive)).code == FAILED
    assert override.read_text() == "services: {}  # second\n"
    second.scenario(psql=0)
    assert second.run("restore", str(archive)).code == OK
    assert override.read_text() == "services: {}  # second\n"


def test_backup_and_restore_are_refused_while_another_command_runs(tmp_path: Path) -> None:
    first = _source(tmp_path)
    archive = _backup(first)
    lock = first.home / "logs" / ".lock"
    assert not lock.exists()
    lock.mkdir()
    (lock / "pid").write_text(f"{os.getpid()}\n")
    # The working directory of the run that holds the lock, with its dump.
    stage = first.home / "secrets" / ".stage-20261122T000000Z-1"
    stage.mkdir()
    (stage / "dump.sql").write_text("dump of the other run")
    before = first.verbs()
    done = first.run("backup", "--unencrypted")
    assert done.code == REFUSED
    assert "läuft bereits" in done.err and "logs/.lock" in done.err
    assert first.verbs() == before
    assert (stage / "dump.sql").is_file()
    assert lock.is_dir()

    second, copied = _second_machine(tmp_path, archive)
    lock = second.home / "logs" / ".lock"
    lock.mkdir(parents=True)
    (lock / "pid").write_text(f"{os.getpid()}\n")
    done = second.run("restore", str(copied))
    assert done.code == REFUSED
    _nothing_restored(second)
    # A lock without a live process (cut off run) does not hold.
    (lock / "pid").write_text("not a number\n")
    assert second.run("restore", str(copied)).code == OK
    assert not lock.exists()


def test_an_encrypted_backup_restores_with_the_identity_only(tmp_path: Path) -> None:
    first = _source(tmp_path)
    identity, recipient = age_key_pair(tmp_path)
    second, archive = _second_machine(tmp_path, _backup(first, "--recipient", recipient))
    assert archive.name.endswith(".tar.gz.age")
    done = second.run("restore", str(archive))
    assert done.code == REFUSED
    assert "--identity" in done.err
    _nothing_restored(second)
    done = second.run("restore", str(archive), f"--identity={identity}")
    assert done.code == OK, done.out + done.err
    assert second.tree() == first.tree()
    # The identity is mounted for reading and never copied.
    assert not any(second.home.rglob(identity.name))


def test_restore_checks_its_arguments(delivery: Delivery, tmp_path: Path) -> None:
    for args in (
        (),
        (str(tmp_path / "missing.tar.gz"),),
        ("one", "two"),
        (str(tmp_path), "--identity"),
        ("--everything",),
    ):
        assert delivery.run("restore", *args).code == USAGE, args
    assert delivery.verbs() == []


def test_an_installation_with_an_external_issuer_restores_with_its_files(tmp_path: Path) -> None:
    """CA file of the issuer, pair of the operator for the edge, no bundled provider."""
    first = make_delivery(tmp_path / "first")
    ca = tmp_path / "issuer-ca.pem"
    ca.write_text("-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----\n")
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = str(probe.getsockname()[1])
    done = first.run(
        "install", "--host", "flow.example.com", "--port", port, "--idp=external",
        "--issuer", "https://id.example.org/realms/works",
        "--admin", "7d3f0c1e-1111-4222-8333-444455556666", "--issuer-ca", str(ca),
    )  # fmt: skip
    assert done.code == OK, done.err
    first.fill_volumes()
    tls = first.home / "config" / "tls"
    (tls / "tls.crt").write_text("-----BEGIN CERTIFICATE-----\nMIIC\n-----END CERTIFICATE-----\n")
    (tls / "tls.key").write_text("key of the operator, made for the test\n")
    (tls / "tls.key").chmod(0o600)
    files = (
        "config/install.env",
        "config/trust/issuer-ca.pem",
        "config/tls/tls.crt",
        "config/tls/tls.key",
        "config/edge/redirect.conf",
    )
    second, archive = _second_machine(tmp_path, _backup(first))
    _check_accounts(second, tmp_path)
    # A restore that fails takes these files away again.
    second.scenario(psql=3)
    assert second.run("restore", str(archive)).code == FAILED
    for name in files:
        assert not (second.home / name).exists(), name
    second.scenario(psql=0)
    (second.bin / "calls.log").unlink()
    done = second.run("restore", str(archive))
    assert done.code == OK, done.out + done.err
    for name in files:
        assert (second.home / name).read_bytes() == (first.home / name).read_bytes(), name
    assert stat.S_IMODE((second.home / "config" / "tls" / "tls.key").stat().st_mode) == 0o600
    # Keys and files, the database, its content, the end of the delegations
    # of the backup, the services: no identity provider of the delivery is
    # started or set up.
    assert second.verbs() == ["run", "up", "exec", "run", "up"]
    assert not any("idp-bundled" in profiles for profiles in second.flags("--profile"))
    # A pair this machine holds already is not replaced by the one of the archive.
    third = make_delivery(tmp_path / "third")
    _check_accounts(third, tmp_path)
    own = third.home / "config" / "tls"
    own.mkdir(parents=True)
    (own / "tls.crt").write_text("certificate of this machine\n")
    (own / "tls.key").write_text("key of this machine\n")
    assert third.run("restore", str(archive)).code == OK
    assert (own / "tls.key").read_text() == "key of this machine\n"


def _staged(delivery: Delivery) -> Path:
    """Where the dump of the last backup lay while it was packed."""
    pack = [call for call in delivery.calls() if "flow-backup-pack" in call][-1]
    mount = next(word for word in pack if word.endswith(":/stage:ro"))
    return Path(mount.split(":")[0])


def test_the_dump_is_never_staged_in_the_output_directory(tmp_path: Path) -> None:
    """The plain dump stays on the machine; a share given with --output sees the archive only."""
    delivery = _source(tmp_path)
    target = tmp_path / "share"
    target.mkdir()
    # An entry of somebody else in the directory the operator chose.
    (target / ".stage-of-somebody-else").write_text("not of this program")
    done = delivery.run("backup", "--unencrypted", "--output", str(target))
    assert done.code == OK, done.out + done.err
    stage = _staged(delivery)
    assert delivery.home in stage.parents and target not in stage.parents
    assert stat.S_IMODE(stage.parent.stat().st_mode) == 0o700  # noqa: PLR2004
    assert not stage.exists()
    assert (target / ".stage-of-somebody-else").read_text() == "not of this program"
    names = sorted(path.name for path in target.iterdir())
    assert len(names) == 3 and names[2] == names[1] + ".sha256"  # noqa: PLR2004


def test_a_backup_that_is_ended_leaves_no_dump(tmp_path: Path) -> None:
    delivery = _source(tmp_path)
    delivery.scenario(kill={"verb": "run", "signal": signal.SIGTERM})
    done = delivery.run("backup", "--unencrypted")
    assert done.code == 128 + signal.SIGTERM, done.out + done.err
    assert not _staged(delivery).exists()
    assert not list(delivery.home.rglob("dump.sql"))
    assert not (delivery.home / "logs" / ".lock").exists()
    assert _archive_files(delivery) == []
    # The next backup runs.
    assert delivery.run("backup", "--unencrypted").code == OK


def _archive_files(delivery: Delivery) -> list[str]:
    return sorted(path.name for path in (delivery.home / "backups").glob("flow-backup-*"))


def test_install_and_uninstall_are_refused_while_another_command_runs(tmp_path: Path) -> None:
    delivery = _source(tmp_path)
    lock = delivery.home / "logs" / ".lock"
    lock.mkdir()
    (lock / "pid").write_text(f"{os.getpid()}\n")
    before, tree = delivery.verbs(), delivery.tree()
    for args in (("uninstall", "--purge"), ("uninstall",), ("install",)):
        done = delivery.run(*args)
        assert done.code == REFUSED, args
        assert "läuft bereits" in done.err and "logs/.lock" in done.err
    assert delivery.verbs() == before
    assert delivery.tree() == tree
    assert (delivery.home / "secrets" / "secrets.env").is_file()
    assert (delivery.home / "config" / "installed").is_file()
    assert lock.is_dir()
