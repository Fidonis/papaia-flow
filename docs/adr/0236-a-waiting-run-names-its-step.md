---
adr: 0236
title: A waiting run names its step
status: Proposed
date: 2026-12-31
deciders:
  - WilhelmSebastian
tags:
  - api
  - suite
supersedes: []
superseded_by: null
---

# ADR 0236: A waiting run names its step

> Adds one field to the answer of `GET /api/v1/runs/{run_id}`. The relay
> route of ADR 0162, the rights of the run view (ADR 0087, FL-07) and the
> run tree (FLOW-066) hold as they are.

## Context

An app of papaia Studio hands an entry over to a workflow and then shows the
state of that run. It reads `GET /api/v1/runs/{run_id}` through the relay as
the person. The answer says that the run waits (`state`, `wait_reason`) and
holds the steps with their ids, but no name a person can read: the id of a
step inside a branch is its path in the run (`route[0]/fill`), and its title
stands only in the run tree, which a caller would have to match against the
steps itself. Studio therefore cannot show "wartet auf <Schritt>" (issue
291).

## Decision

1. **One field.** The answer carries `waiting_step`: `null` unless the run
   is in state `waiting`, else `{id, title, kind}`. The field is always
   present, so a caller tells "not waiting" from an older Flow by the
   field's absence.
2. **`id`** is the id of the step in the run, as `steps[].id` names it
   (with its path inside a branch, a loop or a sub-flow).
3. **`title`** is the display name of the step in the version the run
   started on, in one line and at most 120 characters, as the run tree
   shows it. A step in a branch is found by the last part of its path.
   Without a title it is the id of the step in the definition; when the
   definition does not name the step, the id in the run.
4. **`kind`** is a closed list: `approval`, `form` (an approval whose step
   has a form, as `GET /tasks/{task}` names it), `signal`, `timer`, `retry`
   (the engine waits before the next attempt, wait reason `backoff`) and
   `other` for a reason a later engine adds. A Studio app maps it to its
   own words; Flow sends no sentence.
5. **No payload.** The field is metadata of the version: no input, no
   assignee, no form field, no detail value and no deadline. Whoever may
   read the run may read its tree with the same titles already, so the
   field opens nothing new; a run the caller may not see stays `404`.
6. **The run list follows.** `at_step_title` of `GET /runs` finds the title
   of a step in a branch the same way, by the last part of its path.

## Consequences

- Studio can show the waiting step of a handed-over entry with one call it
  makes already; no new relay route and no new pairing.
- A paused, held or reauthenticating run has no `waiting_step`; it is not
  waiting for a person or a time, and the run view says why it stands.
- A caller that needs the assignees or the due time reads the task
  (`GET /tasks/{task}`), which checks that it is theirs.

## Alternatives considered

- **The title of every step in `steps[]`.** Larger answers on every read and
  more than a caller needs to say what a run waits for.
- **A sentence in the caller's language.** Flow would choose Studio's words;
  a closed `kind` leaves the wording to the app.
- **`kind` from the step type.** The wait reason says what the engine waits
  for; a step type says nothing about a retry and is no closed list.

## References

- Issue 291; ADR 0162 (relay), ADR 0087 (payload of the run view),
  FLOW-066 (run tree).
