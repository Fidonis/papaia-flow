# CORE-P09: The CloudEvents source of events a core profile sends to Flow

| | |
|---|---|
| Target | `papaia` (core) at `1ccc59a` (`feat/rag-isolation-and-classes`, Fidonis/papaia#878) |
| Status | draft, not filed |
| IDs | Flow ADR 0197, ADR 0136, ADR 0115; Fidonis/papaia-flow#68 |
| Dependencies | none |
| Patch | no |

## Problem

- The core renders the delivery of the ingester's change events (profile
  `rag`, `CORE_SENDS` in `tools/lib/events.py`) and writes the entry id into
  `QI_EVENTS_SOURCE`: `qdrant.ingest`.
- The ingester puts that value into the CloudEvents `source` of every event.
  Left empty, it derives `urn:papaia:addon:<link>` from a target that ends in
  `/links/<link>/events`.
- Flow derives the link `qdrant-ingest` from the entry and declares its
  events with the source `urn:papaia:addon:qdrant-ingest` (ADR 0136). Its
  receiver refuses a structured CloudEvent with any other source
  (`wrong_source`, ADR 0115). Every change event of the knowledge base would
  be refused, and template S5 would never start.

## Proposal

1. For a core send whose receiver is Flow's `/links/{entry_slug}/events`,
   render `QI_EVENTS_SOURCE` empty, so the ingester derives
   `urn:papaia:addon:<entry slug>` itself; or render that value directly
   (`urn:papaia:addon:qdrant-ingest`).
2. Name the rule in `docs/events.md`: the source of a delivery to a receiver
   of the catalog is `urn:papaia:addon:<entry slug>`, the same for add-ons
   and core profiles.
3. A test of the render: the `rag` profile with a receiving Flow gives the
   source Flow's receiver accepts.

## What Flow does until then

Nothing: the receiver keeps refusing an event whose source differs from the
declaration, because the source is part of what a person approved.
