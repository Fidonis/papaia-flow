---
adr: 0051
title: Built-in secret store with envelope encryption and an OpenBao/Vault KV v2 driver
status: Accepted
date: 2026-11-16
deciders:
  - WilhelmSebastian
tags:
  - m2
  - security
supersedes: null
superseded_by: null
---

## Context

SE-21 asks for a built-in store with envelope encryption (a data key per
connection, AES-256-GCM, master key outside the database, `kid`, several
valid master keys, online rotation as acceptance test T-12). SE-22: secrets
are write-only and reach neither expressions, code, prompts, run data nor
workers. SE-25: an external store behind `SecretProvider`, first driver
OpenBao/Vault KV v2, read at step time by `flow-control`, login with the
workload identity; an unreachable store fails the step (T-23).

## Decision

* Module `papaia_flow_services.secret_store`, schema `flow_secrets` owned by
  `flow-control`. `flow-api` and `flow-ingress` have no privilege on it
  (tested with the provisioned API role).
* `data_keys`: one data key per connection, wrapped with the master key
  named by `kid`; associated data is connection and `kid`, so a wrapped key
  copied to another connection does not open. `secret_values`: values sealed
  with the data key, associated data connection and secret name.
* Master keys are files `<kid>.key` of 32 bytes in one directory, mode 0600
  (a key readable by group or others is refused). The active `kid` wraps new
  data keys; every key in the directory is valid for reading.
* Rotation: `rotate_master` rewraps one data key per transaction while reads
  go on; a key is retired by removing its file once `kids_in_use` no longer
  names it. `rotate_data_key` seals the values of one connection again.
* Write-only: `put`, `names` (metadata), `delete` for the API through
  commands to `flow-control`; `read` exists only in `flow-control`. A value
  is wrapped in `Secret`, whose `repr` and `str` never show it, and no error
  text names a value.
* `OpenBaoSecrets` reads field `<name>` of KV v2 entry
  `<mount>/data/<prefix>/<connection>`; login at the JWT auth method with
  the service account token of `flow-control`; the client token stays in
  memory and is renewed by a new login on 403. Not reachable, login refused
  or token file missing is `SecretUnavailableError`; there is no fallback to
  the built-in store.

## Consequences

* Backups of the database contain only sealed values; the master key
  directory is backed up separately (operations manual, M5).
* Which secrets a connection has and how a provider gets them is part of
  the connection object (ADR 0052).
