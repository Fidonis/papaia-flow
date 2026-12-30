// The settings every step has besides those of its block (definition schema,
// `step`): a description, a condition under which the step runs at all, a
// time limit, what happens on an error, repeated attempts and a key against
// running twice. The focus view shows them by meaning (ADR 0213): the
// condition at the end of the inputs, the rest under "Wenn etwas
// schiefgeht"; a step without them behaves as the engine's defaults say.

import { type ReactElement } from "react";
import { classes, type Language } from "@papaia/kit";
import { text } from "../i18n";
import { HelpLabel } from "../kit";
import { COMPARISONS, readCondition, subjectOf, UNARY, writeCondition, type Comparison, type Condition } from "./branch";
import type { Source } from "./form";

const UNITS = ["s", "m", "h", "d", "bh", "bd"] as const;
/** Milliseconds are kept as stored and offered only for such a value. */
const STORED_UNITS = ["ms", ...UNITS] as const;
type Unit = (typeof STORED_UNITS)[number];
const DURATION = /^([1-9][0-9]*)(ms|s|m|h|d|bh|bd)$/;

export interface ExpertDraft {
  readonly description: string;
  readonly when: { readonly mode: "off" | "form" | "text"; readonly condition: Condition; readonly raw: string };
  readonly timeout: { readonly amount: string; readonly unit: Unit };
  readonly onError: "" | "fail" | "continue";
  readonly attempts: string;
  readonly backoff: "" | "fixed" | "exponential";
  readonly initial: { readonly amount: string; readonly unit: Unit };
  readonly maxInterval: { readonly amount: string; readonly unit: Unit };
  readonly key: string;
}

/** What the expert settings write on the step; undefined removes a setting. */
export interface ExpertValue {
  readonly description?: string;
  readonly when?: string;
  readonly timeout?: string;
  readonly on_error?: "fail" | "continue";
  readonly retry?: { readonly max_attempts: number; readonly backoff?: string; readonly initial?: string; readonly max_interval?: string };
  readonly idempotency_key?: string;
}

/** The names the expert settings own on a step. */
export const EXPERT_NAMES = ["description", "when", "timeout", "on_error", "retry", "idempotency_key"] as const;

const EMPTY: Condition = { subject: "", comparison: "eq", value: "" };

function duration(value: unknown, fallback: Unit): { amount: string; unit: Unit } {
  const found = typeof value === "string" ? DURATION.exec(value) : null;
  const unit = (found?.[2] ?? fallback) as Unit;
  return { amount: found?.[1] ?? "", unit: (STORED_UNITS as readonly string[]).includes(unit) ? unit : fallback };
}

function isRecord(value: unknown): value is Readonly<Record<string, unknown>> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

/** The draft of the expert settings from the step. */
export function expertDraft(step: Readonly<Record<string, unknown>>): ExpertDraft {
  const retry = isRecord(step.retry) ? step.retry : {};
  return {
    description: typeof step.description === "string" ? step.description : "",
    when: whenDraft(step.when),
    timeout: duration(step.timeout, "m"),
    onError: step.on_error === "fail" || step.on_error === "continue" ? step.on_error : "",
    attempts: typeof retry.max_attempts === "number" ? String(retry.max_attempts) : "",
    backoff: retry.backoff === "fixed" || retry.backoff === "exponential" ? retry.backoff : "",
    initial: duration(retry.initial, "s"),
    maxInterval: duration(retry.max_interval, "m"),
    key: typeof step.idempotency_key === "string" ? step.idempotency_key : "",
  };
}

function whole(amount: string, unit: Unit): string | null | undefined {
  const typed = amount.trim();
  if (typed === "") {
    return undefined;
  }
  return /^[1-9][0-9]{0,5}$/.test(typed) ? `${typed}${unit}` : null;
}

/** The problems of the draft by field, empty when it can be applied. */
export function expertProblems(draft: ExpertDraft): Record<string, string> {
  const out: Record<string, string> = {};
  const when = whenProblem(draft.when);
  if (when !== null) {
    out.when = when;
  }
  for (const [name, value] of [
    ["timeout", draft.timeout],
    ["initial", draft.initial],
    ["maxInterval", draft.maxInterval],
  ] as const) {
    if (whole(value.amount, value.unit) === null) {
      out[name] = "expert.wholeNumber";
    }
  }
  const attempts = draft.attempts.trim();
  if (attempts !== "" && !(/^\d+$/.test(attempts) && Number(attempts) >= 1 && Number(attempts) <= 100)) {
    out.attempts = "expert.attemptsRange";
  }
  if (attempts === "" && (draft.backoff !== "" || draft.initial.amount.trim() !== "" || draft.maxInterval.amount.trim() !== "")) {
    out.attempts = "expert.attemptsNeeded";
  }
  return out;
}

/** The settings to write, assuming the draft has no problems. */
export function expertValue(draft: ExpertDraft): ExpertValue {
  const when = whenValue(draft.when);
  const attempts = draft.attempts.trim();
  const initial = whole(draft.initial.amount, draft.initial.unit);
  const maxInterval = whole(draft.maxInterval.amount, draft.maxInterval.unit);
  const timeout = whole(draft.timeout.amount, draft.timeout.unit);
  return {
    ...(draft.description.trim() === "" ? {} : { description: draft.description.trim() }),
    ...(when === undefined ? {} : { when }),
    ...(typeof timeout === "string" ? { timeout } : {}),
    ...(draft.onError === "" ? {} : { on_error: draft.onError }),
    ...(attempts === ""
      ? {}
      : {
          retry: {
            max_attempts: Number(attempts),
            ...(draft.backoff === "" ? {} : { backoff: draft.backoff }),
            ...(typeof initial === "string" ? { initial } : {}),
            ...(typeof maxInterval === "string" ? { max_interval: maxInterval } : {}),
          },
        }),
    ...(draft.key.trim() === "" ? {} : { idempotency_key: draft.key.trim() }),
  };
}

/** Whether the step has any expert setting, so the section opens by itself. */
export function hasExpert(draft: ExpertDraft): boolean {
  return Object.keys(expertValue(draft)).length > 0;
}

export function Duration(props: {
  readonly lang: Language;
  readonly id: string;
  readonly label: string;
  readonly help: string;
  readonly value: { readonly amount: string; readonly unit: Unit };
  readonly error: string | null;
  readonly onChange: (value: { amount: string; unit: Unit }) => void;
}): ReactElement {
  const { lang, id } = props;
  const described = [`${id}-help`, ...(props.error === null ? [] : [`${id}-error`])].join(" ");
  return (
    <div className={classes.field}>
      <HelpLabel lang={lang} htmlFor={id} label={props.label} help={<p>{props.help}</p>} />
      <div className="flow-expert-duration">
        <input
          id={id}
          type="text"
          inputMode="numeric"
          maxLength={6}
          value={props.value.amount}
          aria-describedby={described}
          aria-invalid={props.error === null ? undefined : true}
          onChange={(e) => props.onChange({ ...props.value, amount: e.target.value })}
        />
        <select aria-label={text(lang, "expert.unit", { field: props.label })} value={props.value.unit} onChange={(e) => props.onChange({ ...props.value, unit: e.target.value as Unit })}>
          {(props.value.unit === "ms" ? STORED_UNITS : UNITS).map((u) => (
            <option key={u} value={u}>
              {text(lang, `expert.unit.${u}`)}
            </option>
          ))}
        </select>
      </div>
      {props.error !== null && (
        <p id={`${id}-error`} className={classes.fieldError}>
          {props.error}
        </p>
      )}
    </div>
  );
}

/** The condition of a step or trigger: always, a comparison the form builds, or an expression. */
export type When = ExpertDraft["when"];

/** The draft of a condition from its stored text. */
export function whenDraft(stored: unknown): When {
  const when = typeof stored === "string" ? stored : "";
  const condition = readCondition(when);
  return { mode: when === "" ? "off" : condition === null ? "text" : "form", condition: condition ?? EMPTY, raw: when };
}

/** The problem of a condition draft, as a text key, or null. */
export function whenProblem(when: When): "branch.incomplete" | "branch.expressionInvalid" | null {
  if (when.mode === "form" && writeCondition(when.condition) === null) {
    return "branch.incomplete";
  }
  if (when.mode === "text" && !/^\$\{.+\}$/s.test(when.raw.trim())) {
    return "branch.expressionInvalid";
  }
  return null;
}

/** The text to store for a condition draft without problems; undefined for "always". */
export function whenValue(when: When): string | undefined {
  if (when.mode === "off") {
    return undefined;
  }
  return (when.mode === "form" ? writeCondition(when.condition) : when.raw.trim()) ?? undefined;
}

/** The fields of a condition: mode, then subject, comparison and value, or the expression. */
export function ConditionFields(props: {
  readonly lang: Language;
  readonly id: string;
  readonly legend: string;
  readonly when: When;
  readonly sources: readonly Source[];
  readonly error: string | null;
  /** The question of the mode and its choices, e.g. "Immer starten" for a trigger. */
  readonly modes?: { readonly question: string; readonly off: string; readonly form: string; readonly text: string };
  readonly onChange: (when: When) => void;
}): ReactElement {
  const { lang, id, when, sources } = props;
  const setWhen = (change: Partial<When>) => props.onChange({ ...when, ...change });
  const setCondition = (change: Partial<Condition>) => setWhen({ condition: { ...when.condition, ...change } });
  const known = new Set(sources.map((s) => subjectOf(s.reference)));
  const modes = props.modes ?? {
    question: text(lang, "expert.whenMode"),
    off: text(lang, "expert.whenAlways"),
    form: text(lang, "expert.whenCondition"),
    text: text(lang, "expert.whenText"),
  };
  return (
    <fieldset className="flow-expert-group">
      <legend>{props.legend}</legend>
      <div className={classes.field}>
        <label htmlFor={`${id}-mode`}>{modes.question}</label>
        <select id={`${id}-mode`} value={when.mode} onChange={(e) => setWhen({ mode: e.target.value as When["mode"] })}>
          <option value="off">{modes.off}</option>
          <option value="form">{modes.form}</option>
          <option value="text">{modes.text}</option>
        </select>
      </div>
      {when.mode === "form" && (
        <div className="flow-branch-condition">
          <div className={classes.field}>
            <label htmlFor={`${id}-subject`}>{text(lang, "branch.subject")}</label>
            <select id={`${id}-subject`} value={when.condition.subject} onChange={(e) => setCondition({ subject: e.target.value })}>
              <option value="">{text(lang, "editor.choose")}</option>
              {sources.map((s) => (
                <option key={s.reference} value={subjectOf(s.reference)}>
                  {s.label}
                </option>
              ))}
              {when.condition.subject !== "" && !known.has(when.condition.subject) && (
                <option value={when.condition.subject}>{when.condition.subject}</option>
              )}
            </select>
          </div>
          <div className={classes.field}>
            <label htmlFor={`${id}-comparison`}>{text(lang, "branch.comparison")}</label>
            <select id={`${id}-comparison`} value={when.condition.comparison} onChange={(e) => setCondition({ comparison: e.target.value as Comparison })}>
              {COMPARISONS.map((k) => (
                <option key={k} value={k}>
                  {text(lang, `branch.op.${k}`)}
                </option>
              ))}
            </select>
          </div>
          {!UNARY.has(when.condition.comparison) && (
            <div className={classes.field}>
              <label htmlFor={`${id}-value`}>{text(lang, "branch.value")}</label>
              <input id={`${id}-value`} type="text" maxLength={500} value={when.condition.value} onChange={(e) => setCondition({ value: e.target.value })} />
            </div>
          )}
        </div>
      )}
      {when.mode === "text" && (
        <div className={classes.field}>
          <label htmlFor={`${id}-raw`}>{text(lang, "branch.expression")}</label>
          <textarea id={`${id}-raw`} rows={2} maxLength={2000} value={when.raw} onChange={(e) => setWhen({ raw: e.target.value })} />
        </div>
      )}
      {props.error !== null && <p className={classes.fieldError}>{props.error}</p>}
    </fieldset>
  );
}
