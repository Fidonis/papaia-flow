# Emergency stop and platform halt

Flow can be stopped in two ways. Both stop new steps at once, pause the runs
and outlast a restart of every service.

| Stop | Set by | Lifted by | Covers |
|---|---|---|---|
| Kill switch of Flow | `flow switch <scope> on --reason ...` (folder, workflow: operating roles; `global`, `provider:<name>`, `capability:<name>`: break-glass) or, without the IdP, `flow-outage pause` on the host ([IdP outage](idp-outage.md)) | `flow switch <scope> off --reason ...`; the reason is required | the scope |
| Halt of the platform | the host command of the platform | the host command of the platform, with a reason | every run of Flow and every other module |

## What happens

1. Within one check (well below the limit of 10 s) no step starts: workers
   claim nothing, flow-control hands out and marks nothing.
2. Within one round of flow-control every running and waiting run is
   `paused`. A write that was already on its way and could not be aborted
   puts its run to `needs_review` with the cause `kill_switch`; it is never
   repeated by itself. Decide it under "Prüfung nötig" once the stop is
   lifted.
3. A start by a person or another module is refused with
   `FLOW-EMERGENCY-STOP` (HTTP 503); the detail says `platform` or `global`.
   Deliveries of providers (webhooks, events, schedules) are rejected;
   schedules are not caught up later.
4. Every interface shows the fixed notice of `GET /api/v1/switches`:

   | Stop | Deutsch | English |
   |---|---|---|
   | Platform | Die Plattform ist angehalten. Es werden keine Schritte ausgeführt. | The platform is stopped. No steps are executed. |
   | Global kill switch | Flow ist durch den Not-Aus angehalten. Es werden keine Schritte ausgeführt. | Flow is stopped by the emergency stop. No steps are executed. |

5. After the stop is lifted the paused runs continue where they were.

## The halt of the platform

Flow reads the state file of the platform from the folder named in
`FLOW_HALT_DIR` (flow-control and the workers; the add-on mounts
`$PAPAIA_CONFIG_DIR/state` read-only at `/run/papaia-halt`). Flow never
writes it.

* No file: no halt.
* A file Flow cannot read or that is not in the expected format, or a
  missing folder: Flow is stopped. The audit entry and the log of
  flow-control name the cause as one word (`folder_missing`, `unreadable`,
  `not_a_file`, `too_large`, `not_json`, `fields`, `active`, `since`,
  `reason`, `by`). Repair the mount or the file; Flow continues by itself.

## Check

```sh
flow stopped     # stopped or not, by what, and the notice
```

Who stopped what and why: every change of a switch is one operator entry
(`kill_on`, `kill_off`) with the scope, the person and the reason. In the
stack it is a row of the audit of the platform (`emergency_stop_set`,
`emergency_stop_lifted`) and is read there. Entries of the halt of the
platform carry the scope `platform` and the account of the host
(`host:<account>`).

Nobody sets or lifts the scope `platform` in Flow; the only way is the host
command of the platform.
