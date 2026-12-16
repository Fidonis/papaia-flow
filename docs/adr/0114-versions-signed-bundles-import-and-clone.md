---
adr: 0114
title: Human versions, signed bundles, import and clone
status: Accepted
date: 2026-11-20
deciders:
  - WilhelmSebastian
tags:
  - release
  - api
  - security
supersedes: null
superseded_by: null
---

# ADR 0114: Human versions, signed bundles, import and clone

> Amended by ADR 0186 on 2026-12-16: the draft of an unsigned bundle still
> needs a release before its first activation; who approves that release
> follows `approvals.four_eyes` (while it is off, the importer may).

## Context

A deployment is identified by its digests only (ADR 0007, ADR 0063). That is
exact and unreadable: nobody says "roll back to `sha256:9f…`", and nothing
tells a caller whether a change breaks what they rely on. The export of
ADR 0049 is an unsigned JSON object that names the authors of the release by
their person id; it can be imported only as a promotion, and
`docs/traceability.md` lists "signed bundles" as open. There is no way to
take a workflow from another installation as a draft, and no way to copy one
under a new name.

Constraints: runs stay pinned to their digest; every way into an environment
stays a submission approved there (SE-12 c); flow-api holds no key material
and writes drafts only (ADR 0044); existing calls keep their shape, because
the assistant module and the command line use them.

## Decision

### 1. Versions

1. **`major.minor` per workflow, assigned by flow-control.** The version is
   assigned in the transaction that makes a deployment active
   (`api_store.Deployments.add_on`), so every path to an active deployment
   gets one: self approval, adoption, approved release, rollback, promotion.
   No caller can state a number.
2. **Bound to the definition digest.** `flow_api.workflow_versions` has the
   primary key `(workflow, major, minor)` and is unique on
   `(workflow, definition_digest)`. Rows cannot be updated or deleted (a
   trigger refuses). Activating a digest again, which is what a rollback
   does, shows its original number and assigns nothing. The same definition
   planned anew in a changed environment has a new deployment digest and
   keeps its version.
3. **The bump is computed.** `papaia_flow_release.versioning.assess` compares
   the definition that was active before (else the one active last) with the
   new one. It is **major** when a trigger is removed or changes its type,
   the input schema of a trigger is narrowed, the set of signal names or of
   end outcomes changes, `run_as` changes, or the capability list gains an
   entry (the `added` side of the capability diff of FA-17). The signal
   names are those of the signalling triggers and of every `wait_signal@1`,
   whether it names one `signal` or a choice of `signals` (ADR 0116). It is
   also **major** when a declared setting (ADR 0117) is removed, changes its
   type or allows fewer values (an `enum` is added or loses a value): the
   values an installation stored for it may no longer fit, and a stored
   value that does not fit falls back to the default without a word. A new
   setting, another default, title or a wider `enum` restrict nothing.
   Otherwise it is **minor**. The first version is `1.0`. The number follows the highest
   version of the workflow, so after a rollback from `2.0` to `1.0` a
   compatible change is `2.1`: a number is never given twice and never goes
   down.
4. **Narrowing is decided conservatively.** Two widenings of an input schema
   are recognised: the schema is dropped, or properties that are not required
   are added. Every other difference counts as narrowing. A wrong "major" costs
   a number; a wrong "minor" would break a caller silently.
5. **Change note, label, changelog.** `change_note` is one line of at most
   200 characters, optional, given with `POST /workflows`, `POST /releases`
   (stored with the release) or `POST /releases/{id}/activate`. Under the
   security profile `kritis` (ADR 0110) flow-control refuses a new version
   without one (`FLOW-VERSION-CHANGE-NOTE-REQUIRED`). `label` is a movable
   lower-case name for a version (`flow_api.workflow_labels`). The changelog
   entry is generated from the structure: steps, triggers and settings
   added, removed or changed (a change inside a block names the inner step
   only), connections newly needed, capabilities added or removed, a failure
   handler (`on_failure`) set, replaced, changed or removed.
6. **Shown, never required.** `version` is an additional member of the
   deployment views (`GET /workflows`, `GET /workflows/{name}`), of the list
   of exposed workflows next to `digest`, and of runs (`GET /runs`,
   `GET /runs/{id}`), also through the tool surfaces, which pass these
   answers on. `GET /workflows/{name}/versions` and `flow workflow history`
   list the versions; `POST /workflows/plan` says what an activation now
   would be called and why. A rollback names `deployment_digest` or
   `version`.
7. **Existing installations.** The migration gives what is active when it
   runs the version `1.0`. Deployments superseded before have no number
   (`version: null`) until they are activated again.

### 2. Bundle, format 2

1. **One canonical JSON document** (`papaia_flow_release.bundle`): members
   sorted, no white space, UTF-8, integers only, built with the canonical
   form the definition digest already uses. It holds `content`, a `manifest`
   of digests and a `signature`.
2. **Content.** The definition of the workflow and the closure of the
   deployments its `subflow` steps pin; version and changelog up to that
   version; the provider actions and trigger types it uses with their major
   version; connections by name and contract; the roles named in the
   definitions; data class; capability list; environment and the id of the
   installation it comes from (`flow_api.installation.id`, a random UUID).
   Where a definition names them, `requires` also has `workflows` (the
   failure handler of `on_failure`, ADR 0116, unless it is a definition of
   the bundle; it is not carried along) and `channels` (the channels of
   `notify` steps and of the handler, ADR 0113, without the built-in task
   list). Both are optional members: a bundle of a workflow that names
   neither has the bytes it had before.
3. **What it never holds.** No person from the records of the installation:
   `authors` is a count, and who wrote, submitted or approved stays at home.
   No run data. No value of a connection: a definition cannot hold a host or
   a secret (the validator refuses), and a connection appears as name and
   contract. The schema of the format is closed at every level, and a test
   scans it and a real export for person ids and the endpoint of the
   connection.
   **Persons an author wrote into a definition** are another matter: the
   definition is exported unchanged, and it may state person identifiers
   itself. Two places are examined: the literal entries of every `persons`
   list of a step (recipients of `notify@1`, assignees of `approval@1` and
   of its escalation stages), and the default of a setting of type `person`.
   A bundle with such a definition, the root or a pinned subflow, is refused
   with `FLOW-BUNDLE-PERSONS` (409); the answer names the places
   (`<workflow>: step '<id>'`, `<workflow>: setting '<name>'`), not the
   identifiers. The author replaces the persons by a role. With
   `?include_persons=true` (`flow workflow bundle --include-persons`) the
   exporter takes them along: `content.persons` then lists the places (an
   optional member, inside the signed content; a bundle without it reads as
   before), and the entry `bundle.persons_included` in the governance chain
   names the exporter, the places and the digest of the bundle. So the claim
   that holds is: **a bundle without `content.persons` has no literal entry
   of a `persons` list and no default of a `person` setting.** Not examined
   and therefore not covered: an identifier inside an expression or inside a
   text (`to: {expression: ...}`, a `set@1` value, a message text), and
   names of roles or groups that identify one person. A default of a
   `person` setting cannot be told from a placeholder and always counts.
4. **Signature.** Ed25519 over `papaia-flow-bundle-v2\n` followed by the
   canonical manifest; key id as for the governance anchor
   (`ed25519:<16 hex>`). The signature covers the manifest only, so it is
   detached in the sense that matters: it can be removed or replaced without
   touching a signed byte. The digest of the manifest is the digest of the
   bundle. Ed25519 is deterministic, and nothing in the content depends on
   the time of the export, so exporting the same deployment again gives the
   same bytes.
5. **The key is the installation's.** flow-control signs; flow-api has no
   key. `FLOW_EXPORT_KEY` names a key of its own; without it the anchor key
   (`FLOW_GOVERNANCE_KEY`) signs, separated by the prefix. flow-control
   publishes the public half in `flow_api.export_keys`
   (`GET /export-key`, `flow publisher key`); earlier keys stay listed, so
   own bundles keep verifying after a rotation.
6. **A new route, the old one unchanged.** `GET /workflows/{name}/bundle`
   (`?version=`) answers the file itself, byte for byte, with the digest in
   `X-Flow-Bundle-Digest`. `GET /workflows/{name}/export` keeps its shape of
   ADR 0049 for its callers. A query parameter on the old route was rejected:
   one route with two shapes cannot be described as one operation.
7. **The export is on record** (`workflow.exported` in the governance chain),
   a refused one with its code.

### 3. Trust store

`flow_api.bundle_publishers` holds public keys of other publishers: proposed
by an administrator (`register_provider` in the rights matrix), accepted by a
reviewer who is not the proposer (`approve_provider`), as provider
registrations in ADR 0050. Rejecting a proposed or an accepted key needs one
person: taking trust away must not wait for a second one. flow-control writes
the table; both steps are in the governance chain. The own keys of the
installation are trusted without an entry.

### 4. Import

`POST /imports` with `{bundle, accept_untrusted}`; `bundle` is the file as
text.

1. **Read strictly.** At most 512 KiB, nested at most 16 deep, no member
   twice, no float, exactly the canonical bytes, the closed schema of
   format 2, at most 32 definitions. Definitions are read by the strict YAML
   reader as everywhere.
2. **Verify.** The content digest, one manifest entry per definition, every
   definition read again with the digest the manifest names. Then the
   signature against the trust store. A digest or a signature of a trusted
   key that does not hold is `FLOW-BUNDLE-TAMPERED`: nothing is created, and
   `bundle.refused` is written to the governance chain with the person who
   brought the file. `accept_untrusted` never helps here.
3. **Unknown signer or no signature** is `FLOW-BUNDLE-UNKNOWN-SIGNER` unless
   `accept_untrusted` is true **and** the caller is the administrator who
   owns the folder (`manage_bindings` on every folder a definition belongs
   to). A signature of an unknown key cannot be checked and counts as none.
   The draft is then marked: `flow_api.deployment_origins.untrusted`, a row
   written with the draft that nobody can update or delete.
4. **Drafts only.** The caller needs `edit_draft` in the folder of every
   definition and in every folder the workflow lived in. An import never
   activates, never creates a connection or a subscription. Drafts, origins,
   the import record and `bundle.imported` are one transaction.
5. **Report.** Provider actions and trigger types that are not registered
   here, connections to bind, roles that name no group known here, other
   findings of the plan, the capability list, name collisions. What the
   environment lacks is a finding, not a refusal: the draft is stored without
   a deployment digest. A definition that is invalid in itself is refused.
   The report is computed here; the `requires` of the bundle are not trusted.
   `missing_workflows` and `missing_channels` list the failure handler
   without an active deployment here and the channels not configured here;
   they are findings only and never block the activation: a failure without
   a handler is recorded as such and a message without its channel stays on
   the task list.
   `unknown_persons` names the places where a definition states persons the
   directory of this installation does not know, with their number
   (`{workflow, place, unknown}`); the identifiers are in the draft and are
   not copied into the report or the import record.
6. **Idempotent by bundle digest** (`flow_api.imports`): the same bundle
   again returns the first result and creates nothing.
7. **Four eyes.** The importer is the author of the draft, so the existing
   rule keeps them from approving its release (SE-12 a,
   `FLOW-ACCESS-OWN-WORK`); nothing new decides this. A release prepared
   while an untrusted draft of the workflow exists since its last activation
   carries `untrusted_origin: true`, also when someone edited the draft in
   between. The mark ends with the activation: what is active then was
   approved here by persons who saw the mark.
8. **Activation names what is missing.** A definition that came from a bundle
   or a clone and does not plan because a provider action, a trigger type or
   a connection is missing is refused with `FLOW-IMPORT-REQUIREMENTS-UNMET`
   and the three lists, on activation and on submission. Other definitions
   are refused as before. flow-control plans again and refuses on its own.

### 5. Clone

`POST /workflows/{name}/clone` with `{new_name, folder, version}`: the signed
bundle of the source, verified, its root definition with only the scalars
`metadata.name` and `metadata.folder` rewritten in place, stored as one draft
whose origin records `derived_from` (workflow, version, both digests). It
needs sight of the source and `edit_draft` in the target folder. No history,
no subscription, no version; subflows are referenced, not copied. A name
that is in use is `FLOW-CLONE-NAME-TAKEN`; the name is looked up again
under a lock in the transaction that stores the draft, so of two clones to
one name at the same time one is stored and the other refused. The lock is
among clones: a draft of that name saved by hand in the same moment is not
held back by it, as two drafts of one workflow never were. Persons a definition names go
along without an acknowledgement: the bundle of a clone does not leave the
installation.

### 6. Rights

No new action in the rights matrix of part 3.3. Export: `view_workflow`.
Import and clone: `edit_draft` in the folder. Accepting an untrusted origin:
`manage_bindings` on the folder. Publisher keys: `register_provider` and
`approve_provider`. The rows of the matrix report are therefore unchanged;
the new operations are tested in `test_bundles.py`.

## Consequences

- **Positive:**
  - People name versions, and the number says whether a change is safe for
    callers.
  - A workflow moves between installations as a file that proves where it
    comes from and tells the importer what is missing before anything runs.
  - A changed file is refused and on record; an unknown origin is a visible,
    lasting mark and a decision of a named role.
- **Negative:**
  - A cosmetic change (title, description) has a new definition digest and
    therefore a new minor version.
  - The comparison of input schemas is coarse; some compatible changes count
    as major.
  - Without `FLOW_EXPORT_KEY` one key signs anchors, federated events and
    bundles, each under its own prefix.
- **Neutral:**
  - `flow_api.deployments` is unchanged; versions, labels and origins are
    tables beside it. The API role may insert into `imports` and
    `deployment_origins` and read the rest.
  - `Deployments.add` is now a wrapper around `add_on`, which runs in the
    caller's transaction.

## Checked how

On PostgreSQL through the API in one process, through the command line, and
through a separate API with its own database role and the command listener
over mutual TLS (`packages/flow-services/tests/test_versions.py`,
`test_bundles.py`; `packages/flow-release/tests/test_versioning.py`,
`test_bundle.py`). Two installations are two rigs one after the other on the
test database with different keys. Not checked on a running stack: the start
of flow-control with `FLOW_EXPORT_KEY`, and an import between two deployed
installations.

## Alternatives considered

- **Version given by the author** — rejected: it would be a claim, and two
  authors could give the same number to different digests.
- **Version bound to the deployment digest** — rejected: the same definition
  would change its number when a connection of the environment changes.
- **A column on `flow_api.deployments`** — rejected: a draft has no version,
  and the row policy of flow-api would have to cover it.
- **Signing in flow-api** — rejected: flow-api holds no key (ADR 0044). A
  command that signs a digest handed in by flow-api was rejected too: it
  would sign anything. flow-control builds what it signs from its own tables.
- **The public key inside the bundle** — rejected: a self-asserted key proves
  nothing about the origin and invites treating it as trust.
- **A new action in the rights matrix** — rejected for now: the matrix is
  part 3.3 of the specification, and the existing actions say what is meant.
- **Bundle as a JSON object in the request** — rejected: only the exact
  bytes show that a file is the one that was signed.

## Open

- **Promotion (ADR 0049) does not use the bundle verification yet.**
  `POST /promotions` takes the old shape. Accepting format 2 there means
  mapping the source authors, which the new format deliberately leaves out,
  onto the rule that source authors never approve; that needs a decision.
- **Regression files** are not stored with deployments, so a bundle carries
  none.
- **Folder on import.** A definition is imported into the folder it names;
  only a clone takes another folder.
- **Tool `import_draft`** on the build surface is not added.
- **Key rotation** has no command; a new `FLOW_EXPORT_KEY` is published at
  the next start.
- **Labels** are set with an activation only; there is no call that moves a
  label alone.
- **The name of a clone** is checked before the draft is stored, without a
  lock: two clones to the same name at the same moment both become drafts.

## References

- ADR 0007 (definition digest), ADR 0044 (separate flow-api), ADR 0046
  (governance chain), ADR 0048 (releases), ADR 0049 (environments, promotion,
  rollback), ADR 0050 (provider registration), ADR 0063 (runs by deployment
  digest), ADR 0085 (canonical form and Ed25519 of federated events),
  ADR 0110 (security profile `kritis`).
- RFC 8785 (JSON Canonicalization Scheme) for the idea of the canonical
  form; the form used here is the subset without floats that the definition
  digest uses.

## Amendments after the security review

1. **An export needs sight of every definition it carries.** A bundle
   carries the workflow and the subflows it pins, and a subflow may live in
   another folder. flow-api, which decides who may have a bundle, checks
   `view_workflow` for the folder of every definition in the closure
   before it asks flow-control for the bundle. Without sight of a pinned
   subflow the export is refused with the access code of the denial (403);
   the answer names no workflow and no folder. flow-api hands flow-control
   the names it checked, and flow-control builds no bundle that carries
   another definition (`409 FLOW-API-CONFLICT` when the deployments changed
   between check and export). A clone reads the root definition only and
   keeps the check of the workflow itself.
2. **A bundle is text in UTF-8.** Half a surrogate pair, written directly
   or as a JSON escape, has no canonical bytes; reading raised outside the
   handling of bundle errors (`500`, no entry). It is refused as
   `FLOW-BUNDLE-INVALID` (reason `syntax`) with the entry `bundle.refused`.
3. **The first activation of a draft of unknown origin takes a second
   person** (extends decision 4, point 7). `untrusted_origin` was a mark
   only: at level G, or for a change outside the behaviour digest, the
   person who accepted the bundle could activate the draft alone (paths
   `self` and `adopt` of `activate`). While the mark holds, flow-control
   takes neither path and flow-api offers neither
   (`FLOW-RELEASE-APPROVAL-REQUIRED`); the release can be submitted at
   every level and change class, its slot `self` is replaced by
   `reviewer`, and the existing rule keeps every author, the importer
   among them, from deciding it (`FLOW-ACCESS-OWN-WORK`). The risk level
   is unchanged. With the activation the mark ends, as before. Promotion
   into another environment and break-glass keep their own rules.
