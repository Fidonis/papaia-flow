---
adr: 0189
title: Own templates are signed bundles in a store of the installation
status: Proposed
date: 2026-12-17
deciders:
  - WilhelmSebastian
tags:
  - console
  - release
supersedes: null
superseded_by: null
---

# ADR 0189: Own templates are signed bundles in a store of the installation

> Builds on ADR 0114 (signed bundles) and ADR 0184 (the catalogue). Changes
> neither.

## Context

The template gallery shows five templates shipped with Flow. A team that has
built a good workflow wants to offer it to the other authors of the
installation as a starting point, without giving them the workflow itself.

## Decision

1. **A template is a signed bundle.** "Als Vorlage speichern" exports the
   current version of a workflow as an ADR 0114 bundle, signed by flow-control
   with the export key of the installation. It is kept in
   `flow_api.templates` with title and description (de/en), the folder it came
   from, the person who saved it and the bundle digest.
2. **Without persons, connection values and test data.** The bundle never
   carries persons or connection values (ADR 0114). Test data of steps
   (`ui.test_output`, ADR 0185) and samples are removed before signing; a
   definition that names persons literally is refused (`FLOW-BUNDLE-PERSONS`).
3. **Who may save, who may use.** Saving needs the admin right of the folder
   of the workflow (`MANAGE_FOLDER`). Every author of the installation sees
   the templates in the gallery under "Eigene"; using one imports the bundle
   through the existing import path as a draft in a folder the author may edit
   (ADR 0114 decision on import). Activation needs the normal review.
4. **Removing.** The person who saved a template and the admins of its folder
   may remove it; drafts made from it stay.
5. **Same gallery.** Own templates appear next to the shipped ones and, once
   ADR 0184 is built, under the filter "Eigene" of the catalogue page. A
   template that needs a block or link the installation lacks is shown
   locked, as the shipped ones are.

## Consequences

* No second format: what an author can download as a bundle, a team can keep
  as a template.
* A template is trusted because the installation signed it; a template from
  outside stays an import with the publisher check of ADR 0114.

## Alternatives considered

* **Templates as plain definitions in the database.** Rejected: no
  signature, and a copied workflow could carry what a bundle never carries.
* **Publishing to the platform catalogue.** Left to ADR 0184; it serves other
  installations, not the authors of this one.
