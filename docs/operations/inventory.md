# Inventory of workflows

Flow answers its part of the platform inventory in `papaia.inventory/1`
(FL-36, GV-17; ADR 0164) at `GET /api/v1/inventory`. Only persons with
`flow-auditor` or `flow-admin` get it; everyone else gets 403. The answer
names objects, never their content.

```sh
curl -fsS -H "Authorization: Bearer $TOKEN" https://flow.example.com/api/v1/inventory \
  > flow-inventory.json
```

## Items

One item per workflow (`flow:workflow:<name>`): title, version, state,
owner, deputy, approval, sharing (group names and the number of persons), catalog
entries with operations and widest effect, highest data class, service
accounts, created, last used, last confirmed and flags.

| State | Meaning |
|---|---|
| `entwurf` | draft, in review or rejected |
| `freigegeben` | approved, not active yet |
| `aktiv` | active |
| `stillgelegt` | archived |

| Flag | Meaning | What to do |
|---|---|---|
| `owner_inactive` | the owner is not active in the directory (leaver) | hand the workflow over to a new owner |
| `deputy_missing` | the workflow writes, sends or deletes and has no deputy, the owner as deputy or a deputy who is not active | name a deputy (below) |
| `class_above_role` | no build role may submit the data class of the workflow any more | raise the ceiling of a build role or lower the class with a new release |
| `unused_180d` | active, no run for more than 180 days | ask the owner whether it is still needed; archive it if not |
| `confirmation_due` | active, writes, sends or deletes, last approval older than 12 months | submit it for review again |

## Deputy and ceiling of the build roles

A workflow that writes, sends or deletes is submitted and released only while
its owner and its deputy are two different active persons in the person
directory (GV-18, ADR 0167). The refusal is `FLOW-DEPUTY-REQUIRED`:

> Eine Vertretung fehlt. Apps und Abläufe, die schreiben, senden oder löschen,
> brauchen eine Vertretung, die bei Ihrer Abwesenheit verantwortlich ist; ohne
> sie kann nicht eingereicht werden. Tragen Sie unter „Verantwortung“ eine
> aktive Person ein, die nicht Sie selbst sind.

Whoever may store drafts of the workflow names the deputy by person id,
or with the submission (`"deputy"` in `POST /api/v1/releases`):

```sh
curl -fsS -X PUT -H "Authorization: Bearer $TOKEN" -H "Idempotency-Key: $(uuidgen)" \
  -H "Content-Type: application/json" -d '{"deputy": "<person id>"}' \
  https://flow.example.com/api/v1/workflows/<name>/deputy
```

Building is a role: `flow-author`, `flow-admin` and the service role
`flow-deployer`; Flow assigns none of them by itself. Each has a highest data
class, set in `PAPAIA_FLOW_BUILD_MAX_CLASS` (`FLOW_BUILD_MAX_CLASS` in the
container), e.g. `flow-author=internal,flow-admin=special`; a role not named
keeps `confidential`. A submission above the ceiling of every build role of
the caller is refused with `FLOW-CLASS-ABOVE-ROLE`. A value that is not
understood stops flow-api at start.

The checksum of the document is `sha256` over its canonical JSON without the
field `checksum` (kit contract `inventory.md`).

## Check folder and counts

The smoke keeps its workflows, runs and tasks in the check folder
`/pruefordner` („Prüfordner“, ADR 0176). The inventory, the library, find
and the run statistics leave it out. An administrator lists it in the
library with `GET /api/v1/library?include_check=true`; a check person
cannot, even with the role `flow-admin`.

`GET /api/v1/inventory/counts` answers how many persons (active in the
directory, without a check grant), workflows (outside the check folder) and
connections (whose newest version lies outside the check folder) the
installation has. Administrators (`flow-admin`) and the
check persons get it; everyone else gets `FLOW-ACCESS-NO-ROLE`. The numbers
before and after a smoke are the same (FLO-20-A3).

```sh
curl -fsS -H "Authorization: Bearer $TOKEN" https://flow.example.com/api/v1/inventory/counts
# {"persons": 12, "workflows": 34, "connections": 5}
```
