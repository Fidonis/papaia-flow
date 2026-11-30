# SUITE-P03: Data-subject requests across the suite

| | |
|---|---|
| Target | `papaia-studio` (intake), `papaia-manager` (federated chains), every module that holds personal data |
| Status | draft, not filed |
| IDs | Review panel roadmap item 18 (DS-09); Flow ADR 0087, ADR 0088; Studio `docs/compliance/gdpr.md` (PRIV-06, PRIV-07, PRIV-14) |
| Dependencies | CORE-P01 (`person_id` claim); federated chains (client decision C1) |
| Patch | no |

## Problem

A person asks the organisation once: "what do you hold on me" or "erase
it". The suite answers in pieces:

- Studio has a privacy coordinator who opens a request with a reference,
  searches app stores by identifiers, needs a second person for export and
  erasure, keeps a deletion journal that is re-applied after a restore, and
  offers "My data" to employees. Its answer says that data sent to other
  systems (workflows among them) is not covered.
- Flow now answers for its own data (ADR 0087): requests of its data
  protection officer over `POST /api/v1/data-subjects/requests`, an export
  built on fetch, erasure of named runs re-applied after a restore through
  its block protocol, restriction of runs.
- Other modules have no such path that Flow knows of.

So the coordinator has to ask each module separately, with different roles,
formats and rules, and the person gets several answers.

## Proposal

1. **One intake.** Studio's privacy-coordinator request is the intake of the
   suite: reference, identifiers, the person's `person_id` (CORE-P01), four
   eyes for export and erasure. Studio fans the request out to the modules
   that hold personal data.
2. **One module contract.** Each module offers the same three operations,
   reached by a service identity of the intake with a role for this purpose
   only:
   - `POST /api/v1/data-subjects/requests` with `kind` (`access`,
     `erasure`, `restriction`, `lift_restriction`), `reference`,
     `person_id`, `identifiers`, and module objects to act on (for Flow
     `run_ids` and `state_entries`); the answer lists what was found by id,
     never content;
   - `GET /api/v1/data-subjects/requests/{id}/export`, built on fetch, never
     stored, `Cache-Control: no-store`;
   - `GET /api/v1/data-subjects/requests` for the record of handled requests.
   Flow offers exactly this today for its data protection officer.
3. **One export envelope.** Every module answers with `format`, `module`,
   `request`, `reference`, `person_id`, `identifiers`, then its own sections,
   and a `retention` section that says per category how long data stays and
   why it is not erased. Studio merges the envelopes into one answer.
4. **Erasure survives a restore in every module.** Each module keeps its
   erasures outside its restore point and re-applies them before it accepts
   traffic (Studio: deletion journal; Flow: block protocol). The journal
   names objects and request ids, never the person or the content.
5. **One rule for persons in federated chains** (C1). Studio keeps
   pseudonymous actors in its trail and destroys the mapping key at the end
   of the retention; Flow's chain holds persons in plain text and keeps them
   for P-22 under Art. 17 (3) (b), (e). The federated chain format should
   carry persons as pseudonyms whose mapping lives outside the chain, so that
   destroying the mapping makes old entries anonymous without breaking the
   hash chain. Flow adopts the rule with its federated chain work.
6. **Four eyes everywhere or nowhere.** Studio requires a second person for
   export and erasure; Flow lets its data protection officer act alone. The
   suite should decide one rule; Flow follows.
7. **"My data" covers the modules.** Studio's "My data" shows counts per
   module (Flow: runs the person started, open approval tasks), with the
   same identifier limits as the coordinator's search.

## Why a proposal and not an issue

This is not certain to fit: whether Studio or Manager should own the intake,
whether the module contract needs a service role in the realm, and how
federated chains carry persons are decisions of the suite owners. Flow's
side (point 2 for its data protection officer, points 3 to 5 for its own
data) is in place or follows with its federated chain work.
