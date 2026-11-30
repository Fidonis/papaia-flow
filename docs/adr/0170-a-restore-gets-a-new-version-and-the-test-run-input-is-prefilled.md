---
adr: 0170
title: A restore gets a new version and the test run input is prefilled
status: Accepted
date: 2026-11-24
deciders:
  - WilhelmSebastian
tags:
  - console
  - releases
supersedes: []
superseded_by: null
---

# ADR 0170: A restore gets a new version and the test run input is prefilled

> FLO-07-A3 and FL-05 (FLO-06) after ADR 0163. Changes ADR 0114 section 1.2
> ("a digest keeps its version") for restores only.

## Context

ADR 0163 restores an earlier version as a new submission, but the restored
definition has the digest of that version, and ADR 0114 binds a version to a
digest for good: restoring 1.0 made 1.0 active again. FLO-07-A3 asks for a
new number ("Version 6 mit Inhalt von Version 2 als Entwurf"), and FL-06
names it in the confirmation before anything is created ("Version <n> wird
als neuer Entwurf <m> angelegt"). The test run form started empty; FL-05
asks for an input prefilled from the trigger schema (FL-04, UXA-P10 Nr. 5).

## Decision

1. **A restore reserves a new number.** `POST
   /api/v1/workflows/{name}/versions/{version}/restore` sends
   `restored_from` with the submission. flow-control stores the release and,
   in the same transaction, a row of `flow_api.workflow_versions` with the
   next number (the bump against the active version as for every activation,
   following the highest number), the digest of the restored content,
   `restored_major`/`restored_minor` and the `release_id` (migration
   `0042_restored_versions.sql`). It checks that the definition is the one
   of the named version and refuses anything else
   (`FLOW-API-INVALID-REQUEST`); no number is taken from the caller. The
   answer carries `version` and `restored_from`.
2. **One first number per digest, any number of restored ones.** The unique
   constraint on `(workflow, definition_digest)` becomes a partial unique
   index for rows without an origin. Rows stay immutable. Activating a
   digest assigns its newest number whose release is approved (a restored
   number counts only once its release is approved, active or superseded),
   so the reviewed restore becomes active under its own number, and a
   rollback to that digest while the restore waits keeps the old number.
3. **A deployment keeps the number it was activated under.** Every
   activation stores the number it showed on the deployment
   (`flow_api.deployments.version_major`/`version_minor`, migration 0042;
   earlier activated deployments get the one number their digest had). A
   deployment, a run (the deployment of its digest that existed at its
   start), the inventory, the version list and a rollback read that stored
   number back; none of them compares timestamps. A run that started on 1.0
   still says 1.0 after the same content became active again as 1.2
   (FLO-07-A2). The list of versions marks a number active only when the
   active deployment carries it, names `restored_from`, and shows a reserved
   number no activation gave as `draft` while its release is submitted or
   approved and as `rejected` once the release was rejected or withdrawn. A
   reserved number names no deployment for a rollback until an activation
   gave it, also after a rollback re-activated the same content under its
   old number, so a restore never skips its review and no unreviewed number
   is shown as active.
4. **Preview of the number.** `GET /api/v1/workflows/{name}/versions/{version}`
   adds `restore_as`, the number a restore now would create. The console's
   confirmation names it; without it the sentence keeps the form without a
   number.
5. **Prefilled test run.** `GET /api/v1/workflows/{name}/test-run/sample`
   (right `edit_draft` on every folder the workflow lived in, as the test run)
   returns `{workflow, trigger, input, placeholders}` from the first trigger
   with an `input_schema`: per field `examples[0]`, else `default`, `const`
   or the first `enum` value, else a placeholder of its type (`2026-05-12`
   for a date, `0` or `minimum` for numbers, `false`, `""`, `[]`); objects
   nest at most 8 levels. The console fills the form with it, marks it
   "Beispiel" and names the fields with placeholders; it never overwrites
   what the author typed. Nothing is run or stored.

## Consequences

- `Versions.of_runs` is keyed by digest and start of a run
  (`versions.run_key`); `GET /runs` and `GET /runs/{id}` use it.
- A rejected restore leaves its number reserved; numbers are never given
  twice and never go down (ADR 0114 section 1.3). The console shows it as
  "Abgelehnt" and offers to restore the content again.
- Reading steps of a test run still take samples (ADR 0163): calling them
  under the person needs the silent sign-in of FL-15 for `flow-engine`, a
  token exchange in flow-control and a provider call through a worker for a
  call that is no run. That is a change of the worker protocol of its own.
