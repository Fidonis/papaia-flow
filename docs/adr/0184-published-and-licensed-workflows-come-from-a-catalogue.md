---
adr: 0184
title: Published and licensed workflows come from a catalogue
status: Proposed
date: 2026-12-16
deciders:
  - WilhelmSebastian
tags:
  - release
  - console
  - catalog
supersedes: null
superseded_by: null
---

# ADR 0184: Published and licensed workflows come from a catalogue

> Proposal. Builds on ADR 0064 (subflows pinned by digest), ADR 0114 (signed
> bundles, import and clone), ADR 0136 (the platform catalog as the one
> source in the stack) and ADR 0165 (templates of the guided start). Holds
> ADR 0001 and ADR 0181 in full: no paid edition, no code that gates
> features by licence (C4-04).

## Context

An organisation should not have to build every workflow itself. Three kinds
of ready workflows are asked for:

- **Templates** of everyday work, shipped with Flow (ADR 0165): five fixed
  definitions in flow-api.
- **Published workflows** from a public catalogue, taken like an add-on
  module of the suite: a leave request with calendar and filing, an invoice
  check with the document archive, an answer of the assistant with sources.
- **Licensed workflows** that an organisation obtains under a licence from
  Fidonis or a partner: worked-out processes of a trade, with their forms,
  checks and texts, maintained over time.

Today a workflow reaches another installation only as a signed bundle
(ADR 0114) that a person exports and imports by hand. Nothing lists the
workflows that exist, nothing tells an installation that a newer version is
there, and nothing records where a draft came from. A workflow of the
catalogue that other workflows call as a subflow (ADR 0064) must stay pinned
like any other.

Constraints:

- Every way into an environment stays a submission approved there
  (SE-12 c); a workflow from outside is never active without a review.
- flow-api holds no key material and writes drafts only (ADR 0044).
- The engine stays MIT in full. Flow contains no licence check, no key that
  unlocks a feature and no code path that depends on a payment (ADR 0001,
  C4-04). A definition stays readable YAML (no obfuscation): an organisation
  can always read, change and keep what runs in its installation.
- The platform catalog is the one source of what is offered in the stack
  (ADR 0136); Flow does not run a second registry.

## Decision

1. **Workflows are entries of the platform catalog.** A published workflow
   is a signed bundle of ADR 0114 with a catalogue entry of kind `workflow`:
   name, title and description in both languages, publisher, version
   (`major.minor`), the blocks and links it needs, the data class, and a
   `terms` field with one of `open` (free to use, the licence named, e.g.
   MIT) or `licensed` (a licence of the publisher applies). The core renders
   these entries like every other (`platform/services.json`); flow-api reads
   them through the same reader.
2. **Distribution decides who receives a licensed workflow, not Flow.** The
   catalogue service of the platform delivers the bundle of a licensed
   workflow only to installations entitled to it. Flow never asks whether an
   installation holds a licence and never refuses to run a definition
   because of one. What Flow checks is what it checks for every bundle
   today: signature, publisher key trusted by the installation, and the
   plan against this installation (blocks, links, data class).
3. **Taking a workflow writes a draft.** "Übernehmen" imports the bundle as
   a draft through the existing import path (ADR 0114) into a folder the
   person may write. The draft records its origin: `origin: catalogue`,
   publisher, version, bundle digest. Activation is a submission reviewed in
   this installation like any other. A missing block or link locks the entry
   with its reason, as for templates (ADR 0165).
4. **Updates are offered, never applied.** When the catalogue lists a newer
   version of a workflow an installation took, the library and the editor
   show "Neue Version 1.3 im Katalog". Taking it writes a new draft from the
   new bundle; the review shows the changes against the active version
   (changelog of ADR 0114). A local change to a taken workflow is kept: the
   new version is a draft beside it, and the author decides.
5. **Catalogue workflows can be called as subflows.** A workflow taken from
   the catalogue is a workflow of this installation; a `subflow@1` step
   names it by its short name, and the lock pins its deployment digest
   (ADR 0064). An update of the called workflow does not change a calling
   workflow until that one is released anew (T-28).
6. **One page in the console.** "Vorlagen" becomes "Katalog" with the
   filters Vorlagen (shipped), Öffentlich (`open`), Lizenziert (`licensed`)
   and Eigene (published by this organisation for its other installations).
   Each entry shows publisher, version, the blocks it needs and its terms.
   The library row and the editor title of a taken workflow name its origin
   and version.
7. **Names.** API, code, texts and records speak of the catalogue, of
   publishing, taking and terms. They use no wording of trade.

## Consequences

- **Positive**: ready workflows reach an installation the way add-ons do,
  with the review the installation requires. A licence is honoured by who
  receives a bundle, so the engine stays free of licence code and an
  organisation never loses access to what already runs. Publishers can
  maintain a workflow over versions, and installations see what changed.
- **Negative**: the platform needs a catalogue service that knows
  entitlements and delivers bundles per installation; that is new work
  outside this repository. A licensed definition is readable once delivered;
  its protection is the licence agreement, not a technical lock.
- **Neutral**: templates of ADR 0165 stay as they are and appear as the
  first filter of the page. Export and import by hand keep working.

## Alternatives considered

- **A registry of workflows in flow-api.** Rejected: a second source beside
  the platform catalog (ADR 0136), and each module would need its own.
- **A licence key checked by flow-control.** Rejected: code that gates a
  feature by licence (ADR 0001, C4-04), and a definition that stops running
  when a key lapses takes an organisation's own process hostage.
- **Encrypted or obfuscated definitions.** Rejected: an installation must be
  able to read and review every step it runs (SE-12 c), and a definition
  nobody can read cannot be reviewed.
- **Bundles by e-mail or file only.** Kept as the manual path, but it offers
  no listing, no update notice and no origin.

## Open questions

- Which component of the platform keeps entitlements and serves bundles
  per installation, and how an installation without a connection to it
  (offline, standalone edition) receives licensed workflows.
- Whether a publisher key is trusted per installation or by the platform.
- How a publisher withdraws a version that must not be taken any more,
  without touching installations that run it.

## References

- ADR 0001, ADR 0181 (licence of the product, C4-04)
- ADR 0044 (flow-api writes drafts only)
- ADR 0064 (subflow runs pinned by deployment digest)
- ADR 0114 (versions, signed bundles, import and clone)
- ADR 0136 (the platform catalog as the one source)
- ADR 0165 (guided start and templates)
