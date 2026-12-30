---
adr: 0224
title: Explanations in the console open on demand
status: Accepted
date: 2026-12-29
deciders:
  - WilhelmSebastian
tags:
  - console
  - accessibility
supersedes: null
superseded_by: null
---

# ADR 0224: Explanations in the console open on demand

## Context

Many pages of the console showed a lead paragraph, a sentence under every
field and a description under every section heading. In the review of
2026-12-29 the product owner found the page "Neuer Ablauf" too full of text
and asked for help that is there when asked for, not shown all the time, in
the whole console. The kit 0.6.0 has no pattern for this.

## Decision

1. **One component.** `Help` in `apps/console/src/kit.tsx` draws a ghost
   button of the kit with the symbol "info" after a label or a heading. It is
   named "Hilfe zu „…“", carries `aria-expanded` and `aria-controls`, and
   shows or hides the text right below it. `HelpLabel` puts a label and its
   help in one line; `Section` takes the purpose of a section as `about`.
   No `details` element, because the kit's design check does not finish on
   the overview with one.
2. **Still a description.** The hidden text stays in the page with its id, so
   an input that names it in `aria-describedby` keeps its description for a
   screen reader.
3. **What goes on demand.** Explanations of what a field, a choice or a
   section is for, and format rules a validation message repeats.
4. **What stays visible.** Text that says a state or a consequence: an
   unavailable block, a missing right, too few runs for figures, that a
   secret cannot be read again, how long approvals are kept, which versions
   a rule applies to, and the progress of a guided step.

## Consequences

- The pages are shorter; a person who needs the explanation opens it with
  one click or the keyboard.
- New help text in the console uses `Help` or `HelpLabel`; a plain paragraph
  under a field is a finding in review.
- A later kit pattern for help replaces the component without changing the
  texts.
