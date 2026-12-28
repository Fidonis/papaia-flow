---
adr: 0165
title: Guided start, templates and administration pages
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

# ADR 0165: Guided start, templates and administration pages

> The overview with a welcome, the guided start and the template gallery
> (FL-02; FLO-11), and the administration pages "Dienstkonten" and
> "Einstellungen" (FL-10; FLO-12). Builds on ADR 0115 (catalogue of usable
> types), ADR 0152 (service accounts) and ADR 0158 (connections).

## Context

A newcomer should reach a first draft without the editor, and an
administrator should see service accounts and the state of the connected
services in the console. The API already stored drafts, listed the
catalogue of usable types, the service accounts a caller may name and the
connected services. The reference templates of the definition package
(ADR 0093) are test material for authors of the API, not a gallery for
newcomers: they name connections and identities an installation replaces.

## Decision

1. **Gallery in flow-api.** `papaia_flow_services/templates` holds five
   templates of everyday work ("Antrag mit Freigabe und Ablage", "Neues
   Dokument verschlagworten", "Wöchentliche Übersicht per Benachrichtigung",
   "Urlaubsantrag", "Rechnungseingang prüfen"). `GET /start/templates` checks
   every block of a template against the catalogue of usable types of this
   installation. A missing block locks the template with "Nicht verfügbar:
   <Baustein> ist in dieser Installation nicht vorhanden.", and a block the
   catalogue lists as locked (the language model without a gateway) locks it
   with that block's reason. A template names no connection, so taking it
   needs no choice beyond name, folder, title and service account.
2. **The guided start writes a definition, nothing else.** Four questions
   with fixed choices: when it starts (form, fixed times, by hand), the
   fields of the form (at most ten, text, date or number), who decides
   (nobody, a person, a person of a group) and who hears of the result. The
   answers are closed objects with bounded lengths. Text answers may hold no
   `${`, because a title is shown as written and is also a template of the
   language. Values reach YAML only through the dumper. A workflow that
   starts by itself or waits for a decision runs under a service account
   (`FLOW-SCHEDULE-NO-SA` for fixed times). Otherwise it runs as the
   caller.
3. **One way to store a draft.** `POST /start/drafts` hands the definition to
   the handler of `POST /workflows` with `state: draft`. The plan against this
   installation, the rights on the folder, the right of use of the service
   account (FLO-27-A5) and the chain entry `workflow.draft_saved` (and so the
   `papaia.audit/1` row) are the same as for every draft. The answer says
   which way was taken (`start: template | guided`).
4. **Administration pages.** `GET /admin/service-accounts` shows, per
   service account, its purpose (the part after `svc-flow-`), the persons who
   assign it, who may use it, the connections shared with it and the newest
   workflows that act as it. `GET /admin/settings` returns the report of the
   connected services. Both need `create_connection`, which only `flow-admin`
   holds installation-wide; everyone else gets 403 before a store is read.
   The console shows "Kein Zugang" on a 403 and offers the group "Verwaltung"
   in the frame only to `flow-admin`. That is an offer, not the control.
5. **Welcome.** The overview greets with the three ways for persons with the
   right of an author (author, deployer, admin roles). It can be dismissed in
   the browser, and "Hilfe › Begrüßung erneut zeigen" (`/?welcome=1`) brings
   it back. Persons without that right see their tasks and the forms they may
   start instead of a new workflow.

## Consequences

- No new role, scope, table, network or volume. The new write operation
  produces the existing chain entry of a draft.
- The welcome's dismissal lives in the browser of the person. A per-person
  setting belongs to "Mein Bereich" (ADR 0142) and can replace it later.
- "Leer beginnen" leads to the library until the editor has a page of its
  own.
- Open: the trigger "Wenn in <Anbindung> etwas Neues eingeht" in the guided
  start, which needs a choice of the link's event. The page "Verbindungen"
  with secret entry (FLO-12-A1), the deputy and last use of a service
  account, and the state "gestört" of the connected services in the stack
  from the diagnosis of the delivery (FLO-12-A3). The link to Me from "Meine
  Einstellungen" (FLO-12-A4), and the archive variant of "Antrag mit Freigabe
  und Ablage" once the archive add-on declares an upload action.

## Addendum 1 (2026-12-25): templates that need a connection, templates that start as the person

Two templates fill Word documents (ADR 0216, ADR 0217): "Angebot aus einer
Word-Vorlage" and "Angebot aus der Wissensbasis mit Quellen". They read and
write files, and the second one searches with the rights of the person who
starts it. Point 1 ("a template names no connection") is amended:

- `gallery.connections` declares a placeholder with its provider and a label.
  `GET /start/templates` lists it; the console offers the connections of the
  chosen folder that belong to this provider. `POST /start/drafts` takes
  `connections` (placeholder to name), refuses a missing or unknown one and
  puts the name into the steps. The right of use is checked where it is
  checked for every draft, in flow-api. `GET /editor/connections` therefore
  also names the connections of the installation file the person may use: the
  shared directory of the delivery is one of them.
- `gallery.run_as: caller` keeps the identity mode of the template. The
  service account is still named: it runs the service blocks.
- The forms of both templates hold only fields the console can show. An offer
  has up to five items with a field each for text and price; a list of any
  length needs a form field for lists, which does not exist yet.
- `dependentRequired` of a form's schema is answered at the field that is
  missing. A text field of 1000 characters or more is shown with several lines.
- The texts inside a template are German, as in the five templates before;
  title and description are given in both languages.
- `docs/examples` holds a Word template for each, with the placeholders the
  steps fill. A test fills both.

## Addendum 2 (2026-12-25): a template asks who decides, and starts a new workflow

In use, a draft from a template could not be submitted: it named groups
(`accounting`, `team-lead`) no installation has. The form stood below the
tiles, out of sight, and asked for a short name.

- `gallery.who` gives every placeholder group a question ("Wer gibt das
  Angebot frei?"). `POST /start/drafts` takes `who` (placeholder to
  `{kind: person | group, subject}`), refuses a missing or unknown one and
  puts the answer into the approvals and notifications. Whether the group
  exists is checked where it is for every draft.
- `POST /start/drafts` always makes a new workflow. A name in use is refused
  with `409 FLOW-CLONE-NAME-TAKEN`; before, the draft became the newest
  version of the workflow that had the name.
- The form takes the place of the tiles. The short name comes from the title
  and stands under "Erweitert", which opens when the name was refused. The
  only service account is chosen already. The confirmation names the title.
- A draft of every template passes the check of a release: the two that hold
  personal data state purpose, legal basis, data subjects and retention, and
  every model step has its test cases. The statements are a proposal; author
  and reviewer check that they are true for the company.
