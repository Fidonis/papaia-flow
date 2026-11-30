---
adr: 0166
title: The editor saves drafts under their revision and an edit lock
status: Accepted
date: 2026-11-23
deciders:
  - WilhelmSebastian
tags:
  - console
  - access
supersedes: []
superseded_by: null
---

# ADR 0166: The editor saves drafts under their revision and an edit lock

> The editor becomes reachable in the console (`/workflows/new`,
> `/workflows/{id}/edit`) and saves the draft on the server: under the
> revision it read (`If-Match`), under an edit lock that names the editing
> person, and never with a block the person may not use (FL-04 no. 9 and 14;
> FLO-04-A4, A8). Closes the open points of ADR 0154 and ADR 0161 on draft
> save, the lock, the route and the 403.

## Context

The editor (ADR 0154, ADR 0161) existed only in tests: no route rendered it,
the library's "Neuer Ablauf" led to the guided start and the overview's
"Leer beginnen" to the library. Drafts were stored by `POST /workflows` with
`state: draft`, without a check of what the author had read: a second
person's save in between was overwritten silently. Two persons could edit
the same workflow at once. The catalogue was the same for everyone, so the
palette offered blocks of integrations the person may not use.

## Decision

1. **Routes.** `/workflows/new` asks for title, short name (derived from the
   title) and folder, then opens the editor on an empty draft
   (`data_class: internal`, `run_as: {mode: caller}`). `/workflows/{id}/edit`
   opens the newest stored version. The library's title of each row opens
   the editor, the frame's primary action "Neuer Ablauf" and the overview's
   "Leer beginnen" open `/workflows/new`. Both pages are in `ui/pages.yaml`
   and in the design check.
2. **Draft over the API.** `GET /workflows/{name}/draft` answers the newest
   stored version (text and parsed document), its revision (the id of that
   row; `etag` is the strong tag of it) and the edit lock in force.
   `PUT /workflows/{name}/draft` stores a new draft under `If-Match` with
   that tag; the first save of a new workflow sends `If-None-Match: *`.
   Without either: `428` `FLOW-DRAFT-PRECONDITION-REQUIRED`; a newer version
   stored in between: `412` `FLOW-DRAFT-CONFLICT` naming who stored it. The
   body has exactly `definition`; its `metadata.name` must be the workflow of
   the path. The checks are those of every draft (folder rights, service
   account, recertification) in one transaction with the revision check.
3. **Edit lock.** `POST /workflows/{name}/edit-lock` takes or renews the
   caller's lock (120 s; the open editor renews it every 30 s, every save
   renews it); `409` `FLOW-DRAFT-LOCKED` with the holder's name while
   another person holds it. `POST …/edit-lock/release` ends the caller's own
   lock; the editor sends it when the page is left (a request that outlives
   the page). An expired lock counts as none. While a lock is held, every
   draft save of that workflow by anyone else is refused, on the editor's
   route and on `POST /workflows`, `POST /start/drafts` alike. Only persons
   hold locks. Taking and ending a lock is one entry in the governance chain
   each (`workflow.edit_locked`, `workflow.edit_unlocked`), so one
   `papaia.audit/1` row; a renewal changes only the end and writes none.
4. **A block the person may not use.** A draft that names a connection the
   caller has no right of use for is refused with `403`
   `FLOW-ACCESS-NO-USE-RIGHT` on every draft route. `GET /catalogue` answers
   per person: an action of a provider or link whose approved connections
   the person may use none of stays listed, locked with the reason
   "Sie dürfen „<Anbindung>“ nicht nutzen."; the palette counts it. The
   palette is an offer, the server is the control.
5. **Console.** The editor saves one second after the last change. The
   status line says "Wird gespeichert …", "Gespeichert <Uhrzeit>" or, while
   the definition is not yet valid, that it is not saved yet. A conflict
   shows the error block of the kit (pattern 8) with "Neu laden" and keeps
   the change in the window; nothing more is sent. A foreign lock at open or
   at a save turns the editor read-only with "Wird von <Name> bearbeitet."

## Consequences

- An author without the right of use of a connection can no longer store a
  draft naming it; before, the draft was stored and only the release was
  raised to level H (SE-14). The author ceiling of a release stays for
  submissions that do not go through a draft.
- The editor sends the definition as JSON text; comments of a YAML
  definition do not survive a save in the editor.

## Open points

- The undo history in `sessionStorage` and reopening the same revision after
  a new sign-in (FL-04 no. 14); a change made less than a second before the
  page is left is not saved.
- The per-person catalogue knows connections approved as objects; a
  connection of the installation file names no provider and locks nothing.

## References

- Specification: interface spec 6.1 (routes, editor no. 9); module spec Flow
  FL-04 no. 14 and "Katalogrechte im Editor" (1.4); error texts
  `FLOW-DRAFT-CONFLICT`, `FLOW-DRAFT-LOCKED`; FLO-04-A1, A4, A8
- ADR 0115, ADR 0154, ADR 0161
