---
adr: 0046
title: Governance chain with signed anchors and an export outside the database
status: Accepted
date: 2026-11-16
deciders:
  - WilhelmSebastian
tags:
  - m2
  - security
  - audit
supersedes: null
superseded_by: null
---

## Context

SE-60 asks for an append-only, hash-chained record of every governance
change, anchored by the continuous export to the SIEM (OP-73) and a signed
anchor (P-25: hourly), so that a database administrator cannot rewrite it
unnoticed (T-13). SE-61 asks for pseudonymous person ids in the export.

## Decision

* Schema `flow_gov`: `chain` (seq, at, canonical JSON body, prev_hash, hash
  = sha256(prev_hash || body)), `head`, `anchors`, `export_position`.
  Triggers refuse UPDATE, DELETE and TRUNCATE on `chain` and `anchors`.
* Entries are written only by the SECURITY DEFINER function
  `flow_gov.append`, which serialises writers on the head row and builds the
  body itself. `flow-api` gets EXECUTE on the function and no privilege on
  the tables.
* Where the change is one transaction (folders, bindings, deployments), the
  entry is written in that transaction. Commands of `flow-control` whose
  effect spans several stores (provider registration, kill switch, position
  reset, replay) write a `requested` entry before and a `done` or `failed`
  entry after the effect: no change happens without an entry; an entry
  without outcome marks an interrupted command.
* `detail` takes short scalars only, so payloads cannot enter the chain.
* The leader of `flow-control` exports new entries every 5 s as JSON lines
  to a file outside the database (the SIEM collects it) and then signs the
  head hourly with an ed25519 anchor key. Persons (actor, person subjects)
  are pseudonymised in the export with a keyed HMAC; services and groups stay
  readable. Anchor key and pseudonym key are mandatory for `flow-control`.
* `governance.verify` reports gaps, broken links, wrong hashes, anchors with a
  wrong signature or hash, and exported lines that differ from the chain.

### Access log per step (SE-61, P-20)

* `flow_gov.access_log`: one row per reported step attempt with the
  pseudonym of the person who started the run (empty for trigger runs),
  workflow, digest, run id, step, attempt, run identity mode, scope (step
  type), decision, reason code, outcome, size of the output, duration and
  the sha256 of the rendered arguments. The column `person` accepts only
  pseudonyms. Arguments, outputs, prompts and mail contents are never
  stored.
* Rows older than 90 days (P-20) are folded into `flow_gov.access_daily`
  (counts and sizes per day, workflow, scope, decision, outcome; no persons).
* All rows are `allow` until the broker (WP9) adds its denials; compensation
  steps are logged with WP9 as well.

## Consequences

* A rewrite of one entry breaks the chain; a rewrite of the chain from that
  entry on is caught by the signed anchor and by the exported copy.
* Starting runs is not a governance change; it stays in the run audit
  (`run.started` in `flow_exec.audit`, written in the transaction of every
  start; ADR 0132, amendment of FLOW-113).
* Note (FLOW-113): the API role has exactly one read access to the chain,
  the SECURITY DEFINER function `flow_gov.run_decisions(run_id, actors,
  max)` (fixed `search_path`, EXECUTE for the API role only). It returns
  the outcome entries (`done`, `failed`) of `approval.decided` with time,
  actor, task, run, phase, code and way, never the comment digest or any
  other detail, and no other action. The role keeps no privilege on
  `flow_gov.chain`.
* Approvals (WP5), connections and keys (WP8), break-glass and support view
  (WP10) add their actions to the same chain.
* Shipping the export to a real SIEM and keeping the anchor public key
  outside the installation are operating tasks (installation handbook).
