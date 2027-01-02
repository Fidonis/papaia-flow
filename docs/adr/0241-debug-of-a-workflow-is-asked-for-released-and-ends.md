---
adr: 0241
title: Debug of a workflow is asked for, released and ends by itself
status: Proposed
date: 2027-01-01
deciders:
  - WilhelmSebastian
tags:
  - governance
  - observability
  - privacy
supersedes: null
superseded_by: null
---

# ADR 0241: Debug of a workflow is asked for, released and ends by itself

> Amended by ADR 0242 on 2027-01-01: spans hold content in debug.
>
> Amended by ADR 0246 on 2027-01-01: who uses the workflow is told, only what they
> entered after that can be recorded, and who can release debug is notified.

## Context

The modes of the traces (ADR 0240) record measurements or nothing. To find a
fault in a workflow somebody may have to see what went in and came out. The trace
contract of the telemetry add-on has a mode `debug` for that. It asks for a
release that names its end, at most 7 days ahead, and the highest data class.

Content is the exception, so switching debug on is a decision about other
people's data. Flow has one rule for decisions: the four-eyes setting of the
platform (ADR 0151, ADR 0205).

## Decision

1. **For one named workflow.** A release belongs to one workflow and to its runs
   created after the release. It reaches neither the runs of its subflows nor
   those from before. At most one request or release per workflow is open. A new
   version of the workflow does not end it: the limit `internal` holds for each
   content, whatever the version. The chain says so (`trace_debug.continued`, with
   both versions), and the page shows which version it was released with.
2. **Who asks.** The person responsible for the workflow (its owner or the
   deputy, ADR 0167), or flow-admin as owner of its folder. A reason is
   required. The form asks not to name anybody.
3. **Who releases.** flow-admin as owner of the folder, or a data protection
   officer (`dpo`). That designation is for the whole installation, so they may
   release debug of every workflow, also without a role in its folder.
   `person_rule` decides: while four eyes are on, and always under `kritis`, the
   person who asked cannot release it. While they are off one administrator does
   both, and the entry carries `selbstfreigabe`. Somebody who is responsible for
   the workflow and data protection officer, but no administrator, still needs a
   second person. Anybody else gets a 403 and no hint.
4. **The second person is not made for the request.** While a second person is
   needed, a designation counts only if it was made before the request and not by
   the person who asked. Otherwise an administrator could designate another
   account after asking and have two names in the audit. The same holds the other
   way round: who named the deputy that asks does not release the request.
   flow-control keeps that name with the request, so it also counts when the deputy
   is another one by then. Naming the same deputy once more does not hide who put
   them in: `set_by` is who did it last, as before, and
   `workflow_deputies.appointed_by` keeps who did it first. Of a deputy named
   before the migration Flow knows only who did it last. If the person who named
   them is erased, the deputy counts as named by themselves. A deputy who named
   themselves cannot ask. Nor does a designation count that was made by who named
   the asking deputy. flow-control checks all this in the transaction of the
   release. The owner needs no such rule: it is who saved the first version, and
   Flow does not hand that over.
5. **Not readable means a second person.** The setting goes on with the last
   valid state of the platform catalog while the file cannot be read. For
   debug that is not enough: `Setting.against_one` asks for a second person
   then. Without a platform catalog the default `off` holds, as everywhere.
6. **How it ends.** After 7 days, by hand, or with the mode `off`, which goes
   first. What one person released alone ends as soon as four eyes are on or
   the setting cannot be read, also if that lasted only a moment between two
   rounds of flow-control. The end is set once, one minute below 7 days for
   a collector whose clock is behind, and nothing moves it. A request nobody
   decides on lapses after 7 days. Ending is possible while the platform is
   halted, asking and releasing are not.
7. **A restore.** A restored database does not know what was ended or switched off
   after the backup. So a restore ends every request and release with the reason
   `restore` and switches the traces of the installation off. They send again once
   an administrator sets *Einstellungen › Telemetrie* to `quality`. `post-restore`
   tells the person so in plain words. This holds only where an OTLP endpoint is
   set or the backup holds a mode or a debug. Anywhere else nothing changes, and an
   add-on that comes later begins with `quality`. Workflows that were switched off after the backup have to be
   switched off again before that.
8. **Right at every moment.** The answer that lets spans leave (ADR 0240) checks
   the clock and the setting each time. flow-control writes down in every round
   what has ended by itself, with the reason, so neither a clock nor a setting
   that goes back revives it. The page shows why it ended.
9. **What spans carry.** `papaia.mode` `debug`, `papaia.debug.scope` `central`, the
   end and `max_class` `internal`. The fields are set when a span is sent, not
   when it is made. Content is not sent yet.
10. **Locked until the notice exists.** Everybody who uses a workflow has to see
   that debug is on, and Flow does not tell them yet. Until then
   `trace_debug.NOTICE_SHOWN` is False: the operations answer 404, flow-control
   refuses the commands, the console shows nothing, and a release in the
   database has no effect. It is a constant, not a setting, and a test holds it.
11. **Traces of the decision.** `trace_debug.requested`, `trace_debug.approved`,
   `trace_debug.continued`, `trace_debug.ended` and `trace_debug.lapsed` in the
   governance chain, without the reason. The answer to a change does not repeat the
   reason or a name, because it is kept for a day under its idempotency key. Flow
   forgets the reason 90 days after the end. The export of a person names what they
   asked for and decided.
12. **Erasing a person** removes them and the reason they wrote. A request that
   waits is withdrawn if it is theirs or the one of a deputy they named: without
   the name nobody could tell whether the second person is independent. A release
   goes on until its end: it was checked when it was given, and it ends within 7
   days or by hand.

## Consequences

- Who asks, releases and ends can be told from the audit, whoever did it alone
  too.
- The change that adds content finds the release at two places: the answer
  right before sending, and the modes flow-control reads when it hands out a step.
- The change that adds the notice sets the constant and its test.
- The data protection officer needs a role in the folder to open the page of
  the workflow in the console; `/workflows/<name>/debug` needs none (ADR 0246).
- **The limit of two persons.** Flow tells accounts apart, not people. Somebody who
  has two accounts that both may release passes for two persons. Accounts are the
  matter of the identity provider. A second administrator is taken as independent,
  whoever gave them the right in the folder.
- If the platform catalog cannot be read when flow-control starts, a release by one
  person ends for good. Two persons, or one once it can be read, begin anew.
- Migration `0061` of flow-api adds one empty table.

## Alternatives considered

- **A mode next to `off` and `quality`.** It would have no end, and saving a
  setting would release content.
- **The declared approval rules (ADR 0218).** They decide about versions of a
  workflow; who may see content of runs must not change with them.
- **Release with the request while one person is enough.** One click less, but one
  entry for two decisions.
- **Ending debug with every new version.** A fault is often looked for over several
  versions, and the limit of the content does not depend on the version.
- **Keeping the modes and releases of the backup after a restore.** What was switched
  off since would send again without anybody noticing.
- **Extending a release.** A new request with a new reason is the same effort
  and leaves a trace.

## References

- ADR 0151, ADR 0167, ADR 0205, ADR 0237, ADR 0240
- TEL-05, TEL-15
