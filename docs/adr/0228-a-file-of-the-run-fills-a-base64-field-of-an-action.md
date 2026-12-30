---
adr: 0228
title: A file of the run fills a Base64 field of an action
status: Proposed
date: 2026-12-30
deciders:
  - WilhelmSebastian
tags:
  - artifacts
  - links
  - security
supersedes: []
superseded_by: null
---

# ADR 0228: A file of the run fills a Base64 field of an action

> Builds on ADR 0096 (input artifacts of a step) and extends the link bridge
> (ADR 0115, ADR 0227) and the MCP bridge (ADR 0075). ADR 0125, ADR 0159,
> ADR 0180 and ADR 0192 hold as they are.

## Context

A run holds a file as an artifact: a mail attachment, an answer kept as a
file, a file read from a share. An action of an add-on that takes a file
declares a string field with the content as Base64 text, such as
`file_base64` of `upload_document` of the document archive. No shipped step
turned one into the other: both bridges passed the reference on as it was, the
declared schema refused the object, and `artifact.get@1` refuses binary
content. Writing the content into the run as Base64 would put whole files into
the run record.

flow-control already did its half. At the claim it checks every reference in
the input of a provider step, whatever provider it is, and adds a fetch token
bound to the artifact and the execution (ADR 0096).

## Decision

1. **The declared schema names the field.** A field the approved schema
   declares as a string with `contentEncoding: base64` also takes an artifact
   reference of the run. The bridges follow `properties`, `items`,
   `prefixItems`, local `$ref`, `allOf`, `anyOf` and `oneOf`. A field that
   also takes an object is no file field: the target gets what it asked for.
   A reference anywhere else is not resolved. Add-ons change nothing, and no
   capability gets another hash.
2. **One order for both bridges.** The other fields, the token and the
   declared size are checked first, and nothing is fetched when one of them is
   wrong. Then the bridge fetches the file over its own channel to
   flow-ingress, checks size and checksum, writes it as Base64 (standard
   alphabet, padded), checks the complete input against the declared schema
   and calls the target.
3. **The smaller bound counts.** A file is bounded by what `maxLength` of the
   field takes as Base64 and by the limit of an artifact (25 MiB, GW-02). The
   files of one call share the limit of an artifact, and a bridge makes one
   call with files at a time: the content is held in memory until the target
   answered. A call that waited for half of its time, or for 240 s, ends as
   `retryable`: its fetch token is good for 300 s from the claim. The server
   of the target may take less than all of these: servers built on the `mcp`
   library 1.30.0 refuse a request above 4 MiB, a file of about 3 MiB. The
   bridge learns it from the answer 413. Nothing was done then, and the step
   gets `file_too_large` for the largest file of the call.
4. **Errors with nothing done.** `file_too_large` and `file_not_handed_over`
   are `invalid_input`; `file_unavailable` is `permanent` for a file that is
   gone or changed and `retryable` when flow-ingress did not answer. Each
   names the field, never a value. A `retryable` error is repeated only for a
   step that names an `idempotency_key`; any other run is held, or goes on in
   the `catch` of a `try` (ADR 0157).
5. **The token goes to flow-ingress only.** The bridges take the token off
   every reference before anything is sent, also where a reference is passed
   on as it is.
6. **The content comes back nowhere.** The answer of the target is recorded
   in the run. The bridge replaces the content of a file in it: in an output
   where the target gives the content back from its beginning, in an error
   also any piece of 15 characters or more, and of 8 or more when it stands
   alone. An error is searched beside the event loop, because a search
   through the largest file takes up to a second.
7. **Not in an address.** A field of the path, or of the query of a reading
   method, takes no file: an address ends in logs.
8. **Who may name a file.** Only a call handed out for a step of a run has a
   token. A call a model asks for in `llm.tools@1` is such a step and passes
   the same check; a test run and a compensation bring no token and are
   refused before anything is sent.
9. **The editor asks the catalogue.** flow-api marks the file fields at the
   top level of the input of an action of a link or an MCP server
   (`x-accepts: file`). The bridges also fill a field inside an object or a
   list; there the form takes the value as an expression. The declaration alone
   cannot tell the console: a provider with an input of its own, such as
   `docs`, declares Base64 fields too and does not resolve a reference in
   them. The form offers the files of earlier steps and still takes typed
   Base64 text.

Two findings on the way are fixed with it:

- `provider-link` reaches flow-ingress past the proxy (`NO_PROXY`), as every
  other provider does. flow-egress opens no way there, so neither a file nor
  the key of a connection could be fetched in the delivered stack.
- A handler of the provider SDK can say that nothing was sent
  (`ActionFailure(..., nothing_sent=True)`), and only that answer is not kept
  for the key of the call. Every attempt of a step brings the same key (ADR
  0157), so a step that once failed to reach flow-ingress got the same answer
  until the bridge restarted. The two bridges say it for `busy`, for a
  `file_unavailable` that is `retryable` and for a target they could not
  connect to before the call. Every other answer, and every other provider,
  stays as it was.

## Consequences

- A PDF or a photo that arrives in a run is filed in an archive with one step.
- The memory limit of `provider-link` is 512 MiB: a file of 25 MiB takes about
  160 MiB beside the bridge itself.
- A file waits at a bridge while another is handed over. An installation that
  files many large documents at once raises the timeout or the concurrency
  limit of its workflow.
- A target that answers with another form of the content (decoded text, Base64
  in lines) is not recognised in an output. The target gets the file and
  decides what it answers; its answer is run payload and follows the view
  rules and the retention.
- The hand-over keeps the rule of ADR 0096 for artifacts of the trigger's
  subscription; aligning it with the narrower rule of ADR 0125 stays open.

## Alternatives considered

- **Inline Base64 in the run.** Rejected: whole files in the run record.
- **flow-control resolves the reference.** Rejected: the content would pass
  flow-control and the worker, and each would hold it.
- **A provider per target.** Rejected: it repeats what the action declares.
- **A keyword of Flow in the declaration** instead of `contentEncoding`.
  Rejected: every add-on would have to change, and its hash with it.
- **Streaming the file into the request.** Rejected for now: the complete
  input is checked against the declared schema before it is sent.

## Verification

- `packages/flow-services/tests/test_file_field_runs.py` (DB): a PDF and a
  photo through flow-control, worker, bridge and flow-ingress into a stand-in
  archive that decodes the field, over a link of the catalog and over an MCP
  server; a foreign artifact; the caught limit; no content and no token in any
  table or log; a model that names a file.
- `packages/flow-providers/tests/test_file_fields.py`: fields, bounds, order,
  errors and the answer of the target, for both bridges.
- `packages/flow-release/tests/test_block_settings.py`: the example
  `docs/examples/file-invoice.workflow.yaml`.
- `packages/flow-services/tests/test_connected_services.py`,
  `apps/console/test/editor/dataFlow.test.tsx`: catalogue and form.
- `deploy/tests/test_wiring_areas_static.py`: the way to flow-ingress.
- Not run against the document archive of an installation.

## References

- ADR 0075, ADR 0096, ADR 0115, ADR 0125, ADR 0157, ADR 0180, ADR 0192,
  ADR 0227.
