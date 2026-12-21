// Values of the API in the words of the page (FLOW-051): the kind of a
// trigger, a duration and an empty folder. A page never shows a trigger type,
// a raw number of seconds or an empty cell.
import type { Language } from "@papaia/kit";
import { text, type TextKey } from "./i18n";

/** The kinds of trigger, in the order of the trigger filter of the library. */
export const TRIGGER_KINDS = ["manual", "form", "schedule", "webhook", "module", "event"] as const;
export type TriggerKind = (typeof TRIGGER_KINDS)[number];

const KIND_TEXTS: Readonly<Record<TriggerKind, TextKey>> = {
  manual: "origin.manual",
  form: "origin.form",
  schedule: "origin.schedule",
  webhook: "origin.webhook",
  module: "origin.module",
  event: "origin.event",
};

/**
 * The kind of a trigger type, as the run identity names the trigger of a run
 * (papaia_flow_interpreter.planner.trigger_kind): by hand and form as they
 * are, a start from another module, a schedule, a call from outside, anything
 * else (providers, links, other workflows) an event.
 */
export function triggerKind(type: string): TriggerKind {
  const base = type.split("@", 1)[0] ?? "";
  if (base === "manual" || base === "form") {
    return base;
  }
  if (base === "api" || base === "mcp") {
    return "module";
  }
  if (base === "schedule" || base.startsWith("schedule/")) {
    return "schedule";
  }
  if (base === "webhook" || base.startsWith("webhook/")) {
    return "webhook";
  }
  return "event";
}

export function kindLabel(lang: Language, kind: TriggerKind): string {
  return text(lang, KIND_TEXTS[kind]);
}

export function triggerLabel(lang: Language, type: string): string {
  return kindLabel(lang, triggerKind(type));
}

/** The labels of the triggers of a workflow, each kind once, in their order. */
export function triggerLabels(lang: Language, types: readonly string[]): string {
  return [...new Set(types.map((t) => triggerLabel(lang, t)))].join(", ");
}

/** A folder as the library shows it; the root and no folder are a dash. */
export function folderText(folder: string): string {
  return folder === "" || folder === "/" ? "–" : folder;
}

const MINUTE = 60;
const HOUR = 60 * MINUTE;
const DAY = 24 * HOUR;
// From the largest unit down; a duration shows its largest unit and the next one.
const UNITS: readonly (readonly [number, TextKey])[] = [
  [DAY, "duration.days"],
  [HOUR, "duration.hours"],
  [MINUTE, "duration.minutes"],
  [1, "duration.seconds"],
];

/**
 * A duration in the largest unit that fits and the next smaller one, if any:
 * "0,4 s", "12,5 s", "1 min 30 s", "1 h", "3 d 2 h". Below a minute with one
 * decimal; from a minute on in whole seconds, so 59.96 s is "1 min".
 */
export function formatDuration(lang: Language, seconds: number | null): string {
  if (seconds === null || !Number.isFinite(seconds) || seconds < 0) {
    return text(lang, "run.none");
  }
  const tenths = Math.round(seconds * 10) / 10;
  if (tenths < MINUTE) {
    const shown = new Intl.NumberFormat(lang, { maximumFractionDigits: 1 }).format(tenths);
    return text(lang, "duration.seconds", { n: shown });
  }
  const total = Math.round(seconds);
  const index = UNITS.findIndex(([size]) => total >= size);
  const [size, key] = UNITS[index] as readonly [number, TextKey];
  const parts = [text(lang, key, { n: String(Math.floor(total / size)) })];
  const smaller = UNITS[index + 1];
  if (smaller !== undefined) {
    const amount = Math.floor((total % size) / smaller[0]);
    if (amount > 0) {
      parts.push(text(lang, smaller[1], { n: String(amount) }));
    }
  }
  return parts.join(" ");
}

/**
 * A point in time as every page shows it: the date with two-digit day and
 * month and the time to the minute ("01.06.2026, 11:00"); `seconds` adds
 * them where a technician compares the steps of a run.
 */
export function formatWhen(lang: Language, iso: string, seconds = false): string {
  return new Date(iso).toLocaleString(lang, { dateStyle: "medium", timeStyle: seconds ? "medium" : "short" });
}
