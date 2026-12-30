---
adr: 0096
title: Input artifacts for provider steps and mail attachments
status: Accepted
date: 2026-11-18
deciders:
  - WilhelmSebastian
tags:
  - artifacts
  - providers
  - mail
supersedes: null
superseded_by: null
---

# ADR 0096: Input artifacts for provider steps and mail attachments

## Context

AR-62 has providers fetch input artifacts with a short-lived token bound to
the execution. flow-ingress serves `GET /artifacts/{ref}`, but nothing ever
issued such a token for a step. Only `batch@1`, which flow-control runs
itself, read artifacts.

A1 needs the PDF attachments of a mail. The `mail/received@1` event names
attachments only, because the event must stay within GW-51. `mail` is a
`pull` provider, so it has no channel to upload while it is polled.

## Decision

1. **Fetch an attachment on demand.** A new action `mail/attachment@1`
   (`read`, `safe`) takes the message `ref` of the event and the
   attachment `index`.
   - It uploads the attachment as an artifact bound to its own execution
     (ADR 0080), at most 25 MiB (GW-04).
   - It returns `{artifact: {ref, size, sha256, media_type}, name,
     content_type}`.
   - Only attachments a workflow asks for leave the mailbox, which serves
     data minimisation.
   - A message whose folder was renumbered (`UIDVALIDITY`) is `permanent`.
   - The folder must be allowed by the connection.
2. **Hand an artifact to a step.** When flow-control hands a provider step
   to a worker, it looks through the step input for artifact references:
   objects with `ref` (`art_` and 32 hex digits) and `sha256`.
   - An artifact may be handed over only if it belongs to the run: it was
     uploaded for an execution of this run, or for the subscription of its
     trigger. The same rule applies to `batch@1`.
   - The checksum must match the reference.
   - flow-control then adds a fetch token, which is valid for
     `ARTIFACT_TOKEN_TTL_S`. The token is bound to the artifact and to this
     execution, and it is marked as input.
   - Otherwise the step fails `permanent` before the call, with detail
     `artifact_not_of_run`; nothing is sent.
   - The token is added only to the call that goes out. It does not enter
     the stored plan, the argument hash of the access log, or any log.
3. **Fetch with the token.** flow-ingress accepts an input token for an
   artifact of another execution, because flow-control checked that the
   artifact belongs to the run. Execution tokens keep their rule.
4. **SDK.** `papaia_flow_sdk.artifacts.fetch_input` fetches the artifact
   and checks size and checksum. A refused, missing or changed artifact is
   `permanent`; only a failed connection is `retryable`.
5. **`docs`.** All readers take `artifact` in place of `content`.
6. **No reference, no extension of life.** An input artifact keeps its
   upload expiry (24 h, `ARTIFACT_UNREFERENCED_TTL_S`); handing it over does
   not mark it `referenced`. This keeps attachments out of the store beyond
   the steps that read them. A step that runs after the expiry is refused
   like a foreign artifact.

## Consequences

- A1 runs end to end on shipped providers: `mail/attachment@1`, then
  `docs/pdf_text@1` with the artifact.
- Any provider step can read the export pages of `sql` and `docs` of the
  same run, and the claim-check bodies of `webhook`.
- Finding, resolved by ADR 0097: artifacts that an event references
  (`flowartifacts`) never expired, and the retention purge of ADR 0088 did
  not cover them. They are now erased with the run data of their event and
  of its runs; an event that started no run keeps them for 24 hours.

## Amendment of 2026-11-20: artifact steps (ADR 0125)

`artifact.put@1` and `artifact.get@1` now run in flow-control on this store
(ADR 0125). An artifact a step puts is bound to the execution of that step
like an upload, keeps the upload expiry of section 6 and is erased with the
run (ADR 0097), so section 2 hands it to a provider step of the same run.
`artifact.get` reads by a narrower rule than section 2: an execution of the
run or of a run of its chain (ADR 0116), or an artifact of the trigger's
subscription only if the run's own event names it; it is refused with
`artifact_not_of_run` otherwise. No artifact passes between a parent and a
subflow or a batch chunk. Sections 2 to 6 are otherwise unchanged; aligning
the hand-over and `batch@1` with the narrower rule is open (ADR 0125).

## Amendment of 2026-12-30: files in the fields of an action (ADR 0228)

The link bridge and the MCP bridge fetch an input artifact with the token of
section 2 and fill a field declared with `contentEncoding: base64` with its
content. Sections 2 to 6 are unchanged.

## Verification

- `packages/flow-contract/tests/test_flow_side.py::test_artifact_upload_fetch_and_tokens`
  (DB): input token.
- `packages/flow-services/tests/test_input_artifacts.py` (DB): ownership,
  checksum, subscription, refusal.
- `packages/flow-services/tests/test_worker_protocol.py::test_an_artifact_of_the_run_is_handed_over_with_a_token`
  (DB): the claim hands the token out, the stored run has none, a foreign
  artifact is never sent.
- `packages/flow-providers/tests/test_mail_inbox.py::test_an_attachment_is_read_without_changing_the_mail`,
  `::test_an_attachment_is_uploaded_for_the_execution`.
- `packages/flow-providers/tests/test_exports.py::test_readers_take_an_artifact_of_the_run`.
- Template `a1-invoice-mail`.
