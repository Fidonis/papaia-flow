# Connections and their credentials

Credentials of a connection are used by the steps of a run and never shown:
there is no read of a value over the API, the CLI or the console, and the run
view, exports and logs carry names only (FLO-33, ADR 0051, ADR 0158).

## One source

| Connection | Credentials come from |
|---|---|
| linked to the connection registry (`config.registry`: account and person) | the registry, through its own client, sealed for one call (ADR 0108, ADR 0158) |
| any other | Flow's own store (built-in, or OpenBao with `FLOW_SECRET_STORE`) |
| a target of the catalog | nothing is stored: the step works with the exchanged token |

A linked connection never falls back to Flow's own store, and Flow takes no
value for it: storing a secret is refused with
`FLOW-CONNECTION-REGISTRY-LINKED`. Change the credentials in the registry.

## Secrets of the delivery

No secret of a delivery is an environment value of a container: `docker
inspect` shows paths only (FLO-53-A1, A2). The secrets of the installation
(`secrets/secrets.env` of the standalone delivery, the add-on's `.env` in the
stack) are read by the one-shot `flow-pki-init` alone (read-only mount, no
network); it writes each secret as a file of mode 0400 into the directory of
the service that needs it, on the volume `flow-pki`, and each service mounts
only its own directory, read only. Settings name the file with `_FILE`
(`FLOW_DSN_PASSWORD_FILE`, `FLOW_CONNECT_CLIENT_SECRET_FILE`,
`FLOW_LLM_GATEWAY_KEY_FILE`, `POSTGRES_PASSWORD_FILE`, `PGPASSFILE`); the
database address `FLOW_DSN` carries no password. The identity provider reads
its passwords from its files at start into the memory of its process.

## Rotating the keyring

The built-in store wraps the data key of every connection with a master key
of the keyring (`FLOW_SECRET_KEYS`, one file `<kid>.key` per key, in
flow-control's directory). `FLOW_SECRET_ACTIVE_KID` names the key that wraps
new data keys (standalone: `FLOW_SECRET_ACTIVE_KID` in
`config/install.env`; add-on: `PAPAIA_FLOW_SECRET_ACTIVE_KID` in the
add-on's `.env`; default `k1`).

1. Set a new kid (lower-case letters, digits and `-`, for example `k2`) and
   start the delivery again. flow-pki-init writes the new key once; from then
   on new secrets are sealed under it, and every old secret still opens with
   its old key.
2. Wrap every data key with the active key, while runs go on:

   ```bash
   docker compose run --rm --no-deps flow-control \
     flow-keyring rewrap --actor <name> --reason "<why>"
   ```

   In the standalone delivery, `./flowctl keyring rewrap --actor <name>
   --reason "<why>"` does steps 1 and 2 in one: it starts the delivery with
   its settings, then rewraps.
   The command prints the active kid, the number of rewrapped data keys, the
   kids still in use and those no data key needs any more (`retirable`).
   It writes one entry `secrets.rewrapped` of the governance chain with the
   actor `host:<name>`; in the stack it is one `papaia.audit/1` row with the
   correlation id of `PAPAIA_CORRELATION_ID` (or a new one).
   `flow-keyring status` prints the same report without changing anything.
3. A retirable key file may be removed from the volume; it opens nothing any
   more. Keep it in the backups until no restore point needs it.

Neither the command nor the chain ever shows a key or a secret value.

## Sharing

A connection with credentials is used only while it is shared with the
identity that uses it. flow-control checks this at the claim of every step
and again wherever it releases the credentials: at the redemption of a step's
reference, at every poll and connection setup of a trigger, and before a
notification delivery.

| Use | Identity |
|---|---|
| step of a run | the identity of the run (person or service account) |
| trigger (poll, stream, push) | the service account the subscribing workflow runs as (`run_as.identity`) |
| notification delivery | the service identity of the delivery |

- Flow's own store: a right of use of the connection in this environment
  names that person, one of their groups, or that service identity
  (`POST /connections/{name}/use-rights`). Revoking it stops the next step,
  the next poll and the next connection setup of a trigger.
- Registry account: only for the person the link names, and only while the
  registry lists the account among those the person lets the service `flow`
  use (the person shares it there and keeps the mandate). A trigger or a
  notification never uses a registry account: they act as a service. The
  check at the claim asks the registry for that list, which carries no value;
  the one use of the account is the hand-over at the redemption, so the
  registry's journal and "my uses" show one use per step.

## When a step does not get its connection

| Run view | Meaning | What to do |
|---|---|---|
| paused, "Verbindung nicht mehr freigegeben" (`FLOW-CONNECTION-WITHDRAWN`) | the sharing was withdrawn, or the registry does not list the account (not shared, consent or mandate missing, target not approved) | share again (right of use, or in the registry); the run asks again every 5 minutes and continues; or cancel it and choose another connection |
| failed, `FLOW-CONNECTION-WITHDRAWN` | the connection is linked to the registry account of another person than the run's, or the run acts as a service account | sharing again cannot help: change the workflow to use a connection of its own identity |
| failed, `upstream_unavailable` (`FLOW-UPSTREAM-UNAVAILABLE`) | the registry did not answer (unreachable, no keys, held, busy, its audit not delivered, a server error or an answer Flow does not know) | bring the registry back, then "retry from this step" |
| failed, `connection` (`FLOW-STEP-CONNECTION`) | the registry refused the call itself (invalid, too large, values that do not open) | ask the operators of Flow |

A person the directory marks inactive holds no right of use, neither direct
nor through a group. A run held after the retries of its step
(`FLOW-TARGET-UNREACHABLE`, see the run view) is not put back by the check
every 5 minutes; a person continues it.

A refused trigger poll or connection setup shows in the governance chain as
`secret.refused` with the reason; the trigger provider gets no values.

Nothing is sent in either case. Every redemption, delivered or refused, is an
entry of the governance chain and a row of the access log, with names only.
