// Settings of a step as a form generated from the block's schema in the
// catalogue (FL-04, oberflaeche 6.1 no. 6, FLO-05) and the plain check of
// those settings while editing (no. 7, FL-11). Labels and help come from the
// schema's `x-title` and `x-description` ({de, en}), else from `title` and
// `description`. Required fields are in the standard view, the others behind
// "Erweitert". No field asks for an expression: a value of the trigger or an
// earlier step is taken with the value picker, a person or a group, named
// values, a duration and the app of the block "Studio-App" have fields of
// their own (`x-widget`). The server
// checks the same schema again (ADR 0168); the form is no control.

import type { Language } from "@papaia/kit";
import { findStep, stepIds, triggersOf, updateStep, type BlockChoice, type Definition } from "./structure";

export type FieldKind =
  | "text"
  | "number"
  | "integer"
  | "boolean"
  | "choice"
  | "list"
  | "principals"
  | "pairs"
  | "duration"
  | "studio_app"
  | "reference"
  | "json";
export type Value = string | number | boolean | readonly string[] | readonly unknown[] | Readonly<Record<string, unknown>>;
export type SettingsKey = "input" | "config" | "step";

export interface Field {
  readonly name: string;
  readonly kind: FieldKind;
  readonly label: string;
  readonly help: string;
  readonly required: boolean;
  readonly options?: readonly { readonly value: string; readonly label: string }[];
  readonly min?: number;
  readonly max?: number;
  readonly maxLength?: number;
}

/** Who decides an approval, checked by flow-api against the installation (FLO-30). */
export type AssigneeCode = "FLOW-APPROVAL-ASSIGNEE-UNKNOWN" | "FLOW-APPROVAL-GROUP-UNCHECKED" | "FLOW-APPROVAL-ROLE-UNCHECKED" | "FLOW-APPROVAL-ASSIGNEE-NOBODY";
export const ASSIGNEE_CODES: readonly AssigneeCode[] = ["FLOW-APPROVAL-ASSIGNEE-UNKNOWN", "FLOW-APPROVAL-GROUP-UNCHECKED", "FLOW-APPROVAL-ROLE-UNCHECKED", "FLOW-APPROVAL-ASSIGNEE-NOBODY"];

export type ProblemCode = "FLOW-REQUIRED-MISSING" | "FLOW-REF-MISSING" | AssigneeCode;

export interface Problem {
  readonly code: ProblemCode;
  readonly step: string;
  readonly field: string;
  readonly values: Readonly<Record<string, string>>;
}

/** A value the picker offers: where it comes from, its name and a sample. */
export interface Source {
  readonly reference: string;
  readonly label: string;
  readonly sample: string;
}

type Schema = Readonly<Record<string, unknown>>;

const MAX_FIELDS = 100;
const NAME = /^[A-Za-z][A-Za-z0-9_]{0,62}$/;
const REFERENCE = /\$\{[^}]*?\bsteps\.([a-z][a-z0-9_-]{0,62})((?:\.[A-Za-z0-9_]+)*)/g;
const TRIGGER_READ = /\$\{\s*trigger\.data\.([A-Za-z][A-Za-z0-9_]{0,62})\s*\}/g;
const WIDGETS = new Set<FieldKind>(["principals", "pairs", "duration", "studio_app", "reference", "json"]);
const SIMPLE: Readonly<Record<string, FieldKind>> = { string: "text", number: "number", integer: "integer", boolean: "boolean" };

function isRecord(value: unknown): value is Schema {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function localized(schema: Schema, key: "title" | "description", lang: Language): string {
  const own = schema[`x-${key}`];
  if (isRecord(own) && typeof own[lang] === "string") {
    return own[lang].trim();
  }
  const plain = schema[key];
  return typeof plain === "string" ? plain.trim() : "";
}

function properties(schema: Schema | undefined): [string, Schema][] {
  const props = schema?.properties;
  if (!isRecord(props)) {
    return [];
  }
  return Object.entries(props)
    .filter((entry): entry is [string, Schema] => NAME.test(entry[0]) && isRecord(entry[1]))
    .slice(0, MAX_FIELDS);
}

function requiredOf(schema: Schema | undefined): Set<string> {
  const list = schema?.required;
  return new Set(Array.isArray(list) ? list.filter((n): n is string => typeof n === "string") : []);
}

/** The field of a property; a value no field can hold is taken with the picker when required. */
function kindOf(prop: Schema, required: boolean): FieldKind | null {
  const widget = prop["x-widget"];
  if (typeof widget === "string" && WIDGETS.has(widget as FieldKind)) {
    return widget as FieldKind;
  }
  if (Array.isArray(prop.enum) && prop.enum.length > 0 && prop.enum.every((v) => typeof v === "string")) {
    return "choice";
  }
  if (typeof prop.type === "string" && SIMPLE[prop.type] !== undefined) {
    return SIMPLE[prop.type] ?? null;
  }
  if (prop.type === "array" && isRecord(prop.items) && prop.items.type === "string") {
    return "list";
  }
  return required ? "reference" : null;
}

function bound(name: "min" | "max" | "maxLength", value: unknown): Partial<Record<typeof name, number>> {
  return typeof value === "number" && Number.isFinite(value) ? { [name]: value } : {};
}

/** One field per property of the schema the form can show, in its order. */
export function fieldsOf(schema: Schema | undefined, lang: Language): Field[] {
  const required = requiredOf(schema);
  const out: Field[] = [];
  for (const [name, prop] of properties(schema)) {
    const kind = kindOf(prop, required.has(name));
    if (kind === null) {
      continue;
    }
    const titles = isRecord(prop["x-enum-titles"]) ? prop["x-enum-titles"][lang] : undefined;
    const label = localized(prop, "title", lang);
    out.push({
      name,
      kind,
      label: label === "" ? name : label,
      help: localized(prop, "description", lang),
      required: required.has(name),
      ...(kind === "choice"
        ? {
            options: (prop.enum as string[]).map((value, i) => ({
              value,
              label: Array.isArray(titles) && typeof titles[i] === "string" ? titles[i] : value,
            })),
          }
        : {}),
      ...bound("min", prop.minimum),
      ...bound("max", prop.maximum),
      ...bound("maxLength", prop.maxLength),
    });
  }
  return out;
}

/** Required fields without label or help in German or English (FLO-05-A1). */
export function missingTexts(schema: Schema | undefined): string[] {
  const required = requiredOf(schema);
  const out: string[] = [];
  for (const [name, prop] of properties(schema)) {
    if (!required.has(name)) {
      continue;
    }
    for (const [key, word] of [["title", "label"], ["description", "help"]] as const) {
      const own = prop[`x-${key}`];
      for (const lang of ["de", "en"] as const) {
        if (!isRecord(own) || typeof own[lang] !== "string" || own[lang].trim() === "") {
          out.push(`${name}: ${word} ${lang}`);
        }
      }
    }
  }
  return out;
}

/** Where a block keeps its settings: on the step, in `input` of a step, in `config` of a trigger. */
export function settingsKey(block: BlockChoice): SettingsKey {
  if (block.settings === "step") {
    return "step";
  }
  return block.kind === "trigger" ? "config" : "input";
}

/** The settings of a step as the form reads them. */
export function settingsOf(step: Readonly<Record<string, unknown>>, key: SettingsKey): Readonly<Record<string, unknown>> {
  if (key === "step") {
    return step;
  }
  const own = step[key];
  return isRecord(own) ? own : {};
}

export function isEmpty(value: unknown): boolean {
  return (
    value === undefined ||
    value === null ||
    (typeof value === "string" && value.trim() === "") ||
    (Array.isArray(value) && value.length === 0) ||
    (isRecord(value) && Object.keys(value).length === 0)
  );
}

/**
 * The values of the form written to the step; an empty value removes the
 * setting. On the step itself only the names of the block's fields are
 * written (`names`), never its id, type or structure.
 */
export function withValues(
  definition: Definition,
  id: string,
  key: SettingsKey,
  values: Readonly<Record<string, Value>>,
  names: readonly string[] = Object.keys(values),
): Definition {
  const allowed = new Set(names);
  return updateStep(definition, id, (step) => {
    const settings: Record<string, unknown> = key === "step" ? step : isRecord(step[key]) ? { ...step[key] } : {};
    for (const [name, value] of Object.entries(values)) {
      if (!NAME.test(name) || !allowed.has(name)) {
        continue;
      }
      if (isEmpty(value)) {
        delete settings[name];
      } else {
        settings[name] = typeof value === "string" ? value.trim() : structuredClone(value);
      }
    }
    if (key === "step") {
      return;
    }
    if (Object.keys(settings).length === 0) {
      delete step[key];
    } else {
      step[key] = settings;
    }
  });
}

function stepName(step: Schema, block: BlockChoice | undefined): string {
  const title = typeof step.title === "string" ? step.title.trim() : "";
  return title !== "" ? title : (block?.name ?? String(step.id ?? ""));
}

function strings(value: unknown): string[] {
  if (typeof value === "string") {
    return [value];
  }
  if (Array.isArray(value)) {
    return value.flatMap(strings);
  }
  return isRecord(value) ? Object.values(value).flatMap(strings) : [];
}

/** Missing required values and values taken from steps that are not there. */
export function checkDefinition(definition: Definition, blocks: readonly BlockChoice[], lang: Language): Problem[] {
  const ids = new Set([...stepIds(definition), ...triggersOf(definition).map((t) => String(t.id ?? ""))]);
  const items = [
    ...triggersOf(definition),
    ...stepIds(definition).map((id) => findStep(definition, id)?.step).filter((s) => s !== undefined),
  ];
  const out: Problem[] = [];
  for (const step of items) {
    const block = blocks.find((b) => b.type === step.type);
    if (block === undefined) {
      continue;
    }
    const id = String(step.id ?? "");
    const name = stepName(step, block);
    const values = settingsOf(step, settingsKey(block));
    // Per step the missing values come first, then the broken references.
    const references: Problem[] = [];
    for (const field of fieldsOf(block.schema, lang)) {
      const value = values[field.name];
      if (field.required && isEmpty(value)) {
        out.push({ code: "FLOW-REQUIRED-MISSING", step: id, field: field.name, values: { step: name, field: field.label } });
      }
      for (const text of strings(value)) {
        for (const match of text.matchAll(REFERENCE)) {
          if (!ids.has(match[1] ?? "")) {
            references.push({
              code: "FLOW-REF-MISSING",
              step: id,
              field: field.name,
              values: { step: name, value: `steps.${match[1] ?? ""}${match[2] ?? ""}` },
            });
          }
        }
      }
    }
    out.push(...references);
  }
  return out;
}

// -- value picker (FLO-05-A5) ------------------------------------------------------------

const PLACEHOLDER_DATE = "2026-05-12";

function sampleOf(prop: Schema, lang: Language): string {
  if (Array.isArray(prop.examples) && prop.examples.length > 0) {
    const first: unknown = prop.examples[0];
    return typeof first === "string" ? first : JSON.stringify(first);
  }
  if (prop.format === "date") {
    return PLACEHOLDER_DATE;
  }
  switch (prop.type) {
    case "integer":
      return "7";
    case "number":
      return "42";
    case "boolean":
      return lang === "de" ? "ja" : "yes";
    case "array":
      return "[…]";
    case "object":
      return "{…}";
    default:
      return lang === "de" ? "Beispieltext" : "Sample text";
  }
}

/** The data of a trigger: the fields of its form, else the schema of its event. */
function triggerData(trigger: Readonly<Record<string, unknown>>, block: BlockChoice | undefined): Schema | undefined {
  return isRecord(trigger.input_schema) ? trigger.input_schema : block?.output;
}

/**
 * The values the picker offers: the fields every trigger of the workflow
 * brings, with the example of its schema (`examples[0]`, else a placeholder
 * of its type) until a test run gives a real value.
 */
export function sourcesOf(definition: Definition, blocks: readonly BlockChoice[], lang: Language): Source[] {
  const triggers = triggersOf(definition);
  if (triggers.length === 0) {
    return [];
  }
  let common: Map<string, Source> | undefined;
  for (const trigger of triggers) {
    const schema = triggerData(trigger, blocks.find((b) => b.type === trigger.type));
    const found = new Map<string, Source>();
    for (const [name, prop] of properties(schema)) {
      const label = localized(prop, "title", lang);
      found.set(name, { reference: `\${trigger.data.${name}}`, label: label === "" ? name : label, sample: sampleOf(prop, lang) });
    }
    const before: Map<string, Source> = common ?? found;
    common = new Map([...before].filter((entry) => found.has(entry[0])));
  }
  return [...(common?.values() ?? [])];
}

/** The text with every value of the trigger replaced by its sample, for the preview. */
export function preview(text: string, sources: readonly Source[]): string {
  return text.replace(TRIGGER_READ, (whole, name: string) => sources.find((s) => s.reference === `\${trigger.data.${name}}`)?.sample ?? whole);
}

/** Whether a text takes a value of the trigger or of a step. */
export function takesValues(text: string): boolean {
  return /\$\{/.test(text);
}
