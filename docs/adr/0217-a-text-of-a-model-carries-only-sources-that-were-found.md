---
adr: 0217
title: A text of a model carries only sources that were found
status: Accepted
date: 2026-12-24
deciders:
  - WilhelmSebastian
tags:
  - documents
  - language-model
  - knowledge
supersedes: null
superseded_by: null
---

# ADR 0217: A text of a model carries only sources that were found

> Builds on ADR 0216 (Word documents from templates), ADR 0159 (model
> answers are data) and ADR 0136 (blocks from the platform catalog).

## Context

A proposal or a report often repeats what a company has already written
somewhere. A workflow can search the knowledge base as the person who asks,
let a model write from the passages and fill a Word template. The parts exist.
What is missing is an answer to the question every reader asks: where does
this sentence come from? A model names sources that do not say what it claims,
mixes up their numbers, or writes without one. A document that looks proven
and is not is worse than one without sources.

## Decision

1. **`docs/cited_text@1` checks and numbers the sources.** Its input is the
   answer of the model (`sections`: per section a list of paragraphs with
   `text` and `quotes`) and the passages the model has read (`passages`, the
   hits of the search). It compares text; no model takes part.
2. **The model quotes, it does not number.** It copies the words that prove a
   paragraph. The step looks them up in all passages and prints the number,
   title and pages of the passage found. Numbers the model wrote are removed.
3. **A paragraph is supported when it has a quotation, all of them were
   found, and its figures stand in the passages found.** A true quotation does
   not carry a wrong amount, term or date next to it: every figure written in
   digits has to stand in a cited passage, written the same way. One invented quotation makes the paragraph unsupported. Case,
   white space, quotation marks and dashes may differ; words, numbers and
   their order may not. At least one quotation has four words or more; a
   shorter one proves nothing alone.
4. **The author decides about the rest.** `unsupported` is `error` (default:
   the step fails), `mark` (`[ohne Beleg]`, `[no source]` in the text) or
   `drop`. The output lists these paragraphs in every case that goes on.
5. **The template `s7-document-with-sources` shows the way.** The search runs
   as the person, everything after it as the service account, and a second
   person releases exactly the file presented (as in S6).

## Consequences

- Every source number in the document leads to a passage that holds the quoted words.
- The check proves that the words and figures exist, not that the paragraph follows from
  them. In trials with a real model a response time of four hours became a
  promise to repair within four hours: quotation and figure were right, the
  statement was not. Numbers written as words are not checked either. The
  release by a person stays necessary; the template has one.
- The draft shows its readers text from documents of the person who asked,
  also when they may not open these documents themselves. The author chooses
  the readers of the drafts and of the release accordingly. The data class of
  the workflow bounds what the search hands out.
- A model has to follow the output schema and copy words exactly. A weak model
  leaves more paragraphs marked, never wrong sources.
- A long answer needs time: `FLOW_LLM_TIMEOUT_S` (default 30 s) bounds a call.

## Alternatives considered

- **The model names the number of the passage.** Rejected: it is the very
  statement that cannot be trusted.
- **The quotation check of the search server.** It reads the whole document
  again with the rights of a person, whose token does not outlive a wait, and
  it is offered by one server only. Here the passages of the run are enough.
  It stays the right tool inside a conversation.
- **A second model as judge.** Rejected as the check: its answer is again an
  answer of a model. It can be added as a step of its own.
- **A built-in step type.** Rejected: it transforms data for documents, like
  the other actions of `docs`.

## Addendum 1: a version for the reader outside

A text with source numbers, marks and names of internal documents cannot go to
a customer, and whoever cleaned it by hand would change a file after its
release. `docs/cited_text@1` therefore also gives `plain`: the supported
paragraphs alone, without numbers and marks. The unsupported ones are left out
whatever `unsupported` says, since a mark is the only thing that keeps such a
paragraph from being read as proven.

The gallery template fills one Word template twice and presents both files. The
release holds for both: if either was changed afterwards, neither is released.
The file for the customer carries the plain name, so that the one with internal
sources is not sent by mistake.
