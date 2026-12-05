# Runbooks of the Flow alerts

Each alert of `deploy/papaia-addon/integration/papaia-flow/prometheus/flow-slo.rules.yml`
links to its section here (OP-76, B-24; ADR 0081). The series carry no person
and no payload; a run is named by its id, a workflow by its name.

Prometheus of Flow answers only inside its container:

```sh
docker compose exec flow-prometheus \
  promtool query instant http://127.0.0.1:9090 'ALERTS{alertstate="firing"}'
```

## FlowErrorBudgetBurn

`FlowErrorBudgetBurnFast` (critical) and `FlowErrorBudgetBurnSlow` (warning):
the entry point in the label `service` (`flow-api` or `flow-ingress`) answers
with 5xx at a rate that uses the monthly error budget of 99.95 % (ADR 0110;
the owner's minimum, also for size class M) too fast. Fast: 14.4 times the
budget over 1 h and 5 m, or 6 times over 6 h and 30 m. Slow: 3 times over
1 d and 2 h, or once over 3 d and 6 h. Deliberate `429` of the load shedding
does not count as an error.

1. `docker compose logs --since 15m <service>` for the error class; the log
   carries no payload (OP-28).
2. Database reachable? `/readyz` of the service, `flow_db_size_bytes` still
   scraped, `FlowTargetDown` for flow-control? A database outage answers 503
   by design; time limits (`55P03`, `57014`) point to lock contention or slow
   statements (docs/operations/availability.md).
3. `flow_http_responses_total{service=...}` by `code` narrows the cause.
4. For flow-ingress: providers retry with their buffer; nothing is lost while
   the buffer holds (`flow_provider_events_total{outcome="buffer_full"}` where
   providers are scraped).

## FlowTriggerStartSlow

Fewer than 99 % of trigger runs start within 2 s of their event.

1. `flow_trigger_backlog_events` and `flow_trigger_backlog_oldest_seconds`:
   does the consumer of flow-control keep up?
2. `flow_freezes_total` of flow-control: a freeze delays every round.
3. Concurrency limits of a subscription (`overlap: skip|queue`) delay starts
   on purpose; compare with `flow_runs{state="queued"}`.

## FlowScheduleLate

Fewer than 99.9 % of scheduled runs start within 5 s of their planned time.
Check provider-schedule (`docker compose logs provider-schedule`) and the
signs of FlowTriggerStartSlow; a late clock of the host shows as a constant
offset.

## FlowQueueAgeHigh

A ready step waited longer than 30 s for a worker.

1. `flow_queue_depth{state="ready"}` against the number of workers.
2. `FlowTargetDown` for flow-worker; `docker compose ps flow-worker`.
3. Kill switches and concurrency limits keep steps ready on purpose.

## FlowEventsLost

An event was dropped under the overflow rule `block`, which promises no loss.
This breaks the SLO "0 lost". Keep the subscription as it is, record
`flow_subscription_dropped_total` per subscription and report it as an
incident; the provider's own log names the event ids.

## FlowAuditExportBehind

The export of the governance chain to the sink in the label is more than 60 s
behind (OP-73, B-21). Nothing is lost: each sink keeps its position and
resumes in order.

1. `flow_audit_export_backlog_entries{sink=...}` grows: the receiver is down
   or refuses. `docker compose logs flow-control | grep "siem export"` names
   the sink and the error class.
2. For `syslog`: TLS trust (`FLOW_SIEM_CA`), host and port of
   `FLOW_SIEM_TARGET`. For `https`: token file and the status the receiver
   answers.
   In the add-on bundle the export goes through the channel `siem` of
   flow-egress (ADR 0098): `docker compose logs flow-egress | grep '"siem"'`
   shows each tunnel with its verdict. `denied` means flow-egress was started
   with another `PAPAIA_FLOW_SIEM_TARGET` than flow-control (recreate both);
   `upstream_failed` means the receiver is not reachable from the host.
3. For `file`: free space of the volume `flow-siem`.

## FlowAuditOutboxBehind

In the stack (`PAPAIA_MODE=suite`) rows for the audit of the platform wait in
Flow's outbox: at least 10 000 rows (`flow_audit_outbox_depth`) or the oldest
older than 15 min (`flow_audit_outbox_oldest_seconds`). Flow keeps working
and loses nothing; flow-control delivers the rows in order once papaia-audit
acknowledges them (ADR 0132).

1. `docker compose logs flow-control | grep -i audit` names the reason code
   of the failed delivery (unreachable, TLS, a row papaia-audit refuses).
2. `tls (... audit_client_missing)`: flow-control has no audit client
   certificate of `papaia-flow`; its start logged which files are missing.
   Run `papaia-ctl audit cert papaia-flow`, then `papaia-ctl addon start
   papaia-flow`, so flow-pki-init copies the files from
   `$PAPAIA_CONFIG_DIR/infra/audit/clients/papaia-flow`; the next delivery
   takes them. `audit_client_unusable`: the files there are no certificate
   and key that belong together; issue them again the same way.
3. Unreachable or another TLS error: papaia-audit is running, the core
   attached it to Flow's network and `flow-audit-link` runs,
   `PAPAIA_AUDIT_INGEST_URL` is empty or points to it, the audit certificate
   has not expired. `rejected` with status 403: the certificate is not the one
   the core issued last (`audit cert` replaces the previous one); start the
   add-on again so flow-pki-init copies the current one.
4. A refused row holds back every later row: report it with the reason code;
   do not delete rows from the outbox.

## FlowBlockLogBacklog

Entries of the block protocol (revocations, deletions, kill switches) wait to
be written outside the database (OP-95). Revocations act at once all the
same. Check the volume `flow-block` (free space, owner uid 10001) and
`docker compose logs flow-control`.

## FlowNeedsReviewOld

A run has waited in `needs_review` for more than 4 hours (GW-27). A person
with `flow-reviewer` resolves it: `flow run list --state needs_review`.

## FlowReviewRateHigh

More than 1 % of the runs of the workflow in the label went to review within
24 hours, from 5 cases on (GW-68). Look for a common cause (a provider that
answers ambiguously, a changed target system) before resolving the runs one
by one; `flow_review_rate_provider` points to the provider.

## FlowReplicationLag

A standby of the Flow database replays more than 30 s behind (GW-46). A
failover now would lose the difference. Check the standby's disk and network.

## FlowDatabaseQuota

The Flow database uses more than 80 % of its quota (warning) or all of it
(GW-42). At 100 % new runs stop. Check retention (`FLOW_EVIDENCE_YEARS`,
partitions of the journal), then raise the quota of the size class in
`flow:db_quota_bytes` if the installation has grown.

## FlowWaitingRunsNearLimit

More than 80,000 of the 100,000 waiting runs of GW-12. Look for a workflow
that waits on a signal that never comes (`flow run list --state waiting`).

## FlowDeadLetter

Events of a subscription are in the dead letter (OP-33). Inspect them with
`flow event list --subscription <id>` and replay one with
`flow event replay <seq>` once the cause is fixed.

## FlowRecoveryHold

Flow is on hold after a restore and starts no run until it is released:
`docker compose exec flow-control flow-restore release` after the block
protocol has been replayed (see `docs/operations/backup.md`).

## FlowProcessFrozen

A process stood still for more than 2 s (OP-93), for example a paused
container or a host under memory pressure. `flow_freeze_seconds` holds the
length of the last freeze. Leases are 30 s: a longer freeze of a worker hands
its steps to another one (GW-20, GW-29).

## FlowTargetDown

Prometheus cannot read `/metrics` of the service in the label, or a collector
of it failed. `docker compose ps`; for 401 compare the token files that
flow-pki-init wrote (`metrics.token` of the service, `metrics-<service>.token`
of flow-prometheus).

## FlowRunsStuck

The watchdog of flow-control flags runs (ADR 0116); the label `reason` says
why: a step is overdue, a run waits for a person or a signal longer than
`FLOW_WATCHDOG_LONG_WAIT_S`, or the queue does not move.

1. `flow run list --stuck` names the runs and their reasons.
2. Overdue step: `FlowTargetDown` for flow-worker, then the provider of the
   step. Long wait: remind the approvers or cancel the run.
3. A failed run is continued with `flow run resume <id>`; several at once
   with `flow run bulk resume` (docs/operations/recovery.md).

## FlowSchedulesMissed

A schedule did not fire within `FLOW_WATCHDOG_SCHEDULE_LATE_S` of its
planned time. Check `docker compose logs provider-schedule`, the kill
switches and the state of the subscription (`flow subscription list`).
Missed times are caught up as the trigger's `catch_up` says.

## FlowNotificationsFailing

Deliveries on the channel in the label `kind` ended as `failed`
(ADR 0113). The message stays on the task list of its recipient.

1. `flow notification list --state failed` shows the deliveries and the
   error class, never the text.
2. Channel `mail`: is the connection of `FLOW_NOTIFY_MAIL_CONNECTION`
   approved and the mail server reachable through flow-egress?
3. `flow notification redeliver <id>` once the cause is fixed
   (docs/operations/notifications.md).

## FlowNotificationSignatureRefused

A receiver of a channel of kind `webhook` answered `401`: it does not hold
the secret the events are signed with, or its clock is more than five
minutes away (ADR 0120). The deliveries are `failed` with the error
`signature_refused` and are not sent again on their own; the messages stay
on the task lists of their recipients.

1. `flow notification list --state failed` shows the deliveries and the
   channel.
2. Compare the secret `signing_secret` of the channel's connection with the
   secret of the receiver (the assistant module: `ASSIST_FLOW_NOTICE_SECRET`).
   Neither is shown anywhere: set both anew when in doubt. Check the clocks.
3. A secret nobody changed that stops matching may mean that someone else
   holds the address of the receiver: look at the governance chain for
   `channel.proposed` and `channel.decided`.
4. `flow notification redeliver <id>` once both sides share the secret; the
   event keeps its id.

## FlowLinkEventsQuarantined

Events of an add-on were kept back: their body does not match the approved
declaration, or the link is suspended (ADR 0115).

1. `flow link quarantine <add-on>` lists them with the reason.
2. A changed application needs its changed declaration approved
   (`flow link show`, `flow link approve --digest ...`); then
   `flow link replay <add-on> <event>`.
3. `flow link discard <add-on> <event>` drops an event for good
   (docs/operations/links.md).

## FlowQuotaRefusals

Starts of runs are refused by a quota (ADR 0117); `code` is
`FLOW-QUOTA-RUNS-EXCEEDED` or `FLOW-QUOTA-CONCURRENT-EXCEEDED`. Look for a
caller in a loop (`flow run list --workflow <name>`), then raise the quota
on purpose (`flow quota set`) or leave it (docs/operations/limits.md).

## FlowApiRateLimited

flow-api answers `429` for the rate limit (`FLOW_API_RATE_PER_S`,
`FLOW_API_RATE_BURST`, `FLOW_API_RATE_ROLES`). The label `operation` of
`flow_api_rate_limited_total` names the calls. A service identity that
needs more gets a role with a wider limit; decisions on approvals, kill
switches and break-glass are never limited (docs/operations/limits.md).

## FlowWebhookAnswersTimingOut

More than half of the webhook callers that wait for the answer of their run
got the fallback after the wait (ADR 0121). The events were accepted and the
runs go on; only the answer came too late.

1. `flow run list --workflow <name>`: are the runs slow (a slow target, a
   full worker pool) or do they wait for an approval before the answer step?
2. Put the `answer` step before slow steps, or answer with a fixed
   confirmation (`mode: ack`) and tell the result another way.
3. `FLOW_ANSWER_TIMEOUT_MAX_S` raises the wait up to 30 s (not under
   kritis); the trigger's `timeout_s` must be raised as well
   (docs/operations/webhook-answers.md).
