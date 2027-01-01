---
adr: 0087
title: Data-subject requests for runs, evidence, logs and the governance chain
status: Accepted
date: 2026-11-18
deciders:
  - WilhelmSebastian
tags:
  - privacy
  - gdpr
  - governance
supersedes: null
superseded_by: null
---

# ADR 0087: Data-subject requests for runs, evidence, logs and the governance chain

## Context

DS-09 asks for a search over run data, approval evidence and logs by an
identifier of the data subject or a business key, an export for the right of
access (Art. 15 GDPR) and the targeted erasure of single runs (Art. 17) that
also reaches the block protocol. T-59: access and erasure for one person over
run data, evidence and logs, then a restore: complete export, the data stays
erased. T-60: the evidence of a decision survives the erasure of the run
data, without content, and cannot be changed. Review panel roadmap item 18
asks for this across the suite.

What Flow holds on a person:

| Where | What |
|---|---|
| `flow_exec.runs`, `step_states` | input, output, step outputs and errors, rendered step configurations, who started the run; journal without payload; operator audit (actor, reason) |
| `flow_api.batches`, `batch_chunks`, `batch_errors` | frame of a batch step, rows not taken yet, error detail per row |
| `flow_api.approval_tasks`, `approval_votes` | rendered title, starter, assignees; votes with form |
| `flow_api.state_entries` | values kept between runs, under a key that can be an identifier |
| `flow_gov.approval_evidence` | decider and deputy, plain or pseudonymised (ADR 0067) |
| `flow_gov.access_log` | pseudonym of the starter per step, no payload (P-20) |
| `flow_gov.chain` | actor and subjects of governance changes, hash-chained (ADR 0046) |
| `flow_access.*` | bindings, designations, delegations, hand-overs |

The governance chain cannot change: every entry is in the hash of every
later one, in the signed anchors and in the export to the SIEM.

## Decision

### 1. Who files requests

Only the person designated as data protection officer of the installation
(designation `dpo` at `/`, ADR 0048) files and reads requests, with a person
token. Requests go through `POST /api/v1/data-subjects/requests` to
flow-control, which records each in `flow_api.subject_requests`: kind, case
reference, person id, identifiers, named runs and state entries, who filed
it, when, what was done. These records show how a request was handled
(Art. 5 (2), Art. 12) and are deleted after three years. The governance
chain gets `subject_request.received` and `subject_request.exported` with
the DPO as actor and the kind or request id as object, never the data
subject.

### 2. How the person is found

By `person_id` (ADR 0069: the Keycloak user id) as the person who started a
run, and by identifiers (mail address, customer number, business key) as a
whole string value anywhere in a run's input, output, step outputs or
errors, in a state entry (key or value) or as the business key of an
evidence row. Exact values, not substrings: a substring search over payloads
would hit other people. The answer of the request lists the runs found by id
only; it is kept with the idempotency keys for 24 hours and holds no
payload.

### 3. Access (Art. 15)

`GET /api/v1/data-subjects/requests/{id}/export` builds the export when it is
fetched and never stores it (`Cache-Control: no-store`; the command is not
kept like other commands). It holds the runs with payload and journal,
approval tasks (as starter or assignee) and votes with forms, approval
evidence (plain, pseudonymised by the key of SE-61, or by business key),
delegations, hand-overs, bindings, designations, the access log by the
person's pseudonym, the governance entries naming the person, state
entries, the person's earlier requests, and the retention of each category.
Each category stops at 1,000 rows and the runs at 500; the DPO narrows the
identifiers when a list is full.

### 4. Erasure (Art. 17)

* The DPO names the runs to erase (DS-09: "gezielte Löschung einzelner
  Läufe"), usually from the access answer. A run that has not ended is
  refused (cancel it first); chunk runs of a batch and subflow runs follow
  their parent.
* The engine erases input, output, step outputs, the rendered step
  configurations, error details (class and code stay) and the starter
  (ADR 0088 uses the same erasure). The tables of flow-control lose the batch
  frame and the remaining rows, the error details, task titles and vote
  forms. Journal, state, times and the operator audit stay; they hold no
  payload.
* Named state entries are deleted.
* With a person id, the person's approval evidence is pseudonymised at once
  instead of at the next sweep, unless the installation registered a duty to
  keep it in plain text (SE-57; Art. 17 (3) (b)). The evidence itself stays
  (T-60).
* Each erased run writes `run.erased` (object: run id, detail: request id) and
  each state entry `state.erased` (object: workflow, detail: request id and
  the sha256 of the key) to the chain. Neither names the person. The block
  protocol (ADR 0047) copies both, and after a restore the leader erases the
  runs and deletes the entries again while it holds the installation; a run
  restored as running is cancelled first (T-59).
* Every answer lists what stays and why (`retained`).

### 5. Restriction (Art. 18)

The DPO restricts named runs. The engine marks them: a running or waiting
run pauses with cause `restricted` and no kill switch releases it; a queued
run or one waiting for a review or a new sign-in is refused (not processed
yet, or waiting for a person). Every view withholds the payload of a
restricted run, break-glass and support views included, and a restricted
run is not retried. Lifting the restriction resumes the run unless a kill
switch holds it. A restriction does not extend the retention (ADR 0088):
P-19 is a maximum, so the DPO hands the export to the person before the
payload is erased if it is needed for legal claims.

### 6. The governance chain is not erased

* The chain holds no run data: `detail` takes short scalars only (ADR 0046),
  and erasures write the run id, never the person.
* The persons in it are the actors and subjects of governance acts (who
  bound whom, who approved which release). These are records of the
  installation's accountability (Art. 5 (2), Art. 24, Art. 32) kept for P-22,
  and Art. 17 (3) (b) and (e) exclude them from erasure while they are kept.
  The export lists them (Art. 15); the copy in the SIEM is pseudonymised
  already (SE-61).
* Considered: writing persons into the chain as commitments or as tokens
  whose key is destroyed on request. That changes the body of every entry
  and the verification, and the format of the chain is being changed for the
  federated chains of the suite (C1, M4 WP9). Studio keeps its trail with
  pseudonymous actors and destroys the mapping key at the end of the
  retention. The suite proposal SUITE-P03 asks for one rule for all
  federated chains; Flow adopts it with WP9.

### 7. Other records

The access log keeps the person's pseudonym and no payload; it folds into
counts without persons after 90 days (P-20) and is not erased on request.
Bindings, designations, delegations and hand-overs are records of the access
control and end with themselves. Assignees and decisions of approval tasks
are the deciders' record like the evidence. The operator audit (AR-48) is
append-only and holds actor and reason, no payload.

### 8. Across the suite

Flow answers for its own data. One intake for the suite, a shared export
envelope, one rule for persons in federated chains and four eyes for export
and erasure are proposed to the suite in `docs/upstream/suite-p03-data-subject-requests.md`.

## Consequences

- T-59 and T-60 hold for run data, evidence and logs, including a restore.
- The erasure is not cryptographic: a backup taken before the erasure still
  holds the payload until GW-35 removes it (P-27). Erasure by destroying
  per-run keys outside the backup (DS-02, OP-110) is not built.
- One DPO acts alone. Studio needs a second person for export and erasure;
  Flow follows when the suite decides (SUITE-P03).
- Identifiers in free text (a mail address inside a sentence) are not found.
- Reasons typed by operators into the audit are not searched or erased.
- The search reads every run whose payload is kept; its cost on a large
  installation is not measured.

## References

- Spec part 3: DS-02, DS-09, SE-57, SE-61, SE-66, P-19, P-20, P-22, P-27,
  T-59, T-60
- ADR 0046 (chain), ADR 0047 (block protocol), ADR 0067 (evidence),
  ADR 0069 (`person_id`), ADR 0088 (retention purge)
- Review panel roadmap item 18; client decision C1
- GDPR Art. 5, 12, 15, 17, 18, 24, 32

## Amendment: commands for the officer, and names leave the directory

1. **Commands.** `flow person export` and `flow person erase` use this interface;
   section 1 is unchanged, only the designated officer may. Each files an
   access request first. `GET /data-subjects/requests/{request}/overview`
   answers from it, on every call and never stored: who the person is, counts
   per kind, the runs by id, state entries by workflow and key, the periods, and
   the folders in which nobody else who is active has the role owner. No
   payload. Each call is on the chain as `subject_request.viewed`.
2. **An erasure of a person** names the runs they started; a run of another
   that holds an identifier is erased only when the officer names it, and so is
   a state entry under another key. The command takes a number or a key only if
   the search found it for this person, and shows all of them before it asks:
   a mistyped one erases nothing. With
   `skip_active` runs that have not ended are left out and named (`not_ended`)
   instead of refusing the whole request.
3. **Nothing is cut silently.** Runs come page by page (`next_before`). The
   other parts of the export hold up to 10,000 rows, and `truncated` names a
   longer one. The export also holds shares, rights of use, rights of service
   accounts, workflows the person is the deputy of, unsaved drafts and the
   entry of the directory.
4. **Names leave the directory** (ADR 0061). The entry of a person was kept for
   ever, with user name and display name, also after the account was deleted.
   Now the reconciliation takes both, and the mail address, from a person the
   identity provider no longer lists: in the round after the lock took effect,
   so an account missing in one answer alone keeps its name. An answer
   without any person is refused while the directory has active ones, and the
   directory is reported as failing; before, it locked everyone. When more
   accounts went within seven days than are active, the answer may be short:
   they are locked as before, their names stay until the seven days are over,
   and every round warns. The id stays with `active = false`:
   without the entry a token that is still valid would meet an unknown person
   instead of a locked one. A person listed again is named again.
   An erasure does the same at once and marks the entry (`forgotten_at`): from
   the lock of the account on, the reconciliation takes no name, address, group
   or role from the source any more. While the account is active it does, since
   the person works with Flow; the command says so. Approval evidence holds ids
   and no names, and is pseudonymised as before. A replay of the erasure journal
   forgets the names and the unsaved drafts again.
5. **The last owner of a folder** is no reason to refuse an erasure. Rights are
   records of the access control (section 7) and are not taken away by it, so
   no rule about owners is broken, and a right under Art. 17 cannot wait for an
   organisational task. The command warns before and names the folder after.
6. **A run an event or a schedule started is not the person's own.** A workflow
   in mode `owner` (ADR 0214) runs under the account of its owner, and the run
   names that person as its starter. What it works on, a message to a shared
   mailbox for example, can come from anybody. An erasure of the owner took
   these runs along, and with them the data of other people. `by_itself` of the
   overview and of the export now tells them apart: an event or a schedule
   started the run, or its input is the event of a subscription. So a
   repetition by hand counts as such a run too. A chunk or subflow run follows
   the run it belongs to, through the input Flow itself wrote; where that run is gone or erased and its start cannot be
   told, it counts as one the officer decides about, as does the run of a
   failure workflow. A run another person started by hand and the person
   repeated by hand still counts as the person's own: Flow keeps no link
   between the two. The sender is not known to Flow, so the command cannot tell
   whose data it is, and it decides nothing: it shows these runs before the
   question, leaves them, and erases them only when the officer names them
   (`--run`) or takes all (`--event-runs`). Afterwards they are left to do, with
   the time after which their content goes by itself. They are never passed
   over in silence, because such a run can also hold the person's own data. In
   the export file they stand on their own (`event_runs`).
