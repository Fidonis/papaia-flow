---
adr: 0208
title: A schedule fires on the last day or the last work day of a month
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

# ADR 0208: A schedule fires on the last day or the last work day of a month

> Extends the cron of `schedule/cron@1` (ADR 0032) by two values of the day
> field.

## Context

Month-end work is common in small and medium companies: closing the books,
an export for the tax advisor, a report on the last work day. Five-field
cron cannot say "the last day of the month"; authors fall back on
`28-31` with a check in the workflow, which fires up to four times a month
and leaves the check to every author. The last work day also depends on
holidays, which only the operating calendar knows (ADR 0077).

## Decision

1. The day-of-month field takes `L`, the last day of the month, and `LW`,
   the last work day of the month. Either stands alone in the field: no
   list, range or step with it. Case does not matter.
2. A work day is a day whose ISO weekday is among the `workdays` of the
   subscription's `calendar` and that is not one of its `holidays`. Flow
   writes that calendar from the operating calendar of the folder. Without
   a calendar the work days are Monday to Friday, with no holidays.
3. A month without a work day has no last work day; the schedule does not
   fire in it.
4. As for a numeric day, a restricted day field and a restricted weekday
   field match when either matches (`0 9 LW * mon`: every Monday and the
   last work day).
5. The time is the local time of the schedule's time zone; the rules for
   gaps and repeated hours of ADR 0032 apply unchanged.

## Consequences

- "Last work day of the month at 16:00" is one trigger: `0 16 LW * *`.
- `LW` together with `business_days_only: true` is allowed and changes
  nothing: the last work day is a work day.
- The other non-standard values (`#` for the n-th weekday, `W` for the
  nearest work day) and intervals not dividing an hour or a day stay open.
