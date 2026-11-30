---
adr: 0073
title: Compliance guardrails for releases
status: Accepted
date: 2026-11-18
deciders:
  - WilhelmSebastian
tags:
  - compliance
  - gdpr
  - codetermination
  - release
supersedes: null
superseded_by: null
---

# ADR 0073: Compliance guardrails for releases

## Context

Review panel item 7 added `spec.compliance`: purpose, legal basis,
retention and the category under Regulation (EU) 2024/1689. Missing fields
were warnings only. Roadmap item 16 asks for guardrails:

- blocked purposes under Annex III and Art. 5;
- no administrative act without a person step unless a legal basis is
  recorded;
- a co-determination feed shared with papaia Studio;
- retention classes.

The client asked for the compliance part to be done as an expert would
(2026-11-18). papaia Studio already has a compliance pack (read only,
`papaia-studio/docs/compliance/`, `packages/core/.../presets.py`,
`risk.py`). Flow is a module of the same suite. It uses the same terms, the
same purpose vocabulary and the same works-council categories, and it does
not invent its own.

This is not legal advice. The rules check that the controller has stated and
documented what the law asks for. They do not decide whether a statement is
correct; the approvers do.

## Decision

### 1. Fields

`spec.compliance` gains these fields. The existing ones stay.

| Field | Content | Law |
|---|---|---|
| `purpose` | Plain-language purpose | Art. 5 (1) (b), 30 (1) (b) GDPR |
| `purpose_category` | Label from the installation's purpose vocabulary, same pattern as Studio (`^[a-z0-9][a-z0-9_.-]{0,62}$`) | § 87 (1) no. 6 BetrVG via the category model |
| `data_subjects` | List: `employees`, `applicants`, `customers`, `prospects`, `suppliers`, `members`, `citizens`, `patients`, `students`, `children`, `other` | Art. 30 (1) (c) GDPR |
| `legal_basis`, `legal_reference` | Art. 6 (1) basis; the provision of Union or member-state law where one is needed | Art. 6 (1), (3) GDPR |
| `special_condition` | Condition of Art. 9 (2): `explicit_consent` (a), `employment_social_security` (b), `vital_interests` (c), `foundation_members` (d), `made_public` (e), `legal_claims` (f), `substantial_public_interest` (g), `health_care` (h), `public_health` (i), `archiving_research` (j) | Art. 9 GDPR |
| `consent_reference` | Where the consents are documented | Art. 7 (1) GDPR |
| `balancing_reference` | Where the balancing test is documented | Art. 6 (1) (f), 5 (2) GDPR |
| `automated_decision` | `{legal_effect, exception, reference}`; exception `contract`, `law` or `explicit_consent` | Art. 22 GDPR; § 35a VwVfG |
| `dpia` | `{status: done \| not_required, reference}` | Art. 35 GDPR |
| `transfers` | `{third_country, mechanism, countries}`; mechanism `adequacy`, `standard_clauses`, `binding_rules`, `derogation` | Art. 44 to 49 GDPR |
| `retention` | Class and details (unchanged) | Art. 5 (1) (e) GDPR |
| `ai_act`, `annex_iii_area` | Category of the use (unchanged) | Regulation (EU) 2024/1689 |
| `ai_disclosure` | `true`: the people concerned are told that content is generated or that they deal with a system | Art. 50 Regulation (EU) 2024/1689 |

`data_subjects` names the people whose data the workflow is about. The
person who starts a run, and approvers named in the run history, are not
counted: their identity is processed by every workflow and is covered by
Flow's own record (platform operation, as in Studio's entry 1). A purchase
request lists `suppliers`; an onboarding workflow lists `employees`.

The policy file is `FLOW_CODETERMINATION_FILE` (TOML, read by flow-api and
flow-control at start). Without it the installation has no works council;
the floor applies anyway. The dev stack uses Studio's preset
"codetermined".

### 2. Two levels, one set of codes

- **Contradictions are errors in the definition** (validator, editor, CLI).
  Examples: `not_personal` with a personal data class; `special_condition`
  without data class `special`; `not_ai` with a language-model step.
- **Missing statements are warnings in the editor and errors at release.**
  The editor shows them while the author works. `prepare()` validates the
  definition again with `release=True`; every `FLOW-COMPLIANCE-*` warning is
  then an error, and the release is refused with
  `FLOW-REL-COMPLIANCE-INCOMPLETE` and the list of issues. No path into an
  environment skips it: submission, self approval of level G, adoption and
  promotion all go through `prepare()`.

### 3. Rules

From data class `personal` up (the order of Studio's eight classes):

1. `purpose`, `legal_basis`, `data_subjects` and `retention` are needed.
2. `legal_obligation` and `public_task` need `legal_reference`
   (Art. 6 (3)).
3. `legitimate_interests` needs `balancing_reference`.
4. `consent` and `explicit_consent` need `consent_reference`. With
   `employees` or `applicants` among the data subjects, consent is a
   warning even at release: in employment it is voluntary only in
   exceptional cases (Recital 43 GDPR, § 26 (2) BDSG).
5. A `legal_reference` that cites § 26 (1) sentence 1 BDSG as the only basis
   is a warning: since CJEU C-34/21 (30 March 2023) it cannot be relied on
   on its own; the Art. 6 basis must be stated.
6. Data class `special` needs `special_condition`. Conditions (b), (g),
   (h), (i) and (j) need `legal_reference` (they need a law).
7. `employees` or `applicants` among the data subjects with a data class
   below `employee` is an error: the class decides the risk level and the
   works-council route.

Automated decisions (Art. 22, roadmap item 16):

8. `automated_decision.legal_effect: true` without any `approval@1` step
   needs an `exception`. `law` needs `reference` (for an administrative act
   § 35a VwVfG with the special provision that permits it). With data class
   `special` only `explicit_consent` or `law` is possible (Art. 22 (4)).
   A workflow with an approval step is not solely automated; whether the
   person really decides is a question for the approvers.

Data protection impact assessment (Art. 35; the triggers follow the list of
the German supervisory authorities, as in Studio):

9. A trigger needs `dpia` with `reference`, either the assessment
   (`done`) or the documented threshold assessment (`not_required`).
   Triggers: data class `special` or `professional_secret`; `children` among
   the data subjects; `automated_decision.legal_effect`; `ai_act:
   high_risk`; a language model receiving run data about `employees` or
   `applicants`.

Transfers:

10. `transfers.third_country: true` needs `mechanism`.

Regulation (EU) 2024/1689:

11. `prohibited` is never released (Art. 5, unchanged).
12. A language-model step with `not_ai` is an error; without a category it
    is a warning, an error at release (unchanged code).
13. `high_risk` needs at least one `approval@1` step (human oversight,
    Art. 14 and Art. 26 (1), (2)) and a DPIA reference (rule 9).
14. `transparency` needs `ai_disclosure: true` (Art. 50).
15. `high_risk` in area `employment` needs the works council
    (Art. 26 (7)), see 4.

### 4. Co-determination: Studio's category model

The installation states its purpose categories in the same form as the
`works_council` block of a Studio preset:

```toml
[codetermination]
enabled = true
allowed = ["absence_statistics_aggregated"]
case_by_case = ["workforce_planning"]
forbidden = ["employee_ranking", "employee_scoring", "llm_employee_evaluation",
             "emotion_inference", "recruitment_screening", "behaviour_monitoring"]
```

- Studio's mandatory forbidden purposes are a floor here too: a policy
  without them is refused at start, and they are forbidden without any
  policy.
- A workflow processes employee data when its data class is `employee` or
  `employees`/`applicants` are among its data subjects. Its route follows
  Studio's `_works_council_route` exactly:
  - a forbidden category is an error (`FLOW-COMPLIANCE-PURPOSE-FORBIDDEN`),
    with or without a works council;
  - without a works council (`enabled = false`) no slot is added;
  - `allowed` and no language model with run data: route `info`;
  - otherwise (case by case, unknown category, language model with
    employee data, Art. 26 (7)): route `approval`, which adds the release
    slot `works_council`.
- Without `purpose_category`, employee data is a warning in the editor and
  an error at release.
- The slot `works_council` is filled by a person designated `works_council`
  for the folder or above (like `data_owner`). It may be deputised and
  escalates like the other designated slots. The slot shows in
  `GET /me/tasks` as "Betriebsrat".
- Route `info` is recorded with the release (`codetermination`) and in the
  governance chain. The information feed with the objection period stays in
  Studio, which owns it (ADR 0040 there): Flow lists its `info` releases in
  the same item shape under `GET /api/v1/works-council/feed`, so Studio can
  merge them. Objections are a Studio proposal (`STUDIO-P02`) until Studio
  takes items from other modules.

### 5. Records of processing

`GET /api/v1/exports/records-of-processing` returns one entry per active
release with personal data, in the field names of Studio's export
(`docs/compliance/records-of-processing-template.md` there): name, purposes,
legal basis, categories of data subjects and data, recipients (the target
systems from the capability list), transfers, retention, DPIA, review (risk
level and approvers' slots, without names). The legal basis is filled from
the definition; Studio marks it manual because its apps do not state it.
Format JSON; the DPO imports it next to Studio's.

## Consequences

- **Positive:**
  - nothing with personal data reaches an environment without the
    statements the GDPR asks of the controller;
  - works council, DPO and data owner see the same categories in Flow and
    Studio;
  - the records of processing cover workflows without manual typing.
- **Negative:**
  - Existing definitions with personal data need the new fields before
    their next release. The editor shows what is missing.
  - The checks are formal. A wrong statement passes; the approvers are the
    control.
- **Open:**
  - One purpose vocabulary for the whole suite served by Manager instead of
    one file per module (proposal `SUITE-P02`).
  - Retention classes take effect after the legal review (C5, unchanged).

## References

- Review panel items 7 and 16
- ADR 0048 (release slots), ADR 0059 (escalation), ADR 0067 (evidence)
- papaia Studio: ADR 0040, `docs/compliance/gdpr.md`, `works-council.md`
- GDPR Art. 5, 6, 7, 9, 22, 30, 35, 44 to 49; BDSG § 26; BetrVG § 87;
  VwVfG § 35a; Regulation (EU) 2024/1689 Art. 5, 14, 26, 50, Annex III
- CJEU C-34/21, judgment of 30 March 2023
