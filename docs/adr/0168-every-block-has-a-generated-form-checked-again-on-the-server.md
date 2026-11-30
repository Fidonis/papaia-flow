---
adr: 0168
title: Every block has a generated form, checked again on the server
status: Accepted
date: 2026-11-24
deciders:
  - WilhelmSebastian
tags:
  - console
  - api
  - security
supersedes: []
superseded_by: null
---

# ADR 0168: Every block has a generated form, checked again on the server

> Every block of the catalogue opens a form generated from its schema: the
> built-in blocks, the shipped providers and the add-on links. Values of the
> trigger are taken with a value picker that previews examples, a timed
> trigger is set by repetition, time and time zone, and flow-api checks the
> required settings and literal values of every block against the same
> schema (FL-04, FL-11; FLO-05-A1 to A6, FLO-11). Closes the open points of
> ADR 0161 on forms, the picker, the schedule, the server check and the
> plan codes.

## Context

ADR 0161 generated the settings form from the catalogue, but the built-in
blocks carried no settings schema (their form showed only the name), the
shipped providers labelled required fields with their technical name, a
timed trigger needed a cron rule typed as text and a value of the trigger
could be used only by typing an expression. `FLOW-REQUIRED-MISSING` was
found by the editor alone; a definition sent over the API with an empty
required setting of a provider was stored and submitted. The `FLOW-REL-*`
codes of release planning had no plain text. The guided start offered no
start by an event of an integration.

## Decision

1. **Built-in blocks.** `GET /catalogue` answers every built-in block with
   `settings: "step"` and its form schema (`config_schema` for a trigger,
   `input_schema` for a step) from `papaia_flow_services.builtin_forms`.
   The fields are those of the step in the definition schema; the form
   writes them on the step itself, never its id, type or structure. Labels
   and help are `x-title` and `x-description` in de and en, choices
   `x-enum-titles`; `default` values form the insert template (an approval
   starts with "approve" and "reject").
2. **Widgets instead of expressions.** `x-widget` names a field the form
   builds without an expression: `principals` (a person or a group),
   `pairs` (one "name = value" per line), `duration` (amount and unit) and
   `reference` (a value taken whole with the value picker). A required value
   no plain field can hold is a `reference`; a number field also takes a
   picked value. A stored value the field cannot show stays unchanged and
   read-only.
3. **Standard view and "Erweitert".** Required fields stand in the standard
   view, every other field inside "Erweitert" (closed by default). The
   reference workflows RA1 to RA3 are built without opening it.
4. **Provider texts.** `papaia_flow_providers.form_texts` adds `x-title` and
   `x-description` in de and en to every required setting of the shipped
   providers; an unknown setting in its table fails at import.
5. **Value picker.** The picker offers the fields every trigger of the
   workflow brings (the fields of a form, else the event's data schema) as
   `${trigger.data.<field>}`, with `examples[0]` or a placeholder of the
   type as sample. A text field shows a preview with the samples.
6. **Schedule form.** `schedule/cron@1` is set by repetition (daily,
   weekdays, weekly on a day, monthly on a day 1 to 28), time and IANA time
   zone (the browser's own, else Europe/Berlin), written as `cron` and
   `timezone`. The provider computes due times in local time, so 08:00 stays
   08:00 across a clock change. A rule the form cannot show is kept and
   named. Triggers get a menu with only "Einstellungen …".
7. **Server check of block settings.** `papaia_flow_release.block_settings`
   runs in `workflows.validate` and in the plan of every submission: a
   required setting of a provider or link block that is missing or empty is
   `FLOW-REQUIRED-MISSING`; literal values are checked against the block's
   schema with the closed-schema checker (`FLOW-SCHEMA-*`); values taken
   from an expression are checked when the run evaluates them. Built-in
   blocks are checked by the definition schema. A broken reference is
   `FLOW-EXPR-UNKNOWN-STEP`, as before.
8. **Plan codes.** `PLAN_CODES` lists the fifteen `FLOW-REL-*` codes;
   `make check-validation-texts` requires a text in de and en for every
   check and plan code (`SHOWN_CODES`).
9. **Guided start by an event.** The guided start offers "Wenn in einer
   Anbindung etwas Neues eingeht" when the person's catalogue has an
   unlocked event of an add-on link. It asks the required plain settings of
   that event; flow-api checks the choice against the same catalogue,
   refuses unknown or locked events and unknown settings, and requires a
   service account (`FLOW-EVENT-NO-SA`).
10. **New workflow page.** `/workflows/new` offers the service accounts the
    person may name; a chosen account becomes `run_as: {mode: service}`.
11. **Catalogue fixture.** `apps/console/test/fixtures/catalogue.json` is
    the catalogue flow-api serves with the built-in blocks, the shipped
    providers and the links K1 and K2 of the system test;
    `make check-catalogue-fixture` fails when it is stale. The per-block
    test of the console and the browser builds of RA1 to RA3 read it.

## Consequences

- A submission with an empty required setting of a provider is refused
  where it was stored before; existing drafts show the problem at the step.
- The browser test server validates every save with flow-api's own check.
- `FLOW_E2E_CONSOLE_PORT` and `FLOW_E2E_ISSUER_PORT` move the browser test
  servers; the sign-in and approval specs keep the default ports.

## Open points

- One successful run of RA1, RA2 and RA3 on the system test landscape
  (FLO-05-A2 "lauffähig") belongs to the joint test tickets.
- Values of earlier steps in the picker (their output schema) and samples
  from a test run instead of examples.
- Provider triggers in the guided start need a connection the guided start
  does not ask for; only link events are offered.

## References

- Specification: interface spec 6.1 (editor no. 6, 7); module spec Flow
  FL-04, FL-11, 1.2 (guided start), 1.4 (Zeitplan); FLO-05-A1 to A6,
  FLO-04, FLO-11
- ADR 0154, ADR 0161, ADR 0165, ADR 0166
