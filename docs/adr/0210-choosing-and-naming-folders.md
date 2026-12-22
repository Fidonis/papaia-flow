---
adr: 0210
title: Folders are chosen from a list and carry a display name beside their fixed path
status: Proposed
date: 2026-12-22
deciders:
  - WilhelmSebastian
tags:
  - access
  - folders
  - console
supersedes: null
superseded_by: null
---

# ADR 0210: Folders are chosen from a list and carry a display name beside their fixed path

> Follows ADR 0156 (library, move) and ADR 0175 (default folder): a new
> workflow named its folder as free text, a typo created a folder nobody
> owned, and a folder could not be renamed without breaking its rights.

## Context

A workflow lives in a folder (`metadata.folder`, e.g. `sales/eu`); its
access path (`/sales/eu`) carries the bindings, the shares, the releases
and the audit entries (ADR 0042, ADR 0156). The console asked for the
folder as free text in four places (new workflow, guided start, template,
own template). A typo saved the draft into a folder that existed only in
the deployment table: no binding, no owner, invisible to the person's
colleagues. The default folder of ADR 0175 offered only folders of the
person's own bindings, so a person whose right came from a group had no
default at all.

Business users asked for a list of the existing folders with one chosen
ahead, and for a way to rename a folder. Renaming the path would have to
rewrite every binding, share, release and audit reference, or break them.

## Decision

1. **The path stays, the name changes.** `flow_access.folders` gets a
   column `title` (1 to 80 characters, `NULL` for none). The console shows
   the title, else the last segment of the path. `PUT
   /api/v1/access/folders/title` with `{path, title}` sets or clears it;
   it needs `manage_bindings` on the folder (an owner or `flow-admin`),
   refuses the root and the check folder, answers a path that does not
   exist with `FLOW-API-FOLDER-UNKNOWN` (as in point 4) and writes one
   chain entry `folder.titled` with the title before and after. Rights, releases and
   the audit keep the path.
2. **One list of folders.** `GET /api/v1/folders?for=create|view` answers
   the folders the caller may create workflows in (`edit_draft`) or see,
   from person and group bindings and their inheritance down the tree,
   with title, parent, depth, `may_create`, `may_manage` and `private`
   (only the caller holds rights there). The root and the check folder are
   never listed; an ancestor the caller has no right on is not listed
   either. The answer carries the default folder when it is among the
   folders to create in, and `may_create_top` (whether the caller may
   create a folder at the top).
3. **The default folder comes from the same list.** The offered and
   accepted values of `default_folder` (ADR 0175) are the folders to create
   in, group bindings included, never the root.
4. **A folder must exist.** Saving a draft, applying and submitting a
   definition whose folder is new for the workflow fails with
   `FLOW-API-FOLDER-UNKNOWN` (422) when no such folder exists. The check
   runs only for a caller who would have the right there, so it tells
   nobody else whether a folder exists; a folder the workflow already lived
   in is not checked again. A migration registers the folders that exist
   only in deployments, so existing workflows keep saving.
5. **Clone and move take both spellings.** The clone of ADR 0114 accepts
   `sales/eu` and `/sales/eu` like the move of ADR 0156, and its target
   must exist.
6. **One picker in the console.** All four places use one `FolderPicker`.
   It chooses ahead, in this order: the folder of the address
   (`?folder=`), the person's default, the last folder used (browser
   storage, optional), the only folder, the first private folder, the
   first folder. Without a folder it says how to get one.
7. **Folders in the library.** The library shows the folders as a tree,
   empty ones included, by display name. A folder's owner gets a menu with
   "Neuer Unterordner …" and "Umbenennen …"; every row gets "In Ordner
   verschieben …" and "Kopieren …", disabled with a reason when the
   caller lacks the own right on the workflow's folder (`may_edit` in the
   listing). A row carries `has_active`, whether a version runs today,
   also while a newer one waits for its review and the status reads
   `in_review` or `approved`. The move dialog says from it that the active
   version keeps running in the old folder until the moved version is
   released (ADR 0156, point 8), and for a row in review that the
   submitted version stays submitted and the moved one needs a submission
   of its own.

## Alternatives

- **Renaming the path.** Every binding, share, release, deputy record and
  audit reference names the path; rewriting them in one transaction is
  possible, but the audit must stay as it was written, and an outside
  system (Studio, reports) may hold the path. A display name leaves all of
  them untouched.
- **Creating a folder implicitly on save.** That is what happened before:
  it creates folders without an owner.
- **A free text field with suggestions.** Keeps the typo.

## Consequences

- A person picks a folder instead of typing it; a typo can no longer
  create an unowned folder.
- The display name is a label only: searching, filters and the API keep
  the path, and the console shows the path beside the name.
- Tests and setups that saved into a folder that was never created now
  create it first.
- Not in this change: moving or copying a whole folder, archiving a
  folder, a right for authors to create folders, a page to manage the
  rights of a folder (the menu has no "Rechte …" entry until such a page
  exists), the folder check for workflows brought in by a bundle import.
