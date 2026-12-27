// The escalation of an approval as stages (round 2, no. 7): after a time,
// remind the persons asked, add a person, a group or a role, or end the
// approval. The value stays the JSON the definition takes; the form reads it
// into stages and writes it back. A stage the form cannot show (several
// actions at once, an expression, more than one name) keeps the JSON field.
import { classes, type Language } from "@papaia/kit";
import type { ReactElement } from "react";
import { text } from "../i18n";

export const STAGE_UNITS = ["m", "h", "d", "bd"] as const;
export type StageUnit = (typeof STAGE_UNITS)[number];
export type StageAction = "remind" | "add" | "cancel" | "reject";
export type AddKind = "persons" | "groups" | "roles";

export interface Stage {
  readonly amount: string;
  readonly unit: StageUnit;
  readonly action: StageAction;
  readonly kind: AddKind;
  readonly who: string;
}

const AFTER = /^([1-9][0-9]{0,5})(m|h|d|bd)$/u;
const STAGES_MAX = 10;

export const NEW_STAGE: Stage = { amount: "1", unit: "d", action: "remind", kind: "persons", who: "" };

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function stageOf(raw: unknown): Stage | null {
  if (!isRecord(raw) || typeof raw.after !== "string") {
    return null;
  }
  const after = AFTER.exec(raw.after);
  const keys = Object.keys(raw).filter((k) => k !== "after");
  if (after === null || keys.length !== 1) {
    return null;
  }
  const base = { amount: after[1] ?? "1", unit: (after[2] ?? "d") as StageUnit, kind: "persons" as AddKind, who: "" };
  if (raw.remind === "assignees") {
    return { ...base, action: "remind" };
  }
  if (raw.then === "cancel" || raw.then === "reject") {
    return { ...base, action: raw.then };
  }
  if (isRecord(raw.add)) {
    const kinds = Object.keys(raw.add);
    const kind = kinds[0];
    const names = kind === undefined ? undefined : raw.add[kind];
    if (kinds.length === 1 && (kind === "persons" || kind === "groups" || kind === "roles") && Array.isArray(names) && names.length === 1 && typeof names[0] === "string") {
      return { ...base, action: "add", kind, who: names[0] };
    }
  }
  return null;
}

/** The stages of a stored escalation; null when the form cannot show it as stages. */
export function stagesOf(typed: string): Stage[] | null {
  if (typed.trim() === "") {
    return [];
  }
  let value: unknown;
  try {
    value = JSON.parse(typed);
  } catch {
    return null;
  }
  if (!Array.isArray(value) || value.length > STAGES_MAX) {
    return null;
  }
  const stages = value.map(stageOf);
  return stages.every((s): s is Stage => s !== null) ? stages : null;
}

/** The JSON the definition takes; "" for no stage. */
export function stagesText(stages: readonly Stage[]): string {
  if (stages.length === 0) {
    return "";
  }
  const out = stages.map((s) => {
    const after = `${s.amount.trim()}${s.unit}`;
    if (s.action === "remind") {
      return { after, remind: "assignees" };
    }
    if (s.action === "add") {
      return { after, add: { [s.kind]: [s.who.trim()] } };
    }
    return { after, then: s.action };
  });
  return JSON.stringify(out, null, 2);
}

/** What is wrong with a stage, in words; null when nothing is. */
export function stageProblem(lang: Language, stage: Stage): string | null {
  if (!/^[1-9][0-9]{0,5}$/u.test(stage.amount.trim())) {
    return text(lang, "escalation.amountInvalid");
  }
  if (stage.action === "add" && stage.who.trim() === "") {
    return text(lang, "escalation.whoMissing");
  }
  return null;
}

export interface EscalationFieldsProps {
  readonly id: string;
  readonly lang: Language;
  readonly stages: readonly Stage[];
  readonly onChange: (stages: Stage[]) => void;
  readonly describedBy?: string | undefined;
  /** The name of the field, for the group. */
  readonly label: string;
}

export function EscalationFields({ id, lang, stages, onChange, describedBy, label }: EscalationFieldsProps): ReactElement {
  const change = (i: number, next: Partial<Stage>) => onChange(stages.map((s, j) => (j === i ? { ...s, ...next } : s)));
  return (
    <div id={id} role="group" aria-label={label} className="flow-escalation" aria-describedby={describedBy}>
      {stages.length === 0 && <p>{text(lang, "escalation.none")}</p>}
      {stages.map((s, i) => {
        const stageId = `${id}-${i}`;
        const problem = stageProblem(lang, s);
        return (
          <fieldset key={i} className={classes.field} aria-describedby={problem === null ? undefined : `${stageId}-problem`}>
            <legend>{text(lang, "escalation.stage", { n: String(i + 1) })}</legend>
            <label htmlFor={`${stageId}-amount`}>{text(lang, "escalation.after")}</label>
            <input id={`${stageId}-amount`} type="text" inputMode="numeric" maxLength={6} value={s.amount} aria-invalid={problem !== null && !/^[1-9][0-9]{0,5}$/u.test(s.amount.trim()) ? "true" : undefined} onChange={(e) => change(i, { amount: e.target.value })} />
            <select aria-label={text(lang, "escalation.unit", { n: String(i + 1) })} value={s.unit} onChange={(e) => change(i, { unit: e.target.value as StageUnit })}>
              {STAGE_UNITS.map((u) => (
                <option key={u} value={u}>
                  {text(lang, `editor.unit.${u}`)}
                </option>
              ))}
            </select>
            <label htmlFor={`${stageId}-action`}>{text(lang, "escalation.action")}</label>
            <select id={`${stageId}-action`} value={s.action} onChange={(e) => change(i, { action: e.target.value as StageAction })}>
              <option value="remind">{text(lang, "escalation.remind")}</option>
              <option value="add">{text(lang, "escalation.add")}</option>
              <option value="reject">{text(lang, "escalation.reject")}</option>
              <option value="cancel">{text(lang, "escalation.cancel")}</option>
            </select>
            {s.action === "add" && (
              <>
                <select aria-label={text(lang, "escalation.kind", { n: String(i + 1) })} value={s.kind} onChange={(e) => change(i, { kind: e.target.value as AddKind })}>
                  <option value="persons">{text(lang, "editor.principal.person")}</option>
                  <option value="groups">{text(lang, "editor.principal.group")}</option>
                  <option value="roles">{text(lang, "editor.principal.role")}</option>
                </select>
                <label htmlFor={`${stageId}-who`}>{text(lang, "escalation.who")}</label>
                <input id={`${stageId}-who`} type="text" maxLength={128} value={s.who} aria-invalid={problem !== null && s.who.trim() === "" ? "true" : undefined} onChange={(e) => change(i, { who: e.target.value })} />
              </>
            )}
            {problem !== null && (
              <p id={`${stageId}-problem`} className={classes.fieldError}>
                {problem}
              </p>
            )}
            <button type="button" className={classes.btn} data-pk-variant="ghost" onClick={() => onChange(stages.filter((_, j) => j !== i))}>
              {text(lang, "escalation.remove", { n: String(i + 1) })}
            </button>
          </fieldset>
        );
      })}
      {stages.length < STAGES_MAX && (
        <button type="button" className={classes.btn} data-pk-variant="secondary" onClick={() => onChange([...stages, NEW_STAGE])}>
          {text(lang, "escalation.addStage")}
        </button>
      )}
    </div>
  );
}
