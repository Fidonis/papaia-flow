---
adr: 0194
title: Knowledge is stored in the linked systems, not in Flow
status: Accepted
date: 2026-12-17
deciders:
  - WilhelmSebastian
tags:
  - links
  - knowledge
supersedes: null
superseded_by: null
---

# ADR 0194: Knowledge is stored in the linked systems, not in Flow

> Builds on ADR 0072 (knowledge lookup) and the link contract
> (`docs/providers/links.md`).

## Context

Authors want to put documents and texts into a knowledge base from a
workflow so that the assistant finds them later. The platform has no
knowledge store of its own; knowledge lives in connected systems such as
Nextcloud or Paperless, which index what they hold.

## Decision

1. **Flow keeps no knowledge store**, no index and no embeddings.
2. **Storing is an action of a link.** A workflow stores knowledge by an
   action of a linked system whose contract declares it: effect `write`,
   and the tag `knowledge.store` on the action (`tags` in the `flow:`
   section of the add-on, a closed list in `link.v1.schema.json`). The
   catalogue carries the tags; the palette of the editor shows these
   actions under their own heading "Wissen ablegen" and nowhere else. A tag
   on an action that does not write is ignored.
3. **The system does the rest.** Splitting into parts, indexing and the
   rights of the stored document belong to the target system.
4. **Same rules as any write.** The connection must serve `write`, the data
   class is capped by the link (`FLOW_LINK_INSTALL_MAX_CLASS`), confidential
   writes need an approval, and the run identity decides the rights.

## Consequences

* Knowledge stays where the people already manage it, with its rights.
* A system without such an action cannot be written to from Flow.

## Alternatives considered

* **A vector store inside Flow.** Rejected: a second copy of documents with
  rights of its own.
