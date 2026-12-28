---
adr: 0197
title: A changed document of the knowledge base is read by the run, at the class of the search
status: Accepted
date: 2026-12-19
deciders:
  - WilhelmSebastian
tags:
  - templates
  - identity
  - links
  - data-classes
supersedes: null
superseded_by: null
---

# ADR 0197: A changed document of the knowledge base is read by the run, at the class of the search

> Applies ADR 0123 (identity of runs started by events) and ADR 0136 (links
> from the platform catalog) to the change events of the knowledge base.
> Template S5; Fidonis/papaia-flow#68.

## Context

The ingester of the knowledge base reports `document.added@1`,
`document.updated@1` and `document.removed@1` for the documents it indexes
(catalog entry `qdrant.ingest` of the core profile `rag`). The events carry
ids only: job, collection, `document_id` (the point id of the document's
first chunk), content hash and run of the ingester. Title, path and text are
left out on purpose, so that an event can be received by a workflow of any
class. Whoever wants the content reads it with its own identity and rights
from the search server (`qdrant.collections`, audience `mcp-qdrant`), whose
reads are `read_document` (by the document's `source`) and
`scroll_collection` (points by filter); neither takes the point id directly.

A template should show the pattern: react to a changed document, read it,
do one useful and safe thing with it. Three questions were open: whose
identity reads, how the id becomes a document, and how the content of a
collection is kept from routes and channels below its class.

## Decision

1. **Template S5 `knowledge-document-summary`.** Triggers
   `qdrant_ingest/document_added@1` and `qdrant_ingest/document_updated@1`
   (the names flow-control derives from the entries, ADR 0136); a removed
   document has nothing to read and starts nothing. Steps: a document of
   another collection ends the run as skipped; `scroll_collection` with the
   filter `{must: [{has_id: [<document_id>]}]}` and `limit: 1` finds the
   first chunk and its `source`; `read_document` reads the first 12 chunks of
   that source; `llm@1` writes a summary of at most five sentences; `notify@1`
   sends it to a role. The output is a notification, not a write: the
   template changes nothing in the knowledge base.
2. **The run's service identity reads.** An event starts the run, so it is a
   `service` run (`svc-flow-knowledge`) and acts as no person (ADR 0123).
   Both reads are actions as the person; they carry the run's token for
   `mcp-qdrant`. flow-control obtains one only while the installation pairs
   `flow-engine` with that audience (ADR 0196) or lists the link in
   `FLOW_OIDC_RESOURCES`, and while the identity provider lets the client of
   the service identity obtain it. The search server maps the token to the
   service account and checks its grant on the collection on every read.
3. **Fail closed.** No run token: the step is refused before anything is sent
   (`FLOW-LINK-NO-RUN-TOKEN`), nothing reaches the search server, the model
   or the team, and the run fails into the failure notice (S1). No point for
   the id (removed again, or not visible to the service account): the run
   ends as failed before the document is read. A refused read
   (`not_found`, `forbidden`) fails the run before the model is asked. There
   is no `try@1` around a read.
4. **The event never chooses what is read.** Event data is untrusted. The
   collection that is read is the setting `collection`; an event of another
   collection reads nothing. The event's `document_id` only goes into the
   `has_id` filter, inside the rights filter the search server adds. The
   model's answer is text for the team; recipients come from the setting
   `team_role` (ADR 0159).
5. **The class of the workflow is the class of the search.** S5 is
   `confidential`, the highest class the search server declares for its reads
   (`data_class_max`). Every place the content goes after the read follows
   from it:
   - the model route must take `confidential`; a route below it is refused at
     the release and at the claim, before the model sees anything
     (`FLOW-MODEL-CLASS`, `FLOW-LLM-ROUTE-REFUSED`, ADR 0155);
   - a notification channel whose ceiling is below `confidential` gets a
     pointer to the run, never the summary (ADR 0113, ADR 0118);
   - the search server itself refuses a collection above the route class of
     the caller; Flow sends no route class, so the server's default applies
     (`internal` in the stack), which is below the class of the workflow.

   A workflow derived from S5 must not lower `data_class` below the class of
   the collection it watches; the template says so. A runtime check of the
   collection's class in the workflow is not made: the operation that names
   it (`get_collection_info`) declares `internal` as its highest class, so a
   `confidential` workflow may not call it (`FLOW-REL-LINK-DATA-CLASS`).

## Consequences

- An installation gets a working pattern for "a document changed, tell the
  team" without a person's token and without writing anything back.
- What the operator sets up for S5 (all outside Flow):
  - the links `qdrant-ingest` and `qdrant-collections` approved in Flow;
  - the pairing `flow-engine` → `mcp-qdrant` (effect `r`), or the resource
    entry `qdrant_collections=mcp-qdrant`;
  - the audience `mcp-qdrant` for the client of `svc-flow-knowledge`;
  - an `r` grant on the watched collection for its service account
    (`service-account-<client>`); on an identity collection the service
    account sees only points that name it;
  - a model route and the team's notification channels at `confidential`.
- New regression file of S5 (five cases) and an end-to-end test over the
  receiver, the registry, the claim, the link bridge and the worker against
  stand-ins of the search server, the token source, the gateway and the
  outbox (`test_knowledge_document_events.py`). No change of schema, API,
  migration, contract or settings.

## Addendum (2026-12-26): the add-on declares `svc-flow-knowledge`

The add-on accepts only the service accounts its manifest declares
(ADR 0169, ADR 0209), and it declared none for this template: a release of
S5 was refused with `FLOW-SERVICE-ACCOUNT-UNDECLARED`. The manifest now
declares `svc-flow-knowledge` with the audience `mcp-qdrant`, the effect
read and no realm role. The core keeps its key like the one of
`svc-flow-notify`; flow-pki-init copies it to the identities of workflows.

`svc-flow-events` was not given the audience instead: every run a webhook
or a schedule starts would then hold a way to the documents, and the search
server could not tell the two purposes apart. One account per purpose keeps
the read right on a collection a decision about the knowledge base alone.

The bundle names no entry of the catalog (FLO-26-A5). The audience of the
account is the one exception besides the two service names of the core
(ADR 0198): the core takes the audiences of a declared account as names
only, so no setting can carry it. The check spares exactly that one line of
the manifest.

Still the operator's: the pairing, the read right on the collection, the
links and the rights `use` and `assign` on the account. The read right names
the account by its user id (`user:<user id>`), since the account holds no
role. The audience reaches the account only while the core's profile `rag`
serves the search server (core 1.16.0, which this bundle needs).

## Alternatives considered

- **Write the summary back into a collection** (`upsert_documents`, or the
  upload route of the manager). Rejected for the template: it needs a write
  pairing and an `rw` grant for a service account, and it creates content of
  the collection's class from a model answer. A workflow may add it with its
  own release.
- **Read `get_collection_info` and skip collections above the class.**
  Rejected: refused at release for a `confidential` workflow (see 5), and the
  field is missing before the search server's release that classifies
  collections.
- **Carry title or text in the event.** Rejected by the ingester's design:
  the event would take the class of the documents, and fewer workflows could
  receive it.
- **Run as the owner of the document.** The event names no person; ADR 0123
  rejects runs on behalf of an owner.

## Checked against stand-ins only

- The search server, the token source of the installation, the model gateway
  and the notification outbox are stand-ins in the chain test; the
  `has_id` filter inside the search server's rights filter was not run
  against a live search server.
- No stack runs S5 yet: the ingester's entry `qdrant.ingest` is not declared
  in the catalog and no ingester release that sends events is pinned
  (Fidonis/papaia#864, Fidonis/papaia#868); the core sets the CloudEvents
  `source` of the ingester to the entry id, which Flow's receiver refuses
  (proposal CORE-P09); the search server's address in the catalog is `http`,
  and the link bridge never sends a run token in clear text.

## References

- ADR 0056, ADR 0113, ADR 0118, ADR 0123, ADR 0136, ADR 0155, ADR 0159,
  ADR 0196
- [CORE-P09](../upstream/core-p09-source-of-core-events.md)
