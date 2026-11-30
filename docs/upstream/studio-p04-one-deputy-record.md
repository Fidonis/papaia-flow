# STUDIO-P04: One deputy record for the suite, 90 days

| | |
|---|---|
| Target | `papaia-studio` @ `47ccf85` (main) |
| Status | draft, not filed |
| IDs | Review panel finding 11, conflict 8, roadmap item 17, decisions C1 and C6; spec SE-28, P-14; Flow ADR 0086 |
| Dependencies | step 1 none; step 2 needs MANAGER-P01 and CORE-P01 (`person_id`) |
| Patch | step 1: [`studio-p04-one-deputy-record.patch`](studio-p04-one-deputy-record.patch), applies with `git apply` to `47ccf85`; step 2: none yet |

## Problem

Studio lets a person name a deputy for up to 180 days
(`api/deputies.py`, `_MAX_PERIOD`; check constraint of `reviewer_deputies`);
Flow allows 90 days (Flow ADR 0058). The spec limits a deputy to 90 days
(P-14), and the client accepted "the suite uses 90 days, renewable, with one
record" on 2026-11-18.

## Step 1: 90 days (patch)

- `_MAX_PERIOD = 90 days`, message "1 second to 90 days";
- model check constraint and migration `0014_deputy_period_90_days`: entries
  longer than 90 days end 90 days after their start, then the constraint is
  90 days. Downgrade restores the 180-day constraint, not the old ends;
- the doc strings and `docs/architecture/backlog-0.2-contract.md`;
- tests: 90 days accepted, 90 days and one second refused
  (`test_reviewer_deputies.py`); the migration shortens a 180-day entry and
  leaves a short one alone (`test_migrations_roundtrip.py`).

Decision for the Studio maintainers: shortening running entries ends some
deputies earlier than their owners chose. The alternative, a `NOT VALID`
constraint that leaves old entries alone, makes
`test_models_match_migrations` fail (the comparison cannot reflect the
option); it would need that test to be taught about it.

Verified on a clone of `main` at `47ccf85`: `git apply --check` clean;
`ruff check`, `ruff format --check` and `mypy` of `services/control-plane`
without findings; `pytest services/control-plane/tests` 322 passed
(PostgreSQL 17 container of the test fixture).

A CHANGELOG entry is left to the maintainers.

## Step 2: the record (no patch yet)

1. Renewal as in Flow: a deputy entry is renewed by naming the deputy again
   for at most 90 days from now; the deputy cannot renew. Studio already
   allows several entries, so this needs no new endpoint; the console can
   offer "renew" on an entry that ends within 14 days.
2. Studio hands its trail events `deputy.added` and `deputy.removed` to the
   Manager as federated events (`papaia.governance.event/v1`) with the
   record `papaia.deputy/v1` (scope `studio:roles:<role>`), so the Manager
   shows one deputy view per person (MANAGER-P01).
3. Studio as the one place to name a deputy for the suite (C6): a read for
   Flow of a person's active deputies, and a scope that names Flow folders
   next to approver roles. Not proposed in detail before step 2 runs.

The pseudonyms of the trail (`HMAC(k_trail, tenant|sub)`) differ from the
`p-` pseudonyms of the format; step 2 maps them, or the suite agrees on one
pseudonym key (open in the specification, section 4).
