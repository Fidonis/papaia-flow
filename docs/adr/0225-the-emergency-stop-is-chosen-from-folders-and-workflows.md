---
adr: 0225
title: The emergency stop is chosen from folders and workflows
status: Accepted
date: 2026-12-29
deciders:
  - WilhelmSebastian
tags:
  - console
  - access
  - emergency-stop
supersedes: null
superseded_by: null
---

# ADR 0225: The emergency stop is chosen from folders and workflows

> Changes the console page of FLO-55-A3. The scopes of the kill switch
> (ADR 0001 execution layer, migrations 0006 and 0015) and the access model
> (ADR 0042, ADR 0210) stay as they are.

## Context

The page "Not-Aus" asked for a scope in a select and then for a folder path
or a workflow name as free text. In the review of 2026-12-29 the product
owner found it unusable: nobody knows the paths by heart, the page did not
say what a switch would reach, and it did not say who set a switch that is
on, since when and why. The owner also asked how the workflows of a single
person are halted, and who sees which folder at all.

Flow has the answer to the second question already. Every workflow lies in
one folder; folders form a tree, and a role given to a person or a group in
a folder holds for everything below it (ADR 0042, point 3). A folder only
one person holds rights in is that person's own folder; flow-api already
marks it `private` (bindings at the root left out). A person's workflows are
therefore halted with the switch of their folder; a person scope in the
kill switch would add a migration and a second meaning of "person" beside
the identity revocation (ADR 0058) without reaching more.

## Decision

1. **Chosen, never typed.** The page offers "Ein Ordner mit allen
   Unterordnern", "Ein einzelner Ablauf" and "Ganz Flow". Folders come from
   `GET /folders?for=view`, workflows from `GET /library`, grouped by folder.
2. **Own folders name their person.** For a caller who manages a private
   folder and is not its person, `GET /folders` adds `holder` with the
   person's id and display name. The page lists such folders apart, as
   "persönlich für <Name>". The person never gets their own name back.
3. **What it reaches.** Before the switch is set the page names the
   workflows the scope reaches, with the number of active ones, from the
   library the caller sees.
4. **Who, since when, why.** `GET /admin/emergency-stop` adds `details` per
   switch: the time, the display name and the reason of the newest
   `kill_on` of its scope in the audit trail. Each switch is a row with its
   own "Aufheben"; the reason for lifting is asked in the confirmation.
5. **The concept on the page.** A disclosure "Wer sieht welchen Ordner?"
   says the rules above in five lines.

## Consequences

- No migration and no new scope; the kill switch reaches what it reached.
- A switch set before the audit kept its rows, or whose row the retention
  removed, shows without time, person and reason.
- A workflow of a person in a shared folder is halted by its own switch;
  halting everything one person started across shared folders stays the
  identity revocation of the platform.
