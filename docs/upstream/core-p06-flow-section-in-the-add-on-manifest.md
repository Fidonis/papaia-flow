# CORE-P06: A `flow:` section in the add-on manifest

| | |
|---|---|
| Target | `papaia` (core) at `fbdb54e` |
| Status | applied on a local branch, not pushed (`docs/flow-section-in-addon-manifest`, commit `ac0a76c`); not filed |
| IDs | Flow ADR 0115, OP-108, OP-52 |
| Dependencies | none |
| Patch | [core-p06-flow-section-in-the-add-on-manifest.patch](core-p06-flow-section-in-the-add-on-manifest.patch) (`docs/architecture.md`, section 6.2) |

## Problem

- An add-on brings an application into the platform. To use it in a
  workflow today someone writes a provider for it or wires a generic HTTP
  step by hand, and the knowledge of what the application can do lives
  outside the add-on.
- The add-on manifest `papaia-app.yaml` already says how an add-on joins
  the network, the identity provider, the chat and the ingress. It has no
  place for "these things happen here" and "these things can be asked of
  me".
- Without a declared place every module that wants to react to an
  application invents its own file, and removal of an add-on leaves
  workflows that call into nothing.

## Proposal

1. **One optional key `flow:`** in `papaia-app.yaml` (schema in the patch):
   `api: 1`, `source: urn:papaia:addon:<name>`, `events` and `actions`.
   The core does not interpret it; readers ignore unknown keys already, so
   no `addon_api` step is needed.
2. **Flow reads it** from the add-on directory, mounted read-only into
   flow-control (`FLOW_ADDON_DIR`, as for the files of ADR 0068). The
   layout it expects is `<add-on>/papaia-app.yaml` with schema files inside
   the same directory.
3. **Validation stays with Flow.** The schema of the section ships with
   papaia Flow (`link.v1.schema.json`); Flow validates the section when it
   reads the add-on directory. The applied text says that the core does not
   validate it. A check in `papaia-ctl addon check` is not part of the
   applied change and stays a proposal.
4. **`papaia-ctl addon uninstall`** should ask Flow for the workflows
   affected (`GET /api/v1/links/<name>`, field `affected_workflows`) and
   name them before it goes on. The applied text says so as an intention;
   the command was not changed. Flow suspends the link when the directory
   is gone and retires it after the grace time, whether or not the core
   asked.
5. **Network.** An add-on that sends events needs a route to Flow's
   receiver (`POST /links/<name>/events/<event>` on flow-ingress); an add-on
   with actions needs its tool server or interface reachable from the link
   bridge. Both are attachments of the existing seam 1 and are named in the
   add-on's `networks` section; nothing new in the core.

## What stays with Flow

The decision. A section is a proposal until a second person approved it in
Flow; a changed section is a new proposal while the approved one stays in
force. Secrets never appear in the manifest: the signing secret of the
receiver and the key of a `service` action are set in Flow.

## Effect on Flow

Flow implements its side since ADR 0115 and works without this proposal as
long as the add-on directory is mounted. With it the section is documented
where add-on authors look, checked at install and named at uninstall.

## The applied change

The patch is the difference of the local branch
`docs/flow-section-in-addon-manifest` against its `main`
(`git diff main...HEAD`, one commit, `docs/architecture.md` only): the key
`flow:` in the manifest reference of section 6.2 and a paragraph on what
the section means, who reads it and that nothing in it takes effect before
a second person approved it in Flow. Nothing was pushed and no pull request
exists.

## Not checked

The patch applies to `fbdb54e` (`git apply --check`). No run against a live
core; `papaia-ctl` was not changed or run.
