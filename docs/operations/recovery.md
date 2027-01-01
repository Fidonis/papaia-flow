# Recovery of runs

## Continue and repeat

```sh
flow run retry 4711                      # a new run from the start
flow run retry 4711 --from-failed-step   # keep what succeeded (ADR 0116)
flow run bulk retry --workflow invoice-check --state failed --max 50 \
    --reason "provider was down" --dry-run
flow run bulk resume --error-class retryable --since 2026-01-10T00:00:00Z --max 200 \
    --reason "provider was down"
flow run bulk cancel --workflow old-import --state waiting --max 100 --reason "retired"
```

A bulk call needs a filter, a ceiling (`--max`, at most 500) and a reason;
`--dry-run` answers what it would touch. Every run is decided as in the
single call. Retries and resumed runs count against the quotas like a start
(docs/operations/limits.md); a run a quota refuses is skipped and named
with the quota's code.

## Failure handlers

A workflow names `on_failure: {workflow: <name>}`; `FLOW_FAILURE_HANDLER`
names the handler of every workflow without one. The handler is a workflow
with a `workflow@1` trigger and receives the redacted facts of the failed
run and, with `FLOW_PUBLIC_URL` (`https`), a link to it. The shipped
template `s1-failure-notice` tells a role and, if wanted, the person who
started the run:

```sh
flow setting set failure-notice owner_role=flow-operator
flow setting approve failure-notice 1 --reason "operators own failures"
```

Templates are listed by `GET /templates`; apply the definition of
`s1-failure-notice` like any other (`flow workflow apply`).

A handler that fails starts no handler. A workflow whose runs fail in a row
starts at most `FLOW_FAILURE_HANDLER_BURST` handler runs (default 10) within
`FLOW_FAILURE_HANDLER_WINDOW_S` seconds (default 600); the last one names
the count of the failures that followed.

## What did not arrive

```sh
flow dead-letter list
flow dead-letter list --kind notification --limit 20
```

One read-only view (`GET /dead-letters`, ADR 0119) of failed deliveries of
notifications (`notification`), quarantined events of add-on links
(`link_event`), events dropped by an overflow rule (`event`), runs in
`needs_review` (`review`) and failed runs (`run`). Each line names its age,
a reason code and the existing operation that drives it again; an entry is
shown only to who may use that operation. The totals of the installation
are the metric `flow_dead_letters{kind}` of flow-control.

## Events between workflows

`emit@1` hands an event to the workflows that wait for it with the trigger
`workflow/event@1`. The provider `workflow` behind that trigger is built in:
flow-control registers it as accepted at every start; it has no process, no
network and no setting.

## Watchdog

flow-control flags runs that do not move and schedules that did not fire.

| Setting | Default | Flags |
|---|---|---|
| `FLOW_WATCHDOG_OVERDUE_S` | 300 | a step past its time limit by this long |
| `FLOW_WATCHDOG_LONG_WAIT_S` | 604800 | a run waiting for a person or a signal |
| `FLOW_WATCHDOG_QUEUE_AGE_S` | 300 | a ready step no worker took |
| `FLOW_WATCHDOG_SCHEDULE_LATE_S` | 300 | a schedule past its planned time |

`flow run list --stuck` lists the runs; `flow_runs_stuck{reason}` and
`flow_schedules_late` feed the alerts `FlowRunsStuck` and
`FlowSchedulesMissed` (runbooks.md).

## A right that has no effect

A right counts in its environment only, and an installation runs in one of
them (`prod`, `dev` or `test`). `flow access bindings --folder <folder>` lists
the rights that count here and names the environment. If a right is missing
there, look in the others:

```sh
flow access bindings --folder <folder> --environment dev
```

Check first whether the person still needs it. Then give it again without
`--environment` and take the other one back with `flow access revoke <id>`.

## A first administrator that is no person

`FLOW_BOOTSTRAP_ADMIN` (in the add-on `PAPAIA_FLOW_BOOTSTRAP_ADMIN`) names
the person id of the first administrator. flow-api binds it once, as `owner`
of `/` in every environment, and only while no binding exists. It accepts a
Keycloak user id; with an issuer whose claim `FLOW_OIDC_PERSON_CLAIM` names,
an id as that claim carries it. Any other value, the placeholder `CHANGE_ME`
included, stops flow-api with a message that names the setting. An empty value
skips the bootstrap. The bootstrap does not ask the directory, so it also works
while that is empty or behind.

Rights and duties are bound to this id. The claim `FLOW_OIDC_PERSON_CLAIM`
names must therefore carry an id that the identity provider assigns once and
that nobody can change or choose, never a user name, a display name or a mail
address.

Once the directory has persons, a right or a duty for a person it does not know
is refused (`FLOW-API-PERSON-UNKNOWN`). A directory that was filled once and is
no longer kept therefore refuses every new person: bring its reconciliation
back (`flow-control reconcile-directory` shows why it fails), or the SCIM
delivery of the identity provider, before you
give rights to new persons.

Release 0.1.0 did not check the value: an installation that started with
`CHANGE_ME` gave the owner binding to that id, and nobody can administer it.
With a later release its flow-api does not start until the value is right, and
the right value alone does not help, because a binding exists. Revoking that
binding does not help either: revoked bindings count, and nobody is left who
may revoke it.

1. Recognise it. Nobody can manage folders, and every binding names the same
   id, which is no person:

   ```sh
   docker compose exec flow-db psql -U flow_owner -d flow -c \
     "SELECT id, kind, subject, folder, role, environment, created_by, revoked_at
        FROM flow_access.bindings ORDER BY id"
   docker compose exec flow-db psql -U flow_owner -d flow -c \
     "SELECT seq, at, body FROM flow_gov.chain
       WHERE body LIKE '%binding.bootstrapped%'"
   ```

   Go on only if these three bindings (`created_by` is `bootstrap`, one per
   environment) are all there are. With any other binding a person
   administers Flow already: correct the bindings in the console and do not
   touch the database.
2. Take a backup (docs/operations/backup.md) and stop flow-api:
   `docker compose stop flow-api`.
3. Remove the bindings. The statement removes nothing as soon as another
   binding exists; it must answer `DELETE 3`:

   ```sh
   docker compose exec flow-db psql -U flow_owner -d flow -v ON_ERROR_STOP=1 -c \
     "DELETE FROM flow_access.bindings
       WHERE NOT EXISTS (SELECT 1 FROM flow_access.bindings
                          WHERE created_by <> 'bootstrap')"
   ```
4. Set the person id of the administrator in the `.env` and start flow-api
   again (add-on: `papaia-ctl addon start papaia-flow`; standalone:
   `docker compose up -d flow-api`). Its log says `bootstrap binding for the
   first administrator created`.
5. Record the change. It did not pass through the API, so the governance
   record holds only the two entries `binding.bootstrapped`, the wrong and the
   right one, and nothing about the removal. Note date, operator, reason, the
   output of steps 1 and 3 and the sequence numbers of both entries where the
   operator keeps its changes. Never edit `flow_gov.chain`: it is append-only
   and verified.
