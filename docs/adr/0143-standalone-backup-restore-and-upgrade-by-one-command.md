---
adr: 0143
title: The standalone delivery is backed up, restored and upgraded by one command each
status: Accepted
date: 2026-11-22
deciders:
  - WilhelmSebastian
tags:
  - deployment
  - standalone
  - operations
  - security
supersedes: []
superseded_by: null
---

# ADR 0143: The standalone delivery is backed up, restored and upgraded by one command each

> Adds the three commands ADR 0138 left open. The add-on bundle is unchanged:
> inside the platform the platform draws the backups.

## Context

A standalone installation holds its state in one PostgreSQL (Flow and the
bundled identity provider), in volumes (keyring, certificate authority,
master key of the secret store, files, exports) and in two files of the
installation directory (settings, secrets). An operator needs one archive of
all of it, a restore on a second machine that never ends half done, and an
upgrade that says before it starts what breaks and ends on a running
installation when it fails. The host has the container runtime and nothing
else.

## Decision

1. **One archive, one checksum.** `flowctl backup` writes
   `flow-backup-<version>-<time>.tar.gz[.age]` and next to it the SHA-256 in
   the form of `sha256sum`. It holds the dump of the whole cluster
   (`pg_dumpall`, drawn by the running server), the volumes with keys and
   files, `config/install.env`, `config/compose.override.yml`,
   `secrets/secrets.env` and, where the installation has them, the CA file
   of an external issuer and the certificate and key of the operator for
   the edge (ADR 0140). The database is dumped first, the files are read
   after it; no service stops. The plain dump is staged in a directory
   below `secrets/` (0700) and never in the directory the archive goes to,
   which may be a share; the stage is removed at the end of the command,
   also when a signal ends it.
2. **The archive program runs in the Flow image.** `backup/archive.py`
   (standard library and the cryptography package of the image) packs,
   verifies and unpacks. Two action services of the compose file mount the
   volumes, without a network: `flow-backup-pack` read-only,
   `flow-backup-unpack` for writing. Verifying and reading single entries
   runs in a container that sees the directory of the archive only.
3. **Encrypted unless asked otherwise.** The archive holds every key and
   secret, so it is encrypted to public recipient keys in the age format,
   version 1, X25519 (`--recipient`, or `FLOW_BACKUP_RECIPIENTS` in the
   settings). Without a recipient the command stops; `--unencrypted` is the
   explicit way around. Private keys never belong on the machine; the
   identity file of a restore is mounted for reading and never copied. The
   age tool opens the archives as well.
4. **Restore reads everything before it writes anything.** A restore needs
   an empty place and the delivery of the version backed up. One pass over
   the whole archive checks the checksum, every entry (only files and
   directories below the known names) and the key material; an archive
   without keyring, certificate authority, master key or secrets is refused
   with "Schlüsselmaterial fehlt". Only then settings, secrets, volumes and
   the database are brought back and the services start. When a later step
   fails, everything brought back is removed again.
5. **The dump is loaded into the fresh cluster of the delivery.** That
   cluster holds the owner role and an empty database: the script drops the
   database and leaves out the one line that would create the role again,
   so the load runs with a stop at the first error.
6. **An upgrade is the new delivery unpacked over the installation.**
   `flowctl upgrade --version=X` requires that version in the directory and
   an older one installed. `install` refuses another version and names the
   command. Every installation keeps a copy of the delivery it runs
   (`config/delivery/`).
7. **Incompatible changes are data of the delivery.** `upgrade-notes.txt`
   lists them per version in German and English. Every line after the
   installed version up to the new one is printed before any change; when
   there is one the command stops until it is repeated with `--yes`.
8. **A failed upgrade ends on the version before, never on a migrated
   database.** Order: state of the migrations, backup, images by digest,
   restart with migrations, smoke test. When backup or images fail or the
   state cannot be read, nothing was changed. The state is one line per
   table that keeps applied migrations (`*_migrations` of Flow, the change
   log of the identity provider) in every database of the cluster, with a
   checksum over its rows. When the start or the smoke test fails, the kept
   delivery and the settings from before are put back, its database alone
   is started and the state is compared. Unchanged: the version before is
   started; if its smoke test passes, that is the way back without a
   restore. Changed, unreadable, or the version before does not start: the
   volumes are removed and the backup of step one is restored. The migration
   runner ignores applied versions it does not know, so the version before
   would start on a newer schema and the smoke test would not see it; the
   comparison is what keeps it from running there. The command exits 1 and
   says which case happened, or names the commands of the way back by hand;
   on a migrated database without a usable backup it stops the services
   first.
   - **The state of before the first restart is kept.** State, name of the
     archive and settings from before are written to `config/` before the
     restart and stay until the upgrade has ended, forward or on a way
     back. A run repeated after a cut-off compares against the kept state,
     not against the one it finds. Same: it starts afresh with a new
     backup. Different, unreadable or not kept: the database counts as
     migrated; no backup named after the version before is drawn over it,
     the way back uses the archive of the first run or, without one, stops
     the services and names the way back by hand.
   - **No volume goes before the backup has been read.** The archive is
     verified in full (checksum, every entry, with the identity given)
     right after it is drawn; when that fails the upgrade ends with nothing
     changed. It is verified again before the volumes are removed; when
     that fails the volumes stay. A restore writes settings and secrets
     next to their place and moves them only once the archive program
     succeeded.
9. **Protocol.** Each backup, restore and upgrade writes one line to
   `logs/operations.jsonl` (time, id, operation, result, version, archive
   with checksum) and never a secret.
10. **One at a time.** Install, backup, restore, upgrade and uninstall
    take a lock in the installation directory (`logs/.lock` with the
    process id); a second call is refused with exit status 3. The lock of
    a process that is gone does not hold. The lock knows the process id
    only: an id the system gives to another process holds it until that
    process ends (handbook).

## Consequences

- The backup is consistent per database at the time of the dump; a file
  written after the dump may be in the archive without a row that names it.
- A restore keeps host name and project of the installation backed up.
- An encrypted backup needs its identity for the automatic restore after a
  failed upgrade (`--identity`); without it the command names the way back
  by hand. The upgrade says so before it draws the backup.
- Without a recipient the backup an upgrade draws is unencrypted
  (`backups/`, 0700/0600) and stays on the machine; the upgrade says so
  before it draws it. The machine holds the same secrets in `secrets/` and
  in the volumes.
- Checksum and encryption prove no origin: the SHA-256 file guards against
  damage, and anyone can encrypt to a public recipient. Whoever can replace
  archive and checksum file delivers a valid archive with keys, settings
  and image pins of their own (`install.env` of the archive names the
  images that are started). Archives are restored from a trusted store
  only, and the checksum is kept apart from the archive. A signature of the
  archive is left to a follow-up.
- A restore from the backup after a migrated upgrade loses what was written
  between the backup and the failure; that is preferred to the version
  before running on a schema it does not know.
- The two archive services run as root with `CHOWN`, `DAC_OVERRIDE` (and
  `FOWNER` for the restore) and without a network; both are listed in
  `deploy/images/images.toml`.
- A passphrase-protected identity file and identities on standard input are
  not read.
- The command line is not a service of Flow: its protocol is the file in
  `logs/`, not a row of the audit chain. Taking the operator commands into
  the chain is left to a follow-up.

## Alternatives considered

- **Copy the data directory of PostgreSQL** — rejected: it needs a stopped
  server and breaks across major versions.
- **Pack on the host with `tar` and an encryption tool** — rejected: the
  host is only required to have the container runtime.
- **Load the dump with errors ignored** — rejected: a restore that passes
  over errors is a half restored state.
- **Fetch the new delivery from inside `flowctl`** — rejected: the program
  that upgrades would replace itself from the network; the operator unpacks
  a delivery whose origin was checked beforehand.

## References

- ADR 0138 (install and smoke test), ADR 0109 (standalone edition)
- ADR 0051 (master key of the secret store), ADR 0034 (Flow CA)
- `editions/standalone/docs/handbuch.md`
