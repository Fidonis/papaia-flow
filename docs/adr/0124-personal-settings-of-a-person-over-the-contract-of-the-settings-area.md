---
adr: 0124
title: Personal settings of a person over the contract of the settings area
status: Accepted
date: 2026-11-20
deciders:
  - WilhelmSebastian
tags:
  - api
  - notifications
  - access
  - data-protection
supersedes: null
superseded_by: null
---

# ADR 0124: Personal settings of a person over the contract of the settings area

## Context

The platform gets one place where a person sees and changes their own
settings of every module, and sees what the platform holds about them. The
owner chose its own module for it (decision of 20.11.2026, variant A of the
concept "Persönlicher Bereich"). Every module keeps and checks its own
values; the area stores nothing. Contract v1 (concept section 3) fixes:

- a section `personal_settings:` in the manifest of the add-on: groups with
  closed field types, `kind: collection` for records with a lifecycle,
  options marked `runtime` that the module may only narrow;
- the module API: `GET {base_path}` with `{contract: 1, groups: {<id>:
  {values, etag, runtime}}}`, `PUT {base_path}/{group}` with `If-Match`
  (`412` stale, `422` with `{errors: [{pointer, code}]}`, `403`
  `step_up_required`), collections with `GET/POST {base_path}/{group}/items`
  and `POST …/items/{id}/{operation}`, `GET {data.summary}` and
  `GET {data.export}` with the caller's own data only;
- the person always comes from the token, never from the request; a
  sensitive group needs a fresh sign-in, checked by the module.

What Flow had before: the notification preferences of a person
(`GET`/`PUT /me/notification-preferences`, ADR 0113, ADR 0119: `channels`,
`mute_info`, `locale`, `quiet_hours`, `digest`); `PUT` replaced everything
without a tag, so two windows overwrote each other. Deputies as delegations
(`/access/delegations`, SE-28, ADR 0086: at most 90 days, own rights only,
no chain, the deputy never renews). An export of everything about a person
only for the data protection officer (DS-09, ADR 0087).

## Decision

### 1. A thin layer over what exists (`me_settings.py`)

New operations, registered as an extension of the API (ADR 0117 pattern):

| Operation | Route |
|---|---|
| `get_my_settings` | `GET /api/v1/me/settings` |
| `set_my_settings_group` | `PUT /api/v1/me/settings/{group}` |
| `list_my_setting_items` | `GET /api/v1/me/settings/{group}/items` |
| `create_my_setting_item` | `POST /api/v1/me/settings/{group}/items` |
| `change_my_setting_item` | `POST /api/v1/me/settings/{group}/items/{item}/{operation}` |
| `my_data_summary` | `GET /api/v1/me/data/summary` |
| `my_data_export` | `GET /api/v1/me/data/export` |

Existing routes stay unchanged in shape. Every operation needs a person
token; a service identity gets `403`. Query parameters are not read; a body
field that names a person is `unknown_field`; an item of another person is
not found (`404`, never confirmed).

### 2. Group `notifications`

The values are the five stored preferences. The group carries a strong
entity tag: a digest of the stored row, so it changes with every change and
never with the installation's channels. `PUT` replaces the group:

- without `If-Match`: `428` `FLOW-ME-SETTINGS-PRECONDITION-REQUIRED`;
- every field is checked before anything is sent: `unknown_field`,
  `invalid_type`, `duplicate`, `not_offered`, each with a JSON pointer, as
  `422` `FLOW-ME-SETTINGS-INVALID` with `errors`;
- flow-control takes a transaction lock per person, compares the tag and
  writes; a changed row is `412` `FLOW-ME-SETTINGS-STALE` and nothing is
  written.

Runtime options narrow: `channels` offers only the channels the
installation has switched on; a stored channel switched off since is not
shown, and a `PUT` with it is `not_offered`. Missing keys take their
defaults, as on the existing route.

The existing route shares the tag: `GET /me/notification-preferences` sends
`ETag`, and its `PUT` honours an optional `If-Match` (`412` when stale) and
answers with the new `ETag`. Without `If-Match` it replaces as before; the
assistant module and older clients are not broken.

### 3. Collection `deputies`

Items are the active delegations of the caller in the environment of the
API, as delegator (`operations: [end, renew]`) or as deputy (`[end]`).
`POST …/items` names a deputy with `delegator` = the caller, never another
person; the folder must be one the caller may delegate (runtime options:
the caller's person bindings and designations as data owner or data
protection officer, the rule of `check_new`). `until` is a day (inclusive,
ending at midnight UTC) or a time with zone, at most 90 days ahead
(`bounds.until.max_days`, `bounds.until.max`). `reason` is optional; the
access store needs one, so `personal settings` is recorded when it is
missing. Every rule of delegation stays in the access store; a refusal is
`409` `FLOW-API-DELEGATION-REFUSED` as on the existing route; the governance
chain records `delegation.created`, `.renewed`, `.ended` as before.

Fresh sign-in: naming and renewing a deputy widen what another person may
do. They need `auth_time` at most 300 s old (`Principal.auth_time`, read
from the token); otherwise `403` `FLOW-ME-STEP-UP-REQUIRED`. Flow checks it
itself and never trusts that the area asked. Ending a deputy narrows reach
and needs no fresh sign-in, so a person can end a deputy at once.

`PUT` on the collection is `405` `FLOW-ME-SETTINGS-COLLECTION`. The two
writing operations need an `Idempotency-Key` like every other writing
operation of Flow.

### 4. What Flow holds about me

`my_data_summary` and `my_data_export` are commands to flow-control
(`me_data_summary`, `me_data_export`; never stored, like `subject_export`),
because flow-api has no grant on the access log and state entries.
`SubjectRights.self_export` reuses the export of an access request scoped
to the caller:

- runs the caller started, as a listing without payload;
- the caller's own rows: notifications and their settings, rate limit,
  approval tasks and votes, delegations, hand-overs, bindings,
  designations, the access log by pseudonym, earlier requests, approval
  evidence by person or deputy.

Left to the request through the data protection officer (`through_request`,
`erasure: request`): run payloads, state entries, the governance chain and
approval evidence found by business key. They can hold data of other
persons. Every category is bounded (`LIST_MAX` 1000 rows, runs 500). The
export is streamed one category at a time with `Cache-Control: no-store`
and `Content-Disposition: attachment`; the chain records
`person.data_exported`. The summary answers categories with counts and a
truncation mark, never content.

### 5. Answers that the contract names its own way

Errors stay problem details with a catalogue code (FA-30). The contract's
codes are added as `contract_code` (`invalid`, `stale`,
`precondition_required`, `step_up_required`); `422` carries `errors`, `403`
carries `max_age_s`. Codes in both catalogues.

### 6. Declaration

`deploy/papaia-addon/papaia-app.yaml` declares `personal_settings:` with
`audience: flow`, the two groups and the data paths. A static test keeps the
declaration and the served operations equal.

## Consequences

- **Positive**: one way to set notifications and deputies for every client;
  two windows no longer overwrite each other; a person sees and exports
  their own data without the data protection officer; no new table, no
  migration.
- **Negative**: the summary builds the export to count it (bounded); the
  export needs the pseudonym key of the installation like the access
  request (`FLOW-SUBJECT-NOT-CONFIGURED` without it).
- **Neutral**: `PUT` of a group is not a writing operation in the sense of
  idempotency keys, like the existing preference route: `If-Match` makes a
  repetition harmless.

## Alternatives considered

- **`PATCH` per field** — rejected: the contract replaces a group, and a
  partial write would bypass the check of the whole group.
- **A version column instead of a digest** — not chosen: a digest of the
  stored row needs no migration and works for persons without a row.
- **Step-up also for ending a deputy** — rejected: ending narrows reach and
  must be possible at once.
- **Run payloads in the self-service export** — rejected: a payload can hold
  data of other persons; it stays with the request (DS-09).
- **Reading `delegator` from the body** (as the existing route does for
  `flow-admin`) — rejected: the facade acts for the caller only.
- **`acr` as an alternative to `auth_time`** — not built; see Open.

## Checked against a stand-in

- All tests run over ASGI with tokens signed by the test key; no live
  identity provider. Whether Keycloak keeps `auth_time` across the token
  exchange of the area (concept section 13) is not checked.
- No settings area exists yet; the contract is checked against its text
  only.

## Alignment with the contract of the core (20.11.2026)

The core fixed contract v1 in `docs/personal-settings-contract.md` (core
ADR 0015, amended). Flow follows it; where this record says otherwise
above, this section wins.

1. **One declaration, the add-on's.** Flow is installed as the add-on
   `papaia-flow`; its manifest carries the only declaration. `module` is
   the add-on name `papaia-flow` (the core renders it only under that
   name), also in the answers of `GET /me/settings` and the summary. The
   endpoint names `scheme: https` and `port: 8444` (flow-api), and
   `operations` belongs to the group, not to `item`. The core accepts the
   audience `flow` because it knows it as the client of Flow's own realm
   setup (action `idp-setup`). The static test checks name, address and
   placement; the core's checker accepted the section.
2. **Runtime options are objects.** `channels`: `{value, title: {de, en}}`,
   the title from the channel kind and name (`E-Mail: mail`); a name
   outside the contract's grammar of option values is not offered.
   `folder`: `{value, title}` with the folder path as title. The bound of
   `until` is `{max_days: 90}` only.
3. **A collection is read in two steps.** `GET /me/settings` carries
   `{etag, count, runtime}` for `deputies`; `GET …/items` carries
   `{etag, items}`. An item is `{id, etag, state, fields, operations, role}`:
   `id` a string, `fields.delegate` `{id, display}` (display: the user name
   of the directory, at most 80 characters, else the id), `until` the last
   day covered, `reason` when one was given. `role` is Flow's own key.
4. **Writes follow a read.** `PUT` names every declared key (`required`
   otherwise) and needs the tag that was read: `*` is no longer accepted on
   the contract route (it stays on `/me/notification-preferences`). A
   stale tag is `412` with the current tag in `etag`. Item operations need
   `If-Match` with the item's tag (`428`, `412`); `end` answers `200` with
   the ended item, `renew` `201` with the new one (and `renews`).
5. **Codes.** Problem details keep Flow's catalogue code in `code`; every
   error of these routes adds the contract's code in `contract_code`
   (`unknown_group`, `unknown_item`, `unknown_operation`, `not_allowed_now`
   for `PUT` on the collection and for a refused delegation,
   `malformed_request`, `rate_limited`, `forbidden`, besides the four of
   section 5). Entries of `errors` carry the contract's code; Flow's
   former one stays as `module_code`. `403` step-up carries `max_age` (and
   `max_age_s` as before).
6. **Choosing a person.** New operation `search_my_setting_persons`,
   `GET /me/settings/{group}/persons?q=`: for `deputies` the active, not
   locked persons of the directory (ADR 0061) other than the caller whose
   user name contains `q` (2 to 64 characters, case-insensitive), at most
   20, sorted, each exactly `{id, display}`. Naming a deputy now also
   refuses any other person (`unknown_person`), so the area can offer
   nothing else. At most 30 searches a minute per person; the bound is
   kept in the process of flow-api (each instance counts its own) and
   answers `429` with `Retry-After`.
7. **Summary titles.** Every category carries `title {de, en}` from a fixed
   table; an unknown category is "Weitere Einträge / Other entries", never
   a table name.
8. **Recorded answers.** `test_me_settings_golden.py` records thirteen
   exchanges over the real routes into
   `packages/flow-services/tests/golden/personal-settings/` (placeholders
   in its README); the settings area replays copies of them.

Rejected: keeping `{kind, items}` in the read of all groups (the contract
reads items separately; two shapes would drift); searching in the identity
provider on every request (flow-api reads only its directory, and a lock
there already takes effect); a bound of searches in the database (one more
table for a convenience limit; the per-identity rate limit of ADR 0117
still applies across instances).

## Closing the open points (20.11.2026, second step)

Where this section says otherwise, it wins over the sections above.

9. **The area reaches flow-api.** The manifest requires add-on API
   generation 4 and attaches `me-web` (the personal settings area of the
   core) to Flow's network. `flow-pki-init` copies the public trust bundle
   of flow-api (`service-ca.pem` and `root-ca.pem`, certificates only) to
   `$PAPAIA_CONFIG_DIR/personal-settings/module-ca/papaia-flow.pem`
   (mode 0644, bind mount `/module-ca`, created when missing); the core
   hands that directory to the area, which checks the name `flow-api` of
   the server certificate against it. A test issues the certificate as
   `flow-pki-init` does and checks the name and the bundle; the core's
   compatibility check accepts the manifest (generation 4 within 1–4).
10. **Display names.** The directory keeps `display_name` (access
    migration 0011): SCIM `displayName`, else `name.formatted`, else given
    and family name; from the IdP `firstName` and `lastName`. A change that
    names nobody keeps the stored name; only the source writes it. The area
    sees the display name as plain text of at most 80 characters, never
    anything with `@` in it and never the login; else exactly
    `Person <first 8 characters of the id>`. The search matches `q`
    against the display name only (case-insensitive) and leaves out display
    names with `@`; a person without one is not found by search.
11. **Address of a created item.** `201` of `create` and `renew` carries
    `Location: /api/v1/me/settings/{group}/items/{id}` (path only), rebuilt
    from the answer, so a replay of the idempotency key carries it too.
12. **Early refusals of the contract routes** (`/me/settings*`,
    `/me/data/*`) carry `contract_code`: no or a bad token `unauthorized`,
    no flow role `forbidden`, a body that is no JSON object, too large, or
    a missing idempotency key `malformed_request`, the same key with
    another request or while the first still runs `conflict` with status
    `409` (instead of `422` for a reused key), the general rate limit
    `rate_limited`. Every other route answers exactly as before.
13. **The search bound is shared.** The 30 searches a minute per person
    are a token bucket `person-search:<person>` in `flow_api.rate_buckets`
    (ADR 0117), charged with the same statement as the rate limit, so every
    flow-api instance counts the same searches. The bucket is part of the
    subject export and the erasure of the person like the rate limit's own
    bucket, and is purged when idle like every bucket. This replaces the
    count in the process of point 6 and the rejection of a database bound
    above.
14. **Recorded answers** now also hold `get-401.json` and
    `item-create-409-conflict.json`, and the `location` header.

## Second review (20.11.2026)

Where this section says otherwise, it wins over the sections above.

15. **The own data is bounded and never scans the chain.** `summary` and
    `export` draw from one shared bucket per person,
    `person-data:<person>` (ADR 0117): ten at once, then one every six
    minutes; above it `429` with `Retry-After` and `contract_code`
    `rate_limited`. The self-service export no longer queries
    `flow_gov.chain` (no index by person; the answer left it out anyway);
    the officer's export (DS-09) still does.
16. **An export is chained once a day.** `me_data_export` is no longer a
    governed command with two entries per download. flow-control appends
    one entry `person.data_exported` (`{"phase": "done", "once_per":
    "day"}`) after the export was built, when the bucket
    `person-data-chain:<person>` (one token a day) has one; further exports
    of that day leave no entry. The record stays (who took their data, and
    on which days), the chain no longer grows with every download, and no
    read of the chain decides it. Both buckets are part of the subject
    export and the erasure of the person and purged when idle. Rejected:
    no entry at all (the owner wants the record), and a lookup of today's
    entry in the chain (the scan the finding was about).
17. **Texts that may speak of others stay out of the own export.** Rows
    stay, so counts stay: `approval_tasks` without `title`, `delegations`
    and `handovers` without `reason` (`SELF_WITHHELD`). They were written for
    a run or by others under rights of that time; the officer's request
    still has them.
18. **Persons of the same name are told apart.** The search of a deputy
    shows the display name and, in brackets, a part of the login the
    administrator gave (`xa…st`: first and last two characters; shorter
    logins less), or `#` and the first 8 characters of the id when the login
    is a mail address or missing; a mail address is never shown, not even in
    part. The display stays within 80 characters (the name is shortened,
    never the hint) and is one string, as the area takes exactly
    `{id, display}`. Only the source of the installation writes names
    (point 10), so where SCIM feeds the directory its names are the ones
    shown and a name a person edits in the IdP never overwrites them.
    Residual risk: in an `idp` installation the name comes from the IdP's
    `firstName` and `lastName`, which a person may be allowed to edit; the
    hint then is the only admin-controlled part, and two logins that share
    their first and last two characters look alike. The directory has no
    unit or department to show instead.
19. **The tag of a deputy item is checked under the lock.** `end` and
    `renew` hand the store a check of `If-Match`; the store runs it on the
    row it locked (`FOR UPDATE`) and refuses with `stale`, which the API
    answers with `412` and the current tag. Of two changes under one tag the
    second gets `412`, never a second effect or a `409`.
20. **The trust bundle.** `flow-pki-init` writes `papaia-flow.pem` through
    `write_module_ca`: a temporary file in the target directory, mode 0644,
    then `mv`; a target or directory that is a link, or a target that is no
    file, is refused (Flow starts, the area then has no trust in flow-api).
    The bundle holds exactly `service-ca.pem` and `root-ca.pem`, the chain of
    the certificate of flow-api, built from the CA directory and not from
    the bundle of the command line. It is meant for the connection to
    `flow-api` only: the provider and worker CAs under the same root are
    name-constrained to their own subdomains, the service CA is not (it
    issues `flow-control`, `flow-ingress`, `flow-api`). The settings area
    loads every module's file into one trust store for all module calls
    (read in `papaia-me`, `app/config.py::module_tls`); scoping a module's
    file to that module's host is a change there, not here.

Tests: `packages/flow-services/tests/test_me_settings.py`
(`test_the_own_data_is_bounded_per_person_and_chained_once_a_day`,
`test_the_own_export_leaves_out_texts_that_may_speak_of_others`,
`test_two_persons_of_the_same_name_are_told_apart_by_what_the_administrator_gave`,
`test_of_two_changes_under_one_tag_the_second_gets_412`), the recorded
answers (`summary.json`, `persons.json`),
`deploy/tests/test_personal_settings_static.py::test_the_bundle_is_the_chain_of_flow_api_written_whole_and_never_through_a_link`.
The concurrent case is reproduced by holding the read of the first request
(a stand-in of the race), not by two requests racing.

## Open

- `acr` as a second way to show a fresh sign-in (not needed: Keycloak
  26.7.0 keeps `auth_time` across the token exchange, measured in the
  settings area).
- The trust bundle is copied when `flow-pki-init` runs; after a CA
  rotation the area reads the new file on its next start.
- No CLI or tool surface: the area is the client.

## Amendment (20.11.2026): the period is a setting

The fixed limit of 90 days became the customer setting
`PAPAIA_DEPUTY_MAX_DAYS` (suite-wide, 1 to 1095 days, default 90), shared
with papaia Studio; the database check of 90 days was dropped and recorded
entries keep their end (ADR 0126). Where this record says "90 days", read
"the deputy period of the installation".

## References

- Concept "Persönlicher Bereich", sections 1–3, 8 (package 8), 9, 13.
- ADR 0086, ADR 0087, ADR 0113, ADR 0117, ADR 0119.
- Tests: `packages/flow-services/tests/test_me_settings.py`,
  `packages/flow-services/tests/test_me_settings_golden.py`,
  `packages/flow-services/tests/test_directory_names.py`,
  `packages/flow-services/tests/test_api.py` (pins and idempotency of
  `create_my_setting_item`, `change_my_setting_item`),
  `deploy/tests/test_personal_settings_static.py`.
