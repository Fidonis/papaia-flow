// The settings of one step as the focus view (ADR 0213; pattern 2), generated
// from the block's schema, with the check's messages at their fields; and the
// problem list beside the canvas (pattern 8, parts 1 and 2). The name is
// edited in the head; the inputs come first (required fields, fields marked
// main and fields with a value, then the other optional ones; those the block
// fills itself behind "n weitere Angaben, wie vorgegeben"), then the
// condition where it means something, "Wenn etwas schiefgeht", what the step
// passes on and an example. Values of the trigger and of earlier steps come
// in with the value picker, show where they come from and their example in a
// preview (FLO-05-A5). A timed trigger has the schedule form (FLO-05-A6), a
// trigger a person starts its start fields. Findings of the editor's own
// check have no correlation id: no request was made.

import { PrincipalInput } from "../PrincipalInput";
import { classes, type Language } from "@papaia/kit";
import { useEffect, useId, useRef, useState, type FormEvent, type ReactElement, type ReactNode } from "react";
import { flushSync } from "react-dom";
import { text } from "../i18n";
import { Alert, HelpLabel, Message } from "../kit";
import { outcomeName, outcomeWord } from "../outcomes";
import { consequenceText, validationMessage } from "../i18n/validation";
import { isEmpty, preview, takesValues, type Field, type Output, type Problem, type Source, type Value } from "./form";
import { defaultZone, fromConfig, MONTH_DAY_MAX, problemOf, REPEATS, toConfig, type Repeat, type ScheduleAnswers } from "./schedule";
import { loadStudioApps, type StudioApps } from "./studioApps";
import { Icon } from "./Icon";
import { Highlighted, segments, UsedValues } from "./Highlight";
import { EscalationFields, stageProblem, stagesOf, stagesText } from "./EscalationFields";
import { BranchFields, branchValue, type BranchDraft, type BranchValue } from "./BranchFields";
import { expertProblems, expertValue, whenDraft, whenProblem, whenValue, type ExpertDraft, type ExpertValue, type When } from "./ExpertFields";
import { shown as shownValue, type Evaluated } from "./livePreview";
import type { SubjectLabel } from "./lanes";
import { StartFields } from "./StartFields";
import { NEXT_KEYS, nextProblem, PREVIOUS_KEYS, problemStep } from "./problemKeys";
import { ConditionRow } from "./inspector/ConditionRow";
import { ExampleSection, type BlockExample } from "./inspector/ExampleSection";
import { FailureSection } from "./inspector/FailureSection";
import { OutputsSection } from "./inspector/OutputsSection";
import type { ConditionRule, FailureRule } from "./inspector/rules";
import "./inspector/focus.css";

/** From this length on a text field has several lines. */
const LONG_TEXT = 4000;

/** How long the live preview waits after the last key before it asks. */
const PREVIEW_PAUSE_MS = 400;

const TITLE_MAX = 200;
const SUBJECT = /^[A-Za-z0-9][A-Za-z0-9._@-]{0,127}$/;
const PAIR_NAME = /^[A-Za-z][A-Za-z0-9_]{0,62}$/;
// Names of free named values such as header names (`X-Api-Key`, `content.type`).
const LOOSE_NAME = /^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$/;
const NUMBER = /^-?\d+(\.\d+)?$/;
const DURATION = /^([1-9][0-9]{0,5})(m|h|d|bd)$/;
const UNITS = ["m", "h", "d", "bd"] as const;
// A value taken whole from the trigger or a step with the value picker.
const WHOLE = /^\$\{[^}]{1,500}\}$/;
// Fields the schedule form sets instead of the generated ones.
const SCHEDULE_FIELDS = new Set(["cron", "timezone"]);
// The zones the browser knows, the usual ones of the installations first.
const ZONES: readonly string[] = (() => {
  const usual = ["Europe/Berlin", "Europe/Vienna", "Europe/Zurich", "UTC"];
  const known = typeof Intl.supportedValuesOf === "function" ? Intl.supportedValuesOf("timeZone") : [];
  return [...usual, ...known.filter((z) => !usual.includes(z))];
})();
const UTC = new Set(["UTC", "Etc/UTC", "GMT", "Etc/GMT"]);

export interface StepFormProps {
  readonly lang: Language;
  readonly step: string;
  readonly title: string;
  /** What the name of the step is read as, when more than a name (the task of an approval). */
  readonly titleHint?: string | undefined;
  readonly fields: readonly Field[];
  readonly values: Readonly<Record<string, unknown>>;
  readonly problems: readonly Problem[];
  /** Field that gets the focus when the form opens; null for the name. */
  readonly focus: string | null;
  /** Counts each request to go to `focus`, so the same field is gone to again. */
  readonly focusSeq?: number | undefined;
  /** Values of the trigger and of earlier steps the value picker offers. */
  readonly sources?: readonly Source[];
  /** What the step passes on to later steps; absent when the form does not list it. */
  readonly outputs?: readonly Output[] | undefined;
  /** The titles of what the block hands on, by name: the rows of its example. */
  readonly outputTitles?: Readonly<Record<string, string>> | undefined;
  /** The field whose names are the step's outputs (`set@1`: "values"), listed as typed. */
  readonly outputsFrom?: string | undefined;
  /** The block is the schedule trigger: its rule is set with the schedule form. */
  readonly schedule?: boolean;
  /** The connection of the step and those the person may choose; null when the step names none. */
  readonly connection?: { readonly options: readonly string[]; readonly value: string; readonly manage?: boolean } | null;
  /** The apps of the block "Studio-App" the person may use (FLO-37-A6); asked only when the block has the field. */
  readonly studioApps?: () => Promise<StudioApps>;
  /** A remark on a field that is switched on, by its name. */
  readonly remarks?: Readonly<Record<string, string>> | undefined;
  /** Values offered for a text field by its name, e.g. the workflows a subflow may run; others may still be typed. */
  readonly suggestions?: Readonly<Record<string, readonly { readonly value: string; readonly label: string }[]>> | undefined;
  /** The block is a branch: its cases are set with the branch form. */
  readonly branch?: BranchDraft | undefined;
  /** The settings every step has (condition, time limit, errors, attempts); absent for a trigger. */
  readonly expert?: ExpertDraft | undefined;
  /** A trigger: its condition "Nur starten, wenn …" over its own data, shown in the main part. */
  readonly start?: { readonly when: unknown; readonly sources: readonly Source[] } | undefined;
  /** Evaluates a text that takes values over the sample context of the draft (#63). */
  readonly evaluate?: ((template: string) => Promise<Evaluated | null>) | undefined;
  /** The test data the author keeps for the step (#63); absent for a trigger. */
  readonly testData?: { readonly value: unknown } | undefined;
  readonly onApply: (title: string, values: Readonly<Record<string, Value>>, connection: string, extras?: StepExtras) => void;
  readonly onCancel: () => void;
  /** Filled by the form: the editor asks it for changes before it moves on. */
  readonly handle?: { current: FormHandle | null } | undefined;
  /** The head of the focus view: symbol, block, its sentence and the steps before and after. */
  readonly head?:
    | {
        readonly symbol: string;
        readonly group?: string | undefined;
        readonly block: string;
        readonly description?: string | undefined;
        readonly neighbours?: { readonly before: Neighbour | null; readonly after: Neighbour | null } | undefined;
      }
    | undefined;
  /** "‹ voriger / nächster ›": the steps the foot walks to. */
  readonly nav?: { readonly prev: Neighbour | null; readonly next: Neighbour | null } | undefined;
  /** Moves the focus view to another step; the editor asks first when the form holds changes. */
  readonly onGo?: ((id: string) => void) | undefined;
  /** Opens the note of the step. */
  readonly onNote?: (() => void) | undefined;
  /** When the condition is offered (rules.ts); collapsed without it. */
  readonly condition?: ConditionRule | undefined;
  /** The case the step lies in, for the note that it runs only there. */
  readonly caseName?: string | undefined;
  /** What the section "Wenn etwas schiefgeht" offers (rules.ts); all without it. */
  readonly failure?: FailureRule | undefined;
  /** The step is guarded by an error path. */
  readonly guarded?: boolean | undefined;
  /** The block's example from the catalogue. */
  readonly example?: BlockExample | undefined;
  /** The block only steers the run. */
  readonly steers?: boolean | undefined;
  /** Shown at the end of the inputs, e.g. how the form of a form trigger looks. */
  readonly preview?: ReactNode;
  /** The name of a value a condition reads, as the canvas says it. */
  readonly subjectLabel?: SubjectLabel | undefined;
  /** A trigger a person starts: its start fields, built here (`input_schema`). */
  readonly startFields?: { readonly schema: unknown } | undefined;
}

/** What the form sets besides the block's own fields. */
export interface StepExtras {
  readonly branch?: BranchValue;
  readonly expert?: ExpertValue;
  /** The condition of a trigger; value undefined removes it. */
  readonly start?: { readonly when: string | undefined };
  /** The kept test data of the step; value undefined removes it. */
  readonly testData?: { readonly value: unknown };
  /** The start fields of a trigger; schema undefined removes them. */
  readonly startFields?: { readonly schema: Readonly<Record<string, unknown>> | undefined };
}

type Draft = Record<string, string | boolean>;

function isRecord(value: unknown): value is Readonly<Record<string, unknown>> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

type PrincipalKind = "persons" | "groups" | "roles";
const PRINCIPAL_KINDS: readonly PrincipalKind[] = ["persons", "groups", "roles"];
/** The roles of Flow an approval can name (FL-16, FLO-30); a group is a group of the directory. */
const FLOW_ROLES = ["flow-member", "flow-author", "flow-reviewer", "flow-admin"] as const;

function isFlowRole(name: string): name is (typeof FLOW_ROLES)[number] {
  return FLOW_ROLES.some((r) => r === name);
}

function isPrincipalKind(kind: string | undefined): kind is PrincipalKind {
  return PRINCIPAL_KINDS.some((k) => k === kind);
}

function principal(stored: unknown): { kind: PrincipalKind; name: string } | null {
  if (!isRecord(stored)) {
    return null;
  }
  const keys = Object.keys(stored);
  const kind = keys[0];
  const list = kind === undefined ? undefined : stored[kind];
  if (keys.length !== 1 || !isPrincipalKind(kind) || !Array.isArray(list) || list.length !== 1 || typeof list[0] !== "string") {
    return null;
  }
  return { kind, name: list[0] };
}

/** The app of the block "Studio-App" as the step keeps it: `{app_ref}`. */
function studioApp(stored: unknown): string | null {
  if (!isRecord(stored) || Object.keys(stored).length !== 1 || typeof stored.app_ref !== "string") {
    return null;
  }
  return stored.app_ref;
}

/** A list the form shows as text: strings without commas, numbers or yes/no values. */
function listText(stored: unknown): string | null {
  if (typeof stored === "string" && WHOLE.test(stored)) {
    return stored;
  }
  if (!Array.isArray(stored)) {
    return null;
  }
  const plain = stored.every((v) => (typeof v === "string" && !v.includes(",")) || typeof v === "number" || typeof v === "boolean");
  return plain ? stored.map(String).join(", ") : null;
}

/** Whether a typed value is meant as structured data. */
function structured(raw: string): boolean {
  return /^[[{]/.test(raw.trim());
}

function pairsText(stored: unknown): string | null {
  if (!isRecord(stored)) {
    return null;
  }
  const lines: string[] = [];
  for (const [name, value] of Object.entries(stored)) {
    if (!["string", "number", "boolean"].includes(typeof value)) {
      return null;
    }
    lines.push(`${name} = ${String(value)}`);
  }
  return lines.join("\n");
}

/** Whether the standard view can show and edit the stored value of a field. */
function shown(field: Field, stored: unknown): boolean {
  if (stored === undefined) {
    return true;
  }
  switch (field.kind) {
    case "boolean":
      return typeof stored === "boolean";
    case "number":
    case "integer":
      return typeof stored === "number" || (typeof stored === "string" && WHOLE.test(stored));
    case "choice":
      return typeof stored === "string" || (field.numeric === true && typeof stored === "number");
    case "reference":
      return typeof stored === "string";
    case "text":
      return typeof stored === "string" || typeof stored === "number";
    case "list":
      return listText(stored) !== null;
    case "value":
      return true;
    case "principals":
      return principal(stored) !== null;
    case "pairs":
      return pairsText(stored) !== null;
    case "duration":
      return typeof stored === "string" && DURATION.test(stored);
    case "studio_app":
      return studioApp(stored) !== null;
    case "json":
      return true;
  }
}

function display(stored: unknown): string {
  if (typeof stored === "string") {
    return stored;
  }
  try {
    return JSON.stringify(stored) ?? String(stored);
  } catch {
    return String(stored);
  }
}

/**
 * The outputs of a step whose output names are its own values (`set@1`):
 * the names as the form holds them now, each with what later steps read of
 * the stored one; otherwise the stored outputs.
 */
function liveOutputs(stored: readonly Output[], from: string | undefined, draft: Draft): readonly Output[] {
  const raw = from === undefined ? undefined : draft[from];
  const names = typeof raw === "string" ? parsePairs(raw, true) : null;
  if (names === null) {
    return stored;
  }
  return Object.keys(names).map(
    (name) => stored.find((o) => o.reference.endsWith(`.output.${name}}`)) ?? { reference: `name:${name}`, label: name, help: "", sample: "", usedIn: [] },
  );
}

/** The outcomes of an approval are typed and shown in words (round 2, no. 6). */
function inWords(field: Field): boolean {
  return field.kind === "list" && field.name === "outcomes";
}

function initial(fields: readonly Field[], values: Readonly<Record<string, unknown>>, lang: Language): Draft {
  const out: Draft = {};
  for (const field of fields) {
    const value = values[field.name];
    const key = field.name;
    if (!shown(field, value)) {
      out[key] = "";
      continue;
    }
    switch (field.kind) {
      case "boolean":
        out[key] = value === true;
        break;
      case "list":
        out[key] = inWords(field) && Array.isArray(value) ? value.map((v) => outcomeWord(lang, String(v))).join(", ") : (listText(value) ?? "");
        break;
      case "value":
        out[key] = value === undefined ? "" : typeof value === "string" ? value : JSON.stringify(value, null, 2);
        break;
      case "principals": {
        const found = principal(value);
        out[key] = found?.name ?? "";
        out[`${key}:kind`] = found?.kind ?? "persons";
        break;
      }
      case "pairs":
        out[key] = pairsText(value) ?? "";
        break;
      case "studio_app":
        out[key] = studioApp(value) ?? "";
        break;
      case "json":
        // A value picked whole stays the reference, not a quoted text.
        out[key] = value === undefined ? "" : typeof value === "string" && WHOLE.test(value) ? value : JSON.stringify(value, null, 2);
        break;
      case "duration": {
        const [, amount = "", unit = "h"] = typeof value === "string" ? (DURATION.exec(value) ?? []) : [];
        out[key] = amount;
        out[`${key}:unit`] = unit;
        break;
      }
      default:
        out[key] = typeof value === "string" || typeof value === "number" ? String(value) : "";
    }
  }
  return out;
}

function parsePairs(raw: string, loose = false): Record<string, string> | null {
  const out: Record<string, string> = {};
  for (const line of raw.split("\n")) {
    if (line.trim() === "") {
      continue;
    }
    const at = line.indexOf("=");
    const name = at < 0 ? "" : line.slice(0, at).trim();
    if (!(loose ? LOOSE_NAME : PAIR_NAME).test(name) || name in out) {
      return null;
    }
    out[name] = line.slice(at + 1).trim();
  }
  return out;
}

/**
 * Puts a picked value into the rows of a pairs field: after a row that still
 * waits for its value ("kunde ="), or as a new row named after the value.
 */
function pairsWithPick(raw: string, reference: string): string {
  const lines = raw.replace(/\s+$/, "").split("\n");
  const last = lines[lines.length - 1] ?? "";
  if (/=\s*$/.test(last)) {
    lines[lines.length - 1] = `${last.trimEnd()} ${reference}`;
    return lines.join("\n");
  }
  const taken = new Set(lines.map((l) => l.slice(0, Math.max(0, l.indexOf("="))).trim()));
  const tail = /([A-Za-z][A-Za-z0-9_]*)[^A-Za-z0-9_]*\}$/.exec(reference.replace(/\s+/g, ""))?.[1] ?? "wert";
  const stem = tail.slice(0, 60);
  let name = stem;
  for (let n = 2; taken.has(name); n += 1) {
    name = `${stem}_${n}`;
  }
  const row = `${name} = ${reference}`;
  return raw.trim() === "" ? row : `${lines.join("\n")}\n${row}`;
}

function localError(field: Field, draft: Draft, lang: Language): string | null {
  const raw = draft[field.name];
  if (typeof raw !== "string" || raw.trim() === "") {
    return null;
  }
  switch (field.kind) {
    case "number":
    case "integer": {
      if (WHOLE.test(raw)) {
        return null;
      }
      const value = Number(raw);
      if (!Number.isFinite(value) || (field.kind === "integer" && !Number.isInteger(value))) {
        return text(lang, "editor.numberInvalid");
      }
      if ((field.min !== undefined && value < field.min) || (field.max !== undefined && value > field.max)) {
        return text(lang, "editor.numberRange", { min: String(field.min ?? "…"), max: String(field.max ?? "…") });
      }
      return null;
    }
    case "principals":
      return SUBJECT.test(raw.trim()) ? null : text(lang, "editor.principalInvalid");
    case "pairs":
      return parsePairs(raw, field.looseNames === true) === null ? text(lang, "editor.pairsInvalid") : null;
    case "duration":
      return DURATION.test(`${raw.trim()}${String(draft[`${field.name}:unit`] ?? "h")}`) ? null : text(lang, "editor.durationInvalid");
    case "json": {
      const stages = field.name === "escalation" ? stagesOf(raw) : null;
      const wrong = stages?.map((s) => stageProblem(lang, s)).find((p) => p !== null);
      if (wrong !== undefined && wrong !== null) {
        return wrong;
      }
      return WHOLE.test(raw.trim()) || parseJson(raw) !== undefined ? null : text(lang, "editor.jsonInvalid");
    }
    case "value":
      return structured(raw) && parseJson(raw) === undefined ? text(lang, "editor.jsonInvalid") : null;
    case "list":
      if (WHOLE.test(raw.trim())) {
        return null;
      }
      if (field.itemPattern !== undefined) {
        // flow-api refuses an entry of another form (e.g. "Freigeben" for an outcome): said here, at the field.
        const form = patternOf(field.itemPattern);
        const items = inWords(field) ? listItems(raw).map(outcomeName) : listItems(raw);
        const wrong = form === null ? undefined : items.find((v) => !form.test(v));
        if (wrong !== undefined) {
          return text(lang, field.itemPattern === IDENTIFIER ? "editor.listItemIdentifier" : "editor.listItemInvalid", { value: wrong });
        }
      }
      if (field.items !== "number") {
        return null;
      }
      return listItems(raw).every((v) => NUMBER.test(v) || WHOLE.test(v)) ? null : text(lang, "editor.numberInvalid");
    default:
      return null;
  }
}

/** The form of a short name of the definition (outcomes): small letters, digits, "-" and "_". */
const IDENTIFIER = "^[a-z][a-z0-9_-]{0,62}$";

function patternOf(source: string): RegExp | null {
  try {
    return new RegExp(source, "u");
  } catch {
    return null;
  }
}

function listItems(raw: string): string[] {
  return raw
    .split(",")
    .map((v) => v.trim())
    .filter((v) => v !== "");
}

/** A value written as JSON; undefined when it is not JSON. */
function parseJson(raw: string): unknown {
  try {
    return JSON.parse(raw) as unknown;
  } catch {
    return undefined;
  }
}

function valueOf(field: Field, draft: Draft, stored: unknown): Value {
  const raw = draft[field.name];
  if (typeof raw === "boolean") {
    return raw;
  }
  const typed = raw ?? "";
  if (typeof stored === "number" && typed === String(stored)) {
    return stored; // an untouched number keeps its type, also in a text field
  }
  switch (field.kind) {
    case "number":
    case "integer":
      return typed.trim() === "" ? "" : WHOLE.test(typed) ? typed : Number(typed);
    case "choice":
      return field.numeric === true && typed !== "" ? Number(typed) : typed;
    case "list":
      if (WHOLE.test(typed.trim())) {
        return typed.trim();
      }
      // A list of numbers (or of any values) keeps its numbers as numbers.
      if (inWords(field)) {
        return [...new Set(listItems(typed).map(outcomeName))];
      }
      return field.items === "number" || field.items === "any" ? listItems(typed).map((v) => (NUMBER.test(v) ? Number(v) : v)) : listItems(typed);
    case "principals":
      return typed.trim() === "" ? "" : { [String(draft[`${field.name}:kind`] ?? "persons")]: [typed.trim()] };
    case "pairs":
      return parsePairs(typed, field.looseNames === true) ?? {};
    case "value":
      if (typed.trim() === "" || WHOLE.test(typed.trim()) || !structured(typed)) {
        return typed;
      }
      return (parseJson(typed) ?? typed) as Value;
    case "duration":
      return typed.trim() === "" ? "" : `${typed.trim()}${String(draft[`${field.name}:unit`] ?? "h")}`;
    case "studio_app":
      return typed === "" ? "" : { app_ref: typed };
    case "json":
      return typed.trim() === "" ? "" : WHOLE.test(typed.trim()) ? typed.trim() : ((parseJson(typed) ?? "") as Value);
    default:
      return typed;
  }
}

function weekdayName(day: number, lang: Language): string {
  // 23 November 2026 is a Monday.
  return new Intl.DateTimeFormat(lang, { weekday: "long", timeZone: "UTC" }).format(Date.UTC(2026, 10, 22 + day));
}

function ScheduleFields(props: {
  readonly lang: Language;
  readonly id: string;
  readonly answers: ScheduleAnswers | null;
  readonly kept: string;
  readonly error: string | null;
  readonly onChange: (answers: ScheduleAnswers) => void;
}): ReactElement {
  const { lang, id, answers } = props;
  const current: ScheduleAnswers = answers ?? { repeat: "weekdays", time: "08:00", timezone: defaultZone() };
  const set = (change: Partial<ScheduleAnswers>) => props.onChange({ ...current, ...change });
  return (
    <fieldset className={classes.field}>
      <legend>{text(lang, "editor.schedule")}</legend>
      {answers === null && props.kept !== "" && <p>{text(lang, "editor.scheduleKept", { rule: props.kept })}</p>}
      <div className={classes.field}>
        <label htmlFor={`${id}-repeat`}>{text(lang, "editor.schedule.repeat")}</label>
        <select
          id={`${id}-repeat`}
          value={answers === null ? "" : answers.repeat}
          onChange={(e) => {
            const repeat = e.target.value as Repeat;
            set({ repeat, ...(repeat === "weekly" ? { weekday: current.weekday ?? 1 } : {}), ...(repeat === "monthly" ? { day: current.day ?? 1 } : {}) });
          }}
        >
          {answers === null && <option value="">{text(lang, "editor.choose")}</option>}
          {REPEATS.map((r) => (
            <option key={r} value={r}>
              {text(lang, `editor.schedule.${r}`)}
            </option>
          ))}
        </select>
      </div>
      {answers?.repeat === "weekly" && (
        <div className={classes.field}>
          <label htmlFor={`${id}-weekday`}>{text(lang, "editor.schedule.weekday")}</label>
          <select id={`${id}-weekday`} value={String(answers.weekday ?? 1)} onChange={(e) => set({ weekday: Number(e.target.value) })}>
            {[1, 2, 3, 4, 5, 6, 7].map((d) => (
              <option key={d} value={String(d)}>
                {weekdayName(d, lang)}
              </option>
            ))}
          </select>
        </div>
      )}
      {answers?.repeat === "monthly" && (
        <div className={classes.field}>
          <label htmlFor={`${id}-day`}>{text(lang, "editor.schedule.day")}</label>
          <select id={`${id}-day`} value={String(answers.day ?? 1)} onChange={(e) => set({ day: Number(e.target.value) })}>
            {Array.from({ length: MONTH_DAY_MAX }, (_, i) => i + 1).map((d) => (
              <option key={d} value={String(d)}>
                {`${d}.`}
              </option>
            ))}
          </select>
        </div>
      )}
      {answers !== null && (
        <>
          <div className={classes.field}>
            <label htmlFor={`${id}-time`}>{text(lang, "editor.schedule.time")}</label>
            <input id={`${id}-time`} type="time" value={answers.time} onChange={(e) => set({ time: e.target.value })} />
          </div>
          <div className={classes.field}>
            <label htmlFor={`${id}-zone`}>{text(lang, "editor.schedule.timezone")}</label>
            <input
              id={`${id}-zone`}
              type="text"
              maxLength={64}
              value={answers.timezone}
              aria-describedby={`${id}-zone-help${props.error === null ? "" : ` ${id}-schedule-error`}`}
              aria-invalid={props.error === null ? undefined : "true"}
              list={`${id}-zones`}
              onChange={(e) => set({ timezone: e.target.value.trim() })}
            />
            <datalist id={`${id}-zones`}>
              {ZONES.map((zone) => (
                <option key={zone} value={zone} />
              ))}
            </datalist>
            <p id={`${id}-zone-help`}>
              {text(lang, "editor.schedule.timezoneHelp")}
              {UTC.has(answers.timezone) ? ` ${text(lang, "editor.schedule.utcHint")}` : ""}
            </p>
          </div>
        </>
      )}
      {props.error !== null && (
        <p id={`${id}-schedule-error`} className={classes.fieldError}>
          {props.error}
        </p>
      )}
    </fieldset>
  );
}

function Picker(props: {
  readonly lang: Language;
  readonly field: string;
  readonly sources: readonly Source[];
  /** The field takes a file. */
  readonly file?: boolean;
  readonly onPick: (source: Source) => void;
  readonly onClose: () => void;
}): ReactElement {
  const { lang } = props;
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => box.current?.querySelector<HTMLButtonElement>("button")?.focus(), []);
  // A field for a file lists the files first; the other values stay choosable.
  const sources = props.file === true ? [...props.sources.filter((s) => s.file === true), ...props.sources.filter((s) => s.file !== true)] : props.sources;
  // One heading per origin (the trigger, a step, a loop), in the order they come about.
  const groups: { name: string; items: Source[] }[] = [];
  for (const s of sources) {
    const name = s.group ?? "";
    const found = groups.find((g) => g.name === name);
    if (found === undefined) {
      groups.push({ name, items: [s] });
    } else {
      found.items.push(s);
    }
  }
  return (
    <div ref={box} role="group" aria-label={text(lang, "editor.picker.title", { field: props.field })} className="flow-editor-picker">
      {sources.length === 0 ? (
        <p>{text(lang, "editor.picker.none")}</p>
      ) : (
        groups.map((g) => (
          <div key={g.name} className="flow-editor-picker-group">
            {g.name !== "" && <p className="flow-editor-picker-head">{g.name}</p>}
            <ul aria-label={g.name === "" ? undefined : g.name}>
              {g.items.map((s) => (
                <li key={s.reference}>
                  <button type="button" className={classes.btn} onClick={() => props.onPick(s)}>
                    {text(lang, "editor.picker.item", { label: s.label, sample: s.sample })}
                    {s.optional === true && <span className="flow-editor-picker-optional"> · {text(lang, "editor.picker.mayBeMissing")}</span>}
                  </button>
                </li>
              ))}
            </ul>
          </div>
        ))
      )}
      <button type="button" className={classes.btn} onClick={props.onClose}>
        {text(lang, "editor.close")}
      </button>
    </div>
  );
}

/** What the editor asks of an open focus view: whether it holds changes, and to apply them. */
export interface FormHandle {
  readonly dirty: () => boolean;
  /** Applies the changes like "Übernehmen"; false when the form refused them (its problems show). */
  readonly apply: () => boolean;
}

/** A step next to this one in the focus view, for the line of origin and "‹ ›". */
export interface Neighbour {
  readonly id: string;
  readonly label: string;
}

export function StepForm(props: StepFormProps): ReactElement {
  const { lang } = props;
  const sources = props.sources ?? [];
  const fields = props.schedule ? props.fields.filter((f) => !SCHEDULE_FIELDS.has(f.name)) : props.fields;
  const id = useId();
  const [title, setTitle] = useState(props.title);
  const [values, setValues] = useState(() => initial(fields, props.values, lang));
  const [checked, setChecked] = useState(false);
  const [branch, setBranch] = useState<BranchDraft | undefined>(props.branch);
  const [expert, setExpert] = useState<ExpertDraft | undefined>(props.expert);
  const [start, setStart] = useState<When | undefined>(() => (props.start === undefined ? undefined : whenDraft(props.start.when)));
  const startWrong = start === undefined ? null : whenProblem(start);
  const [picking, setPicking] = useState<string | null>(null);
  const [testData, setTestData] = useState(() =>
    props.testData === undefined || props.testData.value === undefined ? "" : JSON.stringify(props.testData.value, null, 2),
  );
  const testDataWrong = props.testData !== undefined && testData.trim() !== "" && parseJson(testData) === undefined;
  const [schedule, setSchedule] = useState<ScheduleAnswers | null>(() =>
    props.schedule ? (fromConfig(props.values) ?? (props.values.cron === undefined ? { repeat: "weekdays", time: "08:00", timezone: defaultZone() } : null)) : null,
  );
  // The one connection the person may use is chosen at once (a new step names none yet).
  const [connection, setConnection] = useState(() => props.connection?.value || (props.connection?.options.length === 1 ? (props.connection.options[0] ?? "") : ""));
  const [startFields, setStartFields] = useState<{ readonly schema: Readonly<Record<string, unknown>> | undefined; readonly valid: boolean } | null>(null);
  // The apps of the block "Studio-App", asked once when the form has the field.
  const [apps, setApps] = useState<StudioApps | null>(null);
  const asksApps = fields.some((f) => f.kind === "studio_app");
  const askApps = props.studioApps;
  useEffect(() => {
    if (!asksApps) {
      return;
    }
    let open = true;
    void (askApps ?? (() => loadStudioApps(fetch, lang)))().then((found) => {
      if (open) {
        setApps(found);
      }
    });
    return () => {
      open = false;
    };
  }, [asksApps, askApps, lang]);
  // Fields whose stored value the form cannot show (an expression in a box or a
  // number field, a list or object) are shown read-only and left as they are.
  const kept = (field: Field): boolean => !shown(field, props.values[field.name]);
  const box = useRef<HTMLDivElement>(null);
  // Optional fields the block fills itself when they stay empty, and those it
  // names as rarely set, wait behind "n weitere Angaben"; a field with a
  // value never does.
  const isPreset = (f: Field): boolean => !f.required && f.level !== "main" && (f.preset === true || f.rare === true) && isEmpty(props.values[f.name]);
  const presetNames = new Set(fields.filter(isPreset).map((f) => f.name));
  const [presetsOpen, setPresetsOpen] = useState(() => props.focus !== null && presetNames.has(props.focus));
  useEffect(() => {
    // A finding in the step's name, its condition or a branch's cases has no
    // field of the block; a case is named "case-<n>" and its condition gets the focus.
    const kase = /^case-(\d+)$/.exec(props.focus ?? "");
    const names =
      props.focus === null || props.focus === "title"
        ? [`${id}-title`]
        : props.focus === "when"
          ? // The field the condition lacks: its value in the form, else its text, else its mode.
            [`${id}-x-when-subject`, `${id}-x-when-raw`, `${id}-start-subject`, `${id}-start-raw`, `${id}-x-when-mode`, `${id}-start-mode`, `${id}-x-when-open`, `${id}-start-open`]
          : props.focus === "cases"
            ? [`${id}-cases-error`]
            : props.focus === "connection"
              ? [`${id}-connection`, `${id}-title`]
            : kase !== null
              ? [`${id}-case-${kase[1]}-subject`, `${id}-case-${kase[1]}-raw`]
              : [`${id}-f-${props.focus}`, `${id}-x-${props.focus}`];
    // "" opens the form again after a change on the canvas; the focus stays there.
    if (props.focus === "") {
      return undefined;
    }
    // A field that waits behind "n weitere Angaben" or in a closed section
    // shows first; the section opens on the same request.
    if (props.focus !== null && presetNames.has(props.focus)) {
      flushSync(() => setPresetsOpen(true));
    }
    const go = (): boolean => {
      for (const name of names) {
        const target = box.current?.querySelector<HTMLElement>(`[id="${CSS.escape(name)}"]`);
        if (target && target.closest("[hidden]") === null) {
          target.focus();
          return true;
        }
      }
      return false;
    };
    if (!go()) {
      const frame = requestAnimationFrame(() => {
        go();
      });
      return () => cancelAnimationFrame(frame);
    }
    return undefined;
    // presetNames is read at the request, not followed.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [id, props.focus, props.focusSeq]);

  const local = (field: Field): string | null => (kept(field) ? null : localError(field, values, lang));
  const scheduleError = (): string | null => {
    if (!props.schedule || schedule === null) {
      return null;
    }
    const found = problemOf(schedule);
    return found === null ? null : text(lang, `editor.schedule.invalid.${found}`);
  };
  const errorOf = (field: Field): string | null => {
    const own = checked ? local(field) : null;
    if (own !== null) {
      return own;
    }
    const found = props.problems.find((p) => p.field === field.name);
    // A finding's own sentence, when it says more than its code (a read of a field gone).
    return found === null || found === undefined ? null : (found.what ?? validationMessage(lang, found.code, found.values).what);
  };

  // A finding outside the block's own fields: the name, the condition, the cases of a branch.
  const remote = (name: "title" | "when" | "cases"): string | null => {
    const found = props.problems.find((p) => p.field === name);
    return found === undefined ? null : (found.what ?? validationMessage(lang, found.code, found.values).what);
  };

  // Locked (standalone) an app stored before, for example by an import, can
  // only be removed: the release check refuses it there (FLOW-REL-STUDIO-NOT-CONFIGURED).
  const removable = (field: Field) => apps?.state === "locked" && studioApp(props.values[field.name]) !== null;

  // Every change the form holds; "Änderungen übernehmen?" asks when it differs from the start.
  const snapshot = JSON.stringify([title, values, branch, expert, start, testData, schedule, connection, startFields?.schema]);
  const opened = useRef(snapshot);

  const run = (): boolean => {
    setChecked(true);
    const cases = branch === undefined ? undefined : branchValue(branch);
    const expertWrong = expert !== undefined && Object.keys(expertProblems(expert)).length > 0;
    if (
      fields.some((f) => local(f) !== null) ||
      scheduleError() !== null ||
      cases === null ||
      expertWrong ||
      testDataWrong ||
      startWrong !== null ||
      startFields?.valid === false
    ) {
      // A problem in a closed part opens it, so its message is seen.
      if (fields.some((f) => presetNames.has(f.name) && local(f) !== null)) {
        setPresetsOpen(true);
      }
      return false;
    }
    const out: Record<string, Value> = {};
    for (const field of fields) {
      const stored = props.values[field.name];
      if (kept(field) || (values[field.name] === false && stored === undefined)) {
        continue; // left as stored; an unticked box the step never had stays unset
      }
      if (field.kind === "studio_app" && apps?.state !== "ready" && !(removable(field) && values[field.name] === "")) {
        continue; // locked or Studio not reachable: the app stays as stored unless removed
      }
      out[field.name] = valueOf(field, values, stored);
    }
    if (props.schedule && schedule !== null) {
      Object.assign(out, toConfig(schedule));
    }
    const keptData = props.testData === undefined ? undefined : { value: testData.trim() === "" ? undefined : parseJson(testData) };
    if (cases === undefined && expert === undefined && keptData === undefined && start === undefined && startFields === null) {
      props.onApply(title.trim(), out, connection);
    } else {
      props.onApply(title.trim(), out, connection, {
        ...(cases === undefined ? {} : { branch: cases }),
        ...(expert === undefined ? {} : { expert: expertValue(expert) }),
        ...(start === undefined ? {} : { start: { when: whenValue(start) } }),
        ...(keptData === undefined ? {} : { testData: keptData }),
        ...(startFields === null ? {} : { startFields: { schema: startFields.schema } }),
      });
    }
    return true;
  };
  const apply = (event: FormEvent) => {
    event.preventDefault();
    run();
  };
  const handle = props.handle;
  useEffect(() => {
    if (handle === undefined) {
      return undefined;
    }
    handle.current = { dirty: () => snapshot !== opened.current, apply: run };
    return () => {
      handle.current = null;
    };
  });

  const pick = (field: Field, source: Source) => {
    const current = values[field.name];
    const before = typeof current === "string" ? current : "";
    const next =
      field.kind === "pairs"
        ? pairsWithPick(before, source.reference)
        : field.kind !== "text" || before.trim() === ""
          ? source.reference
          : `${before.trimEnd()} ${source.reference}`;
    setValues((old) => ({ ...old, [field.name]: next }));
    setPicking(null);
    box.current?.querySelector<HTMLElement>(`[id="${CSS.escape(`${id}-f-${field.name}`)}"]`)?.focus();
  };

  const render = (field: Field): ReactNode => {
    const fieldId = `${id}-f-${field.name}`;
    const error = errorOf(field);
    const value = values[field.name];
    const typed = typeof value === "string" ? value : "";
    const numeric = field.kind === "number" || field.kind === "integer";
    // Fields a fixed value can be typed into, or a value picked as a whole.
    const typedOrPicked = numeric || field.kind === "list" || field.kind === "json" || field.kind === "value";
    // Each row of a pairs field takes a fixed value or a picked one.
    const withPicker = !kept(field) && (field.kind === "text" || field.kind === "reference" || field.kind === "pairs" || typedOrPicked);
    const picked = typedOrPicked && WHOLE.test(typed.trim());
    const shownPreview = withPicker && takesValues(typed);
    const readsValues = withPicker && segments(typed, sources).some((s) => "reference" in s);
    const oneOf = field.group !== undefined && field.group.preferred === field.name && field.group.members.length > 1;
    const remark = value === true ? props.remarks?.[field.name] : undefined;
    const hint = field.kind === "value" ? "editor.valueHelp" : field.kind === "list" && !picked ? "editor.listHelp" : null;
    const described = [
      kept(field) ? `${fieldId}-kept` : null,
      field.kind === "studio_app" && !kept(field) ? `${fieldId}-lock` : null,
      field.help === "" ? null : `${fieldId}-help`,
      hint === null ? null : `${fieldId}-hint`,
      remark === undefined ? null : `${fieldId}-remark`,
      oneOf ? `${fieldId}-oneof` : null,
      readsValues ? `${fieldId}-origin` : null,
      shownPreview ? `${fieldId}-preview` : null,
      error === null ? null : `${fieldId}-error`,
    ]
      .filter((x) => x !== null)
      .join(" ");
    const common = {
      id: fieldId,
      "aria-invalid": error === null ? undefined : ("true" as const),
      "aria-describedby": described === "" ? undefined : described,
      required: field.required,
      "aria-required": field.required ? ("true" as const) : undefined,
    };
    const set = (name: string, next: string | boolean) => setValues((old) => ({ ...old, [name]: next }));
    const source = sources.find((s) => s.reference === typed.trim().replace(/\s+/g, ""));
    let control: ReactNode;
    if (kept(field)) {
      control = <input {...common} type="text" readOnly value={display(props.values[field.name])} />;
    } else if (field.kind === "boolean") {
      control = <input {...common} type="checkbox" checked={value === true} onChange={(e) => set(field.name, e.target.checked)} />;
    } else if (field.kind === "choice") {
      control = (
        <select {...common} value={typed} onChange={(e) => set(field.name, e.target.value)}>
          <option value="">{text(lang, "editor.choose")}</option>
          {field.options?.map((o) => (
            <option key={o.value} value={o.value}>
              {o.label}
            </option>
          ))}
        </select>
      );
    } else if (field.kind === "reference" || picked) {
      control = <input {...common} type="text" readOnly value={typed === "" ? "" : (source?.label ?? typed)} placeholder={text(lang, "editor.picker.empty")} />;
    } else if (field.kind === "json" && field.name === "escalation" && stagesOf(typed) !== null) {
      // Stages instead of JSON (round 2, no. 7); a value of another form keeps the JSON field.
      control = (
        <EscalationFields
          id={fieldId}
          lang={lang}
          label={field.label}
          stages={stagesOf(typed) ?? []}
          onChange={(next) => set(field.name, stagesText(next))}
          describedBy={common["aria-describedby"]}
        />
      );
    } else if (field.kind === "json") {
      control = (
        <textarea {...common} className="flow-editor-json" rows={6} maxLength={20000} spellCheck={false} value={typed} onChange={(e) => set(field.name, e.target.value)} />
      );
    } else if (field.kind === "value") {
      control = <textarea {...common} rows={3} maxLength={20000} spellCheck={false} value={typed} onChange={(e) => set(field.name, e.target.value)} />;
    } else if (field.kind === "pairs") {
      control = <textarea {...common} rows={4} maxLength={4000} value={typed} onChange={(e) => set(field.name, e.target.value)} />;
    } else if (field.kind === "principals") {
      control = (
        <>
          <select
            id={`${fieldId}-kind`}
            aria-label={text(lang, "editor.principalKind", { field: field.label })}
            value={String(values[`${field.name}:kind`] ?? "persons")}
            onChange={(e) => set(`${field.name}:kind`, e.target.value)}
          >
            <option value="persons">{text(lang, "editor.principal.person")}</option>
            <option value="groups">{text(lang, "editor.principal.group")}</option>
            <option value="roles">{text(lang, "editor.principal.role")}</option>
          </select>
          {values[`${field.name}:kind`] === "roles" ? (
            // A role is one of the installation's roles, never free text (FLO-30).
            <select {...common} value={typed} onChange={(e) => set(field.name, e.target.value)}>
              <option value="">{text(lang, "editor.choose")}</option>
              {FLOW_ROLES.map((r) => (
                <option key={r} value={r}>
                  {text(lang, `editor.role.${r}`)}
                </option>
              ))}
              {typed !== "" && !isFlowRole(typed) && (
                // A role stored before stays visible; flow-api names it unknown.
                <option value={typed}>{typed}</option>
              )}
            </select>
          ) : (
            // A person or group by name; the draft keeps the id (round 2, no. 4).
            <PrincipalInput
              id={common.id}
              lang={lang}
              kind={values[`${field.name}:kind`] === "groups" ? "groups" : "persons"}
              value={typed}
              onChange={(v) => set(field.name, v)}
              inputProps={{ "aria-invalid": common["aria-invalid"], "aria-describedby": common["aria-describedby"], required: common.required, "aria-required": common["aria-required"] }}
            />
          )}
        </>
      );
    } else if (field.kind === "studio_app") {
      const offered = apps?.state === "ready" ? apps.apps : [];
      // An app already chosen stays visible, also when Studio no longer offers it.
      // Locked, the app stored before stays a choice after "Keine Studio-App" was picked.
      const shownRef = typed !== "" ? typed : removable(field) ? (studioApp(props.values[field.name]) ?? "") : "";
      const shownApps = shownRef === "" || offered.some((a) => a.app_ref === shownRef) ? offered : [...offered, { app_ref: shownRef, name: shownRef, description: "" }];
      const state = apps === null ? text(lang, "editor.studioApp.loading") : apps.state === "locked" ? text(lang, "editor.studioApp.locked", { reason: apps.reason }) : apps.state === "unavailable" ? apps.reason : text(lang, "editor.studioApp.ready", { count: String(offered.length) });
      control = (
        <>
          <select {...common} disabled={apps?.state !== "ready" && !removable(field)} value={typed} onChange={(e) => set(field.name, e.target.value)}>
            <option value="">{text(lang, "editor.studioApp.none")}</option>
            {shownApps.map((a) => (
              <option key={a.app_ref} value={a.app_ref}>
                {a.name}
              </option>
            ))}
          </select>
          <p id={`${fieldId}-lock`} role="status">
            {state}
          </p>
        </>
      );
    } else if (field.kind === "duration") {
      control = (
        <>
          <input {...common} type="text" inputMode="numeric" maxLength={6} value={typed} onChange={(e) => set(field.name, e.target.value)} />
          <select
            id={`${fieldId}-unit`}
            aria-label={text(lang, "editor.durationUnit", { field: field.label })}
            value={String(values[`${field.name}:unit`] ?? "h")}
            onChange={(e) => set(`${field.name}:unit`, e.target.value)}
          >
            {UNITS.map((u) => (
              <option key={u} value={u}>
                {text(lang, `editor.unit.${u}`)}
              </option>
            ))}
          </select>
        </>
      );
    } else if (field.kind === "text" && (field.maxLength ?? 0) >= LONG_TEXT) {
      // A text meant to be long (the instruction of a model, a message) gets
      // lines of its own; Enter starts a new one.
      control = (
        <Highlighted value={typed} sources={sources}>
          <textarea {...common} className="flow-editor-long" rows={6} maxLength={field.maxLength} value={typed} onChange={(e) => set(field.name, e.target.value)} />
        </Highlighted>
      );
    } else {
      const offered =
        field.kind !== "text"
          ? undefined
          : (props.suggestions?.[field.name] ?? (field.suggestions === undefined ? undefined : field.suggestions.map((value) => ({ value, label: value }))));
      const plain = (
        <>
          <input
            {...common}
            type="text"
            inputMode={field.kind === "integer" ? "numeric" : field.kind === "number" ? "decimal" : undefined}
            maxLength={field.maxLength ?? 2000}
            value={typed}
            list={offered === undefined ? undefined : `${fieldId}-offered`}
            autoComplete={offered === undefined ? undefined : "off"}
            onChange={(e) => set(field.name, e.target.value)}
          />
          {offered !== undefined && (
            <datalist id={`${fieldId}-offered`}>
              {offered.map((o) => (
                <option key={o.value} value={o.value}>
                  {o.label}
                </option>
              ))}
            </datalist>
          )}
        </>
      );
      control = field.kind === "text" ? (
        <Highlighted value={typed} sources={sources}>
          {plain}
        </Highlighted>
      ) : (
        plain
      );
    }
    return (
      <div key={field.name} className={classes.field}>
        {field.help === "" ? (
          <label htmlFor={fieldId}>{field.label}</label>
        ) : (
          <HelpLabel lang={lang} htmlFor={fieldId} label={field.label} help={<p>{field.help}</p>} />
        )}
        {(field.required || oneOf) && <span className="flow-editor-required">{text(lang, "editor.required")}</span>}
        {control}
        {withPicker && (
          <button
            type="button"
            className={`${classes.btn} flow-editor-pick`}
            data-pk-variant="ghost"
            aria-expanded={picking === field.name}
            onClick={() => setPicking(picking === field.name ? null : field.name)}
          >
            {field.kind === "reference" && field.accepts === "file" && typed === ""
              ? text(lang, "editor.picker.file")
              : text(lang, field.kind === "text" || field.kind === "pairs" ? "editor.picker.insert" : "editor.picker.choose", { field: field.label })}
          </button>
        )}
        {picked && (
          <button type="button" className={classes.btn} onClick={() => set(field.name, "")}>
            {text(lang, numeric ? "editor.picker.own" : "editor.picker.typed", { field: field.label })}
          </button>
        )}
        {picking === field.name && (
          <Picker lang={lang} field={field.label} sources={sources} file={field.accepts === "file"} onPick={(s) => pick(field, s)} onClose={() => setPicking(null)} />
        )}
        {kept(field) && <p id={`${fieldId}-kept`}>{text(lang, "editor.keptValue")}</p>}
        {hint !== null && <p id={`${fieldId}-hint`}>{text(lang, hint)}</p>}
        {remark !== undefined && (
          <div id={`${fieldId}-remark`}>
            <Alert tone="warning">
              <Message>{remark}</Message>
            </Alert>
          </div>
        )}
        {oneOf && (
          <p id={`${fieldId}-oneof`}>
            {text(lang, "editor.oneOf", { fields: (field.group?.members ?? []).map((m) => fields.find((f) => f.name === m)?.label ?? m).join(" · ") })}
          </p>
        )}
        {readsValues && <UsedValues id={`${fieldId}-origin`} lang={lang} value={typed} sources={sources} />}
        {shownPreview &&
          (props.evaluate === undefined ? (
            <p id={`${fieldId}-preview`} className="flow-editor-preview">
              {text(lang, "editor.preview", { value: preview(typed, sources) })}
            </p>
          ) : (
            <LivePreview id={`${fieldId}-preview`} lang={lang} template={typed} evaluate={props.evaluate} fallback={preview(typed, sources)} />
          ))}
        {error !== null && (
          <p id={`${fieldId}-error`} className={classes.fieldError}>
            {error}
          </p>
        )}
      </div>
    );
  };

  // Required fields, fields the block marks main and fields with a value
  // stand first; the other optional fields follow; those the block fills
  // itself wait behind "n weitere Angaben, wie vorgegeben" (ADR 0213).
  const first = (f: Field): boolean => f.required || f.level === "main" || !isEmpty(props.values[f.name]);
  const visible = fields.filter((f) => !presetNames.has(f.name));
  const main = [...visible.filter(first), ...visible.filter((f) => !first(f))];
  const presets = fields.filter((f) => presetNames.has(f.name));
  const changedPresets = presets.filter((f) => {
    const now = values[f.name];
    return now !== undefined && now !== "" && now !== false;
  }).length;
  const label = text(lang, "editor.settingsTitle", { step: props.step });
  const head = props.head;
  const trigger = props.start !== undefined;
  // Without a rule (a form outside the editor) everything is offered, as before.
  const failureRule: FailureRule = props.failure ?? { section: expert !== undefined, onError: true, timeout: true, retry: true, key: true, safe: false };
  const conditionRule = props.condition ?? { show: "collapsed" as const };
  const describedStored = props.expert !== undefined && props.expert.description.trim() !== "";
  const inputLabel = (name: string): string => fields.find((f) => f.name === name)?.label ?? name;
  const outputLabel = (name: string): string => props.outputs?.find((o) => o.reference.endsWith(`.${name}}`))?.label ?? props.outputTitles?.[name] ?? name;
  const neighbours = head?.neighbours;
  return (
    // The settings as one form for assistive technology; the <form> element
    // holds the inputs only, so a form of the step's own (the preview of a
    // form) can stand beside it without nesting forms.
    <div ref={box} className="flow-focus" role="form" aria-labelledby={`${id}-heading`} data-group={head?.group}>
      <header className="flow-focus-head">
        {head !== undefined && (
          <span className="flow-editor-step-symbol" aria-hidden="true">
            <Icon name={head.symbol} />
          </span>
        )}
        <div className="flow-focus-names">
          <h2 id={`${id}-heading`} className={classes.srOnly}>
            {label}
          </h2>
          {head !== undefined && <p className="flow-focus-kind">{text(lang, trigger ? "inspector.kindTrigger" : "inspector.kindStep", { name: head.block })}</p>}
          <input
            id={`${id}-title`}
            form={`${id}-form`}
            className="flow-focus-name"
            type="text"
            maxLength={TITLE_MAX}
            value={title}
            aria-label={text(lang, "editor.stepTitle")}
            placeholder={head?.block}
            aria-invalid={remote("title") === null ? undefined : true}
            aria-describedby={[remote("title") === null ? "" : `${id}-title-error`, props.titleHint === undefined ? "" : `${id}-title-hint`].filter((x) => x !== "").join(" ") || undefined}
            onChange={(e) => setTitle(e.target.value)}
          />
          {props.titleHint !== undefined && (
            <p id={`${id}-title-hint`} className="flow-focus-about">
              {props.titleHint}
            </p>
          )}
          {remote("title") !== null && (
            <p id={`${id}-title-error`} className={classes.fieldError}>
              {remote("title")}
            </p>
          )}
          {head?.description !== undefined && head.description !== "" && <p className="flow-focus-about">{head.description}</p>}
          {neighbours !== undefined && (neighbours.before !== null || neighbours.after !== null) && (
            <p className="flow-focus-origin">
              {neighbours.before !== null && (
                <span>
                  {text(lang, "inspector.before")}{" "}
                  <button type="button" className="flow-focus-link" onClick={() => props.onGo?.(neighbours.before?.id ?? "")}>
                    {neighbours.before.label}
                  </button>
                </span>
              )}
              {neighbours.after !== null && (
                <span>
                  {text(lang, "inspector.after")}{" "}
                  <button type="button" className="flow-focus-link" onClick={() => props.onGo?.(neighbours.after?.id ?? "")}>
                    {neighbours.after.label}
                  </button>
                </span>
              )}
            </p>
          )}
        </div>
        {props.onNote !== undefined && (
          <button type="button" className={`${classes.btn} flow-focus-note`} data-pk-variant="ghost" onClick={props.onNote}>
            {text(lang, "inspector.note")}
          </button>
        )}
      </header>
      <div className="flow-focus-body">
        <form id={`${id}-form`} className="flow-focus-main" onSubmit={apply} noValidate>
          <section className="flow-focus-section" aria-labelledby={`${id}-inputs`}>
            <h3 id={`${id}-inputs`}>{text(lang, "inspector.inputs")}</h3>
            {describedStored && expert !== undefined && (
              <div className={classes.field}>
                <label htmlFor={`${id}-x-description`}>{text(lang, "expert.description")}</label>
                <textarea
                  id={`${id}-x-description`}
                  rows={2}
                  maxLength={2000}
                  aria-describedby={`${id}-x-description-help`}
                  value={expert.description}
                  onChange={(e) => setExpert({ ...expert, description: e.target.value })}
                />
                <p id={`${id}-x-description-help`}>{text(lang, "inspector.descriptionHelp")}</p>
              </div>
            )}
            {props.connection !== undefined && props.connection !== null && props.connection.options.length === 0 && props.connection.value === "" && (
              <div className={classes.field}>
                {props.connection.manage === true ? (
                  <p className="flow-focus-hint">
                    {text(lang, "editor.noMatchingConnectionAdmin")} <a href="/admin/connections">{text(lang, "templates.toConnections")}</a>
                  </p>
                ) : (
                  <p className="flow-focus-hint">{text(lang, "editor.noMatchingConnection")}</p>
                )}
              </div>
            )}
            {props.connection !== undefined && props.connection !== null && (props.connection.options.length > 0 || props.connection.value !== "") && (
              <div className={classes.field}>
                <label htmlFor={`${id}-connection`}>{text(lang, "editor.connection")}</label>
                <select id={`${id}-connection`} aria-describedby={`${id}-connection-help`} value={connection} onChange={(e) => setConnection(e.target.value)}>
                  <option value="">{text(lang, "editor.noConnection")}</option>
                  {[...new Set([...props.connection.options, ...(props.connection.value === "" ? [] : [props.connection.value])])].map((name) => (
                    <option key={name} value={name}>
                      {name}
                    </option>
                  ))}
                </select>
                <p id={`${id}-connection-help`}>{text(lang, "editor.connectionHelp")}</p>
              </div>
            )}
            {props.schedule && (
              <ScheduleFields
                lang={lang}
                id={id}
                answers={schedule}
                kept={typeof props.values.cron === "string" ? props.values.cron : ""}
                error={checked ? scheduleError() : null}
                onChange={setSchedule}
              />
            )}
            {props.startFields !== undefined && (
              <StartFields
                lang={lang}
                id={`${id}-start-fields`}
                schema={props.startFields.schema}
                checked={checked}
                onChange={(next) => setStartFields(next)}
              />
            )}
            {branch !== undefined && remote("cases") !== null && (
              <p id={`${id}-cases-error`} className={classes.fieldError} tabIndex={-1}>
                {remote("cases")}
              </p>
            )}
            {branch !== undefined && <BranchFields lang={lang} id={id} draft={branch} sources={sources} checked={checked} onChange={setBranch} />}
            {fields.length === 0 && !props.schedule && branch === undefined && props.startFields === undefined && start === undefined && !describedStored && (
              <p>{text(lang, "editor.noSettings")}</p>
            )}
            {main.map(render)}
            {presets.length > 0 && (
              <div className="flow-focus-presets">
                <button
                  type="button"
                  className="flow-focus-toggle"
                  aria-expanded={presetsOpen}
                  aria-controls={`${id}-presets`}
                  onClick={() => setPresetsOpen(!presetsOpen)}
                >
                  {changedPresets > 0
                    ? text(lang, presets.length === 1 ? "inspector.presetOneChanged" : "inspector.presetsChanged", { n: String(presets.length), m: String(changedPresets) })
                    : presets.some((f) => f.preset !== true)
                      ? text(lang, presets.length === 1 ? "inspector.moreOne" : "inspector.more", { n: String(presets.length) })
                      : text(lang, presets.length === 1 ? "inspector.presetOne" : "inspector.presets", { n: String(presets.length) })}
                </button>
                <div id={`${id}-presets`} hidden={!presetsOpen}>
                  {presets.map(render)}
                </div>
              </div>
            )}
            {start !== undefined && (
              <ConditionRow
                lang={lang}
                id={`${id}-start`}
                rule={conditionRule}
                trigger
                when={start}
                sources={props.start?.sources ?? []}
                error={checked && startWrong !== null ? text(lang, startWrong) : remote("when")}
                subjectLabel={props.subjectLabel}
                onChange={setStart}
              />
            )}
            {expert !== undefined && (
              <ConditionRow
                lang={lang}
                id={`${id}-x-when`}
                rule={conditionRule}
                trigger={false}
                when={expert.when}
                sources={sources}
                error={(checked ? (whenProblem(expert.when) === null ? null : text(lang, whenProblem(expert.when) ?? "branch.incomplete")) : null) ?? remote("when")}
                caseName={props.caseName}
                subjectLabel={props.subjectLabel}
                onChange={(when) => setExpert({ ...expert, when })}
              />
            )}
          </section>
          {expert !== undefined && (
            <FailureSection
              lang={lang}
              id={id}
              draft={expert}
              rule={failureRule}
              checked={checked}
              guarded={props.guarded}
              open={props.focus !== null && ["timeout", "on_error", "retry", "idempotency_key"].includes(props.focus)}
              seq={props.focusSeq}
              onChange={setExpert}
            />
          )}
        </form>
        <div className="flow-focus-aside">
          {props.preview}
          {props.outputs !== undefined && <OutputsSection lang={lang} outputs={liveOutputs(props.outputs, props.outputsFrom, values)} steers={props.steers === true} example={props.example?.output} />}
          <ExampleSection
            lang={lang}
            id={id}
            example={props.example}
            inputLabel={inputLabel}
            outputLabel={outputLabel}
            inputOptions={(name) => fields.find((f) => f.name === name)?.options}
            sources={sources}
            testData={props.testData === undefined ? undefined : { value: testData, wrong: checked && testDataWrong, onChange: setTestData }}
          />
        </div>
      </div>
      <div className={`${classes.formActions} flow-focus-foot`}>
        <button type="submit" form={`${id}-form`} className={classes.btn} data-pk-variant="primary">
          {text(lang, "editor.apply")}
        </button>
        <button type="button" className={classes.btn} data-pk-variant="ghost" onClick={props.onCancel}>
          {text(lang, "editor.cancel")}
        </button>
        {props.nav !== undefined && (
          <span className="flow-focus-walk">
            <button type="button" className={classes.btn} data-pk-variant="ghost" disabled={props.nav.prev === null} title={props.nav.prev?.label} onClick={() => props.onGo?.(props.nav?.prev?.id ?? "")}>
              {text(lang, "inspector.previous")}
            </button>
            <button type="button" className={classes.btn} data-pk-variant="ghost" disabled={props.nav.next === null} title={props.nav.next?.label} onClick={() => props.onGo?.(props.nav?.next?.id ?? "")}>
              {text(lang, "inspector.next")}
            </button>
          </span>
        )}
      </div>
    </div>
  );
}

/** The value a text yields over the sample context, asked after a short pause. */
function LivePreview(props: {
  readonly id: string;
  readonly lang: Language;
  readonly template: string;
  readonly evaluate: (template: string) => Promise<Evaluated | null>;
  readonly fallback: string;
}): ReactElement {
  const { id, lang, template, evaluate, fallback } = props;
  const [answer, setAnswer] = useState<Evaluated | null | undefined>(undefined);
  // Asked again only when the text changes, not on every render of the form.
  const ask = useRef(evaluate);
  ask.current = evaluate;
  useEffect(() => {
    let live = true;
    const timer = setTimeout(() => {
      void ask.current(template).then((found) => {
        if (live) {
          setAnswer(found);
        }
      });
    }, PREVIEW_PAUSE_MS);
    return () => {
      live = false;
      clearTimeout(timer);
    };
  }, [template]);
  let line: string;
  if (answer === undefined || answer === null) {
    line = text(lang, "editor.preview", { value: fallback });
  } else if (answer.ok) {
    line = text(lang, "editor.previewLive", { value: shownValue(answer.value) });
  } else if (MISSING_KEY.test(answer.message)) {
    // A step without test data or a field the sample does not have: the example values instead, no evaluator jargon.
    line = text(lang, "editor.preview", { value: fallback });
  } else {
    line = text(lang, answer.line === null ? "editor.previewFails" : "editor.previewFailsAt", {
      message: answer.message,
      line: String(answer.line ?? ""),
      column: String(answer.column ?? ""),
    });
  }
  return (
    <p id={id} className="flow-editor-preview" aria-live="polite" data-preview={answer === undefined || answer === null ? "local" : answer.ok ? "ok" : "error"}>
      {line}
    </p>
  );
}

/** The evaluator's words for a name the sample context does not have (`NOT_FOUND: Key not found in map : "check"`). */
const MISSING_KEY = /Key not found in map\s*:\s*"?([^"\s]{1,80})"?/;

export function Problems(props: {
  readonly lang: Language;
  readonly problems: readonly Problem[];
  /** The last save was refused: no finding may say the change is kept. */
  readonly unsaved?: boolean;
  readonly onJump: (problem: Problem) => void;
}): ReactElement {
  const { lang, problems } = props;
  // The list folds to its count line, so it leaves the room to the canvas or the settings.
  const [folded, setFolded] = useState(false);
  // F8 and Shift+F8 go through the problems one after the other.
  const [cursor, setCursor] = useState(-1);
  const go = (direction: 1 | -1) => {
    const jumpable = problems.map((p) => p.nowhere !== true);
    const at = nextProblem(jumpable, cursor < 0 && direction === 1 ? -1 : cursor < 0 ? 0 : Math.min(cursor, problems.length - 1), direction);
    const found = problems[at];
    if (found === undefined) {
      return;
    }
    setCursor(at);
    props.onJump(found);
  };
  const latest = useRef(go);
  latest.current = go;
  useEffect(() => {
    const listener = (event: KeyboardEvent) => {
      const direction = problemStep(event);
      if (direction !== 0) {
        event.preventDefault();
        latest.current(direction);
      }
    };
    document.addEventListener("keydown", listener);
    return () => document.removeEventListener("keydown", listener);
  }, []);
  const jumps = problems.filter((p) => p.nowhere !== true).length;
  const consequence = (problem: Problem, given: string): string =>
    props.unsaved === true ? text(lang, "editor.notSavedYet") : problem.warning === true ? consequenceText(lang, "change_kept") : given;
  // Findings that block are problems; the others (warnings) are hints.
  const hints = problems.filter((p) => p.warning === true).length;
  const blocking = problems.length - hints;
  const summary =
    problems.length === 0
      ? ""
      : hints === 0
        ? text(lang, "editor.problems", { n: String(blocking) })
        : blocking === 0
          ? text(lang, "editor.hints", { n: String(hints) })
          : text(lang, "editor.problemsAndHints", { n: String(blocking), m: String(hints) });
  // One polite status tells a change of the count; the items stay plain list
  // entries so an edit does not read every open problem out again.
  return (
    <>
      <p aria-live="polite" aria-atomic="true" className={classes.srOnly}>
        {summary}
      </p>
      {problems.length > 0 && (
        <section className="flow-editor-problems" aria-label={summary} data-tone={blocking === 0 ? "hint" : undefined}>
          {/* The count, visible; the polite status above reads it out. */}
          <div className="flow-editor-problems-head">
            <p className="flow-editor-problems-title" aria-hidden="true">
              {summary}
            </p>
            {jumps > 1 && (
              <span className="flow-editor-problems-step">
                <button type="button" className={classes.btn} data-pk-variant="ghost" aria-keyshortcuts={PREVIOUS_KEYS} title={text(lang, "editor.problemPreviousKeys")} onClick={() => go(-1)}>
                  {text(lang, "editor.problemPrevious")}
                </button>
                <button type="button" className={classes.btn} data-pk-variant="ghost" aria-keyshortcuts={NEXT_KEYS} title={text(lang, "editor.problemNextKeys")} onClick={() => go(1)}>
                  {text(lang, "editor.problemNext")}
                </button>
              </span>
            )}
            <button type="button" className={classes.btn} data-pk-variant="ghost" aria-expanded={!folded} onClick={() => setFolded((f) => !f)}>
              {text(lang, folded ? "editor.problemsShow" : "editor.problemsHide")}
            </button>
          </div>
          <ul hidden={folded}>
            {problems.map((problem, index) => {
              const message = validationMessage(lang, problem.code, problem.values);
              return (
                <li key={`${index}:${problem.code}:${problem.step}:${problem.field}:${problem.values.value ?? ""}`}>
                  <div className={problem.warning === true ? "flow-editor-hint" : classes.error} data-tone={problem.warning === true ? "warning" : undefined}>
                    <p data-pk-part="what">
                      {problem.warning === true && <Icon name="warning" size="sm" />}
                      {problem.what ?? message.what}{" "}
                      <span data-pk-part="consequence">{consequence(problem, message.consequence)}</span>
                    </p>
                    <p data-pk-part="todo">
                      {message.todo}{" "}
                      {problem.nowhere !== true && (
                        <button type="button" className={classes.btn} onClick={() => props.onJump(problem)}>
                          {text(lang, problem.code === "FLOW-TRIGGER-MISSING" ? "editor.chooseTrigger" : "editor.toField")}
                        </button>
                      )}
                    </p>
                  </div>
                </li>
              );
            })}
          </ul>
        </section>
      )}
    </>
  );
}
