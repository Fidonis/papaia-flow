"""``flowctl upgrade`` (FLO-21, SA-10) against a release made for the test."""

from __future__ import annotations

import hashlib
import json
import os
import re
import signal
import subprocess
import sys
from pathlib import Path

from harness import Delivery, age_key_pair

OK, FAILED, USAGE, REFUSED = 0, 1, 2, 3
# Exit status of the archive program for an archive it cannot open.
IDENTITY_MISSING = 12
NEW_IMAGE = "ghcr.io/fidonis/papaia-flow:0.2.0@sha256:" + "b" * 64
RENAMED = (
    "0.2.0|Die Einstellung FLOW_OLD heißt jetzt FLOW_NEW.|The setting FLOW_OLD is now FLOW_NEW."
)


def _release(delivery: Delivery, version: str = "0.2.0", *notes: str) -> None:
    """The delivery of a later version, unpacked over the installation."""
    (delivery.home / "VERSION").write_text(version + "\n")
    example = delivery.home / ".env.example"
    text = re.sub(
        r"^PAPAIA_FLOW_IMAGE=.*$", f"PAPAIA_FLOW_IMAGE={NEW_IMAGE}", example.read_text(), flags=re.M
    )
    example.write_text(text + "FLOW_NEW_SETTING=default\n")
    (delivery.home / "upgrade-notes.txt").write_text(
        "# version|Deutsch|English\n" + "\n".join(notes) + "\n"
    )
    compose = delivery.home / "docker-compose.yml"
    compose.write_text(compose.read_text() + "# delivery of the later version\n")


def _installed(delivery: Delivery) -> None:
    delivery.install()
    delivery.fill_volumes()


def _marker(delivery: Delivery) -> str:
    return (delivery.home / "config" / "installed").read_text()


def _settings(delivery: Delivery) -> str:
    return (delivery.home / "config" / "install.env").read_text()


def test_an_incompatible_change_is_named_before_the_upgrade_starts(delivery: Delivery) -> None:
    """FLO-21-A3 with a release made for the test (reading P9)."""
    _installed(delivery)
    _release(delivery, "0.2.0", RENAMED)
    before, settings = delivery.verbs(), _settings(delivery)
    done = delivery.run("upgrade", "--version=0.2.0")
    assert done.code == REFUSED
    assert "Die Einstellung FLOW_OLD heißt jetzt FLOW_NEW." in done.out
    assert "--yes" in done.err
    assert delivery.verbs() == before
    assert _settings(delivery) == settings
    assert not (delivery.home / "backups").exists()
    assert "version=0.1.0" in _marker(delivery)


def test_with_consent_the_change_is_named_first_and_the_upgrade_runs(delivery: Delivery) -> None:
    _installed(delivery)
    _release(delivery, "0.2.0", RENAMED)
    before = len(delivery.verbs())
    done = delivery.run("upgrade", "--version", "0.2.0", "--yes")
    assert done.code == OK, done.out + done.err
    assert done.out.index("FLOW_OLD heißt jetzt FLOW_NEW") < done.out.index("1/4")
    # State of the migrations (the databases, then each of the two), backup
    # (dump, pack), images, the workflows that halt, start in order, smoke test.
    verbs = delivery.verbs()[before:]
    assert verbs[:10] == ["exec", "exec", "exec", "exec", "run", "pull", "run", "up", "run", "up"]
    # Before any change the archive was read once in full.
    calls = delivery.calls()
    verified = next(index for index, call in enumerate(calls) if "verify" in call)
    assert verified < next(index for index, call in enumerate(calls) if "pull" in call)
    assert set(verbs[10:]) <= {"ps", "exec", "run"}
    # The one action of the smoke test: its check persons, created and removed.
    actions = [c[c.index("check-persons") + 1] for c in calls if "check-persons" in c]
    assert actions == ["remove", "create", "remove"]
    assert "version=0.2.0" in _marker(delivery)
    settings = _settings(delivery)
    assert f"PAPAIA_FLOW_IMAGE={NEW_IMAGE}" in settings
    assert "FLOW_NEW_SETTING=default" in settings
    assert "FLOW_PUBLIC_HOST=flow.example.com" in settings
    assert len(list((delivery.home / "backups").glob("flow-backup-0.1.0-*.tar.gz"))) == 1
    assert list((delivery.home / "logs").glob("smoke-*.jsonl"))
    assert (delivery.home / "config" / "delivery" / "VERSION").read_text().strip() == "0.2.0"
    assert "Rauchtest bestanden" in done.out
    # The running version is backed up with its own delivery, not the new one.
    pack = next(call for call in delivery.calls() if "flow-backup-pack" in call)
    kept = str(delivery.home / "config" / "delivery")
    assert pack[pack.index("--project-directory") + 1] == kept
    # A second call changes nothing.
    count = len(delivery.verbs())
    again = delivery.run("upgrade", "--version=0.2.0")
    assert again.code == OK
    assert len(delivery.verbs()) == count


def test_only_changes_between_the_two_versions_are_named(delivery: Delivery) -> None:
    _installed(delivery)
    _release(
        delivery,
        "0.2.0",
        "0.1.0|Schon enthalten.|Already there.",
        "0.3.0|Kommt später.|Comes later.",
    )
    done = delivery.run("upgrade", "--version=0.2.0")
    assert done.code == OK, done.out + done.err
    assert "Schon enthalten" not in done.out and "Kommt später" not in done.out
    assert "Keine inkompatiblen Änderungen" in done.out


def test_a_release_that_does_not_start_ends_on_the_version_before(delivery: Delivery) -> None:
    """FLO-21-A2: exit status not 0, the version before runs, smoke passes, way back named."""
    _installed(delivery)
    files = ("VERSION", "docker-compose.yml", ".env.example", "upgrade-notes.txt", "flowctl")
    before = {name: (delivery.home / name).read_bytes() for name in files}
    settings = _settings(delivery)
    tree = delivery.tree()
    _release(delivery)
    delivery.scenario(up_sequence=[1])
    done = delivery.run("upgrade", "--version=0.2.0")
    assert done.code == FAILED
    assert "Rückweg" in done.err
    assert "Die Ausgangsversion 0.1.0 läuft wieder" in done.err
    assert "Wiederherstellung war nicht nötig" in done.err
    assert "Rückweg 1 von 2" in done.err
    assert "Rauchtest bestanden" in done.out
    assert _operations(delivery)[-1]["result"] == "failed, version before runs unchanged"
    assert {name: (delivery.home / name).read_bytes() for name in files} == before
    assert _settings(delivery) == settings
    assert "version=0.1.0" in _marker(delivery) and "state=installed" in _marker(delivery)
    assert delivery.tree() == tree
    assert "down" not in delivery.verbs()
    # The archive drawn before the change is named.
    archive = next((delivery.home / "backups").glob("flow-backup-0.1.0-*.tar.gz"))
    assert archive.name in done.err


def test_a_failed_smoke_test_of_the_release_ends_on_the_version_before(delivery: Delivery) -> None:
    _installed(delivery)
    _release(delivery)
    # The API of the release answers wrongly once: its smoke test fails, the
    # one after the way back passes.
    program = delivery.bin / "docker"
    program.write_text(
        program.read_text().replace(
            'code = scenario["exec"].get(service, 0)',
            'code = scenario["exec"].get(service, 0)\n'
            '        if scenario.get("flaky") and service == "flow-api":\n'
            '            scenario["flaky"] -= 1\n'
            "            save()\n"
            "            sys.exit(1)",
        )
    )
    delivery.scenario(flaky=6)
    done = delivery.run("upgrade", "--version=0.2.0")
    assert done.code == FAILED
    assert "nicht bestanden" in done.out
    assert "Die Ausgangsversion 0.1.0 läuft wieder" in done.err
    assert "version=0.1.0" in _marker(delivery)


def test_when_the_version_before_does_not_start_either_it_is_restored(delivery: Delivery) -> None:
    _installed(delivery)
    settings, tree = _settings(delivery), delivery.tree()
    secrets = hashlib.sha256((delivery.home / "secrets" / "secrets.env").read_bytes()).hexdigest()
    _release(delivery)
    # The release fails, the database of the version before comes up
    # unchanged, its services do not.
    delivery.scenario(up_sequence=[1, 0, 1])
    done = delivery.run("upgrade", "--version=0.2.0")
    assert done.code == FAILED
    assert "Rückweg 2 von 2" in done.err
    assert "migriert" not in done.err
    assert "aus der Sicherung wiederhergestellt" in done.err
    assert "Die Ausgangsversion 0.1.0 läuft wieder" in done.err
    assert "down" in delivery.verbs()
    assert "CREATE DATABASE flow" in (delivery.bin / "restored.sql").read_text()
    assert delivery.tree() == tree
    assert _settings(delivery) == settings
    now = hashlib.sha256((delivery.home / "secrets" / "secrets.env").read_bytes()).hexdigest()
    assert now == secrets
    assert "version=0.1.0" in _marker(delivery)
    assert (delivery.home / "VERSION").read_text().strip() == "0.1.0"


def _ups(delivery: Delivery) -> list[list[str]]:
    """Every start the runtime was asked for, with what follows the verb."""
    return [call[call.index("up") :] for call in delivery.calls() if "up" in call]


def test_a_release_that_migrates_and_then_fails_is_restored_from_the_backup(
    delivery: Delivery,
) -> None:
    """BE-33: the version before never runs on a database the release has migrated."""
    _installed(delivery)
    settings, tree = _settings(delivery), delivery.tree()
    _release(delivery)
    starts = len(_ups(delivery))
    # The identity provider starts; then the services start, flow-control
    # migrates, and another service does not become ready.
    delivery.scenario(up_sequence=[0, 1], up_migrates=[False, True])
    done = delivery.run("upgrade", "--version=0.2.0")
    assert done.code == FAILED
    assert "hat die Datenbank bereits migriert" in done.err
    assert "Rückweg 2 von 2" in done.err
    assert "Rückweg 1 von 2" not in done.err
    assert "nicht nötig" not in done.err and "unverändert" not in done.err
    last = _operations(delivery)[-1]
    assert last["result"] == "failed, version before restored from the backup"
    assert "database migrated" in last["detail"]
    # Between the failure and the removal of the volumes only the database
    # was started: no service of the version before saw the migrated state.
    calls = delivery.calls()
    down = next(index for index, call in enumerate(calls) if "down" in call)
    before_down = [call[call.index("up") :] for call in calls[:down] if "up" in call][starts:]
    assert [start[-1] for start in before_down] == ["flow-idp", "--remove-orphans", "flow-db"]
    assert "--volumes" in calls[down]
    assert "CREATE DATABASE flow" in (delivery.bin / "restored.sql").read_text()
    assert delivery.scenario()["migrations"].endswith("of the installed version")
    assert delivery.tree() == tree
    assert _settings(delivery) == settings
    assert "version=0.1.0" in _marker(delivery)
    assert (delivery.home / "VERSION").read_text().strip() == "0.1.0"
    assert "Rauchtest bestanden" in done.out


def test_a_migrated_database_without_the_identity_stops_the_services(
    delivery: Delivery, tmp_path: Path
) -> None:
    """Encrypted backup, no identity: no way back 1 on a migrated database either."""
    _installed(delivery)
    _, recipient = age_key_pair(tmp_path)
    settings = delivery.home / "config" / "install.env"
    settings.write_text(settings.read_text() + f"FLOW_BACKUP_RECIPIENTS={recipient}\n")
    _release(delivery)
    starts = len(_ups(delivery))
    delivery.scenario(up_sequence=[0, 1], up_migrates=[False, True])
    done = delivery.run("upgrade", "--version=0.2.0")
    assert done.code == FAILED
    assert "hat die Datenbank bereits migriert" in done.err
    assert "Rückweg 1 von 2" not in done.err and "Rückweg 2 von 2" not in done.err
    assert "unverändert" not in done.err
    archive = next((delivery.home / "backups").glob("flow-backup-0.1.0-*.tar.gz.age"))
    assert f"./flowctl restore {archive} --identity=DATEI" in done.err
    assert "uninstall --purge" in done.err
    assert "Die Dienste sind gestoppt" in done.err
    # The services are stopped, the volumes stay; nothing of the version
    # before was started but its database.
    downs = [call for call in delivery.calls() if "down" in call]
    assert len(downs) == 1 and "--volumes" not in downs[0]
    assert [start[-1] for start in _ups(delivery)[starts:]][2:] == ["flow-db"]
    assert _operations(delivery)[-1]["result"] == "failed, database migrated, services stopped"
    assert "version=0.1.0" in _marker(delivery)


def test_a_state_of_the_migrations_that_cannot_be_read_counts_as_changed(
    delivery: Delivery,
) -> None:
    _installed(delivery)
    _release(delivery)
    # The release fails, and so does the database of the version before.
    delivery.scenario(up_sequence=[1, 1])
    done = delivery.run("upgrade", "--version=0.2.0")
    assert done.code == FAILED
    assert "lässt sich nicht feststellen" in done.err
    assert "Rückweg 1 von 2" not in done.err
    assert "Rückweg 2 von 2" in done.err


def test_without_a_readable_state_of_the_migrations_nothing_is_changed(
    delivery: Delivery,
) -> None:
    _installed(delivery)
    settings = _settings(delivery)
    _release(delivery)
    starts = len(_ups(delivery))
    delivery.scenario(state=2)
    done = delivery.run("upgrade", "--version=0.2.0")
    assert done.code == FAILED
    assert "läuft unverändert" in done.err
    assert len(_ups(delivery)) == starts
    assert _settings(delivery) == settings
    assert "version=0.1.0" in _marker(delivery)
    assert _operations(delivery)[-1]["result"] == "failed, nothing changed"


def test_the_upgrade_says_before_it_starts_what_its_backup_means(
    delivery: Delivery, tmp_path: Path
) -> None:
    _installed(delivery)
    _release(delivery)
    done = delivery.run("upgrade", "--version=0.2.0")
    assert done.code == OK, done.out + done.err
    hint = "unverschlüsselt in backups/"
    assert hint in done.out and "bleibt dort" in done.out
    assert done.out.index(hint) < done.out.index("1/4")
    assert "--identity" not in done.out

    other = Delivery(delivery.home, delivery.bin, delivery.env)
    identity, recipient = age_key_pair(tmp_path)
    settings = other.home / "config" / "install.env"
    settings.write_text(settings.read_text() + f"FLOW_BACKUP_RECIPIENTS={recipient}\n")
    _release(other, "0.3.0")
    done = other.run("upgrade", "--version=0.3.0")
    assert done.code == OK, done.out + done.err
    assert "ohne --identity=DATEI" in done.out
    assert done.out.index("ohne --identity=DATEI") < done.out.index("1/4")
    assert "unverschlüsselt" not in done.out
    _release(other, "0.4.0")
    done = other.run("upgrade", "--version=0.4.0", f"--identity={identity}")
    assert done.code == OK, done.out + done.err
    assert "ohne --identity" not in done.out and "unverschlüsselt" not in done.out


def test_an_upgrade_is_refused_while_another_command_runs(delivery: Delivery) -> None:
    _installed(delivery)
    _release(delivery)
    before = delivery.verbs()
    lock = delivery.home / "logs" / ".lock"
    lock.mkdir(parents=True)
    (lock / "pid").write_text(f"{os.getpid()}\n")
    done = delivery.run("upgrade", "--version=0.2.0")
    assert done.code == REFUSED
    assert "läuft bereits" in done.err and str(os.getpid()) in done.err
    assert delivery.verbs() == before
    assert lock.is_dir()
    # The lock of a process that is gone does not hold.
    gone = subprocess.run(  # noqa: S603 - the interpreter of the test with a fixed program
        [sys.executable, "-c", "import os; print(os.getpid())"],
        capture_output=True,
        text=True,
        check=True,
    )
    (lock / "pid").write_text(gone.stdout)
    done = delivery.run("upgrade", "--version=0.2.0")
    assert done.code == OK, done.out + done.err
    assert not lock.exists()


def _operations(delivery: Delivery) -> list[dict[str, str]]:
    path = delivery.home / "logs" / "operations.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()]


def test_when_nothing_starts_the_way_back_by_hand_is_named(delivery: Delivery) -> None:
    _installed(delivery)
    _release(delivery)
    delivery.scenario(up=1)
    done = delivery.run("upgrade", "--version=0.2.0")
    assert done.code == FAILED
    archive = next((delivery.home / "backups").glob("flow-backup-0.1.0-*.tar.gz"))
    assert f"./flowctl restore {archive}" in done.err
    assert "uninstall --purge" in done.err


def test_images_that_cannot_be_loaded_change_nothing(delivery: Delivery) -> None:
    _installed(delivery)
    settings = _settings(delivery)
    _release(delivery)
    before = len(delivery.verbs())
    delivery.scenario(pull=1)
    done = delivery.run("upgrade", "--version=0.2.0")
    assert done.code == FAILED
    assert delivery.verbs()[before:] == ["exec", "exec", "exec", "exec", "run", "pull"]
    assert not list((delivery.home / "config").glob("install.env.before-upgrade*"))
    assert _settings(delivery) == settings
    assert "version=0.1.0" in _marker(delivery)
    assert "läuft unverändert" in done.err


def _archives(delivery: Delivery) -> list[Path]:
    found = sorted((delivery.home / "backups").glob("flow-backup-*.tar.gz*"))
    return [path for path in found if not path.name.endswith(".sha256")]


def _open_upgrade(delivery: Delivery) -> Path:
    return delivery.home / "config" / "install.env.before-upgrade"


def _cut_off(delivery: Delivery, *, migrated: bool) -> Path:
    """A first run that is killed while the release starts; returns its archive."""
    if migrated:
        # The identity provider starts; the services migrate, then the command dies.
        delivery.scenario(
            up_sequence=[0, 1],
            up_migrates=[False, True],
            kill={"verb": "up", "skip": 1, "signal": signal.SIGKILL},
        )
    else:
        delivery.scenario(up_sequence=[1], kill={"verb": "up", "signal": signal.SIGKILL})
    first = delivery.run("upgrade", "--version=0.2.0")
    assert first.code == -signal.SIGKILL, first.out + first.err
    assert _open_upgrade(delivery).is_file()
    assert ("of the release" in delivery.scenario()["migrations"]) is migrated
    archives = _archives(delivery)
    assert len(archives) == 1
    delivery.scenario(up_sequence=[], up_migrates=[])
    return archives[0]


def test_a_cut_off_upgrade_that_had_migrated_is_never_followed_by_the_version_before(
    delivery: Delivery,
) -> None:
    """The state of before the first restart decides, not the one a repeated run finds."""
    _installed(delivery)
    settings, tree = _settings(delivery), delivery.tree()
    _release(delivery)
    archive = _cut_off(delivery, migrated=True)
    delivery.scenario(up_sequence=[1])
    done = delivery.run("upgrade", "--version=0.2.0")
    assert done.code == FAILED
    assert "Rückweg 1 von 2" not in done.err
    assert "unverändert" not in done.err and "nicht nötig" not in done.err
    assert "hat die Datenbank bereits migriert" in done.err
    assert "Rückweg 2 von 2" in done.err and archive.name in done.err
    last = _operations(delivery)[-1]
    assert last["result"] == "failed, version before restored from the backup"
    assert "database migrated" in last["detail"] and archive.name in last["detail"]
    # No second archive named after the version before over the migrated database.
    assert _archives(delivery) == [archive]
    assert delivery.scenario()["migrations"].endswith("of the installed version")
    assert delivery.tree() == tree
    assert _settings(delivery) == settings
    assert "version=0.1.0" in _marker(delivery)
    assert not _open_upgrade(delivery).exists()


def test_a_repeated_run_over_a_migrated_database_draws_no_second_backup(
    delivery: Delivery,
) -> None:
    _installed(delivery)
    _release(delivery)
    archive = _cut_off(delivery, migrated=True)
    done = delivery.run("upgrade", "--version=0.2.0")
    assert done.code == OK, done.out + done.err
    assert _archives(delivery) == [archive]
    assert f"Sicherung von vor dem Upgrade: {archive}" in done.out
    assert "bereits migriert" in done.out
    assert "version=0.2.0" in _marker(delivery)
    assert not list((delivery.home / "config").glob("install.env.before-upgrade*"))
    assert archive.name in _operations(delivery)[-1]["detail"]


def test_a_cut_off_upgrade_that_had_not_migrated_starts_afresh(delivery: Delivery) -> None:
    _installed(delivery)
    _release(delivery)
    first = _cut_off(delivery, migrated=False)
    delivery.scenario(up_sequence=[1])
    done = delivery.run("upgrade", "--version=0.2.0")
    assert done.code == FAILED
    # The database is as it was: the version before runs on it, and the
    # backup of this run is a backup of the version before.
    assert "Rückweg 1 von 2" in done.err
    assert not _open_upgrade(delivery).exists()
    assert first in _archives(delivery)


def test_an_open_upgrade_without_its_recorded_state_counts_as_migrated(
    delivery: Delivery,
) -> None:
    _installed(delivery)
    settings = _settings(delivery)
    secrets = (delivery.home / "secrets" / "secrets.env").read_bytes()
    _release(delivery)
    _open_upgrade(delivery).write_text(settings)
    (delivery.home / "config" / "install.env").write_text(
        settings.replace("papaia-flow:0.1.0@", "papaia-flow:0.2.0@")
    )
    # Images that cannot be loaded: the settings from before are in force
    # again and the upgrade stays open.
    delivery.scenario(pull=1)
    done = delivery.run("upgrade", "--version=0.2.0")
    assert done.code == FAILED
    assert "läuft unverändert" not in done.err
    assert _settings(delivery) == settings
    assert _open_upgrade(delivery).is_file()
    # The release fails: nothing tells that the database is as it was.
    delivery.scenario(pull=0, up_sequence=[1])
    done = delivery.run("upgrade", "--version=0.2.0")
    assert done.code == FAILED
    assert "Rückweg 1 von 2" not in done.err and "Rückweg 2 von 2" not in done.err
    assert "unverändert" not in done.err
    assert "Die Dienste sind gestoppt" in done.err
    assert not _archives(delivery)
    downs = [call for call in delivery.calls() if "down" in call]
    assert len(downs) == 1 and "--volumes" not in downs[0]
    assert (delivery.home / "secrets" / "secrets.env").read_bytes() == secrets
    assert _operations(delivery)[-1]["result"] == "failed, migrations unknown, services stopped"


def _encrypting(delivery: Delivery, tmp_path: Path) -> Path:
    """Backups go to a recipient; returns the identity that opens them."""
    identity, recipient = age_key_pair(tmp_path)
    settings = delivery.home / "config" / "install.env"
    settings.write_text(settings.read_text() + f"FLOW_BACKUP_RECIPIENTS={recipient}\n")
    return identity


def test_a_backup_the_identity_does_not_open_stops_the_upgrade_before_any_change(
    delivery: Delivery, tmp_path: Path
) -> None:
    _installed(delivery)
    _encrypting(delivery, tmp_path)
    other, _ = age_key_pair(tmp_path, "other.txt")
    settings, tree = _settings(delivery), delivery.tree()
    secrets = (delivery.home / "secrets" / "secrets.env").read_bytes()
    _release(delivery)
    starts, before = len(_ups(delivery)), len(delivery.verbs())
    delivery.scenario(up_sequence=[0, 1], up_migrates=[False, True])
    done = delivery.run("upgrade", "--version=0.2.0", f"--identity={other}")
    assert done.code == FAILED
    assert "lässt sich mit der Identitätsdatei nicht öffnen" in done.err
    assert "läuft unverändert" in done.err
    assert not {"down", "pull", "up"} & set(delivery.verbs()[before:])
    assert len(_ups(delivery)) == starts
    assert (delivery.home / "secrets" / "secrets.env").read_bytes() == secrets
    assert _settings(delivery) == settings
    assert delivery.tree() == tree
    assert not _open_upgrade(delivery).exists()
    assert _operations(delivery)[-1]["result"] == "failed, nothing changed"


def test_the_way_back_keeps_the_volumes_when_the_backup_does_not_open(
    delivery: Delivery, tmp_path: Path
) -> None:
    _installed(delivery)
    identity = _encrypting(delivery, tmp_path)
    tree = delivery.tree()
    secrets = (delivery.home / "secrets" / "secrets.env").read_bytes()
    _release(delivery)
    # The archive opens right after it was drawn and no more at the way back.
    delivery.scenario(
        up_sequence=[0, 1], up_migrates=[False, True], archive={"verify": [0, IDENTITY_MISSING]}
    )
    done = delivery.run("upgrade", "--version=0.2.0", f"--identity={identity}")
    assert done.code == FAILED
    assert "Rückweg 1 von 2" not in done.err and "Rückweg 2 von 2" not in done.err
    assert "Die Dienste sind gestoppt" in done.err and "uninstall --purge" in done.err
    downs = [call for call in delivery.calls() if "down" in call]
    assert len(downs) == 1 and "--volumes" not in downs[0]
    assert delivery.tree() == tree
    assert (delivery.home / "secrets" / "secrets.env").read_bytes() == secrets
    assert _operations(delivery)[-1]["result"] == "failed, database migrated, services stopped"


def test_unmigrated_data_stay_when_the_version_before_does_not_start_and_the_backup_does_not_open(
    delivery: Delivery, tmp_path: Path
) -> None:
    _installed(delivery)
    identity = _encrypting(delivery, tmp_path)
    tree = delivery.tree()
    _release(delivery)
    delivery.scenario(up_sequence=[1, 0, 1], archive={"verify": [0, IDENTITY_MISSING]})
    done = delivery.run("upgrade", "--version=0.2.0", f"--identity={identity}")
    assert done.code == FAILED
    assert "down" not in delivery.verbs()
    assert delivery.tree() == tree
    assert _operations(delivery)[-1]["result"] == "failed, version before does not run"


def test_a_way_back_that_cannot_read_the_archive_leaves_settings_and_secrets(
    delivery: Delivery,
) -> None:
    _installed(delivery)
    settings = _settings(delivery)
    secrets = (delivery.home / "secrets" / "secrets.env").read_bytes()
    _release(delivery)
    # The archive verifies; reading the secrets from it fails afterwards.
    delivery.scenario(
        up_sequence=[0, 1], up_migrates=[False, True], archive={"show": [IDENTITY_MISSING]}
    )
    done = delivery.run("upgrade", "--version=0.2.0")
    assert done.code == FAILED
    assert "Rückweg 2 von 2" not in done.err and "uninstall --purge" in done.err
    assert (delivery.home / "secrets" / "secrets.env").read_bytes() == secrets
    assert _settings(delivery) == settings
    assert not list((delivery.home / "secrets").glob("*.new"))


def test_upgrade_checks_version_and_delivery(delivery: Delivery) -> None:
    _installed(delivery)
    before = delivery.verbs()
    for args in ((), ("--version",), ("--version=latest",), ("--version=0.2.0", "--force")):
        assert delivery.run("upgrade", *args).code == USAGE, args
    # The delivery in the directory is still the installed one.
    other = delivery.run("upgrade", "--version=0.2.0")
    assert other.code == REFUSED
    assert "0.1.0" in other.err
    _release(delivery, "0.0.9")
    assert delivery.run("upgrade", "--version=0.0.9").code == REFUSED
    (delivery.home / "upgrade-notes.txt").unlink()
    (delivery.home / "VERSION").write_text("0.2.0\n")
    assert delivery.run("upgrade", "--version=0.2.0").code == REFUSED
    assert delivery.verbs() == before


def test_upgrade_needs_an_installation(delivery: Delivery) -> None:
    assert delivery.run("upgrade", "--version=0.2.0").code == REFUSED
    assert delivery.verbs() == []


def test_install_does_not_replace_another_version(delivery: Delivery) -> None:
    _installed(delivery)
    _release(delivery)
    before = delivery.verbs()
    done = delivery.run("install")
    assert done.code == REFUSED
    assert "./flowctl upgrade --version=0.2.0" in done.err
    assert delivery.verbs() == before


def test_install_keeps_the_delivery_it_runs_for_the_way_back(delivery: Delivery) -> None:
    delivery.install()
    kept = delivery.home / "config" / "delivery"
    for name in ("flowctl", "VERSION", "docker-compose.yml", ".env.example", "backup/archive.py"):
        assert (kept / name).read_bytes() == (delivery.home / name).read_bytes(), name
    assert delivery.run("uninstall", "--purge").code == OK
    assert not kept.exists()


def test_an_upgrade_gives_an_installation_without_roles_the_person_roles(
    delivery: Delivery,
) -> None:
    """FLO-17, FLOW-093: an installation made before the person roles gets
    them with the upgrade, without a step by hand. The upgrade runs the setup
    of the identity provider (``flow-idp setup`` creates the roles and gives
    ``flow-admin`` to the first administrator) before the services start, and
    its smoke test checks the roles by name."""
    _installed(delivery)
    _release(delivery, "0.2.0")
    before = len(delivery.calls())
    delivery.scenario(
        check_roles=1,
        check_roles_output="ERROR realm flow: realm role flow-member is missing (FLO-35)\n",
    )
    done = delivery.run("upgrade", "--version=0.2.0")
    calls = delivery.calls()[before:]
    setup = [i for i, c in enumerate(calls) if c[-1:] == ["flow-idp-setup"] and "run" in c]
    roles = [i for i, c in enumerate(calls) if "check-roles" in c]
    assert setup, calls
    # The release's setup runs before the first check of the roles.
    assert roles and setup[0] < roles[0]
    # A missing role fails the smoke of the upgrade, which ends on the version before.
    assert done.code == FAILED
    assert "realm role flow-member is missing" in done.out + done.err


def test_the_workflows_that_halt_are_named_before_anything_restarts(delivery: Delivery) -> None:
    """Issue 206: the image of the new version names the live workflows that
    halt at a changed building block; the list stands before the restart and
    the upgrade goes on."""
    _installed(delivery)
    _release(delivery)
    delivery.scenario(halting="rechnung-ablegen\tfiles/write_file@1, docs/csv_read@1\n")
    done = delivery.run("upgrade", "--version=0.2.0")
    assert done.code == OK, done.out + done.err
    assert "rechnung-ablegen: files/write_file@1, docs/csv_read@1" in done.out
    assert done.out.index("rechnung-ablegen") < done.out.index("3/4")
    # Asked of the image of the new version, without starting a service for it.
    asked = next(c for c in delivery.calls() if "papaia_flow_services.upgrade_check" in c)
    assert "--no-deps" in asked
    assert asked[asked.index("--project-directory") + 1] == str(delivery.home)
    calls = delivery.calls()
    assert calls.index(asked) > next(i for i, c in enumerate(calls) if "pull" in c)
    assert "version=0.2.0" in _marker(delivery)


def test_without_halting_workflows_the_upgrade_says_so(delivery: Delivery) -> None:
    _installed(delivery)
    _release(delivery)
    done = delivery.run("upgrade", "--version=0.2.0")
    assert done.code == OK, done.out + done.err
    assert "Kein laufender Ablauf hält wegen eines geänderten Bausteins an." in done.out


def test_a_list_that_cannot_be_drawn_does_not_stop_the_upgrade(delivery: Delivery) -> None:
    _installed(delivery)
    _release(delivery)
    delivery.scenario(halting_code=1)
    done = delivery.run("upgrade", "--version=0.2.0")
    assert done.code == OK, done.out + done.err
    assert "ließ sich vorab nicht prüfen" in done.out
    assert "version=0.2.0" in _marker(delivery)

