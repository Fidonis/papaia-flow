---
adr: 0068
title: Overlay and add-on files create drafts and proposals only
status: Accepted
date: 2026-11-17
deciders:
  - WilhelmSebastian
tags:
  - releases
  - operations
  - security
supersedes: null
superseded_by: null
---

# ADR 0068: Overlay and add-on files create drafts and proposals only

## Context

SE-12 (c): "Overlay, Add-on-Manifeste und Bündel aus anderen Installationen
erzeugen nur Entwürfe." OP-24: add-on workflows arrive as a proposal. OP-26:
files in the customer overlay `overlay/flow/` take effect without approval
only on four kinds of operational parameters; definitions, bindings,
switching on and provider registrations create only a proposal. T-25 and
B-22 test this. Threat actor A5 (write access to the overlay, Teil 3) must
not get around the release path through a file.

ADR 0049 removed `FLOW_WORKFLOWS_DIR`, the only file path that activated
definitions, and made bundles submissions. Overlay and add-on files had no
path into Flow at all.

## Decision

1. flow-control reads two optional directories, `FLOW_OVERLAY_DIR` (the
   customer overlay) and `FLOW_ADDON_DIR` (what an add-on brings), at start
   and then every 60 s. Each `*.yaml` or `*.yml` file is handled once per
   content:
   * a workflow definition becomes a **draft** deployment of its workflow,
     author `file:<source>/<name>`, planned against the providers and the
     connections in force. It runs only after the normal release path
     (submission, approval in this installation, activation; ADR 0048);
   * a provider manifest becomes a **proposed** registration. A known
     provider keeps endpoint, trust level and signing keys, and its approved
     registration stays in force until a second person decides (ADR 0050,
     ADR 0066);
   * anything else has **no effect**.
2. A file never activates, approves, switches on or changes what is in
   force. A file seen before with the same content, or a definition whose
   digest the workflow already has, is "unchanged". Symbolic links, files
   over 1 MiB and files that are not a valid definition or manifest are
   skipped as "invalid".
3. Every outcome other than "unchanged" writes a governance entry
   `file.draft`, `file.proposed`, `file.invalid` or `file.not_effective`
   with source, kind and content digest of the file.
4. The four operational parameters of OP-26 (switching off a trigger,
   values of declared variables, limits, retention) are **not read yet**:
   such a file has no effect, which is stricter than OP-26. Values of
   variables need a declared schema and range in the definition, which the
   definition format does not have (M3 editor).
5. Signed bundles of a registered publisher (the alternative of SE-12 c)
   are not built; every bundle stays a submission (ADR 0049).

## Consequences

* SE-12 (c) and T-25 hold for overlay files, add-on workflows and bundles:
  each creates only a draft, a submission or a proposal
  (`packages/flow-services/tests/test_file_paths.py`).
* B-22 is met for the "no effect, appears as a proposal" half; the
  "operational parameter takes effect" half and the tombstone remain open
  (OP-26 operational parameters).
* A draft from a file names the file as its author. A person who submits it
  is the submitter; the file author excludes no approver, since it is no
  person.
