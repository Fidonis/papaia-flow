---
adr: 0215
title: An incomplete draft is kept as the author's scratch copy
status: Accepted
date: 2026-12-24
deciders:
  - WilhelmSebastian
tags:
  - editor
  - drafts
supersedes: null
superseded_by: null
---

# ADR 0215: An incomplete draft is kept as the author's scratch copy

> Amends ADR 0166 (the editor's draft over the API). The stored draft and
> its revision, lock and conflict rules stay as they are.

## Context

The editor saves a second after the last change (`PUT
/workflows/{name}/draft`). flow-api stores a draft only when it is a valid
definition: every draft is a row of `flow_api.deployments` with its plan,
digests and capabilities, and the library, the risk level, the release and
the trial run read those rows. A draft that is not valid yet is refused
with `422` and stays in the browser window only.

A walkthrough showed what that means: a new workflow without a trigger, or
a step whose required setting is still empty, is not stored at all. A
closed tab, a crash or a second device loses the work. Since the editor
asks before leaving with a change not stored, a deliberate close is
caught; an accident is not.

Storing an invalid definition as a draft row would make every reader of
those rows handle definitions without a plan.

## Decision

1. **A scratch copy beside the drafts.** flow-api keeps at most one scratch
   copy per workflow and person (`flow_api.draft_scratch`: workflow,
   person, text, the revision it started from, saved at). It holds the
   text as the editor had it, nothing derived. No library, release, trial
   or run ever reads it.
2. **When it is written.** The editor sends `PUT
   /workflows/{name}/draft/scratch` when a save of the draft is refused
   as not yet valid (`422` with issues). The same rights as for a draft
   apply: the lock of another person refuses it, and for a new workflow the
   caller must be allowed to create in the folder its metadata names. The
   text is capped at 1 MiB like a draft.
3. **When it ends.** A successful save of the draft by the same person
   deletes the person's scratch copy of that workflow. The hourly purge of
   the control loop deletes a scratch copy not written for 30 days and
   every scratch copy of a person who is no longer active in the directory.
   The caller may delete their own one (`DELETE
   /workflows/{name}/draft/scratch`, "Verwerfen").
4. **How it comes back.** `GET /workflows/{name}/draft` names the caller's
   scratch copy (`scratch: {saved_at, base_revision}`) when one exists;
   `GET /workflows/{name}/draft/scratch` returns its text. The editor then
   offers "Ungespeicherte Fassung vom … öffnen" or "Verwerfen"; opening it
   loads the text into the editor, where the findings show as usual. A
   scratch copy started from an older revision says so: the stored draft
   moved on in between. A new workflow that has only a scratch copy has no
   draft yet: `GET /me/draft-scratch` lists the caller's scratch copies,
   and the overview shows them as "Nicht gespeicherte Entwürfe" with a link
   into the editor.
5. **Only for its author.** A scratch copy is visible to the person who
   wrote it only, not to reviewers, deputies or the administration. It is
   no version: it has no number, no audit entry and no part in the
   governance chain.

## Consequences

- Incomplete work survives a closed tab and moves to another device.
- The drafts table keeps holding valid definitions only.
- One more table (migration 0053) and five routes; texts de/en.

## Open

- Several scratch copies per person and workflow (one per device).
