# ADDONS-P01: The document archive declares `document.added` and a read action

| | |
|---|---|
| Target | `papaia-addons` at `d506a84`, add-on `paperless` |
| Status | applied on a local branch, not pushed (`feat/paperless-flow-link`, `d506a84..2baddeb`, nine commits); not filed |
| IDs | Flow ADR 0115, OP-108 |
| Dependencies | CORE-P06 (documentation only; the section works without it) |
| Patch | [addons-p01-document-archive-events.patch](addons-p01-document-archive-events.patch): the change of that branch below `paperless/` and in `.github/workflows/ci.yml`, without `paperless/flow-relay/relay.py` (see "The patch") |

## Problem

A workflow that should start when a document arrives in the archive has no
trigger for it. The archive can call an address when a document was added,
and its tool server can read a document with the rights of the person, but
neither is declared anywhere a workflow could use.

## What the branch holds

1. **The declaration.** A `flow:` section in `paperless/papaia-app.yaml`:
   - the event **`document.added`** (`delivery: webhook`, `auth: hmac`,
     `format: plain`), mapped from the body to an event with the id
     `<document id>:added`, the subject `<document id>` and the data
     `document_id`, `title`, `added`; the data schema is a file of the
     add-on (`integration/flow/schemas/document-added.v1.json`); the hint
     for the data class is `personal`, because titles of documents name
     people;
   - the action **`get_document`** over the add-on's tool server
     (`via: tools`, server `paperless-mcp`, `identity: person`, audience
     `mcp-paperless`, `effect: read`, `retry: safe`,
     `data_class_max: personal`). Its input is **`id`** (an integer,
     required, nothing else): the tool server names the parameter so. In a
     workflow it is filled from the event, for example
     `id: ${trigger.data.document_id}`. It acts as the person the run acts
     for, so the archive's own rights decide what is readable.
2. **The signing relay as an optional component.** The archive's own
   webhook action sends fixed headers and cannot compute a signature over
   the body. The add-on now ships a relay for that
   (`paperless/flow-relay/relay.py`, service `paperless-flow-relay`, compose
   profile `paperless-flow-relay`, off by default): the stock Python image
   with the standard library only, no published port, unprivileged on a
   read-only file system. It takes the archive's call on the add-on network
   (the archive presents a token), keeps the three fields of the event,
   signs them with the secret of the link and posts them over TLS to the one
   configured receiver address. It does not start without address, secret
   and token. The manifest lists it as the component `flow-relay` and asks
   for `PAPERLESS_FLOW_RELAY_TARGET_URL`, `PAPERLESS_FLOW_LINK_SECRET` and
   `PAPERLESS_FLOW_RELAY_TOKEN`.
3. **The bound signature.** The relay signs what Flow's receiver checks
   since the amendments of ADR 0115: the message id, the timestamp,
   `paperless/document.added`, one line feed and the body
   (`docs/providers/links.md`, "Receive events"). A signature over id,
   timestamp and body alone is refused; add-on and event are taken from the
   path of the receiver address the relay is configured with.
4. **Tests and CI.** `paperless/flow-relay/test_relay.py` (standard library
   `unittest`), run by a new job of `.github/workflows/ci.yml`.
5. **README.** A section "papaia Flow": the approval by digest, the secret,
   the workflow of the archive that calls the relay, and that an unknown
   add-on or event is answered like a wrong signature.

In Flow these become the types `paperless/document_added@1` and
`paperless/get_document@1` once a second person approved the link.

## What the operator does

1. In Flow: approve the link (`flow link approve paperless --digest ...
   --reason ...`, the digest as `flow link show paperless` prints it) and
   set a signing secret of at least 32 random bytes, base64
   (`flow link secret paperless --from-file <file>`).
2. In the add-on: turn the profile `paperless-flow-relay` on and set the
   receiver address
   (`https://<flow receiver>/links/paperless/events/document.added`), the
   same secret and the token.
3. In the archive, under its workflows: one workflow with the trigger
   "document added" and the action "webhook" that calls the relay with the
   token and the placeholders for the document's id, title and date of
   addition in the fields `document_id` (a number), `title` and `added`.

## The patch

Regenerated from the branch with

```sh
git diff -U1 main...HEAD -- paperless .github ':!paperless/flow-relay/relay.py'
```

and the text after the second `@@` of each hunk header removed. One line of
context instead of three, the removed header texts and the left-out file
keep three lines of the full difference out of this repository, two of them
unchanged lines of the add-on and one a line of the relay that names an HTTP
header. The relay script is therefore **not in the patch**: `paperless/flow-relay/relay.py`,
510 lines, blob `d08a36f` at `2baddeb`. The branch is the source; the full
difference is `git diff main...HEAD -- paperless .github` there.

## Open

- The branch is local. Nothing was pushed and no pull request exists.
- The receiver needs a route from the add-on's network to flow-ingress
  (the relay `flow-link-in` of Flow's add-on, ADR 0118).
- The name of the tool and its input `id` were taken from the tool server
  of the add-on as the branch describes it; Flow did not call it.

## Not checked

The patch applies to `d506a84` (`git apply --check`), and applied there it
gives the files of `2baddeb` below `paperless/` and `.github/` except the
relay script. No archive and no relay were running here: neither the
webhook action, the relay nor the tool server was called, and the tests of
the relay were not run from this repository.
