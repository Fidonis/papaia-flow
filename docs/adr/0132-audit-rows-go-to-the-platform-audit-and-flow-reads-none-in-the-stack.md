---
adr: 0132
title: Audit rows go to the platform audit, and Flow reads none in the stack
status: Accepted
date: 2026-11-21
deciders:
  - WilhelmSebastian
tags:
  - audit
  - security
  - suite
supersedes: null
superseded_by: null
---

# ADR 0132: Audit rows go to the platform audit, and Flow reads none in the stack

## Context

Flow keeps two records of who did what: the governance chain (`flow_gov`,
SE-60) with every change of rights, releases, connections and persons, and
the operator audit of the execution layer (AR-48) with kill switch, cancel,
review and erasure. Both could be read through Flow: `GET
/runs/{run_id}/logs` answered with the operator audit of a run, including the
acting persons, to everyone who may see the run.

In the papaia stack one service, `papaia-audit`, stores the audit rows of
every module in the format `papaia.audit/1` and is the only place where they
are read, searched and exported; a filter by person needs two auditors there.
A module route that reads audit rows would be a way around that rule
(FLO-52-A4 and A6 as changed, PLT-64-A1). Without the platform there is no
such service, and Flow needs its own reading.

## Decision

1. **One switch.** `PAPAIA_MODE=suite` is the stack; unset or `standalone`
   is a Flow of its own. Any other value stops the start, so a typing error
   cannot turn the stack into a Flow that reads its own audit rows.
2. **Every entry gives one row.** In the stack
   `governance.append` writes the entry of the chain and one
   `papaia.audit/1` row in one transaction; the operator actions of the
   execution layer do the same through a hook of the layer
   (`platform_audit.attach`). The row goes into the outbox of the platform
   kit's audit writer (`audit_outbox`, `audit_outbox_state`; governance
   migration 0010). Entry and row are written or rolled back together; when
   the outbox cannot be written, the action fails. Each process reads the
   mode from its own environment on its first entry, so none can leave the
   forwarding out.
3. **What a row carries.** Time, writer (`flow/<component>`), event, acting
   identity, authorized party, operation, effect, result and a reference to
   the object. The chain stays the origin record with its detail. A row has
   no detail, no reason and no payload; a value that is not a plain
   identifier (a folder path that starts with `/`, a free text, a value
   shaped like a secret) appears as `sha256:<hex>` only. Entries the format
   names keep that name (`delegation_granted`, `delegation_revoked`,
   `role_changed`, `emergency_stop_set`, `emergency_stop_lifted`); every
   other entry is an `operation` with `role: server`.
4. **Correlation.** flow-api accepts `X-Papaia-Correlation-Id` by the rule of
   the kit and writes it, with the `azp` of the token, into the rows of that
   request. A missing or invalid value is replaced by a new id. A command
   carries both to flow-control (`X-Papaia-Correlation-Id`, `X-Flow-Azp`,
   `X-Flow-Service`, taken from the client certificate `service/api` only and
   checked again there). A run keeps the id of its start
   (`flow_exec.runs.correlation_id`; a run started by a trigger gets a new
   one); the write of a step and the use of a registry account carry it.
9. **One row per action (FLO-52-A1).** A command chained as requested and
   done (or failed) gives one row, for its outcome; a failed one is `denied`
   (401, 403, 404) or `error`, with the code; a failure that is no answer of
   the API (database, network, a fault after the effect) is `error` with
   `FLOW-API-INTERNAL`, so a failed command never goes without a row. The kill switch gives the row of
   the operator action of the execution layer, an activation the row of the
   stored deployment (`workflow.activated`), not that of the release. The
   start of a run gives `run.started` in the transaction of the start, naming
   the person who started it (a trigger: the service account). A step that
   writes, sends or deletes at its target gives one row as the caller
   (`role: caller`, operation `step.call`, object `target/<provider>`,
   `catalog_id` `<provider>.<action>`, the effect and the result); a reading
   step gives none, nor does a step refused at the claim (it never reached
   the target; the access log keeps the reason). A run from before the named
   identity acts as the person or service that started it. A write that flow-api refuses for the rights of the
   caller gives one `denied` row (`api.<operation>`) unless flow-control
   already wrote it. The object of a row names its version where the entry
   has one: `<id>@<version>`, `@release-<id>` or `@deployment-<id>` (a
   draft), and the deployment digest for a run.
10. **Outbox metric.** flow-control serves `flow_audit_outbox_depth` and
   `flow_audit_outbox_oldest_seconds` (Flow's series of
   `papaia_audit_outbox_depth{source}`); `FlowAuditOutboxBehind` warns from
   10 000 rows or 15 min.
5. **Delivery.** flow-control runs the one delivery loop: in order, at most
   500 rows per call, a row is deleted only after `papaia-audit` acknowledged
   it. The transport is the kit's: `https` only, the server checked against
   the CA of the suite PKI with its host name, the client certificate of
   flow-control always presented (`client.crt`, `client.key` of ADR 0128).
   In the stack flow-control refuses to start without these files.
   `PAPAIA_AUDIT_INGEST_URL` replaces the default address.
6. **Least privilege.** A database role that writes entries may take the next
   number and insert a row; it cannot read, change or delete rows. Only the
   delivering role (flow-control, the owner) reads and deletes.
7. **No read route in the stack.** `GET /audit` (operator audit of the
   installation or of one run, capability `audit`) exists standalone. In the
   stack it answers everyone `404` with the class `forbidden_or_not_found`,
   before any store is asked, and is not part of the API description; the
   same holds over the MCP surfaces. `GET /runs/{run_id}/logs` carries the
   journal only. Standalone both keep their content, and the file export of
   the chain stays in both modes.
8. **The kit is a dependency of the services.** Its wheel lies under
   `vendor/papaia-kit/<version>/` with its SHA-256 in `vendor/papaia-kit/kit.lock`
   and in `uv.lock`; the image build copies it. The check tools under
   `tools/kit` keep their own pinned version.

## Amendment (FLOW-113): the standalone read path

The own audit view of a standalone installation (FL-37) did not show who
started a run and who decided its approval: `GET /audit` read only the
operator audit of the execution layer, the start of a run was handed only to
the platform row of the stack (item 9), and the decision of an approval is an
entry of the governance chain.

11. **The start in the run audit, in every mode.** Every start of a run
    (also a run that continues another one at its failed step) writes one
    row `run.started` into `flow_exec.audit`, in the transaction of the
    start: the run, the person who started it (a run nobody started: the
    service account it acts as, the rule of the platform row), the way of
    the start as a fixed word as reason (`manual`, `form`, `webhook`,
    `schedule`, `event`, `module`, `assistant`, `retry`) and the deployment
    digest and identity kind as detail. It is not handed to the operator
    hook (`audit_forward`): in the stack the one platform row of the start
    stays the one of item 9. A start whose row cannot be written fails as a
    whole. Nothing is reconstructed for runs started before.
12. **The decisions from the chain, without table privileges.** The API
    role reads the outcome entries (`done`, `failed`) of `approval.decided`
    through `flow_gov.run_decisions(run_id, actors, max)` (governance
    migration 0011; SECURITY DEFINER with a fixed `search_path`, EXECUTE
    for the API role only; ADR 0046). The run of a decision is the run of
    its approval task. The `requested` entry, the comment digest and every
    other detail stay in the chain.
13. **One list.** Standalone, `GET /audit` merges the rows of the run audit
    and the decisions of the function into one list, newest first by time.
    `run`, `action`, `actor` (the subject id or the display name, exactly)
    and `limit` mean the same for both. A row carries `at`, `action`,
    `actor`, `actor_name` (the display name of the directory, resolved at
    read time; absent for a service or an unknown subject), `run`, `scope`,
    `object` (the task of a decision), `result` (`done`, `denied`, `error`)
    with `code`, `version` (the deployment digest of a start) and `reason`.
    These are the facts the platform rows of the stack carry for the same
    actions. Each source is filtered and limited in the database (the run
    audit newest first by its id, the function before `max`), so a page
    never reads the whole run audit, which grows by one row per start; the
    merge keeps the newest `limit` of the two pages. In the stack item 7 is
    unchanged: 404 before any store is asked.
14. **Erasure.** The rows stay when a run is erased (append-only; the
    subject id only, the name is resolved at read time, so a removed person
    shows its id). The approval task of an erased run is deleted with the
    run, so its decisions stay in the list without a run and a filter on the
    run no longer finds them.

Not covered by the standalone view (open point): the other actions of
FLO-52-A1 (create, change, submit, release, activate, share) and the export
in the platform format (FLO-52-A4).

## Consequences

- An outage of `papaia-audit` does not stop Flow: rows wait in the outbox,
  which grows until the delivery succeeds.
- All transactions that write an entry in the stack run one after another on
  the counter row of the outbox, as they already do on the head of the chain.
- A row that the audit of the platform never accepts holds back every later
  row; the kit logs the reason code on every attempt.

## Open points

- The network from flow-control to `papaia-audit` belongs to the operations
  work of the stack.
- The step row is written after the report of the step, in a transaction of
  its own: a crash between the two loses that row, never the effect's record
  in the run journal and the access log.
- The registry's use endpoint takes no purpose: the service (`flow`, from the
  token) is the purpose the registry journals.
- Other read routes with persons in their answers (break-glass activations,
  support views, approval evidence) are records of their own features, not
  audit rows; PLT-64-A1 is proven for them in the joint test.

## Tests

`packages/flow-services/tests/test_audit_correlation.py` (the ten actions of
FLO-52-A1, one row per governed command, the command channel, the step row,
the outbox metric), `packages/flow-services/tests/test_platform_audit.py`
(mode, refusal of the read route, mapping of every action name found in the
sources, checksums for values that are no identifier, statements of the kit
on the database driver, migration equals the kit's tables, grants,
transport), `packages/flow-services/tests/test_platform_audit_db.py` on
PostgreSQL (each action of FLO-52-A1 through the API gives exactly one row
with correlation id and `azp`, a refused write one denied row, one row per
entry, commit and rollback together, no gap in the counter, nothing written
without the outbox, operator actions, the writing role can only append,
delivery keeps rows until acknowledged) and the step row in
`packages/flow-services/tests/test_worker_protocol.py`. The amendment:
`packages/flow-engine/tests/test_start_audit.py` (the start row in the
transaction of the start, never forwarded), `packages/flow-services/tests/test_standalone_audit.py`
(the read function, the API role, `GET /audit` with both persons) and
`apps/console/test/AdminPages.test.tsx`.

## References

- ADR 0128 (suite PKI), ADR 0082 (export of the chain), ADR 0109 (editions)

## Amendment (kit 0.1.0, 2026-11-23)

Item 8: the check tools under `tools/kit` stay a uv project of their own, but
they run the same kit release as the services (kit 0.1.0, the kit's first
release): `tools/kit/kit.lock` names the same version, commit and SHA-256 as
`vendor/papaia-kit/kit.lock`, checked by `scripts/tests/test_kit_lock.py`.
Two kit versions in one module made the suite's bill of materials ambiguous
(PLT-37).

## Amendment (core 1.10.0): the core's audit certificate and the way to papaia-audit

In the stack Flow wrote no audit row: the bundle took `PAPAIA_MODE` from the
core, and the core sets none. With the mode set by hand the delivery would
still have failed three times over. flow-control presented its client
certificate of the suite PKI, but papaia-audit accepts only certificates of
its own ingest CA (core `docs/audit.md`). flow-control had no network to
papaia-audit. And every row named the writer `flow/<component>`, while
papaia-audit stores a row only when its writer names the source of the
client certificate, `papaia-flow`: the first row would have held back every
later one.

15. **The bundle fixes the mode.** The add-on bundle runs in the stack only
    and sets `PAPAIA_MODE: suite` for every Flow process, as papaia Studio
    does; the standalone edition sets `standalone`. Item 1 stays for a
    process started outside both.
16. **Writer.** Item 3 changes: the writer is `papaia-flow/<component>`
    (`papaia-flow` without a component), the audit source the core issues
    the certificate for. `catalog_id` keeps the prefix `flow.`.
17. **The core's audit certificate.** Item 5 changes: flow-control presents
    the audit client certificate of the source `papaia-flow`, which the core
    issues from its ingest CA (`papaia-ctl audit cert papaia-flow`, until the
    core issues it at install and start), and checks papaia-audit's
    certificate with the name `papaia-audit` against `ca.crt` of the same
    folder, the ingest CA. flow-pki-init mounts the core's folder
    `infra/audit/clients/papaia-flow` read-only (that folder only, never the
    folder of every source) and copies `client.crt`, `client.key` and
    `ca.crt` for uid 10001 into flow-control's directory
    (`FLOW_AUDIT_CLIENT_DIR`, `/run/flow/audit`) on every start: all three
    or none, never through a link, staged and renamed into place. It reads
    the key (mode 0600, of root or of the account that owns the core's
    configuration) with the `DAC_OVERRIDE` it already holds for the core's
    other key files; no capability is added. flow-control keeps its request
    of a client certificate of the suite PKI for the directory with `ca.crt`
    (amendment to ADR 0128) and no longer presents it.
18. **Without the certificate.** Item 5 no longer refuses the start:
    flow-control starts without the files and the rows wait in the outbox
    (Consequences). A failed delivery is `tls` with the detail
    `audit_client_missing` or `audit_client_unusable` in the kit's log at
    every attempt; flow-control logs the missing files at its start and on
    every change, and `FlowAuditOutboxBehind` names the missing certificate.
    The files are read at the first delivery and again whenever one of them
    changes, so a certificate the next start of flow-pki-init copies is used
    without restarting flow-control. A missing `FLOW_AUDIT_CLIENT_DIR` or an
    ingest address that is not `https` still stops the start: both are
    mistakes of the delivery, not of the installation.
19. **Network.** The manifest attaches `papaia-audit`. `flow-audit-link`
    (socat, TCP only) on the app network answers as `papaia-audit` on the
    internal network `flow-audit`, which only it and flow-control join. TLS
    runs from flow-control to papaia-audit; the link sees neither
    certificate nor row. This closes the first open point.

Consequences of the amendment: the bind of the client folder is created when
missing, so an installation without the certificate starts. Docker then
creates the empty folder for root, and `papaia-ctl audit cert` run as another
account cannot write into it: run it as root, or remove the empty folder
first. An installation that set `PAPAIA_MODE=suite` in the core's `.env`
itself holds rows under the old writer, which papaia-audit refuses.

Tests: `packages/flow-services/tests/test_platform_audit_delivery.py` (the
start without the files, the rows kept with the reason, a certificate that
arrives or is replaced after the start used without a restart, the server
checked against the ingest CA, https only; against a TLS stand-in of the
ingest that keeps its writer rule), `packages/flow-services/tests/test_platform_audit.py`
(the writer), `deploy/tests/test_audit_delivery_static.py` (the mode, the
link and its network, the mount and the copy of flow-pki-init, the install
notes) and `deploy/tests/test_addon_static.py`.
