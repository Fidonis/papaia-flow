// The settings of a branch (switch@1): its cases, each with a condition put
// together from a value, a comparison and a value, and whether a lane for all
// other cases ("Sonst") follows. A case keeps its steps; removing a case
// removes its steps, which the person sees before applying (undo brings them
// back).

import { type ReactElement } from "react";
import { classes, type Language } from "@papaia/kit";
import { text } from "../i18n";
import { Help } from "../kit";
import { COMPARISONS, readCondition, subjectOf, UNARY, writeCondition, type Comparison, type Condition } from "./branch";
import type { Source } from "./form";

/** One case while it is edited. */
export interface CaseDraft {
  /** "form" while the condition is put together, "text" for an expression of its own. */
  readonly mode: "form" | "text";
  readonly condition: Condition;
  readonly raw: string;
  /** The steps of the case, kept as they are. */
  readonly steps: readonly unknown[];
  /** The index of the case in the stored step; absent for a case added in the form. */
  readonly origin?: number;
}

export interface BranchDraft {
  readonly cases: readonly CaseDraft[];
  readonly otherwise: boolean;
  /** The ids of the steps in "Sonst" when the form opened. */
  readonly otherwiseIds?: readonly string[];
}

/** What the branch writes on its step. */
export interface BranchValue {
  /** `origin`: the index of the case in the stored step, absent for a new one. */
  readonly cases: readonly { readonly when: string; readonly steps: readonly unknown[]; readonly origin?: number }[];
  readonly otherwise: boolean;
  /** The ids of the steps in "Sonst" when the form opened. */
  readonly otherwiseIds?: readonly string[];
}

const EMPTY: Condition = { subject: "", comparison: "eq", value: "" };

function isRecord(value: unknown): value is Readonly<Record<string, unknown>> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

/** The draft of the branch from its step. */
export function branchDraft(step: Readonly<Record<string, unknown>>): BranchDraft {
  const stored = Array.isArray(step.cases) ? step.cases.filter(isRecord) : [];
  const cases = stored.map((c, origin): CaseDraft => {
    const when = typeof c.when === "string" ? c.when : "";
    const condition = readCondition(when);
    return {
      mode: condition === null && when !== "" ? "text" : "form",
      condition: condition ?? EMPTY,
      raw: when,
      steps: Array.isArray(c.steps) ? c.steps : [],
      origin,
    };
  });
  return {
    cases: cases.length > 0 ? cases : [{ mode: "form", condition: EMPTY, raw: "", steps: [] }],
    otherwise: Array.isArray(step.default),
    otherwiseIds: Array.isArray(step.default) ? step.default.filter(isRecord).map((s) => String(s.id ?? "")) : [],
  };
}

/** The `when` of a case, or null while it is incomplete. */
function whenOf(draft: CaseDraft): string | null {
  if (draft.mode === "text") {
    const raw = draft.raw.trim();
    return /^\$\{.+\}$/s.test(raw) ? raw : null;
  }
  return writeCondition(draft.condition);
}

/** The value to write, or null while a case is incomplete. */
export function branchValue(draft: BranchDraft): BranchValue | null {
  const cases = draft.cases.map((c) => ({ when: whenOf(c), steps: c.steps, origin: c.origin }));
  if (cases.some((c) => c.when === null)) {
    return null;
  }
  return { cases: cases.map((c) => ({ when: c.when ?? "", steps: c.steps, ...(c.origin === undefined ? {} : { origin: c.origin }) })), otherwise: draft.otherwise, otherwiseIds: draft.otherwiseIds ?? [] };
}

export function BranchFields(props: {
  readonly lang: Language;
  readonly id: string;
  readonly draft: BranchDraft;
  readonly sources: readonly Source[];
  readonly checked: boolean;
  readonly onChange: (draft: BranchDraft) => void;
}): ReactElement {
  const { lang, id, draft, sources } = props;
  const setCase = (index: number, change: Partial<CaseDraft>) =>
    props.onChange({ ...draft, cases: draft.cases.map((c, i) => (i === index ? { ...c, ...change } : c)) });
  const setCondition = (index: number, change: Partial<Condition>) => {
    const current = draft.cases[index];
    if (current !== undefined) {
      setCase(index, { condition: { ...current.condition, ...change } });
    }
  };
  const remove = (index: number) => props.onChange({ ...draft, cases: draft.cases.filter((_, i) => i !== index) });
  const add = () => props.onChange({ ...draft, cases: [...draft.cases, { mode: "form", condition: EMPTY, raw: "", steps: [] }] });
  const known = new Set(sources.map((s) => subjectOf(s.reference)));

  return (
    <div className="flow-branch">
      <Help lang={lang} id={`${id}-branch-help`} about={text(lang, "branch.about")}>
        <p>{text(lang, "branch.help")}</p>
      </Help>
      {draft.cases.map((c, index) => {
        const base = `${id}-case-${index}`;
        const incomplete = props.checked && whenOf(c) === null;
        const n = String(index + 1);
        return (
          <fieldset key={index} className="flow-branch-case" aria-describedby={incomplete ? `${base}-error` : undefined}>
            <legend>{text(lang, "editor.lane.case", { n })}</legend>
            {c.mode === "form" ? (
              <div className="flow-branch-condition">
                <div className={classes.field}>
                  <label htmlFor={`${base}-subject`}>{text(lang, "branch.subject")}</label>
                  <select id={`${base}-subject`} value={c.condition.subject} onChange={(e) => setCondition(index, { subject: e.target.value })}>
                    <option value="">{text(lang, "editor.choose")}</option>
                    {sources.map((s) => (
                      <option key={s.reference} value={subjectOf(s.reference)}>
                        {s.label}
                      </option>
                    ))}
                    {c.condition.subject !== "" && !known.has(c.condition.subject) && <option value={c.condition.subject}>{c.condition.subject}</option>}
                  </select>
                </div>
                <div className={classes.field}>
                  <label htmlFor={`${base}-comparison`}>{text(lang, "branch.comparison")}</label>
                  <select
                    id={`${base}-comparison`}
                    value={c.condition.comparison}
                    onChange={(e) => setCondition(index, { comparison: e.target.value as Comparison })}
                  >
                    {COMPARISONS.map((k) => (
                      <option key={k} value={k}>
                        {text(lang, `branch.op.${k}`)}
                      </option>
                    ))}
                  </select>
                </div>
                {!UNARY.has(c.condition.comparison) && (
                  <div className={classes.field}>
                    <label htmlFor={`${base}-value`}>{text(lang, "branch.value")}</label>
                    <input id={`${base}-value`} type="text" maxLength={500} value={c.condition.value} onChange={(e) => setCondition(index, { value: e.target.value })} />
                  </div>
                )}
              </div>
            ) : (
              <div className={classes.field}>
                <label htmlFor={`${base}-raw`}>{text(lang, "branch.expression")}</label>
                <textarea id={`${base}-raw`} rows={2} maxLength={2000} value={c.raw} onChange={(e) => setCase(index, { raw: e.target.value })} />
              </div>
            )}
            {incomplete && (
              <p id={`${base}-error`} className={classes.fieldError}>
                {text(lang, c.mode === "form" ? "branch.incomplete" : "branch.expressionInvalid")}
              </p>
            )}
            <div className="flow-branch-actions">
              <button
                type="button"
                className={classes.btn}
                data-pk-variant="ghost"
                onClick={() => {
                  const written = whenOf(c);
                  setCase(index, c.mode === "form" ? { mode: "text", raw: written ?? c.raw } : { mode: "form", condition: readCondition(c.raw) ?? c.condition });
                }}
              >
                {text(lang, c.mode === "form" ? "branch.asText" : "branch.asForm")}
              </button>
              {draft.cases.length > 1 && (
                <button type="button" className={classes.btn} data-pk-variant="ghost" onClick={() => remove(index)}>
                  {text(lang, "branch.remove", { n })}
                </button>
              )}
            </div>
            {c.steps.length > 0 && draft.cases.length > 1 && <p className="flow-branch-note">{text(lang, "branch.removeNote", { count: String(c.steps.length) })}</p>}
          </fieldset>
        );
      })}
      <button type="button" className={classes.btn} data-pk-variant="secondary" onClick={add}>
        {text(lang, "branch.add")}
      </button>
      <div className={classes.field}>
        <label htmlFor={`${id}-otherwise`}>
          <input id={`${id}-otherwise`} type="checkbox" checked={draft.otherwise} onChange={(e) => props.onChange({ ...draft, otherwise: e.target.checked })} />{" "}
          {text(lang, "branch.otherwise")}
        </label>
      </div>
    </div>
  );
}
