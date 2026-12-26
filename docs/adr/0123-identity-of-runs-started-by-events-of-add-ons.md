---
adr: 0123
title: Identity of runs started by events of add-ons
status: Accepted
date: 2026-11-20
deciders:
  - WilhelmSebastian
tags:
  - identity
  - providers
  - add-ons
  - templates
supersedes: null
superseded_by: null
---

# ADR 0123: Identity of runs started by events of add-ons

> Amended by ADR 0196 on 2026-12-18: the resource of run tokens of points 2
> and 3 is no longer only an entry of `FLOW_OIDC_RESOURCES`. A link of the
> platform catalog whose entry names `flow-engine` among its approved
> callers (`azp`) is one as well; `FLOW-LINK-NO-RUN-TOKEN` stays for every
> other provider.

## Context

"A document is added in the archive, then a page in the wiki or a note in
the CRM" starts with an event of the archive add-on
(`paperless/document_added@1`, ADR 0115). The archive declares one action,
`paperless/get_document@1`, with `identity: person` (audience
`mcp-paperless`); the wiki declares its actions with `identity: service`
(one wiki account, `Papaia-flow`). ADR 0115 §10 refuses a `service` action
in a step with a person's rights. The question was which token the read gets
in a run that no person started, whether one run may use both kinds of
action, and whether the archive's tool server accepts anything but a
person.

What the code does today, read and then pinned by tests
(`packages/flow-services/tests/test_event_identity.py`):

1. **A run started by an event is always a `service` run.** The validator
   refuses `run_as.mode: caller` with a trigger of a provider or a link
   (`FLOW-IDENTITY-SERVICE-REQUIRED`, ADR 0092); `approver` and `owner` are
   not offered (ADR 0011). The run has no starter (`started_by` empty).
2. **An action as the person forwards the run's token, whoever that is.**
   `StepAuth.for_step` obtains a token only for a provider the installation
   lists in `FLOW_OIDC_RESOURCES`; in a `service` run it is a client
   credentials token of `run_as.identity` for that audience (ADR 0056). The
   link bridge forwards it unchanged. So `get_document` in an event-started
   run carries a token of the service identity for `mcp-paperless` -- or,
   when the archive is no resource, no token, and the bridge failed the call
   with `auth` after the step had been handed out.
3. **Mixing works already.** In a `service` run the release analysis and the
   claim admit both a `service` action (the step is in a service section)
   and a `person` action (nothing refuses it). The refusal of ADR 0115 only
   bites in a section of a person.
4. **The archive's tool server takes any token of the issuer for its
   audience** (`paperless-mcp-rbac` 0.1.1, `src/auth/oidc.py`,
   `src/mcp_app/middleware.py`): signature, issuer, expiry, audience
   `mcp-paperless`, and a `preferred_username`, which it passes to the
   archive as the remote user. A Keycloak service account is named
   `service-account-<client id>`, so a run token of `flow-sa-office` reads
   as the archive account `service-account-flow-sa-office`, with that
   account's permissions in the archive. The server needs no change for it.
5. The shipped template S2 does not call `get_document`; it looks the
   customer up by the title of the event. The event carried
   `document_id`, `title` and `added` only, and the map of the add-on read
   `input.body.title` and `input.body.added` although the relay leaves empty
   fields out: an event without a title would have been quarantined.

## Decision

1. **The event carries the metadata (option a), and the templates read
   nothing.** The archive's relay forwards `owner`, `correspondent`,
   `document_type`, `tags` and `link` besides `document_id`, `title` and
   `added`; never the text. Its data schema bounds every field (the link
   to `http(s)://host[:port]/…/documents/<id>/` with plain path
   characters), and the map gives every optional field a value of its type
   (`''`, `[]`) with `has()`, so a workflow tests a field instead of failing
   on a missing key. Event data stays untrusted (`flowtaint: untrusted`);
   the owner is data about the document, never an identity a run acts as.
2. **A read that is needed runs as the run's service identity (option b,
   without a new action).** `identity: person` means "the token of the run's
   identity": the person in a section of a person, the service identity in a
   `service` run. The archive maps it to its own account of that identity,
   whose permissions decide. The operator sets up three things: the add-on
   in `FLOW_OIDC_RESOURCES`, the audience for the client of the service
   identity in the identity provider, and the account in the archive with
   view permission on the documents meant for Flow only.
3. **No call without a run token.** flow-control refuses a step of an
   action with `identity: person` whose provider is no resource of run
   tokens of the installation, before anything is sent: `link_token`,
   `FLOW-LINK-NO-RUN-TOKEN` (permanent, `error.detail`, catchable by
   `try@1`). `Links.refusal` takes `resource`; the other reasons come first.
4. **Mixing identities stays per section.** In a `service` run both kinds
   of action are allowed in any step; in a run of a person, `service`
   actions only in a `block` with `as: service` (ADR 0092). The refusal of
   ADR 0115 §10 stays.
5. **Audit attribution.** A run started by an event is attributed to the
   event (`source`, `id`, `flowlink` in the run's input) and to the workflow
   and its release; calls with a run token carry the context assertion with
   the token's subject, calls with a key are attributed by the application to
   its own account (the wiki's history names `Papaia-flow`, the archive's the
   service account). Nobody's name is borrowed.
6. **Templates.** S2 looks the customer up by the correspondent (the title
   when there is none) and adds the link to the note. New S4 "document in
   the archive, page in the wiki": trigger filter on the tag `wiki`,
   `mediawiki/create_page@1` with `title`, `source` and `comment`; the source
   is a reference (number, title, type, date, link), every piece of event
   text escaped inside its own `<nowiki>` span; data class `internal`
   (the wiki account's pages are readable by every signed-in person), the
   owner is not written. Both run as `flow-sa-office` and read nothing.

## Rejected

- **(c) On behalf of the owner by a standing grant.** Needs the `owner`
  mode, which ADR 0011 keeps out of this release, a custody of renewable
  person tokens or offline sessions per workflow, and a consent record per
  person and workflow. Attribution would name a person who did nothing in
  the run. Far more effort and more personal data than the case needs.
- **A separate action `get_document_as_service`, or an identity chosen per
  approval.** The tool server already maps whatever token it gets; a second
  action would declare the same call twice, and a per-approval choice would
  put an identity decision into a decision about something else.
- **Refusing `person` actions in `service` runs.** Would break the shipped
  S2 (its CRM lookup is such an action) and the read that option b needs;
  the token is the run's own, one audience, at most 300 s, and the
  application's permissions of that account bound it.
- **A new declaration field saying whether a tool server accepts a service
  identity.** No add-on needs it today: the wiki declares `service`, the
  archive accepts both. Open below.
- **Checking the declared `audience` against `FLOW_OIDC_RESOURCES`.** The
  installation decides the audience (ADR 0056); a mismatch ends in a refusal
  by the application, which the run reports.

## Consequences

- The common chain needs no token of anybody for the archive; the only
  credential is the wiki's or the CRM's key from the connection.
- A missing resource entry is a clear, catchable error before the call
  instead of a refusal inside the bridge after it.
- `link.REFUSAL_CODES` has `link_token`; `ControlApi.link_refusal` is a
  protocol with the keyword `resource`. New error code
  `FLOW-LINK-NO-RUN-TOKEN` (de, en). No schema, API, migration or contract
  change.
- Add-ons (branch `feat/event-identity`): relay, schema, map, README of the
  archive; version 1 of the event stays (only optional fields were added).

## Amendment of 2026-11-20 (second review): the link in the wiki page

The template `s4-archive-page-in-wiki` checks the shape of the archive's
link again with `matches()` before it writes it into the page (the shape of
the archive's event schema: `http(s)://host[:port]/…/documents/<n>/`). The
schema check of the event stays the first line; a link of another shape
(a schema of a later version, a relay that maps differently) is left out
of the page with "The archive gave no usable link." Regression case in the
template's `regression.yaml`.

## Checked against stand-ins only

- The archive's tool server, the wiki's tool server, the token source of
  the installation and the one-time secret reference are stand-ins in the
  chain test; the receiver, the link bridges, the claim and the worker are
  Flow's own code in the test.
- The archive's webhook parameters (`{{ owner_username }}`,
  `{{ correspondent }}`, `{{ document_type }}`) were not checked against a
  running archive; tags are sent as a fixed value per archive workflow.
- That Keycloak puts `preferred_username = service-account-<client>` into a
  client credentials token, and how the archive treats a remote user it does
  not know, were not checked on a live system; the README asks to create the
  account beforehand.

## Open

- A declaration field for a `person` action whose tool server must never be
  called with a service identity.
- The tags of a document as event data straight from the archive (no
  placeholder known); today one archive workflow per tag.
- The wiki's tool server cannot take a run token of a person; writing a
  page as the person who acted needs the wiki's own sign-in for Flow.
- The other add-ons in the platform declare no events yet.
- The CRM of the templates is a declaration in tests only; no add-on ships
  it.

## Amendment (19.12.2026): the templates read the document

The archive add-on as shipped (papaia-addons paperless, `document.added`
version 1) delivers `document_id` only; its relay forwards nothing else, and
its payload schema allows no other field. Decision 1 (option a) does not
hold for that add-on: S2 and S4 would never see a title, a tag or a link, and
R2 would never see the document type.

1. **The templates follow option b.** S2, S4 and R2 read the document with
   `paperless_documents/get_document` as the run's service identity
   (decision 2), right after the trigger. The guided-start template
   "Tag a new document" did so already.
2. **Numbers, not names.** The archive gives type, correspondent, owner and
   tags as numbers. A filter that decision 1 put on the trigger moves into
   the run: S4 ends `skipped` unless the tag number of the setting
   `wiki_tag` is on the document, R2 unless its type is the number of
   `order_type`. Both settings default to 0, which is no number in the
   archive, so an installation that sets nothing gets no page and no order.
   R2 sets the tags `review_tag` and `booked_tag` by number, keeping the
   document's other tags (`update_document` replaces the list), and writes
   the ERP reference with `add_note`.
3. **The link is built from a setting.** S2 and S4 build
   `<archive_url>/documents/<id>/` from the setting `archive_url` and leave
   the link out while it is empty or has another shape.
4. **S2 looks the customer up by the title.** The correspondent is a number
   in the archive; there is no lookup of its name without a loop over all
   correspondents.
5. **What a tool returns.** An action `via: tools` answers
   `{content, structured}`; the fields of the document are read from
   `steps.read.output.structured`.
6. **Cost.** Every event costs one read in the archive, also for documents
   the run then skips, and the archive account of the service identity
   needs view permission on the documents meant for Flow.

## Amendment of 2026-12-19: events that carry ids only (ADR 0197)

The change events of the knowledge base carry ids only, so a workflow has to
read the document (option b of decision 2). The new template S5 does it as
the run's service identity on the search server, with a run token for the
search server's audience that flow-control obtains through the pairing of
ADR 0196 or the resource entry; without one it is refused before anything is
sent (decision 3). The event chooses neither the collection nor anything
else that is read: the collection is a setting of the workflow.
