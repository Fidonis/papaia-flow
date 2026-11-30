---
adr: 0041
title: Reference workflows R3 and A5 in M1, stand-ins and the trigger field check
status: Accepted
date: 2026-11-16
deciders:
  - WilhelmSebastian
tags:
  - m1
  - providers
  - definition
supersedes: null
superseded_by: null
---

## Context

The exit criterion of M1 (1.11) is R3 and A5 in continuous operation. A5
used type names the shipped `files` provider does not offer, and R3 needs
`sql/query`, `llm` and `notify`, whose real providers arrive with M4. The
live test of WP10 found a trigger field (`${trigger.time}`) that passed
validation and plan and failed at run time, an empty step name on
expression errors, and `env.*` empty at run time.

## Decision

1. `files` gets the action `move_file@1` (effect `write`, `idempotent`,
   answer recorded per idempotency key; a repeat after a crash between
   rename and key record finds the target). A5 uses `files/new_file@1` and
   `files/move_file@1`.
2. R3 runs in M1 with stand-ins: provider `sql` (version 0.0.1) answers
   fixed rows and records each call once per key (recording sink); the
   worker answers `llm` with a fixed text and lets `notify` only log
   (`FLOW_WORKER_STANDINS`). R3 uses the shipped `schedule/cron@1`; the name
   `schedule/due` of the definition is replaced (spec change 29).
3. A manifest may list, per event type, the optional CloudEvents attributes
   every event carries (`events[].envelope`: `subject`, `time`,
   `datacontenttype`, `dataschema`). `validate` (with a registry) and `plan`
   report `FLOW-TRIGGER-FIELD-UNKNOWN` with line and column when an
   expression reads a trigger attribute outside the required ones, `data`
   and that list, or a `data` field outside the declared properties of every
   event of the trigger. Built-in triggers and unknown types are not checked.
4. An expression failure while a step is planned names that step.
5. The interpreter receives the values of the environment of the process.

## Consequences

- Both workflows run end to end in the dev stack (`make dev-demo-a5`,
  `make dev-demo-r3`); the stand-ins are labelled as such in the manifest
  title, the worker variable and the run output (`"standin": true`).
- The stand-ins are replaced in M4 by the real providers; R3 then needs no
  change besides the connection.
- Environment values are read from the running process, not pinned in the
  deployment lock: a change of a value between two decisions of one run
  changes its replay. Pinning the values in the lock belongs with the replay
  checkpoint of M2 (spec change 32).
