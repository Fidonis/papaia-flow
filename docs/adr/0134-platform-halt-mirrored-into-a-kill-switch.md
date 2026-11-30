---
adr: 0134
title: The halt of the platform is read from its state file and mirrored into a kill switch
status: Accepted
date: 2026-11-21
deciders:
  - WilhelmSebastian
tags:
  - engine
  - operations
  - security
  - suite
supersedes: null
superseded_by: null
---

# ADR 0134: The halt of the platform is read from its state file and mirrored into a kill switch

## Context

Flow has kill switches of its own: global, per folder, per workflow, per
provider and per capability (AR-22, ADR 0028, ADR 0060, ADR 0065). They live
in the database, pause runs within a round and outlast a restart.

A platform that Flow runs in has one more stop: a command on the host that
halts every write, send and delete of the whole installation without any
service being up. It writes a state file `halt.json` with exactly the four
fields `active`, `since`, `reason` and `by`, replaces it by a rename, and
every module mounts the folder of the file read-only. The requirement for
Flow (FLO-55, PLT-61 in the wording of change 39): within 10 s after the
command returned no step starts and no write, send or delete begins; a write
that was on its way is reviewed and never repeated by itself; after the halt
waiting runs continue; the state outlasts a restart of every service; every
interface shows a fixed notice.

## Decision

1. **One variable, one folder.** `FLOW_HALT_DIR` names the mounted folder.
   Only flow-control and the workers get it: they are the processes that
   start steps. Without the variable Flow runs outside a platform and nothing
   changes. The folder is mounted, never the file, and Compose does not
   create it.
2. **Reading fails closed.** No file is no halt. A file that cannot be read,
   is larger than 4096 bytes, is no JSON object with exactly the four fields
   or has a field of the wrong kind counts as an active halt, and so does a
   missing folder. The reason of such a state is a fixed word; content of the
   file is never logged or stored.
3. **Checked where a step starts, with one `stat` call and no network.**
   * flow-control asks the file before it hands out a step, a delivery of a
     notification, a test-set run, a compensation or a poll, and before it
     marks an attempt (`409 platform_halt`). A step claimed just before the
     halt therefore gets no mark and sends nothing.
   * A worker asks the file before each claim round and before each step.
   * A start by a person or another module is refused with
     `FLOW-EMERGENCY-STOP` (HTTP 503) while the platform is halted or the
     global kill switch of Flow is on. The detail names `platform` or
     `global`. Nothing is started and nothing is caught up later.
4. **Mirrored into the execution layer.** Every round of flow-control (0.5 s)
   compares the file with the kill switch `platform` and sets or lifts it.
   From then on the halt acts exactly like the global switch: running and
   waiting runs pause, a call that could not be aborted goes to
   `needs_review` with the cause `kill_switch` (ADR 0028), deliveries of
   providers are rejected, and lifting lets the runs continue. The switch has
   a scope of its own, so lifting the halt of the platform never lifts a
   switch Flow set itself, and the other way round.
5. **Audit.** Setting and lifting are operator entries of the execution layer
   (`kill_on`, `kill_off`, scope `platform`) with the person of the file
   (`host:<account>`) and its reason; a state without a usable person is
   entered as `host:unknown` with the fixed word of the problem. The entry
   is written in the transaction of the change, and in the stack it is the
   one row of the platform audit for it (`emergency_stop_set`,
   `emergency_stop_lifted`; ADR 0132). The host command of the platform
   writes its own row; Flow adds no entry of the governance chain, so one
   change of Flow's state is one row.
6. **Nobody sets `platform` over the API.** The scope is refused there for
   every role; its only source is the file. The switches of Flow keep their
   rules (folder and workflow by the operating roles, installation-wide ones
   under break-glass, the host command `flow-outage pause` without the IdP).
7. **The notice.** `GET /switches` tells every signed-in person whether Flow
   is stopped, by what (`platform` or `global`), and the fixed text in German
   and English. The single scopes name folders and workflows and are listed
   only for callers who may set a kill switch at the root.

## Consequences

* The limit of 10 s is met with a wide margin: a worker and flow-control stop
  at their next check, the runs are paused after at most one round.
* A broken mount stops Flow instead of letting it run unguarded. The log of
  flow-control names the state at its start.
* Events that providers deliver while the halt holds are rejected at the
  entry (`kill_switch`); schedules are therefore not caught up after the
  halt (FLO-55-A3 in the wording of the specification). Events accepted
  before the halt start their runs paused.
* flow-api needs no mount: it reads the mirrored switch with the read
  privilege on the switch table.

## Open points

* The console page `/admin/emergency-stop` and the banner in the frame use
  `GET /switches` and `POST /switches`; they belong to the console.
* The scope "catalogue entry" of FLO-55-A4 is the existing switch
  `provider:<name>`; the action of the manifest that calls the host command
  of Flow from the core's command line belongs to the core.
