---
adr: 0216
title: Word documents are filled from templates, in place
status: Accepted
date: 2026-12-24
deciders:
  - WilhelmSebastian
tags:
  - documents
  - providers
  - security
supersedes: null
superseded_by: null
---

# ADR 0216: Word documents are filled from templates, in place

## Context

Offers, letters and reports leave a company as Word documents in its own
layout. The provider `docs` reads documents and writes only CSV, so the last
step of such a workflow was done by hand. Templates have to be written by the
people who own the layout, in Word, without help.

Word splits text into runs wherever it likes, also inside a placeholder, and
refuses a file whose namespace prefixes or parts do not fit together. Values
come from forms, foreign systems and language models and are not trusted;
neither is a template somebody uploads.

## Decision

1. **Two actions in `docs`**, both `read` and `safe`, without network:
   `docx_fields@1` lists the values a template needs as JSON Schema;
   `docx_fill@1` fills it and uploads the document as an artifact of the
   execution (ADR 0096).
2. **Placeholders are text in the document**: `{{name}}`, sections
   `{{#name}}` … `{{/name}}` and `{{^name}}` … `{{/name}}`, and three formats
   (`money`, `number`, `date`). No expressions: what has to be computed is
   computed in the workflow, where it is reviewed and versioned.
3. **The file is edited, not rebuilt.** The text elements with a placeholder are
   replaced at their byte offsets; everything else stays byte for byte. A
   serialiser would have to keep prefixes that only `mc:Ignorable` names.
4. **A value is text.** It is escaped and never read for placeholders again. It
   cannot create fields, links, relationships or parts.
5. **Templates are untrusted.** Macros, controls, embedded programs and content
   loaded from outside are refused. The path of an attached template, which
   Word writes into most documents and which names a person's folder, is
   replaced. Entries, unpacked size, ratio, repetitions and result are limited.
6. **A missing value stops the step** and all missing names are listed, unless
   the workflow says otherwise. An empty place in a contract must be a decision.
7. **`files/write_file@1` takes an artifact**, so the document can be stored.
8. **A release is bound to the file by its checksum.** The shipped template reads
   the presented file again after the decision and compares. The engine needs no
   change; an artifact cannot serve as the presented file, since it expires
   before a longer approval ends (ADR 0096, section 6).

## Consequences

- No new dependency.
- The manifests of `docs` and `files` change, so an installation has to accept
  both providers again.
- No PDF, no pictures as values. PDF needs a conversion service and a decision
  of its own.
- A template that uses a section as a condition with names inside is described
  as a list by `docx_fields@1`; the author of the form corrects that.

## Alternatives considered

- **A library that models Word documents**: rebuilds the parts it knows, adds
  two dependencies and still leaves placeholders split over runs to solve.
- **Content controls instead of text placeholders**: exact, but few authors know
  them, and repeating rows are hard to set up.
- **Expressions in the template**: a second language outside of review.

## Verification

- `packages/flow-providers/tests/test_docx_template.py`
- `packages/flow-providers/tests/test_files.py::test_write_file_stores_an_artifact_of_the_run`
- Template `s6-document-from-template` with its regression file.
