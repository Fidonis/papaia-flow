---
adr: 0206
title: A schedule repeats every n minutes within the hours of its cron
status: Proposed
date: 2026-12-21
deciders:
  - WilhelmSebastian
tags:
  - triggers
  - schedule
supersedes: null
superseded_by: null
---

# ADR 0206: A schedule repeats every n minutes within the hours of its cron

> Adds an interval to `schedule/cron@1` (ADR 0032, ADR 0205).

## Context

"Every 90 minutes during working hours" is a common wish: fetching orders,
checking a mailbox of a partner, a report during the day. Five-field cron
repeats only by steps that divide an hour or a day (`*/15`, `0 */2`);
90 minutes, 45 minutes from 07:30 or 25 minutes cannot be written. Common
workflow tools offer an interval next to a calendar rule.

An interval counted from an arbitrary moment (the activation, the last run)
drifts with every new release and is hard to predict. A schedule of Flow is
computed from its configuration alone, so a restart catches up from its
marker (ADR 0032).

## Decision

1. `schedule/cron@1` takes `every_min`, a whole number of minutes from 1
   to 1440.
2. With `every_min` the cron gives the window: its day, month and weekday
   fields (and `L`, `LW`, `business_days_only`) choose the days, its hour
   field the hours. The minute field is one start minute; a list, range or
   step there is refused.
3. On each chosen day the schedule starts at the first hour of the hour
   field, at the start minute, and repeats every `every_min` minutes while
   the hour is one of the hour field. Each day starts afresh; nothing
   carries over midnight.
4. The times are local wall-clock times of the schedule's time zone; the
   rules for gaps and repeated hours of ADR 0032 apply to every one of
   them.

## Consequences

- `cron: "0 7-17 * * mon-fri"`, `every_min: 90`: 07:00, 08:30, … 17:30 on
  Monday to Friday.
- An interval that does not divide a day leaves a shorter gap at midnight
  (`every_min: 600` from 00:15: 00:15, 10:15, 20:15, then 00:15 again).
- Several windows a day with different starts need several triggers.
- Start and end dates of a schedule stay open.
