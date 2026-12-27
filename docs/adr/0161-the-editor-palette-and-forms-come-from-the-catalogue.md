---
adr: 0161
title: The editor palette and forms come from the catalogue
status: Accepted
date: 2026-11-22
deciders:
  - WilhelmSebastian
tags:
  - console
  - editor
supersedes: []
superseded_by: null
---

# ADR 0161: The editor palette and forms come from the catalogue

> Second part of the editor of the console (FL-04, FL-11; FLO-04, FLO-05;
> interface spec 6.1 no. 1, 2, 6, 7). Builds on ADR 0154 (canvas) and
> ADR 0115 (catalogue of usable types).

> Amended by ADR 0211 on 2026-12-22: the editor's check also names a draft
> without a trigger (`FLOW-TRIGGER-MISSING`) and reads of the trigger's data
> (`trigger.data.<field>`) the triggers do not bring; it has three codes.

## Context

People build workflows from blocks without knowing their technical types and
configure them without writing expressions. A block an add-on brings must
appear without any change in the console, and every finding of the check must
read as a plain sentence in German and English.

## Decision

1. **Palette from `GET /api/v1/catalogue`.** The console reads the entries
   (`apps/console/src/editor/catalog.ts`): type by the definition schema's
   patterns, kind, origin, title (one line, at most 200 characters; `en` is
   required as in the provider and link contracts, a missing `de` falls back
   to it), optional description (at most 500, the same fallback), add-on link name, settings
   schema; at most 2000 entries. An entry it does not understand is left out;
   an answer that is no catalogue is refused. Groups in a fixed order:
   triggers, integrations (blocks of providers and add-on links), decisions
   (approval, branch, validate), flow control, data and values. The search
   looks at name, description and link name (all words, case and accents
   ignored), never at the technical type. Each block shows a symbol of the
   kit's sprite and its plain name. Locked entries are not offered; the
   palette counts them per reason.
2. **Forms from the block schema.** `input_schema` of an action (written to the
   step's `input`) and `config_schema` of a trigger (`config`). Labels and help
   come from `x-title` and `x-description` (`{de, en}`), else from `title` and
   `description`. Only strings, numbers, integers, booleans and string
   enumerations get a field (choice labels from `x-enum-titles`); objects and
   lists are never asked for in the standard view. A stored value the
   field cannot show (an expression in a yes/no or number field, a list or an
   object) is shown read-only with a hint and left as it is; an untouched
   number keeps its type. `missingTexts()` names the
   required fields without label or help in both languages (FLO-05-A1).
3. **Plain check while editing.** The editor reports `FLOW-REQUIRED-MISSING`
   (required value empty) and `FLOW-REF-MISSING` (a `${ steps.<id> ... }`
   reference to a step the workflow does not have; since ADR 0211 also a
   read of `trigger.data.<field>` the triggers do not bring) and, since
   ADR 0211, `FLOW-TRIGGER-MISSING` (a draft without a trigger) at the step (symbol and
   text on the canvas, message at the field) and in the problem list below the
   canvas in the form of pattern 8 (part 1 with the consequence sentence,
   part 2 with "Go to the field"). The check makes no request, so the
   messages have no correlation id. The items are plain list entries; one
   polite live region tells a change of their count, so an edit does not read
   every open problem out again.
4. **Texts of all check codes.** `papaia_flow_definition.codes` exports every
   code the check of `POST /workflows/validate` can report: those of
   `flow-definition`, the three of the editor (ADR 0211) and `FLOW-TRIGGER-FIELD-UNKNOWN`
   of the trigger field check in `flow-release` (a test there keeps it in the
   list). The `FLOW-REL-*` codes come from planning a release against an
   environment (`plan`), not from the check of a definition, and are not in
   the list; `apps/console/src/i18n/validation.{de,en}.json`
   hold part 1, consequence key and part 2 for each.
   `make check-validation-texts` (part of `make lint`) fails on a missing,
   stale or empty entry, on a text that names a code and on a consequence
   sentence that is not character for character the kit's (FLO-05-A4). The
   texts of the four codes in the table of FL-11 are taken from there; the
   others start from the error catalogue of the services.

## Consequences

- An add-on block appears in the palette with the next catalogue read.
- Saving remains the server's: the client view is no control.

## Open points

ADR 0166 closes the 403 and the draft save; ADR 0168 closes the forms of
built-in blocks, the trigger forms, the value picker, the server check of
required settings, the plan code texts, the provider texts and the browser
builds.

- 403 for a draft with a block the person may not use, and the per-person
  filter of the catalogue (FLO-04-A4 server side), with draft save.
- Forms of built-in blocks: the catalogue carries no settings schema for them
  yet, so their form shows only the name.
- Trigger forms (schedule, FLO-05-A6) and the value picker with sample data
  (FLO-05-A5).
- `FLOW-REQUIRED-MISSING`, `FLOW-REF-MISSING` and `FLOW-TRIGGER-MISSING`
  (ADR 0211) are found by the editor only;
  the submit route that blocks on them (or a server check of required inputs
  against the block schema) comes with draft save and submit.
- The `FLOW-REL-*` codes of release planning need plain texts once the console
  shows a plan.
- The shipped provider schemas carry no `x-title` or `x-description` yet, so
  their required fields are labelled with the technical name.
- FLO-05-A2 browser builds need the editor route and draft save.
