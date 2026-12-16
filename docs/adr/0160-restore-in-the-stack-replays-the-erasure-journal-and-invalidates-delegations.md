---
adr: 0160
title: Restore in the stack replays the erasure journal and invalidates delegations
status: Accepted
date: 2026-11-22
deciders:
  - WilhelmSebastian
tags:
  - operations
  - backup
  - delegation
  - privacy
supersedes: []
superseded_by: null
---

# ADR 0160: Restore in the stack replays the erasure journal and invalidates delegations

> Backup, restore and upgrade of Flow as an add-on of the platform (FL-43;
> FLO-50, PLT-66; RE-06, RE-65; SA-11 and FLO-50-A1 in the wording of Ä-22).
> Builds on ADR 0137 (delegation `flow.run`), ADR 0047 (block protocol) and
> ADR 0132 (audit in the stack). Standalone (ADR 0143) is unchanged.

## Context

In the stack the core takes the backup and runs the restore. Three things
must hold for Flow afterwards: the backup holds everything Flow needs and
names it in the manifest (FLO-50-A4); nothing deleted after the restore point
comes back (PLT-66, RE-06); and delegations from the restore point are
invalid, while the person, not the operator, makes a halted run continue
(ISB-P05, Ä-22). The core offers contract generation 13 (`volumes[]` with
`backup: include|exclude`) and 14 (reserved actions `erasure-replay` and
`post-restore`, run by `restore` and `rollback` before the add-on starts).

## Decision

1. **What a backup takes.** The manifest requires generation 14 and lists
   every volume of the compose project under `volumes:` with a reason:
   database (`flow-pgdata`), keyring of the secret store and certificate
   authority (`flow-pki`), file store (`flow-files`), outbox of the
   federation (`flow-federation`), block protocol, SIEM spool and egress
   targets go into every restore point. `flow-prometheus` (metrics),
   `flow-delegation-key` ("Vollmachten gelten nach Wiederherstellung nicht")
   and `papaia-erasure` (local copy of the journal) never do. A static test
   keeps the list equal to the compose file. The two volumes that never go
   into a backup keep the name Compose gives them (no `name:`): the core's
   backup resolves an add-on volume as `<project>_<key>` and recognises a
   key volume found by the project label by the suffix `_<key>`, so an
   explicit name would hide the delegation key from that check. The block protocol is restored
   with the database, so a restore by the core does not trigger the hold of
   ADR 0047; the journal below takes its place in the stack.
2. **Erasure journal.** flow-control writes one line through the kit's
   writer (`papaia_kit.erasure.ErasureJournal`) to
   `$PAPAIA_BACKUP_DIR/erasure-journal/flow.jsonl` before a deletion
   commits: `run:<id>` (`erase`, a run erased on request), `person`
   (`erase_subject`, a person erased on request), `notifications`
   (`erase_subject`, the person deletes their notifications in the personal
   area) and `delegation:<uuid>` (`revoke`, a delegation ended other than by
   a restore). A line holds the reference and `subject_ref` =
   HMAC(`erasure-hmac`, sub), never content or the `sub` (PLT-66-A3). Any
   other reference is refused. The applied `seq` lives in
   `flow_api.erasure_applied` (migration `0036_erasure_applied.sql`) and is
   stored in the transaction of the deletion. flow-pki-init copies the
   installation key `erasure-hmac` of the core into flow-control's directory.
   A journal that cannot be written fails the deletion (fail closed: nothing
   is deleted that a restore would bring back). A revocation of a delegation
   does not fail: a person, a lock or an emergency stop must end it. When
   the local copy cannot be written, the line waits in
   `flow_api.erasure_parked`, in the transaction of the revocation; the
   waiting line names the delegation, never the person (PLT-66-A3), and the
   person's HMAC is computed from the delegation when the line is written;
   each
   round of flow-control writes the waiting lines in order with their
   applied `seq`, and flow-control's `/readyz` fails (`erasure_journal`)
   while one waits. A restore taken meanwhile cannot bring the delegation
   back in use: `post-restore` ends every delegation of the restore point.
   The audit rows of the kit are taken per call before any await, so each
   goes into the transaction of its own line.
3. **`erasure-replay`.** The service `flow-lifecycle` (profile `actions`,
   database network only) sees of the keys of `flow-pki` only its own
   directory `lifecycle`, which flow-pki-init fills with `erasure-hmac`
   alone: no master key of the secret store, no key or identity of the
   identity provider, no password of another role and no signing key (the
   governance entries of the actions are hash-chained rows, signed by the
   anchor of flow-control later). Besides it gets the local copy of the
   journal, the backup target, the delegation key and, read-only, the suite
   PKI directory of flow-control, of which it reads only `ca.crt` to verify
   the database (that directory also holds flow-control's TLS key; a
   directory of its own from the suite PKI is listed under Open). It
   migrates the schemas, takes the leadership while
   no other part of Flow runs, reads target, local copy and mirror, and
   applies every line after the applied `seq` in order: the run is erased
   again (cancelled first if it was restored unfinished), the delegation
   ends and the person's runs halt as after a revocation, the person's
   deliveries, address, preferences and rate bucket are deleted (persons
   found by matching `subject_ref`). A target that cannot be read, a damaged
   journal or a gap fails the action, and the core keeps Flow down.
4. **`post-restore`.** A new delegation key replaces the one in
   `flow-delegation-key` (atomic, mode 0600); every active delegation ends
   without material with reason `restore`; every unfinished person run halts
   with `identity_revoked` and the new mark `identity_hold = 'restore'`
   (migration `0020_restore_hold.sql`): a running or waiting run pauses, a
   queued run or one waiting for a sign-in keeps its state and is not
   assigned, a run waiting for a review keeps its question. Service-account
   runs go on. Ending the offline sessions at the identity provider and the
   realm's "not before" stay with the core's own post-restore.
5. **The person continues.** When the person grants a new delegation, the
   holder releases their runs with the restore mark
   (`release_after_restore`); a release that fails after the grant has
   committed leaves the grant in force, and the next round of flow-control
   releases every marked run whose person holds an active delegation
   (`release_granted`): the mark and the error class are cleared, and
   a paused run runs again unless restricted or under a kill switch. It
   re-enters the step it halted at, as after a kill switch. A revocation
   after the restore clears the mark, so that hold is final again (ADR 0137
   decision 6). A run that the restore did not halt (one waiting for a
   review, whose question an operator resolves before the person grants
   again) reaches its next step with the delegation ended by the restore:
   the holder answers `restore_revoked` when the person's latest delegation
   ended with reason `restore`, and the step halts the run with
   `identity_revoked` and the same mark (`hold_revoked(restore=True)`), so
   the person's new grant releases it too.
6. **Audit.** Each action writes one governance entry,
   `restore.erasure_replayed` (event `erasure_replayed`) or
   `restore.post_restore_applied` (event `post_restore_applied`), with the
   correlation id the core passes in `PAPAIA_CORRELATION_ID`; every ended
   delegation is a `run_delegation.revoked` entry; the journal writes its
   own `erasure_journaled` rows. In the stack each becomes one
   `papaia.audit/1` row; none names content or the person in clear.

## Consequences

- An installation of the platform needs `PAPAIA_BACKUP_DIR` and the
  installation key `erasure-hmac` of the core; without them the compose
  project does not start (fail closed). The add-on needs a core with
  contract generation 14.
- A released run re-enters the step it halted at, as after a kill switch; a
  timer wait begins again.
- The upgrade (FLO-50-A2/A3) keeps the behaviour of the core and of
  ADR 0143: migrations forward at the start of flow-control, runs end on
  their start version; nothing in this ADR changes it.

- `erasure-replay` runs the retention purge once after the journal
  (PLT-66): a payload whose retention ended after the restore point is
  erased, with its envelopes and artifacts, before the first request rather
  than with the first hourly sweep. The governance entry
  `restore.erasure_replayed` counts it as `retention_erased`.

## Open

- flow-control does not mount `flow-delegation-key` yet: the grant page in
  the stack (listener, ingress routes, redirect URI) is the deployment
  ticket named in ADR 0137. Until then `post-restore` replaces a key nobody
  uses and ends no delegation.
- flow-lifecycle mounts the suite PKI directory of flow-control for its
  `ca.crt`; a certificate directory of its own (`papaia-flow/flow-lifecycle`
  in the manifest's PKI list) would drop flow-control's TLS key from it.
- Re-applying the pseudonymisation of approval evidence after a restore
  (`person`) is left to the governance chain; the restored chain is
  verified, not rewritten.
- The ownership of `$PAPAIA_BACKUP_DIR/erasure-journal` must allow uid 10001
  to write `flow.jsonl`; checked only in the joint test of the platform.
  Until then every line is provisional in the local copy, and
  `erasure-replay` refuses to replay from the copy alone.

## Amendment (30.11.2026): the journal service writes the journal

Core 1.10.0 binds the journal of an add-on only into its writer services and
refuses an add-on that mounts the backup target (ADR 0182). The journal is
now `papaia-flow.jsonl` (module `papaia-flow`); flow-control hands every line
to the journal service `flow-lifecycle journal`, which runs as the account of
the core's configuration and alone holds the key, the local copy and the
journal file; `post-restore` runs in `flow-post-restore`. Where this record
says `flow.jsonl` or `$PAPAIA_BACKUP_DIR/erasure-journal`, read the file the
core binds; where it says that flow-control writes the journal, read that it
writes through the journal service. The open point on the ownership of the
folder is settled by the core: it creates the file for that account.

## Addendum (2026-12-16): the local copy where no journal is kept at a target

The core keeps erasure journals at the backup target only with its profile
`lifecycle`, which is off by default. Flow then wrote every line into the local
copy, but `erasure-replay` failed with `journal_unavailable` and the core kept
Flow down after every restore. Leaving the step out would bring deletions back
without a word, and for good: the next deletion raises the applied `seq` past
the lines that were left out.

1. **The core says that there is no target**: `PAPAIA_ERASURE_TARGET=none`, set
   only while no journal of the add-on was ever kept there. Then the local copy
   is the journal. Without it an unreachable target stays a fault. The label
   `de.fidonis.erasure.local-copy` at the service tells the core that the action
   knows the setting.
2. **The row `erasure_replayed`**, printed for `papaia-ctl`, names `source`
   (`target`, `local_copy`) and, for the copy, `complete`, `behind` (it ends
   before the state of the restore point) or `missing`. All three let Flow
   start; the core warns for the last two.
3. **The numbering goes on.** A copy that ends before the applied `seq` is
   filled up to it with lines without an object (reason `copy_lost`). Otherwise
   the next deletions would get numbers the next replay skips. An older restore
   point that needs such lines gets `behind`.
4. **A new volume is told from an old one without a deletion** by a mark the
   journal service sets when it starts.
5. **A damaged copy or a gap stays a fault.** The operator brings back an intact
   copy or runs the action `journal-set-aside`, which keeps the file under
   another name; the next replay reports `missing`. The copy is the proof of
   deletions, so the chain and the audit of the platform get an entry
   (`restore.journal_set_aside`) with the new file name; the one in the chain
   also holds the applied `seq`.
6. **`recover-snapshot`** of the core starts the actions too; Flow refused it.
   Database and copy come back equally old there, so `complete` says nothing
   about deletions after the snapshot.
7. **The copy does not survive everything.** A plain `restore` leaves its volume
   alone. That is where the copy matters most: the volume with the delegation
   key stays as well, so a delegation revoked after the backup would hold
   again, and after the person's next grant the runs it had stopped would go
   on. `rollback` and `restore --restart-clean` delete the volumes of every
   add-on, and `backup: exclude` does not protect this one. `missing` is
   therefore the normal case after a rollback and a new upgrade: Flow starts,
   the numbering goes on behind the restored database, and the core warns.
   What can be back then are Flow's own deletions: runs, notifications, and
   the halt of runs whose delegation was revoked.

Rejected: start without the replay and only warn (deletions come back although
the copy holds them), and reset the applied `seq` (an older restore point would
skip lines without notice).
