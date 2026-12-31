---
adr: 0234
title: Studio asks which workflows use an app or an operation
status: Proposed
date: 2026-12-31
deciders:
  - WilhelmSebastian
tags:
  - api
  - suite
  - security
supersedes: []
superseded_by: null
---

# ADR 0234: Studio asks which workflows use an app or an operation

> Adds two reading routes to the API and to the relay of ADR 0162. The rule
> of the library (ADR 0156, ADR 0176), the field `studio_app` of FL-24 and
> the REST operations of the catalog (ADR 0136, ADR 0227) hold as they are.

## Context

papaia Studio shows for every app the workflows that use it. For the
direction "workflow uses app" it can only say "defined in papaia Flow": Flow
offers no way to ask which workflows reference a given app (issue 289). A
workflow refers to an app of Studio in two ways:

- an approval served by the app names it in `studio_app.app_ref` (FL-24);
- a step calls a REST operation of Studio's catalog entry, for example
  `assign_entry` of `studio.api`, as `studio_api/assign_entry@1`
  (ADR 0227), with the app in its input; often the app comes from the run
  (`${entryLink(trigger.data.order).app}`), sometimes it is fixed.

Studio's gateway reaches Flow only through the relay, as the signed-in
person, and the relay forwards fixed query strings only.

## Decision

1. **Two routes with the ids in the path.**
   `GET /api/v1/studio-apps/{app}/workflows` lists the workflows with a step
   whose `studio_app.app_ref` is `app`.
   `GET /api/v1/catalog-operations/{entry}/{operation}/workflows` lists the
   workflows with a step of that operation of the catalog entry. The ids
   stand in the path so the relay can check them against a pattern
   (`app` as the definition keeps it, `entry` and `operation` as the catalog
   spells them); a query string is refused. Both are relay routes for
   `papaia-studio-gateway` only.
2. **The step type comes from the derivation of the catalog.** The operation
   is matched by the type a definition writes for it: the link name of the
   entry (`studio.api` -> `studio-api`) and the name of the operation, turned
   into `<provider>/<action>` as for every link, in any version. An entry or
   operation from which the catalog derives no action gives an empty list.
3. **The app of an operation step only where it is fixed.** Each step of the
   operation route carries `app`: the value of its input field `app` when it
   is a fixed id, else `null`. A value computed in the run is known only in
   the run, so Flow does not guess it; Studio matches the fixed ones to its
   app and shows the others as "uses the operation". The app route counts
   `studio_app` only, because an input field `app` of any other block means
   nothing Flow can tell.
4. **What the person may see, nothing more.** A workflow is listed only when
   the caller holds `view_workflow` on it, shares included, by the rule of
   the library; the check folder is never listed. A workflow the person may
   not see leaves no trace: no name, no count. An app or operation nobody
   uses, or nobody the person may see, gives `200` with an empty list, never
   `404`, so the answer does not tell which ids exist.
5. **One version per workflow.** The version the library shows is read: the
   active one where there is one, else the newest. Each workflow carries
   name, title, folder, the status of the library (`draft`, `in_review`,
   `approved`, `active`, `rejected`, `archived`), `has_active` and the
   referencing steps with id, title, type and the way they refer (`via`:
   `studio_app` or `operation`). At most 200 workflows; `truncated` says
   that there are more.
6. **Read only.** Nothing is written, so nothing enters the governance chain
   or the audit of the platform; the routes need the capability
   `view_workflow`, as the library does.

## Consequences

- Studio can list, per app, the workflows that use it, each as the person
  may see it, with one call through the relay.
- A draft that newly uses an app is listed only while no version of the same
  workflow is active; an active version that stopped using the app is listed
  until the new version is active. This follows the library.
- Studio has to name its catalog entry and the operation itself; Flow does
  not know which entries belong to Studio.

## Alternatives considered

- **Query strings (`?app=`).** The relay forwards fixed query strings only;
  opening it to free values would widen every route.
- **Every version of a workflow.** More answers than a person can act on,
  and versions the library does not show.
- **Guessing the app of a computed input.** The value depends on the run;
  any guess would be wrong for some runs.

## References

- Issue 289; ADR 0156 (library), ADR 0162 (relay), ADR 0176 (check folder),
  ADR 0227 (REST operations of the catalog); FL-24.
