---
adr: 0190
title: Git carries signed bundles and the console compares versions by step
status: Accepted
date: 2026-12-17
deciders:
  - WilhelmSebastian
tags:
  - release
  - console
supersedes: null
superseded_by: null
---

# ADR 0190: Git carries signed bundles and the console compares versions by step

> Builds on ADR 0114 (bundles) and ADR 0049 (environments). Flow does not
> become a Git client of its own repository of truth.

## Context

Teams keep their workflows in Git next to their code: for history, review by
pull request and moving workflows between installations. Today a bundle can
be downloaded and imported by hand; the console compares two versions as
text lines.

## Decision

1. **Git is a transport, not the source of truth.** The installation stays
   the place where workflows are reviewed and activated. Git holds signed
   bundles, one file per workflow (`<folder>/<name>.bundle.json`), and the
   readable definition beside it (`<name>.yaml`) for the review in Git.
2. **The command line does it.** `flow git export <dir>` writes the bundles
   and definitions of the workflows a person may export; `flow git import
   <dir>` sends every bundle of the directory to `POST /imports`, keyed by
   its digest, so a bundle imported before has no second effect. Import creates
   drafts only and checks signature and publisher (ADR 0114); a bundle signed
   by an unknown key is refused as today. The command calls the API with the
   person's token; Flow stores no Git credentials and opens no connection to
   a Git server.
3. **The YAML beside the bundle is only for reading.** Import reads the
   bundle; a definition edited in Git without a new bundle is reported as
   differing and not imported.
4. **Comparing versions by step.** The console compares two versions by
   step: added, removed, moved and changed steps, and for a changed step the
   fields that changed; a change of only title, description or layout is
   marked, as it leaves the behaviour digest as it is (ADR 0063). The list
   comes from `GET /workflows/{name}/versions/{version}/changes?from=<v>`
   and is shown before the text diff, which stays available.

## Consequences

* Pull requests in Git show a readable definition; what gets activated is
  what a reviewer approved in Flow.
* A CI job of a team can run `flow git import` with a service account that
  may only create drafts.

## Alternatives considered

* **Flow pushes and pulls itself.** Rejected: Git credentials and a network
  path out of Flow for a convenience the command line gives as well.
* **Git as the source of truth.** Rejected: activation needs the review and
  the four-eyes rules of Flow, which a merge in Git does not prove.
