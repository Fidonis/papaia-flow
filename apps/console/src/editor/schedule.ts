// The schedule form of a timed trigger (FLO-05-A6, modul-flow 1.4 "Zeitplan"):
// repetition (daily, weekdays, weekly on a day, monthly on a day), time of
// day and IANA time zone, written as the trigger's `cron` and `timezone`.
// The provider computes the due times in local time, so 08:00 stays 08:00
// across a clock change. A rule this form cannot show is kept as it is.

import type { Language } from "@papaia/kit";
import { text, type TextKey } from "../i18n";

export type Repeat = "daily" | "weekdays" | "weekly" | "monthly";

export interface ScheduleAnswers {
  readonly repeat: Repeat;
  readonly time: string;
  readonly timezone: string;
  /** Day of the week, 1 (Monday) to 7 (Sunday), for "weekly". */
  readonly weekday?: number;
  /** Day of the month, 1 to 28, for "monthly": every month has it. */
  readonly day?: number;
}

export const REPEATS: readonly Repeat[] = ["daily", "weekdays", "weekly", "monthly"];
export const MONTH_DAY_MAX = 28;
const TIME = /^([01][0-9]|2[0-3]):([0-5][0-9])$/;
const ZONE = /^[A-Za-z][A-Za-z0-9_+-]*(\/[A-Za-z0-9_+-]+){0,2}$/;
const CRON = /^([0-9]{1,2}) ([0-9]{1,2}) (\*|[0-9]{1,2}) \* (\*|1-5|[0-7])$/;

/** Whether `zone` names a time zone this browser knows (IANA names only). */
export function knownZone(zone: string): boolean {
  if (!ZONE.test(zone) || zone.length > 64) {
    return false;
  }
  try {
    new Intl.DateTimeFormat("en", { timeZone: zone });
    return true;
  } catch {
    return false;
  }
}

/** The zone a new schedule starts with: the person's own, else Europe/Berlin. */
export function defaultZone(): string {
  const own = Intl.DateTimeFormat().resolvedOptions().timeZone;
  return typeof own === "string" && knownZone(own) ? own : "Europe/Berlin";
}

/** What is wrong with the answers, or null. */
export function problemOf(answers: ScheduleAnswers): "time" | "timezone" | "weekday" | "day" | null {
  if (!TIME.test(answers.time)) {
    return "time";
  }
  if (!knownZone(answers.timezone)) {
    return "timezone";
  }
  if (answers.repeat === "weekly" && !(Number.isInteger(answers.weekday) && (answers.weekday ?? 0) >= 1 && (answers.weekday ?? 0) <= 7)) {
    return "weekday";
  }
  if (answers.repeat === "monthly" && !(Number.isInteger(answers.day) && (answers.day ?? 0) >= 1 && (answers.day ?? 0) <= MONTH_DAY_MAX)) {
    return "day";
  }
  return null;
}

/** The trigger's configuration for valid answers. */
export function toConfig(answers: ScheduleAnswers): { cron: string; timezone: string } {
  const [, hour = "0", minute = "0"] = TIME.exec(answers.time) ?? [];
  const at = `${Number(minute)} ${Number(hour)}`;
  const rule: Record<Repeat, string> = {
    daily: `${at} * * *`,
    weekdays: `${at} * * 1-5`,
    // Cron counts Sunday as 0.
    weekly: `${at} * * ${(answers.weekday ?? 1) % 7}`,
    monthly: `${at} ${answers.day ?? 1} * *`,
  };
  return { cron: rule[answers.repeat], timezone: answers.timezone };
}

/** The answers of a stored configuration, or null when the form cannot show its rule. */
export function fromConfig(config: Readonly<Record<string, unknown>>): ScheduleAnswers | null {
  const cron = typeof config.cron === "string" ? config.cron.trim() : "";
  const timezone = typeof config.timezone === "string" ? config.timezone : "UTC";
  const match = CRON.exec(cron);
  if (match === null) {
    return null;
  }
  const [, minute = "", hour = "", day = "", weekday = ""] = match;
  if (Number(minute) > 59 || Number(hour) > 23) {
    return null;
  }
  const time = `${hour.padStart(2, "0")}:${minute.padStart(2, "0")}`;
  if (day !== "*") {
    const n = Number(day);
    return weekday === "*" && n >= 1 && n <= MONTH_DAY_MAX ? { repeat: "monthly", time, timezone, day: n } : null;
  }
  if (weekday === "*") {
    return { repeat: "daily", time, timezone };
  }
  if (weekday === "1-5") {
    return { repeat: "weekdays", time, timezone };
  }
  return { repeat: "weekly", time, timezone, weekday: Number(weekday) === 0 ? 7 : Number(weekday) };
}

/** Whether a block is the schedule trigger this form sets. */
/**
 * The rule of a schedule in one line for its card, e.g. "Werktags um 08:00 Uhr";
 * null when the form cannot show it. The time zone is named only when it is
 * not the one of this browser ("… (UTC)"): the card has room for one line.
 */
export function ruleText(lang: Language, config: Readonly<Record<string, unknown>>, here: string = defaultZone()): string | null {
  const answers = fromConfig(config);
  if (answers === null) {
    return null;
  }
  const { time, timezone } = answers;
  // 5 January 2026 is a Monday: day n of the week is 4 + n.
  const weekday = answers.weekday === undefined ? "" : new Intl.DateTimeFormat(lang, { weekday: "long", timeZone: "UTC" }).format(new Date(Date.UTC(2026, 0, 4 + answers.weekday)));
  const rule = text(lang, `editor.schedule.rule.${answers.repeat}` as TextKey, { time, weekday, day: String(answers.day ?? "") });
  return timezone === here ? rule : `${rule} (${timezone})`;
}

export function isSchedule(type: string): boolean {
  return /^schedule\/cron@[0-9]+$/.test(type);
}
