// Settings of a step as a form generated from the block's schema in the
// catalogue (FL-04, oberflaeche 6.1 no. 6, FLO-05) and the plain check of
// those settings while editing (no. 7, FL-11). Labels and help come from the
// schema's `x-title` and `x-description` ({de, en}), else from `title` and
// `description`. Every property of the schema gets a field: simple values a
// box, lists and named values their rows, a file a reference taken from an
// earlier step, any other nested value JSON. `x-level` places a field in the
// first part of the form ("main") or under "Weitere Einstellungen" ("more");
// without it required fields, the preferred member of an `anyOf` group and
// fields with a value are main. No field asks for an expression: a value of
// the trigger or an earlier step is taken with the value picker, a person or
// a group, named values, a duration and the app of the block "Studio-App"
// have fields of their own (`x-widget`). The server checks the same schema
// again (ADR 0168); the form is no control.

import type { Language } from "@papaia/kit";
import { text } from "../i18n";
import { findStep, forwardReads, nestedLists, PROVIDER_TYPE_PATTERN, stepIds, triggersOf, updateStep, type BlockChoice, type Definition } from "./structure";
import { laneText } from "./lanes";
import { subjectName } from "./branch";
import { laneName } from "./layout";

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
  | "json"
  | "value";
export type Value = string | number | boolean | readonly string[] | readonly unknown[] | Readonly<Record<string, unknown>>;
export type SettingsKey = "input" | "config" | "step";
/** Where a field stands: in the first part of the form or under "Weitere Einstellungen". */
export type Level = "main" | "more";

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
  /** Where the field stands unless it already has a value. */
  readonly level?: Level;
  /** The field takes a file of an earlier step. */
  readonly accepts?: "file";
  /** The `anyOf` group the field belongs to: one of its members is needed. */
  readonly group?: { readonly id: string; readonly members: readonly string[]; readonly preferred: string };
  /** A list holds numbers (or any values, read as numbers where they are). */
  readonly items?: "string" | "number" | "any";
  /** The form every entry of a list of texts must have (`items.pattern`), checked while typing. */
  readonly itemPattern?: string;
  /** The options of a choice are numbers. */
  readonly numeric?: boolean;
  /** Names of named values may hold dots and dashes (header names). */
  readonly looseNames?: boolean;
  /** The block gives the field a value of its own when it is left empty (`default` in the schema). */
  readonly preset?: boolean;
  /** An optional field the block names as rarely set (`x-level: more`): behind "n weitere Angaben". */
  readonly rare?: boolean;
  /** Values the installation knows for a text field (`x-suggestions`), offered while typing. */
  readonly suggestions?: readonly string[];
}

/** Who decides an approval or is told, checked by flow-api against the installation (FLO-30, ADR 0113). */
export type AssigneeCode = "FLOW-APPROVAL-ASSIGNEE-UNKNOWN" | "FLOW-APPROVAL-GROUP-UNCHECKED" | "FLOW-APPROVAL-ROLE-UNCHECKED" | "FLOW-APPROVAL-ASSIGNEE-NOBODY" | "FLOW-NOTIFY-NO-CHANNEL";
export const ASSIGNEE_CODES: readonly AssigneeCode[] = ["FLOW-APPROVAL-ASSIGNEE-UNKNOWN", "FLOW-APPROVAL-GROUP-UNCHECKED", "FLOW-APPROVAL-ROLE-UNCHECKED", "FLOW-APPROVAL-ASSIGNEE-NOBODY", "FLOW-NOTIFY-NO-CHANNEL"];

export type ProblemCode =
  | "FLOW-REQUIRED-MISSING"
  | "FLOW-REF-MISSING"
  | "FLOW-TRIGGER-MISSING"
  | "FLOW-CONNECTION-MISSING"
  | "FLOW-EXPR-FORWARD-REFERENCE"
  | "FLOW-TRIGGER-FIELD-UNKNOWN"
  | "FLOW-SCHEDULE-NO-SA"
  | "FLOW-EVENT-NO-SA"
  | "FLOW-IDENTITY-SERVICE-REQUIRED"
  | "FLOW-IDENTITY-WEBHOOK-PERSON"
  | "FLOW-IDENTITY-SECTION-TOO-LONG"
  | AssigneeCode;

export interface Problem {
  readonly code: ProblemCode;
  readonly step: string;
  readonly field: string;
  readonly values: Readonly<Record<string, string>>;
  /** Shown, but flow-api does not refuse the draft for it: submitting stays possible. */
  readonly warning?: true;
  /** The sentence of the finding when it says more than its code's text (an empty lane). */
  readonly what?: string;
  /** The finding is at a place of the whole workflow, not at a step or trigger: no "Zum Feld". */
  readonly nowhere?: true;
}

/** A value the picker offers: where it comes from, its name and a sample. */
export interface Source {
  readonly reference: string;
  readonly label: string;
  readonly sample: string;
  /** The heading the picker shows it under: the trigger, a step, a loop. */
  readonly group?: string;
  /** Where it comes from in plain words, e.g. "Text aus Schritt „PDF-Text lesen“". */
  readonly origin?: string;
  /** The value may be missing: its step may not have run. */
  readonly optional?: boolean;
  /** The value is a file. */
  readonly file?: boolean;
  /** Schema of the value, e.g. to know the fields of an item of a list. */
  readonly schema?: Readonly<Record<string, unknown>>;
}

/** An output of a step for the list of what it passes on. */
export interface Output {
  readonly reference: string;
  readonly label: string;
  readonly help: string;
  readonly sample: string;
  /** Names of the later steps that read it. */
  readonly usedIn: readonly string[];
}

type Schema = Readonly<Record<string, unknown>>;

const MAX_FIELDS = 100;
const NAME = /^[A-Za-z][A-Za-z0-9_]{0,62}$/;
// A read of a step: `steps.lead…` or, for an id with a dash, `steps['docs-pdf_text']…`.
// A dotted id with a dash is still matched so a stored one is not named missing.
const REFERENCE = /\$\{[^}]*?\bsteps(?:\.([a-z][a-z0-9_-]{0,62})|\[\s*['"]([a-z][a-z0-9_-]{0,62})['"]\s*\])((?:\.[A-Za-z0-9_]+)*)/g;
const IDENTIFIER = /^[A-Za-z_][A-Za-z0-9_]*$/;

/**
 * The path of a step in an expression. A step id may hold a dash
 * (`docs-pdf_text`), which the expression language reads as a subtraction
 * after a dot; such an id is written as an index: `steps['docs-pdf_text']`.
 */
export function stepPath(id: string): string {
  return IDENTIFIER.test(id) ? `steps.${id}` : `steps['${id}']`;
}
const WIDGETS = new Set<FieldKind>(["principals", "pairs", "duration", "studio_app", "reference", "json", "value"]);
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

/** The title of each property of a schema in the person's language; a property without one is left out. */
export function propertyTitles(schema: Schema | undefined, lang: Language): Readonly<Record<string, string>> {
  return Object.fromEntries(properties(schema).flatMap(([name, prop]) => {
    const title = localized(prop, "title", lang);
    return title === "" ? [] : [[name, title]];
  }));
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

/**
 * The `anyOf` groups of a schema: each alternative names fields of which
 * one set is needed, e.g. a file as `artifact` or as `content`.
 */
function groupsOf(schema: Schema | undefined): string[][] {
  const any = schema?.anyOf ?? schema?.oneOf;
  if (!Array.isArray(any)) {
    return [];
  }
  const members = any.map((alt) => (isRecord(alt) ? [...requiredOf(alt)] : [])).filter((names) => names.length > 0);
  return members.length > 1 ? [members.flat().filter((n, i, all) => all.indexOf(n) === i)] : [];
}

/** A file as the steps pass it on: an object with its `ref`, or one marked as a file. */
function isFile(prop: Schema): boolean {
  if (prop["x-kind"] === "file" || prop["x-accepts"] === "file") {
    return true;
  }
  return prop.type === "object" && isRecord(prop.properties) && isRecord(prop.properties.ref) && requiredOf(prop).has("ref");
}

const SCALAR_ITEMS = new Set(["number", "integer", "boolean"]);

/** The field of a property. Nested values the form has no own field for are written as JSON. */
function kindOf(prop: Schema, required: boolean): FieldKind {
  const widget = prop["x-widget"];
  if (typeof widget === "string" && WIDGETS.has(widget as FieldKind)) {
    return widget as FieldKind;
  }
  if (Array.isArray(prop.enum) && prop.enum.length > 0 && (prop.enum.every((v) => typeof v === "string") || prop.enum.every((v) => typeof v === "number"))) {
    return "choice";
  }
  if (prop.type === "string" && isFile(prop)) {
    // A file field of an action of another system: a file of an earlier step
    // taken as a whole, or its content typed as Base64 text (ADR 0228).
    return "value";
  }
  if (typeof prop.type === "string" && SIMPLE[prop.type] !== undefined) {
    return SIMPLE[prop.type] ?? "text";
  }
  if (isFile(prop)) {
    return "reference";
  }
  if (prop.type === "array") {
    const items = prop.items;
    if (!isRecord(items) || items.type === "string" || (typeof items.type === "string" && SCALAR_ITEMS.has(items.type))) {
      return "list";
    }
    return isFile(items) ? "reference" : "json";
  }
  if (prop.type === "object") {
    const extra = prop.additionalProperties;
    const named = !isRecord(prop.properties) || Object.keys(prop.properties).length === 0;
    return named && isRecord(extra) && typeof extra.type === "string" && SIMPLE[extra.type] !== undefined ? "pairs" : "json";
  }
  if (prop.type === undefined) {
    // Any value: a fixed text or structured data may be typed, or a value picked.
    return "value";
  }
  return required ? "reference" : "json";
}

function bound(name: "min" | "max" | "maxLength", value: unknown): Partial<Record<typeof name, number>> {
  return typeof value === "number" && Number.isFinite(value) ? { [name]: value } : {};
}

/** The label of a property without a title: a file or content given directly, else its name. */
function fallbackLabel(name: string, prop: Schema, lang: Language): string {
  if (isFile(prop)) {
    return text(lang, "field.file");
  }
  if (prop.contentEncoding === "base64") {
    return text(lang, "field.base64");
  }
  return name;
}

function itemsOf(prop: Schema): NonNullable<Field["items"]> {
  const items = isRecord(prop.items) ? prop.items : undefined;
  if (items === undefined) {
    return "any";
  }
  return items.type === "number" || items.type === "integer" ? "number" : items.type === "string" ? "string" : "any";
}

/** The properties in the order of "x-order" (the catalogue is stored without key order); the rest after them. */
function ordered<T>(props: readonly (readonly [string, T])[], schema: Schema | undefined): (readonly [string, T])[] {
  const order = schema !== undefined && Array.isArray(schema["x-order"]) ? (schema["x-order"] as unknown[]).filter((n): n is string => typeof n === "string") : [];
  if (order.length === 0) {
    return [...props];
  }
  const rank = (name: string): number => {
    const at = order.indexOf(name);
    return at === -1 ? order.length : at;
  };
  return [...props].sort((a, b) => rank(a[0]) - rank(b[0]));
}

/** One field per property of the schema, in its order. */
export function fieldsOf(schema: Schema | undefined, lang: Language): Field[] {
  const required = requiredOf(schema);
  const props = ordered(properties(schema), schema);
  const kinds = new Map(props.map(([name, prop]) => [name, kindOf(prop, required.has(name))]));
  // In a group the file is the usual way; content given directly is the other one.
  const groups = groupsOf(schema).map((members, i) => {
    const known = members.filter((m) => kinds.has(m));
    const preferred = known.find((m) => kinds.get(m) === "reference") ?? known[0] ?? "";
    // The preferred member first, so hints name the usual way first.
    return { id: `g${i}`, members: [preferred, ...known.filter((m) => m !== preferred)], preferred };
  });
  const out: Field[] = [];
  for (const [name, prop] of props) {
    const kind = kinds.get(name) ?? "json";
    const titles = isRecord(prop["x-enum-titles"]) ? prop["x-enum-titles"][lang] : undefined;
    const label = localized(prop, "title", lang);
    const group = groups.find((g) => g.members.includes(name));
    const level = prop["x-level"] === "main" || prop["x-level"] === "more" ? prop["x-level"] : required.has(name) || group?.preferred === name ? "main" : "more";
    const numeric = kind === "choice" && (prop.enum as unknown[]).every((v) => typeof v === "number");
    out.push({
      name,
      kind,
      label: label === "" ? fallbackLabel(name, prop, lang) : label,
      help: localized(prop, "description", lang) || (kind === "value" && isFile(prop) ? text(lang, "field.fileHelp") : ""),
      required: required.has(name),
      level,
      ...(kind === "choice"
        ? {
            options: (prop.enum as (string | number)[]).map((value, i) => ({
              value: String(value),
              label: Array.isArray(titles) && typeof titles[i] === "string" ? titles[i] : String(value),
            })),
          }
        : {}),
      ...(numeric ? { numeric: true } : {}),
      ...(isFile(prop) || (prop.type === "array" && isRecord(prop.items) && isFile(prop.items)) ? { accepts: "file" as const } : {}),
      ...(group === undefined ? {} : { group }),
      ...(kind === "list" ? { items: itemsOf(prop) } : {}),
      ...(kind === "list" && isRecord(prop.items) && typeof prop.items.pattern === "string" ? { itemPattern: prop.items.pattern } : {}),
      ...(kind === "pairs" && prop["x-widget"] !== "pairs" ? { looseNames: true } : {}),
      ...(prop.default !== undefined ? { preset: true } : {}),
      ...(prop["x-level"] === "more" && !required.has(name) ? { rare: true } : {}),
      ...(Array.isArray(prop["x-suggestions"]) && prop["x-suggestions"].every((v) => typeof v === "string")
        ? { suggestions: (prop["x-suggestions"] as string[]).slice(0, 200) }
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

// An expression and, inside it, a read of the trigger's data:
// `trigger.data.invoice` or `trigger.data['invoice']`.
const EXPRESSION = /\$\{[^}]*\}/g;
const TRIGGER_READ = /\btrigger\.data(?:\.([A-Za-z_][A-Za-z0-9_]*)|\[\s*['"]([^'"\]]+)['"]\s*\])/g;

/** The top-level fields of the trigger's data the text reads. */
function triggerFieldsIn(value: string): string[] {
  const out: string[] = [];
  for (const expression of value.matchAll(EXPRESSION)) {
    for (const read of expression[0].matchAll(TRIGGER_READ)) {
      out.push(read[1] ?? read[2] ?? "");
    }
  }
  return out;
}

/** A read of the trigger's data by a step: the step, its field and the data field. */
interface TriggerRead {
  readonly step: string;
  readonly name: string;
  readonly field: string;
  /** The label of the field that reads, e.g. "Betreff"; it survives a reload, the trigger's label may not. */
  readonly label: string;
  readonly data: string;
}

/**
 * Every read of the trigger's data in the steps: in the fields of their
 * block, their name, their condition and the conditions of a branch. The question before a trigger is removed
 * counts the findings these reads give, so both name the same steps.
 */
function triggerReads(definition: Definition, blocks: readonly BlockChoice[], lang: Language): TriggerRead[] {
  const out: TriggerRead[] = [];
  for (const id of stepIds(definition)) {
    const step = findStep(definition, id)?.step;
    if (step === undefined) {
      continue;
    }
    const block = blocks.find((b) => b.type === step.type);
    const name = stepName(step, block);
    const places: [string, string, unknown][] = [];
    if (block !== undefined) {
      const values = settingsOf(step, settingsKey(block));
      for (const field of fieldsOf(block.schema, lang)) {
        places.push([field.name, field.label, values[field.name]]);
      }
    }
    // The name and the condition of the step, and the conditions of a branch's cases.
    places.push(["title", text(lang, "editor.stepTitle"), step.title], ["when", text(lang, "inspector.condition"), step.when]);
    if (Array.isArray(step.cases)) {
      for (const c of step.cases) {
        places.push(["cases", text(lang, "inspector.condition"), isRecord(c) ? c.when : undefined]);
      }
    }
    for (const [field, label, value] of places) {
      for (const part of strings(value)) {
        for (const data of triggerFieldsIn(part)) {
          out.push({ step: id, name, field, label, data });
        }
      }
    }
  }
  return out;
}

/** Built-in triggers whose data are their start fields only. */
const NO_DATA_WITHOUT_FIELDS: ReadonlySet<string> = new Set(["manual@1", "api@1", "mcp@1"]);

function intersect(a: ReadonlySet<string>, b: ReadonlySet<string>): Set<string> {
  return new Set([...a].filter((k) => b.has(k)));
}

/** The declared fields of a data schema, of every variant of an `anyOf`; null when it is open. */
function declaredFields(schema: Schema | undefined): Set<string> | null {
  if (schema === undefined) {
    return null;
  }
  const variants: unknown[] = Array.isArray(schema.anyOf) ? schema.anyOf : [schema];
  let out: Set<string> | null = null;
  for (const variant of variants) {
    const props = isRecord(variant) ? variant.properties : undefined;
    if (!isRecord(props)) {
      return null;
    }
    const keys = new Set(Object.keys(props));
    out = out === null ? keys : intersect(out, keys);
  }
  return out;
}

/**
 * The fields of the trigger's data a step may read, as flow-api's check of
 * the trigger fields takes them (FLOW-TRIGGER-FIELD-UNKNOWN): those every
 * trigger that declares its data brings; a trigger with open data is left
 * out, and with none declaring any field may be right (null). `server` tells
 * whether flow-api checks them too: only when every trigger is a provider's.
 * Without a trigger no field is there.
 */
function triggerFields(definition: Definition, blocks: readonly BlockChoice[]): { fields: Set<string> | null; server: boolean } {
  const triggers = triggersOf(definition);
  if (triggers.length === 0) {
    return { fields: new Set(), server: false };
  }
  let fields: Set<string> | null = null;
  let server = true;
  for (const trigger of triggers) {
    const block = blocks.find((b) => b.type === trigger.type);
    if (block?.kind !== "trigger" || typeof trigger.type !== "string" || !PROVIDER_TYPE_PATTERN.test(trigger.type)) {
      server = false;
    }
    // A start by hand, over the interface or as a function brings only the
    // start fields it declares: none without them (not open data).
    const declared =
      trigger.input_schema === undefined && typeof trigger.type === "string" && NO_DATA_WITHOUT_FIELDS.has(trigger.type)
        ? new Set<string>()
        : declaredFields(triggerData(trigger, block));
    if (declared !== null) {
      fields = fields === null ? declared : intersect(fields, declared);
    }
  }
  return { fields, server };
}

/**
 * The plain name of a field of the trigger's data: its title in the schema of
 * a trigger of the workflow, else of a trigger it had before, else of a
 * trigger block that brings it, else its name.
 */
export function triggerFieldName(
  definition: Definition,
  blocks: readonly BlockChoice[],
  lang: Language,
  name: string,
  former: readonly Schema[] = [],
): string {
  const schemas = [
    ...[...triggersOf(definition), ...former].map((trigger) => triggerData(trigger, blocks.find((b) => b.type === trigger.type))),
    ...blocks.filter((b) => b.kind === "trigger").map((b) => b.output),
  ];
  for (const schema of schemas) {
    const prop = isRecord(schema) && isRecord(schema.properties) ? schema.properties[name] : undefined;
    if (isRecord(prop)) {
      return fieldTitle(name, prop, lang);
    }
  }
  return name;
}

/**
 * The identity a trigger needs, as flow-api's check of `run_as` asks it: a
 * schedule or an event of a provider starts without a person and needs a
 * service account; a provider's webhook and the failure of another workflow
 * need the mode `service`; a person's webhook runs as that person.
 */
function identityProblems(definition: Definition, blocks: readonly BlockChoice[]): Problem[] {
  const spec = definition.spec;
  const runAs = isRecord(spec) && isRecord(spec.run_as) ? spec.run_as : null;
  if (runAs === null) {
    return [];
  }
  const service = runAs.mode === "service";
  // A run as the owner starts by itself under the owner's delegation (ADR 0214).
  const owner = runAs.mode === "owner";
  const account = owner || (service && typeof runAs.identity === "string" && runAs.identity !== "");
  // As in flow-api: a person's webhook is refused in every mode but `caller`.
  const out: Problem[] = [];
  for (const trigger of triggersOf(definition)) {
    const type = typeof trigger.type === "string" ? trigger.type : "";
    const id = String(trigger.id ?? "");
    const at = { step: id, field: "", values: { step: stepName(trigger, blocks.find((b) => b.type === type)) } };
    if (!account && PROVIDER_TYPE_PATTERN.test(type)) {
      if (type.startsWith("schedule/")) {
        out.push({ code: "FLOW-SCHEDULE-NO-SA", ...at });
      } else if (!type.startsWith("webhook/")) {
        out.push({ code: "FLOW-EVENT-NO-SA", ...at });
      }
    }
    if ((runAs.mode === "caller" || owner) && (type.startsWith("webhook/") || type === "workflow@1")) {
      out.push({ code: "FLOW-IDENTITY-SERVICE-REQUIRED", ...at });
    }
    if (owner && type === "webhook@1") {
      out.push({ code: "FLOW-IDENTITY-SERVICE-REQUIRED", ...at });
    } else if (runAs.mode !== "caller" && type === "webhook@1") {
      out.push({ code: "FLOW-IDENTITY-WEBHOOK-PERSON", ...at });
    }
  }
  return out;
}

/**
 * What the shape of the steps still lacks: a case without a condition and a
 * lane without steps (the definition asks at least one step in each). Both
 * are a value missing in the step that holds them; the field of an empty lane
 * is `lane:<its list>`, so the finding leads to the lane's insert point. An
 * empty "Sonst" is none: it is left out when the draft is stored.
 */
function structureProblems(definition: Definition, blocks: readonly BlockChoice[], lang: Language): Problem[] {
  const out: Problem[] = [];
  for (const id of stepIds(definition)) {
    const found = findStep(definition, id);
    if (found === null) {
      continue;
    }
    const { step } = found;
    const block = blocks.find((b) => b.type === step.type);
    const name = block === undefined ? id : stepName(step, block);
    const pointer = `${found.list}/${found.index}`;
    if (typeof step.type === "string" && step.type.startsWith("switch@") && Array.isArray(step.cases)) {
      step.cases.forEach((c: unknown, n: number) => {
        const when = c !== null && typeof c === "object" ? (c as Record<string, unknown>).when : undefined;
        if (typeof when !== "string" || when.trim() === "") {
          out.push({ code: "FLOW-REQUIRED-MISSING", step: id, field: `case-${n}`, values: { step: name, field: text(lang, "branch.conditionOf", { n: String(n + 1) }), kind: text(lang, "editor.kindStep") } });
        }
      });
    }
    // An empty "Sonst" is no finding: there the run goes on after the branch.
    const otherwise = `${pointer}/default`;
    for (const [items, at] of nestedLists(step, pointer)) {
      if (items.length === 0 && at !== otherwise) {
        const lane = laneText(lang, laneName(step, pointer, at), (subject) => {
          const field = /^trigger\.data\.([A-Za-z0-9_]+)$/.exec(subject)?.[1];
          return field === undefined ? subjectName(subject) : triggerFieldName(definition, blocks, lang, field);
        });
        // Named as on the canvas: a try step around one step by that step.
        const inner = typeof step.type === "string" && step.type.startsWith("try@") && Array.isArray(step.steps) && step.steps.length === 1 && isRecord(step.steps[0]) ? step.steps[0] : null;
        const owner = inner === null ? name : text(lang, "editor.guardedName", { step: stepName(inner, blocks.find((b) => b.type === inner.type)) });
        out.push({
          code: "FLOW-REQUIRED-MISSING",
          step: id,
          field: `lane:${at}`,
          values: { step: owner, field: text(lang, "editor.laneStep", { lane }), kind: text(lang, "editor.kindStep") },
          what: text(lang, "editor.laneEmpty", { lane, step: owner }),
        });
      }
    }
  }
  return out;
}

/** Missing required values and values taken from steps that are not there. */
export function checkDefinition(
  definition: Definition,
  blocks: readonly BlockChoice[],
  lang: Language,
  /** The triggers the workflow had last, e.g. before a removal: they still name their fields. */
  former: readonly Schema[] = [],
): Problem[] {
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
    const kind = text(lang, triggersOf(definition).includes(step) ? "editor.kindTrigger" : "editor.kindStep");
    const values = settingsOf(step, settingsKey(block));
    // Per step the missing values come first, then the broken references.
    const references: Problem[] = [];
    const fields = fieldsOf(block.schema, lang);
    for (const field of fields) {
      const value = values[field.name];
      // A present empty object is a value to flow-api ("required" asks for
      // the key; set@1 with `values: {}` goes on and sets nothing), unless
      // its schema asks for properties. Who decides or is notified (the
      // widget "principals": approval@1 `assignees`, notify@1 `to`, …) has
      // `minProperties: 1` in the definition schema, which the catalogue
      // does not carry. The form itself never writes an empty object.
      const prop = isRecord(block.schema) && isRecord(block.schema.properties) ? block.schema.properties[field.name] : undefined;
      const needsProperties = isRecord(prop) && ((typeof prop.minProperties === "number" && prop.minProperties > 0) || prop["x-widget"] === "principals");
      const presentObject = isRecord(value) && !needsProperties;
      if (field.required && isEmpty(value) && !presentObject) {
        out.push({ code: "FLOW-REQUIRED-MISSING", step: id, field: field.name, values: { step: name, field: field.label, kind } });
      }
      // Of a group one member is needed; the finding stands at the preferred one.
      if (field.group?.preferred === field.name && field.group.members.every((m) => isEmpty(values[m]))) {
        out.push({ code: "FLOW-REQUIRED-MISSING", step: id, field: field.name, values: { step: name, field: field.label, kind } });
      }
      for (const part of strings(value)) {
        for (const match of part.matchAll(REFERENCE)) {
          const target = match[1] ?? match[2] ?? "";
          if (!ids.has(target)) {
            references.push({
              code: "FLOW-REF-MISSING",
              step: id,
              field: field.name,
              values: { step: name, value: `${stepPath(target)}${match[3] ?? ""}` },
            });
          }
        }
      }
    }
    out.push(...references);
    // A block that acts through a connection (a file in a folder, a mail
    // box) cannot work without one; the release does not refuse it.
    if (block.connects === true && (typeof step.connection !== "string" || step.connection.trim() === "")) {
      out.push({ code: "FLOW-CONNECTION-MISSING", step: id, field: "connection", values: { step: name, kind }, warning: true });
    }
  }
  out.push(...structureProblems(definition, blocks, lang));
  // A read of a step that has not run there, in document order, as flow-api checks it.
  // The finding names who reads which step; outside the steps the place.
  const named = (id: string): string => {
    const found = findStep(definition, id)?.step;
    return found === undefined ? id : stepName(found, blocks.find((b) => b.type === found.type));
  };
  for (const { reader, read, place } of forwardReads(definition)) {
    const trigger = place?.startsWith("trigger:") === true ? place.slice("trigger:".length) : null;
    const triggerStep = trigger === null ? undefined : triggersOf(definition).find((t) => t.id === trigger);
    const who =
      place === undefined
        ? text(lang, "editor.forward.step", { step: named(reader) })
        : trigger !== null
          ? text(lang, "editor.forward.trigger", { name: triggerStep === undefined ? trigger : stepName(triggerStep, blocks.find((b) => b.type === triggerStep.type)) })
          : text(lang, place === "concurrency" ? "editor.forward.concurrency" : place === "on_failure" ? "editor.forward.onFailure" : "editor.forward.spec");
    out.push({
      code: "FLOW-EXPR-FORWARD-REFERENCE",
      // A trigger is opened by "Zum Feld"; a place of the whole workflow has no field there.
      step: place === undefined ? reader : (trigger ?? ""),
      // On a trigger "Zum Feld" leads to its condition.
      field: trigger !== null ? "when" : "",
      values: { step: reader, read },
      what: text(lang, "editor.forward.what", { who, read: named(read) }),
      ...(place !== undefined && trigger === null ? { nowhere: true as const } : {}),
    });
  }
  // A draft without a trigger: one finding, and every read of the trigger's
  // data names its field; with triggers a field the triggers do not bring.
  // A read flow-api does not check itself (a built-in trigger) is a warning.
  const triggers = triggersOf(definition);
  if (triggers.length === 0) {
    out.unshift({ code: "FLOW-TRIGGER-MISSING", step: "", field: "", values: {} });
  }
  const { fields, server } = triggerFields(definition, blocks);
  if (fields !== null) {
    for (const read of triggerReads(definition, blocks, lang)) {
      if (!fields.has(read.data)) {
        // Without the trigger that named it (after a reload) the value has
        // only its key: the sentence then names the field that reads it.
        const named = triggerFieldName(definition, blocks, lang, read.data, former);
        const unnamed = named === read.data;
        const field = text(lang, "origin.fromTrigger", { field: named });
        // A field of a trigger the workflow had before is gone; any other was never there.
        const gone = former.some((t) => declaredFields(triggerData(t, blocks.find((b) => b.type === t.type)))?.has(read.data) === true);
        out.push({
          code: gone ? "FLOW-REF-MISSING" : "FLOW-TRIGGER-FIELD-UNKNOWN",
          step: read.step,
          field: read.field,
          values: { step: read.name, value: field, read: read.data },
          ...(unnamed ? { what: text(lang, gone ? "editor.triggerValueGone" : "editor.triggerValueUnknown", { step: read.name, field: read.label }) } : {}),
          ...(server ? {} : { warning: true as const }),
        });
      }
    }
  }
  out.push(...identityProblems(definition, blocks));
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

// -- values of earlier steps ---------------------------------------------------------------

/** How deep the picker offers fields of nested objects, e.g. `trigger.data.body.order`. */
const MAX_DEPTH = 3;
/** Step lists that run only on compensation; their values are no one's input. */
const COMPENSATE = "/compensate";
/** Fields of a step that hold nested steps. */
const NESTED_KEYS = new Set(["steps", "cases", "default", "catch", "finally", "branches", "compensate"]);
/** Blocks that hold steps; their errors are the errors of those steps. */
const CONTAINERS = new Set(["switch", "for", "repeat", "parallel", "try", "block"]);

type Step = Readonly<Record<string, unknown>>;

function fieldTitle(name: string, prop: Schema, lang: Language): string {
  const title = localized(prop, "title", lang);
  return title === "" ? name : title;
}

/**
 * The fields of a schema with their path below `base`, nested objects one
 * level per depth ("Body › Nummer"); a file stays one value.
 */
function fieldsBelow(schema: Schema | undefined, lang: Language, depth = 1): { path: string; title: string; prop: Schema }[] {
  const out: { path: string; title: string; prop: Schema }[] = [];
  for (const [name, prop] of properties(schema)) {
    const title = fieldTitle(name, prop, lang);
    out.push({ path: name, title, prop });
    if (depth < MAX_DEPTH && prop.type === "object" && !isFile(prop)) {
      for (const inner of fieldsBelow(prop, lang, depth + 1)) {
        out.push({ path: `${name}.${inner.path}`, title: `${title} › ${inner.title}`, prop: inner.prop });
      }
    }
  }
  return out;
}

/**
 * What a draft brings so far, for the choice of blocks: whether a trigger or
 * a step gives any value, and whether one gives a file. A step whose block
 * declares no output still passes something on.
 */
export function draftGives(definition: Definition, blocks: readonly BlockChoice[]): { readonly data: boolean; readonly file: boolean } {
  const schemas: (Schema | undefined)[] = triggersOf(definition).map((t) => triggerData(t, blocks.find((b) => b.type === t.type)));
  const ids = stepIds(definition);
  for (const id of ids) {
    const step = findStep(definition, id)?.step;
    schemas.push(blocks.find((b) => b.type === step?.type)?.output);
  }
  let data = ids.length > 0;
  let file = false;
  for (const schema of schemas) {
    for (const { prop } of fieldsBelow(schema, "en")) {
      data = true;
      file = file || isFile(prop) || (prop.type === "array" && isRecord(prop.items) && isFile(prop.items));
    }
  }
  return { data, file };
}

/** The values of one trigger's own data, for its condition "Nur starten, wenn …". */
export function ownTriggerSources(definition: Definition, id: string, blocks: readonly BlockChoice[], lang: Language): Source[] {
  return triggerSources(definition, blocks, lang, triggersOf(definition).filter((t) => t.id === id), false);
}

/** The trigger values every trigger brings, nested fields included, with their origin. */
function triggerSources(
  definition: Definition,
  blocks: readonly BlockChoice[],
  lang: Language,
  triggers: readonly Readonly<Record<string, unknown>>[] = triggersOf(definition),
  withStart = true,
): Source[] {
  let common: Map<string, Source> | undefined;
  for (const trigger of triggers) {
    const schema = triggerData(trigger, blocks.find((b) => b.type === trigger.type));
    const found = new Map<string, Source>();
    for (const { path, title, prop } of fieldsBelow(schema, lang)) {
      found.set(path, {
        reference: `\${trigger.data.${path}}`,
        label: title,
        sample: sampleOf(prop, lang),
        group: text(lang, "origin.groupTrigger"),
        origin: text(lang, "origin.fromTrigger", { field: title }),
        ...(isFile(prop) ? { file: true } : {}),
        schema: prop,
      });
    }
    const before: Map<string, Source> = common ?? found;
    common = new Map([...before].filter((entry) => found.has(entry[0])));
  }
  return [...(common?.values() ?? []), ...(withStart && triggers.length > 0 ? startValues(lang) : [])];
}

/** What every start brings besides the data of its trigger: its id and who started it. */
function startValues(lang: Language): Source[] {
  const group = text(lang, "origin.groupTrigger");
  return [
    { reference: "${trigger.id}", label: text(lang, "origin.startId"), sample: "4711", group, origin: text(lang, "origin.startId") },
    { reference: "${trigger.started_by}", label: text(lang, "origin.startedBy"), sample: text(lang, "origin.startedBySample"), group, origin: text(lang, "origin.startedBy") },
  ];
}

function blockOf(step: Step, blocks: readonly BlockChoice[]): BlockChoice | undefined {
  return blocks.find((b) => b.type === step.type);
}

function baseType(step: Step): string {
  return typeof step.type === "string" ? (step.type.split("@")[0] ?? "") : "";
}

/** Whether the output of a step may be missing at a later step: it runs only under a condition or may fail quietly. */
function mayBeSkipped(step: Step): boolean {
  return step.when !== undefined || step.on_error === "continue";
}

/** The values a step passes on: its output fields, else its whole output. */
function stepSources(step: Step, blocks: readonly BlockChoice[], lang: Language, optional: boolean): Source[] {
  const block = blockOf(step, blocks);
  const id = String(step.id ?? "");
  const name = stepName(step, block);
  const output = block?.output;
  const own = optional || mayBeSkipped(step);
  const base = { group: text(lang, "origin.groupStep", { step: name }), ...(own ? { optional: true } : {}) };
  const make = (path: string, title: string, prop: Schema): Source => {
    const label = text(lang, "origin.fromStep", { field: title, step: name });
    return {
      reference: path === "" ? `\${${stepPath(id)}.output}` : `\${${stepPath(id)}.output.${path}}`,
      label,
      sample: sampleOf(prop, lang),
      origin: label,
      ...(isFile(prop) ? { file: true } : {}),
      schema: prop,
      ...base,
    };
  };
  if (output === undefined) {
    // A provider or link action without a declared output is taken whole.
    return block !== undefined && block.settings !== "step" && block.kind === "step" ? [make("", text(lang, "origin.result"), {})] : [];
  }
  const from = output["x-properties-from"];
  if (typeof from === "string") {
    // The output holds the names of the step's own values (`set`).
    const named = step[from];
    return isRecord(named) ? Object.keys(named).filter((k) => NAME.test(k)).map((k) => make(k, k, {})) : [];
  }
  const fields = fieldsBelow(output, lang);
  const whole = fields.length === 0 || isFile(output);
  const title = localized(output, "title", lang);
  return [...(whole ? [make("", title === "" ? text(lang, "origin.result") : title, output)] : []), ...fields.map((f) => make(f.path, f.title, f.prop))];
}

/** A step and every step nested in it, in walk order, compensation left out. */
function withNested(step: Step): Step[] {
  const out: Step[] = [step];
  for (const [list, pointer] of nestedLists(step, "")) {
    if (pointer.startsWith(COMPENSATE)) {
      continue;
    }
    for (const inner of list) {
      if (isRecord(inner)) {
        out.push(...withNested(inner));
      }
    }
  }
  return out;
}

/** The values the steps of a list leave behind for a step after them. */
function afterSteps(steps: readonly Step[], blocks: readonly BlockChoice[], lang: Language, optional: boolean): Source[] {
  const out: Source[] = [];
  for (const step of steps) {
    out.push(...stepSources(step, blocks, lang, optional));
    const kind = baseType(step);
    if (kind === "batch") {
      continue; // its steps run in runs of their own
    }
    // Inside a section a step runs when the section does; in any other
    // container (a case, a branch, a loop, a try) it may not have run.
    const inner = kind === "block" ? optional || mayBeSkipped(step) : true;
    for (const [list, pointer] of nestedLists(step, "")) {
      if (!pointer.startsWith(COMPENSATE)) {
        out.push(...afterSteps(list.filter(isRecord), blocks, lang, inner));
      }
    }
  }
  return out;
}

interface Frame {
  readonly items: readonly Step[];
  readonly index: number;
  /** The step whose nested list `items` is, and the pointer of the list below it. */
  readonly owner: Step | null;
  readonly list: string;
}

/** The lists from the main list down to the step, with its place in each. */
function framesTo(definition: Definition, id: string): Frame[] | null {
  const visit = (items: readonly Step[], owner: Step | null, list: string, above: Frame[]): Frame[] | null => {
    for (let index = 0; index < items.length; index++) {
      const item = items[index];
      if (item === undefined) {
        continue;
      }
      const here = [...above, { items, index, owner, list }];
      if (item.id === id) {
        return here;
      }
      for (const [nested, pointer] of nestedLists(item, "")) {
        const found = visit(nested.filter(isRecord), item, pointer, here);
        if (found !== null) {
          return found;
        }
      }
    }
    return null;
  };
  const spec = isRecord(definition.spec) ? definition.spec : {};
  return visit(Array.isArray(spec.steps) ? spec.steps.filter(isRecord) : [], null, "", []);
}

/** The item of a loop and, when the list it walks has known fields, those fields. */
function itemSources(loop: Step, found: readonly Source[], blocks: readonly BlockChoice[], lang: Language): Source[] {
  const name = stepName(loop, blockOf(loop, blocks));
  const group = text(lang, "origin.groupLoop", { loop: name });
  const items = typeof loop.items === "string" ? loop.items.replace(/\s+/g, "") : "";
  const list = found.find((s) => s.reference.replace(/\s+/g, "") === items)?.schema;
  const element = isRecord(list?.items) ? list.items : {};
  const whole = text(lang, "origin.item", { loop: name });
  return [
    { reference: "${item}", label: whole, sample: sampleOf(element, lang), group, origin: whole, schema: element, ...(isFile(element) ? { file: true } : {}) },
    ...fieldsBelow(element, lang).map(({ path, title, prop }) => {
      const label = text(lang, "origin.itemField", { field: title, loop: name });
      return { reference: `\${item.${path}}`, label, sample: sampleOf(prop, lang), group, origin: label, schema: prop, ...(isFile(prop) ? { file: true } : {}) };
    }),
  ];
}

/** The errors of the steps of a try, for its error path. */
function errorSources(steps: readonly Step[], blocks: readonly BlockChoice[], lang: Language): Source[] {
  return steps
    .flatMap(withNested)
    .filter((s) => !CONTAINERS.has(baseType(s)))
    .map((s) => {
      const name = stepName(s, blockOf(s, blocks));
      const label = text(lang, "origin.error", { step: name });
      return { reference: `\${${stepPath(String(s.id ?? ""))}.error}`, label, sample: "{…}", group: text(lang, "origin.groupStep", { step: name }), origin: label, optional: true };
    });
}

/**
 * The values a step can take, in the order they come about: the trigger's
 * data (fields every trigger brings), the outputs of the steps that run
 * before it, the item of each loop it is in and, in the error path of a
 * try, the errors of the steps tried. Steps of another case or branch, the
 * step itself and later steps are not offered. A value whose step may not
 * have run (a condition, a case, a loop, a try) is marked optional.
 */
export function valuesBefore(definition: Definition, stepId: string, blocks: readonly BlockChoice[], lang: Language): Source[] {
  const out: Source[] = triggerSources(definition, blocks, lang);
  const frames = framesTo(definition, stepId) ?? [];
  for (const frame of frames) {
    const owner = frame.owner;
    const kind = owner === null ? "" : baseType(owner);
    if (owner !== null && (kind === "for" || kind === "batch") && frame.list === "/steps") {
      out.push(...itemSources(owner, out, blocks, lang));
    }
    if (owner !== null && kind === "try" && (frame.list === "/catch" || frame.list === "/finally")) {
      const tried = Array.isArray(owner.steps) ? owner.steps.filter(isRecord) : [];
      out.push(...afterSteps(tried, blocks, lang, true), ...errorSources(tried, blocks, lang));
      if (frame.list === "/finally" && Array.isArray(owner.catch)) {
        out.push(...afterSteps(owner.catch.filter(isRecord), blocks, lang, true));
      }
    }
    out.push(...afterSteps(frame.items.slice(0, frame.index), blocks, lang, false));
  }
  const seen = new Set<string>();
  return out.filter((s) => !seen.has(s.reference) && seen.add(s.reference) !== undefined);
}

/** The steps that read an output of a step, each read with the path below `output`. */
function* readsOf(definition: Definition, stepId: string): Generator<{ readonly step: Readonly<Record<string, unknown>>; readonly path: string }> {
  const escaped = stepId.replace(/[^a-z0-9_]/g, "\\$&");
  const pattern = new RegExp(`\\bsteps(?:\\.${escaped}|\\[\\s*['"]${escaped}['"]\\s*\\])\\.output((?:\\.[A-Za-z0-9_]+)*)(?![A-Za-z0-9_-])`, "g");
  for (const id of stepIds(definition)) {
    const step = findStep(definition, id)?.step;
    if (step === undefined || id === stepId) {
      continue;
    }
    // Only the step's own settings: its nested steps are visited on their own,
    // of the cases of a branch only their conditions.
    const own: Record<string, unknown> = Object.fromEntries(Object.entries(step).filter(([k]) => !NESTED_KEYS.has(k)));
    if (Array.isArray(step.cases)) {
      own.cases = step.cases.map((c) => (isRecord(c) ? c.when : undefined));
    }
    for (const value of strings(own)) {
      for (const match of value.matchAll(pattern)) {
        yield { step, path: match[1] ?? "" };
      }
    }
  }
}

/** Where later steps read the outputs of a step: per reference the names of those steps. */
export function usagesOf(definition: Definition, stepId: string, blocks: readonly BlockChoice[]): Map<string, string[]> {
  const out = new Map<string, string[]>();
  const at = stepPath(stepId);
  for (const { step, path } of readsOf(definition, stepId)) {
    const name = stepName(step, blockOf(step, blocks));
    // A read of a nested field counts for each field above it too.
    const parts = path.split(".").filter((p) => p !== "");
    for (let n = 0; n <= parts.length; n++) {
      const reference = n === 0 ? `\${${at}.output}` : `\${${at}.output.${parts.slice(0, n).join(".")}}`;
      const names = out.get(reference) ?? [];
      if (!names.includes(name)) {
        out.set(reference, [...names, name]);
      }
    }
  }
  return out;
}

/** Whether a block of a connected system sends (mail, web call); a notice inside the platform does not count. */
function sendsOutside(type: unknown, blocks: readonly BlockChoice[]): boolean {
  return typeof type === "string" && type.includes("/") && blocks.find((b) => b.type === type)?.effect === "send";
}

/**
 * The name of a step that sends what this step puts out, itself or through
 * steps between them; null when none is found. Only a hint: values that go
 * through a store, a subflow or a condition are not followed.
 */
export function sentBy(definition: Definition, stepId: string, blocks: readonly BlockChoice[]): string | null {
  const own = findStep(definition, stepId)?.step;
  if (own !== undefined && Array.isArray(own.tools) && own.tools.some((t) => isRecord(t) && (t.effect === "send" || sendsOutside(t.type, blocks)))) {
    return stepName(own, blockOf(own, blocks));
  }
  // An answer goes back to what started the run: outside when a connected system did, as by a webhook.
  const answersLeave = triggersOf(definition).some((t) => String(t.type ?? "").includes("/"));
  const seen = new Set([stepId]);
  for (const id of seen) {
    for (const { step } of readsOf(definition, id)) {
      if (sendsOutside(step.type, blocks) || (answersLeave && String(step.type ?? "").startsWith("answer@"))) {
        return stepName(step, blockOf(step, blocks));
      }
      seen.add(String(step.id ?? ""));
    }
  }
  return null;
}

/** What a step passes on to later steps, with the steps that read it; empty when it passes nothing on. */
export function outputsOf(definition: Definition, stepId: string, blocks: readonly BlockChoice[], lang: Language): Output[] {
  const step = findStep(definition, stepId)?.step;
  if (step === undefined) {
    return [];
  }
  const used = usagesOf(definition, stepId, blocks);
  // The fields of the first level; nested ones are read through them.
  const top = /^\$\{steps(?:\.[a-z][a-z0-9_]*|\['[a-z][a-z0-9_-]*'\])\.output(\.[A-Za-z0-9_]+)?\}$/;
  return stepSources(step, blocks, lang, false)
    .filter((s) => top.test(s.reference))
    .map((s) => ({
      reference: s.reference,
      label: s.schema === undefined ? s.label : fieldTitleOf(s, lang),
      help: s.schema === undefined ? "" : localized(s.schema, "description", lang),
      sample: s.sample,
      usedIn: used.get(s.reference) ?? [],
    }));
}

function fieldTitleOf(source: Source, lang: Language): string {
  const title = source.schema === undefined ? "" : localized(source.schema, "title", lang);
  if (title !== "") {
    return title;
  }
  const last = /\.([A-Za-z0-9_]+)\}$/.exec(source.reference)?.[1];
  return last === undefined || source.reference.endsWith(".output}") ? text(lang, "origin.result") : last;
}

/** The text with every value it takes replaced by its sample, for the preview. */
export function preview(value: string, sources: readonly Source[]): string {
  return value.replace(/\$\{[^}]*\}/g, (whole) => {
    const bare = whole.replace(/\s+/g, "");
    return sources.find((s) => s.reference === bare)?.sample ?? whole;
  });
}

/** Whether a text takes a value of the trigger or of a step. */
export function takesValues(value: string): boolean {
  return /\$\{/.test(value);
}
