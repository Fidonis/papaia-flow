---
adr: 0182
title: The erasure journal is written by the journal service flow-lifecycle
status: Proposed
date: 2026-11-30
deciders:
  - marko-boehm
tags:
  - operations
  - backup
  - privacy
  - suite
supersedes: []
superseded_by: null
---

# ADR 0182: The erasure journal is written by the journal service flow-lifecycle

> Amends ADR 0160 (restore in the stack): who writes the erasure journal and
> under which name. Requirements RE-06, PLT-66; the core's contract of the
> journals of its modules (core 1.10.0, "Each module reaches its own journal
> alone").

## Context

Since core 1.10.0 each add-on reaches its own erasure journal alone. The
core creates `<add-on>.jsonl` at its backup target (empty, mode 0600, owned
by the account that owns the core's configuration) and binds that one file
read-write into the writer services of the add-on, at
`/var/lib/papaia-backup/erasure-journal/<add-on>.jsonl` inside an empty
folder of their own. Writer services are the services of the reserved
actions `erasure-replay` and `person-erase` and the service behind the
add-on's `exposes` entry of kind `me`; they must run as that account. The
compatibility gate refuses, even with `--force`, an add-on whose own compose
file mounts `PAPAIA_BACKUP_DIR` or anything under `erasure-journal`.

Flow wrote the journal from flow-control (every deletion of personal data and
every revocation of a delegation, before it commits) and replayed it from
flow-lifecycle, both through a mount of the whole folder
`$PAPAIA_BACKUP_DIR/erasure-journal`, as `flow.jsonl`. The gate refuses that
bundle. flow-control is no writer service in the core's sense, and it cannot
become one: it runs as uid 10001 with its own keys, volumes and the
certificates the core issues for that uid, so it cannot run as the account of
the core's configuration.

## Decision

1. **The journal is named after the add-on.** The module of the journal is
   `papaia-flow` (`erasure_journal.MODULE`): the file is `papaia-flow.jsonl`
   and every line names that module, as the core's check of the folder
   expects.
2. **flow-lifecycle is the journal service.** The service of the action
   `erasure-replay` runs, besides the actions, as the long-running process
   `flow-lifecycle journal` (`papaia_flow_services.journal_service`), as the
   account of the core's configuration (`user:
   "${PAPAIA_FLOW_JOURNAL_UID:-1000}:10001"`; `addon install` takes the
   variable from `UID` of the core's `.env`) and in the group of the Flow
   services. It holds the
   installation key `erasure-hmac`, the local copy (`papaia-erasure`) and the
   journal file the core binds into it, and writes every line through the
   kit's writer. No network: the way in is a Unix socket in the volume
   `flow-journal`, which only flow-lifecycle and flow-control mount; the
   socket is writable by the group, the folder only by the journal service.
3. **flow-control hands its lines over.** With `FLOW_ERASURE_SOCKET` set,
   flow-control's writer is the client of the journal service: one
   connection per line, the answer carries the `seq` and the
   `papaia.audit/1` rows of the kit, which flow-control stores and forwards
   in the transaction of the deletion as before. The rules of ADR 0160 hold
   unchanged: no line, no deletion; the line of a revocation waits in the
   database while the journal service does not answer, and flow-control
   writes it through the service later. flow-control no longer gets the key,
   the local copy or anything of the backup target, and starts after the
   journal service is healthy.
4. **The replay stays where it was.** `erasure-replay` runs in the same
   service, with the key, the local copy and the journal file, and the
   database through the owner password and the CA bundle of the suite PKI,
   which flow-pki-init copies for that account. `post-restore`, which writes
   the delegation key flow-control reads (uid 10001), moves to its own action
   service `flow-post-restore` (uid 10001, owner password only).
5. **The bundle mounts nothing of the backup target** and no longer asks for
   `PAPAIA_BACKUP_DIR`. `flow-api`, the service behind the `me` entry, gets
   the file from the core as well; it writes no line and, as uid 10001,
   cannot open the file.

## Consequences

- **Positive**: the compatibility gate of core 1.10.0 passes, the journal of
  Flow is the only one Flow can write, and the key and the journal are in one
  process without a network instead of the busiest one.
- **Positive**: while the backup target is away the lines wait in the local
  copy (the kit's model); the journal service delivers them with the next
  line, every five minutes and before a replay.
- **Negative**: one more long-running service, which runs as the account of
  the core's configuration, not as a dedicated uid; it has no network and no
  capability, and mounts only its key folder, the local copy and the socket
  folder.
- **Negative**: a deletion now waits for one round trip over the socket; an
  unanswered journal service stops deletions as an unwritable journal did.
- **Neutral**: an installation of a pre-release with `flow.jsonl` and the
  applied `seq` of the module `flow` starts a new journal `papaia-flow`; no
  release carried the old name.

## Alternatives considered

- **Let flow-api write the journal** (the service behind the `me` entry) —
  rejected: flow-api faces the network, would have to hold the key, run as
  the core's account and receive the lines of flow-control over a new
  channel.
- **Declare `person-erase` on flow-control** to get the file bound into it —
  rejected: flow-control cannot run as the core's account (item 2 of the
  context), and the action would be declared for its mount, not for what it
  does.
- **Write only the local copy in flow-control and deliver it from
  flow-lifecycle** — rejected: the local copy would be shared between two
  accounts, and the kit writes its files for its own account only.

## Verification

- `packages/flow-services/tests/test_journal_service.py` (a line through the
  socket into a journal folder as the core lays it out, the rows of the kit,
  refused and unavailable answers, the socket's mode, the choice of the
  writer from the environment).
- `deploy/tests/test_erasure_journal_contract_static.py` (no mount of the
  backup target, the writer services of the manifest, the account and the
  volumes of the journal service, flow-control's way to it).
- `packages/flow-services/tests/test_stack_restore.py`,
  `packages/flow-services/tests/test_stack_restore_db.py` (the replay of
  `papaia-flow.jsonl`).
- The core's own check `lib.erasure_journal.compose_problems` and the
  compatibility gate of core 1.10.0 over the bundle, and the add-on smoke
  test with the core's journal override.
